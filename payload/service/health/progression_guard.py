"""Configured increase floors, per-user preferences and loadable retries."""
import math
import hashlib
import json
import os
from pathlib import Path
from ui_labels import i18n


def rules():
    return json.loads(Path(__file__).with_name('increase_floor_rules.json').read_text())


def overrides(value):
    """Validate a complete or partial user preference before persisting it."""
    if not isinstance(value, dict):
        raise ValueError('increase floor must be an object')
    bands = {row['key']: row for row in rules()['bands']}
    result = {}
    for key, number in value.items():
        if key not in bands:
            raise ValueError('unknown increase floor band: ' + str(key))
        if (isinstance(number, bool) or not isinstance(number, (int, float))
                or not math.isfinite(number)):
            raise ValueError('increase floor requires finite numbers')
        if 'fixed_reps' in bands[key]:
            if number < 1 or int(number) != number:
                raise ValueError('strength fixed floor must be a whole count >= 1')
        elif not 40 <= number <= 100:
            raise ValueError('increase floor percentages must be 40-100')
        result[key] = number
    return result


def effective(value=None):
    custom = overrides(value or {})
    return {row['key']: custom.get(row['key'], row.get('fixed_reps', row.get('percent')))
            for row in rules()['bands']}


def confirmation(value=None):
    current = effective(value)
    return i18n('health.progression.floor_confirmation',
                **{key: '%g' % value for key, value in current.items()})


def target_at(load, capacity, reserve):
    """Nearest whole post-increase target, with halves rounded upward."""
    return max(1, int(math.floor(30 * (capacity / load - 1) - reserve + 0.5 + 1e-9)))


def policy(slot, program=None, preferences=None):
    program = program or {}
    goal = slot.get("rep_goal") or program.get("rep_goal")
    goals = program.get("rep_goals") or {}
    data = goals.get(goal) if isinstance(goals, dict) and goal else None
    band = data.get('rep_range') if isinstance(data, dict) else slot.get('rep_range')
    if band is None:
        return dict(status='missing_goal_data', goal=goal)
    try:
        lo, hi = band
        values = (lo, hi)
        if any(isinstance(v, bool) or not isinstance(v, (int, float))
               or not math.isfinite(v) or int(v) != v for v in values):
            raise ValueError("whole counts required")
        if not 0 < lo <= hi:
            raise ValueError("invalid goal band")
    except (KeyError, TypeError, ValueError):
        return dict(status="invalid_goal_data", goal=goal)
    config = rules()
    row = next(row for row in config['bands']
               if row['lower_max'] is None or lo <= row['lower_max'])
    custom = overrides((preferences or {}).get('increase_floor') or {})
    value = effective(custom)[row['key']]
    floor = (int(value) if 'fixed_reps' in row else
             max(config['minimum_reps'], int(math.floor(lo * value / 100 + 0.5))))
    return dict(status='ready', goal=goal, band=[int(lo), int(hi)], floor=floor,
                floor_band=row['key'], value=value,
                source='user' if row['key'] in custom else 'default')


def half_step(previous, attempted, round_fn, down_fn):
    """Largest available increase at most half the rejected increase."""
    limit = previous + (attempted - previous) / 2.0
    candidate = round_fn(limit)
    while candidate is not None and candidate > limit + 1e-9:
        lower = down_fn(candidate)
        if lower is None or lower >= candidate:
            return None
        candidate = lower
    if candidate is None or candidate <= previous + 1e-9:
        return None
    return round(candidate - previous, 4)


def _retry_path(db, name, machine):
    root = (os.environ.get("LIFEKIT_HEALTH_STATE_DIR")
            or Path(__file__).resolve().parents[2] / 'files' / 'program')
    key = json.dumps([os.path.realpath(db), name, machine])
    return Path(root) / ".increase-retries" / hashlib.sha256(key.encode()).hexdigest()


def retry(db, name, machine, previous_session):
    path = _retry_path(db, name, machine)
    try:
        record = json.loads(path.read_text()) if path else {}
        return record if isinstance(record, dict) and record.get("session_id") == previous_session else {}
    except (OSError, ValueError):
        return {}


def record(db, name, machine, session_id, decision, actual_load):
    """A retry becomes durable only after a set uses the reverted load."""
    if (not decision.get("reverted") or
            abs(actual_load - decision["previous_load"]) > 1e-6):
        return
    path = _retry_path(db, name, machine)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(decision, session_id=session_id)))
    os.replace(tmp, path)


def evaluate(previous, attempted, target, capacity, reserve, goal_policy,
             round_fn, down_fn, fixed_stack=False, reps_first_extra=None):
    """A structured decision; the caller persists it with the served plan."""
    result = dict(goal_policy, previous_load=previous, attempted_load=attempted,
                  predicted_reps=target, reverted=False)
    if attempted <= previous + 1e-9 or goal_policy["status"] != "ready":
        return result
    result["status"] = "accepted"
    if target >= goal_policy["floor"]:
        return result
    from e1rm_rx import reps_at
    result.update(status="reverted", reverted=True, weight_kg=previous,
                  target_reps=max(1, reps_at(previous, capacity, reserve)),
                  retry_step_kg=None if fixed_stack else half_step(
                      previous, attempted, round_fn, down_fn),
                  code="increase_below_goal_floor")
    if (fixed_stack or result['retry_step_kg'] is None) and reps_first_extra is not None:
        result["target_reps"] = min(2 * goal_policy["band"][1],
                                    max(result["target_reps"],
                                        goal_policy["band"][1] + reps_first_extra))
        result["retry_mode"] = "reps_first"
    else:
        result["retry_mode"] = ("half_step" if result["retry_step_kg"]
                                else "no_smaller_loadable_step")
    if not fixed_stack:
        # Keep the planned prescription until the owner answers. The fallback
        # and smaller retry are proposals, never an automatic load override.
        result.update(status="awaiting_choice", reverted=False,
                      previous_reps=result['target_reps'],
                      weight_kg=attempted, target_reps=target)
    return result


def choose(decision, choice):
    if decision.get('status') != 'awaiting_choice' or choice not in ('previous', 'planned'):
        raise ValueError('no pending increase choice')
    result = dict(decision, choice=choice, reverted=choice == 'previous')
    if choice == 'previous':
        result.update(status='reverted', weight_kg=decision['previous_load'],
                      target_reps=decision['previous_reps'])
    else:
        result.update(status='accepted')
    return result
