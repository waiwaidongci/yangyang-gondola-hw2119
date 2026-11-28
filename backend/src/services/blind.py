"""Enrollment, shared readings, scoring and publication for weekly blind trials."""

import json
import logging

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from src.config.database import Session
from src.constants.workflow import BlindStatus, Role
from src.models.blind import BlindSchedule, BlindTrial, BlindWeek
from src.models.dataset import Dataset
from src.services.audit import record
from src.services.queue import notify_worker
from src.services.runs import validate_settings
from src.utils.time import utc_stamp

from src.domain import blind as domain

SCHEDULE_ID = 1
log = logging.getLogger(__name__)


def ensure_schedule() -> None:
    """Create the single scheduling row used to serialize the week boundary."""
    with Session.begin() as session:
        if session.get(BlindSchedule, SCHEDULE_ID) is not None:
            return
        try:
            # A SAVEPOINT keeps the outer transaction usable if another process
            # inserted the same primary key first.
            with session.begin_nested():
                session.add(BlindSchedule(id=SCHEDULE_ID))
        except IntegrityError:
            pass


def lock_schedule(session) -> None:
    """Hold the cross-process lock that orders publication against enrollment."""
    row = session.scalar(select(BlindSchedule).where(BlindSchedule.id == SCHEDULE_ID).with_for_update())
    if row is None:
        raise RuntimeError('盲测周调度尚未初始化')


def _published_readings(session, before: str) -> dict[str, float]:
    """Only published weeks may contribute reviewer readings to a later lock.

    Uses a locking read so it sees publications committed before the schedule
    lock was granted, even under REPEATABLE READ.
    """
    readings = {}
    weeks = session.scalars(select(BlindWeek).where(BlindWeek.published_at.is_not(None))
                            .where(BlindWeek.week_start < before).with_for_update())
    for week in weeks:
        for row in week.actuals or []:
            readings.setdefault(row['date'], float(row['liters']))
    return readings


def _locked_training(session, dataset: Dataset, week_start: str) -> list[dict]:
    end = domain.week_end(week_start)
    ledger = {row['date']: row['liters'] for row in dataset.rows if row.get('liters') is not None}
    # A week already observed in the source ledger is not blind to its enrollees.
    if any(week_start <= day <= end for day in ledger):
        raise ValueError('该周实测已存在于台账，无法作为盲测周。')
    # Published reviewer readings only fill days the ledger itself does not already
    # hold, so a shared blind week can extend a continuous history without
    # overriding the authoritative register.
    for day, liters in _published_readings(session, week_start).items():
        if day < week_start:
            ledger.setdefault(day, liters)
    return domain.build_training({day: float(liters) for day, liters in ledger.items()
                                  if day < week_start}, week_start)


def _week_row(session, week_start: str) -> BlindWeek:
    """Read the week with a locking (current) read, then create it if absent.

    Callers already hold the schedule lock, so a locking read is safe and always
    sees the latest committed publication state rather than a stale snapshot.
    """
    week = session.scalar(select(BlindWeek).where(BlindWeek.week_start == week_start).with_for_update())
    if week is None:
        week = BlindWeek(week_start=week_start, week_end=domain.week_end(week_start))
        session.add(week)
        session.flush()
    return week


def _published_at(session, week_start: str) -> str | None:
    """Current-read publication state, never creating a week row.

    `with_for_update` forces a locking read so it cannot fall back to an older
    REPEATABLE READ snapshot taken before the schedule lock was acquired.
    """
    row = session.scalar(select(BlindWeek).where(BlindWeek.week_start == week_start).with_for_update())
    return row.published_at if row else None


def _enrollable_week(session, requested: str) -> str:
    """Roll a confirmed request forward past every already-published week."""
    effective = requested
    while _published_at(session, effective) is not None:
        effective = domain.following_week(effective)
    return effective


def _info(session, trial: BlindTrial, week: BlindWeek | None = None) -> dict:
    week = week or session.get(BlindWeek, trial.week_start)
    return {
        'id': trial.id, 'label': trial.label, 'requested_week_start': trial.requested_week_start,
        'week_start': trial.week_start, 'week_end': domain.week_end(trial.week_start),
        'dataset_id': trial.dataset_id, 'created_at': trial.created_at, 'status': trial.status,
        'settings': trial.settings, 'training_through': trial.training_through,
        'training_days': len(trial.training),
        'locked_training_checksum': domain.training_checksum(trial.training),
        'published_at': week.published_at if week else None,
    }


def list_trials(session) -> list[dict]:
    trials = session.scalars(select(BlindTrial).order_by(BlindTrial.id.desc()).limit(100))
    return [_info(session, trial) for trial in trials]


def enroll(session, payload, actor) -> dict:
    """Lock parameters and pre-week history; publication is the week boundary."""
    dataset = session.get(Dataset, payload.dataset_id)
    if dataset is None:
        raise LookupError('找不到来源台账')
    options = validate_settings(dict(payload.settings))
    requested = domain.parse_week_start(payload.requested_week_start)

    lock_schedule(session)
    effective = _enrollable_week(session, requested)
    week = _week_row(session, effective)
    training = _locked_training(session, dataset, effective)
    status = BlindStatus.QUEUED if week.actuals is not None else BlindStatus.WAITING_ACTUALS
    trial = BlindTrial(
        label=payload.label, requested_week_start=requested, week_start=effective,
        dataset_id=dataset.id, created_by=actor.id, created_at=utc_stamp(), status=status,
        settings=options, training=training, training_through=training[-1]['date'],
    )
    session.add(trial)
    session.flush()
    record(session, 'blind.enrolled', trial.id, actor.id)
    info = {**_info(session, trial, week), 'rolled_to_next_week': effective != requested}
    session.commit()
    if status == BlindStatus.QUEUED:
        notify_worker()
    return info


