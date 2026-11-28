"""Weekly blind trials: lock parameters and prior readings, then score a whole week."""

from datetime import date, timedelta
from hashlib import sha256
from json import dumps
from math import isfinite

from . import baseline
from .backtest import ForecastCheck, error_summary
from .reports import blind_accuracy, blind_trace, final_state
from .settings import DAYS_PER_WEEK, MAX_LITERS
from .smoothing import HoltWinters

MIN_TRAINING_DAYS = 2 * DAYS_PER_WEEK


def parse_week_start(value) -> str:
    """Accept one explicit YYYY-MM-DD day that opens the seven-day blind window."""
    if not isinstance(value, str):
        raise ValueError('盲测周起始日期须为 YYYY-MM-DD。')
    text = value.strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        parsed = None
    if parsed is None or parsed.isoformat() != text:
        raise ValueError('盲测周起始日期须为有效的 YYYY-MM-DD。')
    return text


def week_dates(week_start: str) -> list[str]:
    first = date.fromisoformat(week_start)
    return [(first + timedelta(days=offset)).isoformat() for offset in range(DAYS_PER_WEEK)]


def week_end(week_start: str) -> str:
    return week_dates(week_start)[-1]


def following_week(week_start: str) -> str:
    return (date.fromisoformat(week_start) + timedelta(days=DAYS_PER_WEEK)).isoformat()


def read_actual_liters(value, line: int) -> float:
    if type(value) not in (int, float) or not isfinite(value) or not 0 <= value <= MAX_LITERS:
        raise ValueError(f'第 {line} 条实测补水量须为 0 至 {MAX_LITERS} 之间的有限数值。')
    return float(value)


def normalize_actuals(rows: list[dict], week_start: str) -> list[dict]:
    """Require exactly one numeric reading for each of the seven target days."""
    if not isinstance(rows, list) or not rows:
        raise ValueError('请提交该盲测周的实测补水量。')
    dates = week_dates(week_start)
    readings = {}
    for line, raw in enumerate(rows, start=1):
        if not isinstance(raw, dict) or raw.keys() - {'date', 'liters'}:
            raise ValueError(f'第 {line} 条实测须且仅须包含 date 和 liters。')
        try:
            day = parse_week_start(raw['date'])
        except ValueError as error:
            raise ValueError(f'第 {line} 条实测日期须为有效的 YYYY-MM-DD。') from error
        if day not in dates:
            raise ValueError(f'第 {line} 条实测日期 {day} 不在盲测周 {week_start} 的七天之内。')
        if day in readings:
            raise ValueError(f'第 {line} 条实测日期 {day} 重复。')
        readings[day] = read_actual_liters(raw['liters'], line)
    missing = [day for day in dates if day not in readings]
    if missing:
        raise ValueError(f'盲测周仍缺实测：{", ".join(missing)}。')
    return [{'date': day, 'liters': readings[day]} for day in dates]


def build_training(readings: dict[str, float], week_start: str) -> list[dict]:
    """Lock a continuous history that ends the day before the blind week starts."""
    target = date.fromisoformat(week_start)
    end = week_end(week_start)
    for day in readings:
        if week_start <= day <= end:
            raise ValueError('该周实测已存在于台账，无法作为盲测周。')
    ordered = sorted(readings)
    if not ordered:
        raise ValueError('盲测周之前没有可锁定的实测历史。')
    for earlier, later in zip(ordered, ordered[1:]):
        if (date.fromisoformat(later) - date.fromisoformat(earlier)).days != 1:
            raise ValueError('盲测周之前的训练数据须逐日连续，不能有漏录。')
    if date.fromisoformat(ordered[-1]) != target - timedelta(days=1):
        raise ValueError(f'锁定历史须逐日覆盖到 {target - timedelta(days=1)}，请先补齐盲测周之前的读数。')
    if len(ordered) < MIN_TRAINING_DAYS:
        raise ValueError(f'盲测周之前至少需要 {MIN_TRAINING_DAYS} 天连续实测。')
    return [{'date': day, 'liters': float(readings[day])} for day in ordered]


def training_checksum(training: list[dict]) -> str:
    encoded = dumps(training, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    return sha256(encoded).hexdigest()


def score_week(training: list[dict], settings: dict, actuals: list[dict], week_start: str) -> dict:
    """Fit on the locked history only, then score each target day exactly once."""
    values = [row['liters'] for row in training]
    model = HoltWinters.fit(values, settings['alpha'], settings['beta'], settings['gamma'])
    forecasts = model.week_ahead()
    naive = baseline.week_ahead(values, len(values))
    checks = [
        ForecastCheck(
            origin=training[-1]['date'], target=target['date'], step=step,
            actual=target['liters'], holt_winters=forecast, seasonal_naive=reference,
        )
        for step, (target, forecast, reference) in enumerate(zip(actuals, forecasts, naive), start=1)
    ]
    summary = error_summary(checks)
    overall = summary[0]
    dates = [row['date'] for row in actuals]
    warnings = []
    if overall['mae_delta_liters'] > 0:
        warnings.append('本次盲测周季节平滑 MAE 高于季节朴素，请核对锁定参数。')
    return {
        'blind_week': {'week_start': week_start, 'week_end': week_end(week_start), 'dates': dates},
        'locking': {
            'training_from': training[0]['date'], 'training_through': training[-1]['date'],
            'training_days': len(training), 'settings': dict(settings),
            'training_checksum': training_checksum(training),
        },
        'summary': (
            f'盲测周 {week_start} 至 {week_end(week_start)}，共 {DAYS_PER_WEEK} 天；'
            f'以截至 {training[-1]["date"]} 的 {len(training)} 天锁定历史计分。'
            f'季节平滑 MAE {overall["hw_mae_liters"]:.6f} 升，'
            f'季节朴素 MAE {overall["naive_mae_liters"]:.6f} 升。'
        ),
        'metrics': {
            '盲测周起始': week_start, '盲测周结束': week_end(week_start), '盲测天数': len(dates),
            '训练截至': training[-1]['date'], '训练天数': len(training), '可比较预测数': len(checks),
            '季节平滑 MAE（升）': round(overall['hw_mae_liters'], 6),
            '季节朴素 MAE（升）': round(overall['naive_mae_liters'], 6),
            '季节平滑 RMSE（升）': round(overall['hw_rmse_liters'], 6),
            '季节朴素 RMSE（升）': round(overall['naive_rmse_liters'], 6),
        },
        'tables': [blind_trace(checks), blind_accuracy(summary),
                   final_state(model, training[0]['date'], training[-1]['date'])],
        'warnings': warnings,
    }


def preview(training: list[dict], settings: dict, week_start: str) -> dict:
    """Show the lock-derived forecast only; shared readings stay hidden until publication."""
    values = [row['liters'] for row in training]
    model = HoltWinters.fit(values, settings['alpha'], settings['beta'], settings['gamma'])
    forecasts = model.week_ahead()
    naive = baseline.week_ahead(values, len(values))
    rows = [
        {'date': day, 'step': step, 'hw_liters': round(hw, 6), 'naive_liters': round(ref, 6)}
        for step, (day, hw, ref) in enumerate(zip(week_dates(week_start), forecasts, naive), start=1)
    ]
    return {'week_start': week_start, 'week_end': week_end(week_start), 'rows': rows}
