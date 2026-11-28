from fastapi import APIRouter

from src.controllers.dependencies import Actor, Admin, Db, Writer
from src.schemas.blind import ActualsSubmit, TrialCreate
from src.services import blind

router = APIRouter(prefix='/blind')


@router.get('/trials')
def trials(session: Db, actor: Actor):
    return blind.list_trials(session)


@router.post('/trials', status_code=202)
def enroll(payload: TrialCreate, session: Db, actor: Writer):
    return blind.enroll(session, payload, actor)


@router.get('/trials/{trial_id}')
def trial(trial_id: int, session: Db, actor: Actor):
    return blind.get_trial(session, trial_id, actor)


@router.get('/weeks')
def weeks(session: Db, actor: Actor):
    return blind.list_weeks(session)


@router.get('/weeks/{week_start}')
def week(week_start: str, session: Db, actor: Actor):
    return blind.week_info(session, week_start)


@router.post('/weeks/{week_start}/actuals', status_code=201)
def actuals(week_start: str, payload: ActualsSubmit, session: Db, actor: Admin):
    return blind.submit_actuals(session, week_start, payload.readings, actor)