def submit_actuals(session, week_start: str, readings, actor) -> dict:
    """Store one shared reviewer reading set for the week and release its trials."""
    start = domain.parse_week_start(week_start)
    actuals = domain.normalize_actuals([reading.model_dump() for reading in readings], start)

    lock_schedule(session)
    week = _week_row(session, start)
    if week.published_at is not None:
        raise HTTPException(409, '该盲测周已发布，实测不能再改。')
    if week.actuals is not None:
        if week.actuals != actuals:
            raise HTTPException(409, '该盲测周已提交过实测，同周共用一套复核读数。')
        return {'week_start': start, 'week_end': domain.week_end(start),
                'queued_trials': 0, 'published_at': None}
    week.actuals = actuals
    week.actuals_by = actor.id
    week.actuals_at = utc_stamp()
    queued = 0
    for trial in session.scalars(select(BlindTrial).where(BlindTrial.week_start == start)
                                 .where(BlindTrial.status == BlindStatus.WAITING_ACTUALS)):
        trial.status = BlindStatus.QUEUED
        queued += 1
    record(session, 'blind.actuals', int(start.replace('-', '')), actor.id)
    session.commit()
    if queued:
        notify_worker()
    return {'week_start': start, 'week_end': domain.week_end(start),
            'queued_trials': queued, 'published_at': None}


def week_info(session, week_start: str) -> dict:
    start = domain.parse_week_start(week_start)
    week = session.get(BlindWeek, start, populate_existing=True)
    published = bool(week and week.published_at)
    pending = session.scalar(select(func.count()).select_from(BlindTrial)
                             .where(BlindTrial.week_start == start)
                             .where(BlindTrial.status.in_([BlindStatus.WAITING_ACTUALS,
                                                           BlindStatus.QUEUED, BlindStatus.RUNNING]))) or 0
    return {
        'week_start': start, 'week_end': domain.week_end(start),
        'published_at': week.published_at if week else None,
        'first_score_trial_id': week.first_score_trial_id if week else None,
        'pending_trials': int(pending),
        # Shared readings stay hidden until the first score is published.
        'actuals': week.actuals if published else None,
    }


def list_weeks(session) -> list[dict]:
    return [
        {'week_start': week.week_start, 'week_end': week.week_end,
         'published_at': week.published_at, 'first_score_trial_id': week.first_score_trial_id,
         'actuals': week.actuals if week.published_at else None}
        for week in session.scalars(select(BlindWeek).order_by(BlindWeek.week_start.desc()).limit(100))
    ]


def get_trial(session, trial_id: int, actor) -> dict:
    trial = session.get(BlindTrial, trial_id)
    if trial is None:
        raise LookupError('找不到盲测报名')
    week = session.get(BlindWeek, trial.week_start, populate_existing=True)
    published = bool(week and week.published_at)
    if actor.role == Role.VIEWER and not published:
        raise LookupError('找不到盲测报名')
    detail = {**_info(session, trial), 'training': trial.training,
              'preview': domain.preview(trial.training, trial.settings, trial.week_start),
              'result': trial.result if published else None, 'error': trial.error,
              'published': published}
    if published:
        detail['actuals'] = week.actuals
    return detail


def recover() -> None:
    """Re-queue interrupted scores without moving them to a newer week."""
    with Session.begin() as session:
        session.execute(update(BlindTrial).where(BlindTrial.status == BlindStatus.RUNNING)
                        .values(status=BlindStatus.QUEUED))


def claim():
    """Take the next released trial whose week already has shared readings."""
    with Session.begin() as session:
        trial = session.scalar(
            select(BlindTrial)
            .join(BlindWeek, BlindWeek.week_start == BlindTrial.week_start)
            .where(BlindTrial.status == BlindStatus.QUEUED, BlindWeek.actuals.is_not(None))
            .order_by(BlindTrial.id).limit(1)
            .with_for_update(skip_locked=True, of=BlindTrial)
        )
        if trial is None:
            return None
        trial.status = BlindStatus.RUNNING
        record(session, 'blind.started', trial.id)
        week = session.get(BlindWeek, trial.week_start)
        return trial.id, trial.training, trial.settings, week.actuals, trial.week_start


def execute(job) -> None:
    """Score one trial and publish its week together with the first finished score."""
    trial_id, training, settings, actuals, week_start = job
    result = None
    error_message = None
    try:
        result = domain.score_week(training, settings, actuals, week_start)
        json.dumps(result, ensure_ascii=False, allow_nan=False)
    except ValueError as error:
        error_message = str(error)
    except Exception:
        log.exception('盲测计分 %s 失败', trial_id)
        error_message = '计分遇到内部错误，请检查锁定数据后重试。'
    with Session.begin() as session:
        trial = session.get(BlindTrial, trial_id)
        trial.status = BlindStatus.FAILED if error_message is not None else BlindStatus.COMPLETED
        trial.result = result
        trial.error = error_message
        trial.completed_at = utc_stamp()
        record(session, 'blind.' + trial.status, trial.id)
        if error_message is None:
            # Take the same lock enrollment uses, so a concurrent sign-up either
            # lands before this publication (same week) or rolls to the next.
            lock_schedule(session)
            week = session.get(BlindWeek, trial.week_start, with_for_update=True)
            if week.published_at is None:
                week.published_at = utc_stamp()
                week.first_score_trial_id = trial.id
                record(session, 'blind.published', int(trial.week_start.replace('-', '')), trial.created_by)
