"""Freeze a weekday's reduced lineup per session, leaving the queue intact."""
import copy
import datetime
import hashlib
import json
import math
import os
from pathlib import Path

WEEKDAYS = ('MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN')
_SWAP_RX = None


def _swap_rx():
    global _SWAP_RX
    if _SWAP_RX is None:
        from free_session import module
        _SWAP_RX = module('rx-calc')
    return _SWAP_RX


def validate_time_plan(plan):
    if plan is None:
        return
    if not isinstance(plan, dict):
        raise ValueError('time_plan must be an object')
    caps = plan.get('lift_minutes', {})
    if not isinstance(caps, dict):
        raise ValueError('time_plan.lift_minutes must be a weekday map')
    for day, minutes in caps.items():
        if (day not in WEEKDAYS or isinstance(minutes, bool)
                or not isinstance(minutes, (int, float))
                or not math.isfinite(minutes) or minutes < 0):
            raise ValueError('time_plan.lift_minutes needs nonnegative finite minutes')


def path_for(db, sid):
    root = Path(os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or
                Path(__file__).resolve().parents[2] / 'files/program')
    key = hashlib.sha256(os.path.realpath(db).encode()).hexdigest()[:16]
    return root / '.day-trim' / ('%s-%s.json' % (key, int(sid)))


def effective_path(program, db, sid):
    if sid is None:
        return program
    path = path_for(db, sid)
    from session_state import matches
    base = (str(path) if path.is_file() and
            matches(json.loads(path.read_text()), db, sid) else program)
    return flow_path(fatigue_path(base, db, sid), db, sid)


def entry_slot(originals, name, ent):
    """The program slot of one flow-ledger lift: its own row when the lineup
    already names it, else a substitution built from the ledger entry."""
    slot = dict(originals.get(name) or {})
    if name not in originals:
        slot['session_substitution'] = True
        position = next((ex for ex in originals.values() if ex.get('slot')==ent.get('slot')), {})
        for key in ('priority', 'role'):
            if key in position:
                slot[key] = position[key]
    for key in ('slot', 'sets', 'rep_range', 'target_rir', 'rest_sec', 'lattice',
                'unilateral', 'laterality', 'rep_unit', 'history_variant',
                'equipment', 'load_form', 'load_basis', 'implement_count'):
        if key in ent:
            slot[key] = ent[key]
    slot.update(name=name, display=ent.get('display') or name)
    if name not in originals:
        slot['weight_kg'] = ent.get('kg') or None
    return slot


def number_slots(slots):
    """Every lineup row keeps a place: a lift added outside the lineup has no
    number yet and takes the next free one (set tables read it)."""
    top = max((int(s['slot']) for s in slots if s.get('slot') is not None), default=0)
    for row in slots:
        if row.get('slot') is None:
            top += 1
            row['slot'] = top
    return slots


def flow_path(program, db, sid):
    """Project the effective flow lineup, including substitutions absent at consult."""
    if not program or '-retired-' in Path(program).stem:
        return program
    import session_flow
    state = session_flow.load(sid) or {}
    env = state.get('env') or {}
    if not (state.get('swaps') or state.get('adds')) or os.path.realpath(env.get('db') or '') != os.path.realpath(db):
        return program
    from free_session import save
    rx = _swap_rx()
    data = copy.deepcopy(rx.load_yaml(program))
    if data.get('_flow_source'):
        program = data['_flow_source']
        data = copy.deepcopy(rx.load_yaml(program))
    day = (data.get('days') or {}).get(state.get('split'))
    if day is None:
        return program
    originals = {ex['name']: ex for ex in day.get('exercises', [])}
    slots = [entry_slot(originals, name, state['plan'][name]) for name in state['order']]
    day['exercises'] = number_slots(slots)
    from session_state import bound
    bound(data, db, sid)
    data['_flow_source'] = os.path.abspath(program)
    data.setdefault('_day_trim', dict(source=os.path.abspath(source_path(program)),
                                    day=state['split'], removed=[], budget=None))
    target = path_for(db, sid).with_name(path_for(db, sid).stem + '-flow.json')
    if not target.exists() or json.loads(target.read_text()) != data:
        save(target, data)
    return str(target)


def fatigue_path(program, db, sid):
    """Project confirmed swaps into the normal session prescription.

    Rebuild from the unswapped snapshot on every read: revert/keep cannot leave
    a stale row behind, and day trimming, source prep and other days survive.
    All per-set tools already read effective_path; none needs a swap prep lane.
    """
    if program is None:
        return program
    root = path_for(db, sid).parent.parent
    try:
        from session_state import guard
        state = (json.loads((root / '.fatigue-brief' / ('%s.json' % sid)).read_text())
                 if guard(sid, root) else {})
    except (OSError, ValueError):
        state = {}
    from free_session import save
    # A caller may pass yesterday's effective path back in (set-add does).
    overlay = Path(program).stem.endswith('-fatigue') and Path(program).parent.name == '.day-trim'
    rx = None
    if overlay:
        rx = _swap_rx()
        program = rx.load_yaml(program)['_fatigue_source']
    swaps = [p for p in state.get('swaps', []) if not p.get('reverted')]
    added = state.get('prep_added')
    if not swaps and not added:
        return program
    rx = rx or _swap_rx()
    data = copy.deepcopy(rx.load_yaml(program))
    days = data.get('days') or {}
    # Read the session's day rather than replacing matching names on other days.
    import sqlite3
    with sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True) as conn:
        row = conn.execute('SELECT st.code FROM workouts w JOIN session_type st '
                           'ON st.id=w.session_type_id WHERE w.id=?', (sid,)).fetchone()
    day = row[0] if row else (state.get('open') or {}).get('day')
    if added and added.get('day') != day:
        added = None
    if not swaps and not added:
        return program
    if day not in days:
        raise ValueError('Swap session day is not in the program')
    templates = {ex['name']: ex for block in days.values()
                 for ex in block.get('exercises', [])}
    replacements = {p['orig']: p for p in swaps}
    slots = []
    for original in days[day].get('exercises', []):
        swap = replacements.get(original['name'])
        if not swap:
            slots.append(original)
            continue
        # Weight, setup and implement belong to the substitute; slot and dose
        # belong to today's session. Never transfer a barbell's 70 kg to a DB.
        candidate = templates.get(swap['new'])
        if candidate is None:
            raise ValueError('Swap substitute has no program prescription: %s' % swap['new'])
        slot = copy.deepcopy(candidate)
        for key in ('slot', 'sets', 'rep_range', 'target_rir', 'rir_floor',
                    'rest_sec', 'priority', 'role'):
            if key in original:
                slot[key] = original[key]
        slots.append(slot)
    days[day]['exercises'] = slots
    data.pop('_prep_added', None)
    if added:
        data['_prep_added'] = added
    data['_fatigue_source'] = os.path.abspath(program)
    data.setdefault('_day_trim', {'source': os.path.abspath(source_path(program)),
                                 'day': day, 'removed': [], 'budget': None})
    target = path_for(db, sid).with_name(path_for(db, sid).stem + '-fatigue.json')
    if not target.exists() or json.loads(target.read_text()) != data:
        save(target, data)
    return str(target)


def source_path(program):
    """Ancillary prep/history files remain beside the original program."""
    if program and Path(program).parent.name == '.day-trim':
        data = json.loads(Path(program).read_text())
        return data['_day_trim']['source']
    return program


def trimmed_program(program, day, date, rx):
    """Return (copy, removed names, budget); None budget means no decision."""
    import compose_rank
    if day in (program.get('owner_choices') or {}):
        return program, [], None
    plan = program.get('time_plan') or {}
    validate_time_plan(plan)
    weekday = WEEKDAYS[datetime.date.fromisoformat(date).weekday()]
    cap = (plan.get('lift_minutes') or {}).get(weekday)
    if plan.get('status') != 'set' or plan.get('pick') != 'shrink' or cap is None:
        return program, [], None
    result = copy.deepcopy(program)
    slots = ((result.get('days') or {}).get(day) or {}).get('exercises') or []
    if not slots:
        return result, [], cap
    slots, removed = cut_lineup(slots, cap, rx)
    result['days'][day]['exercises'] = slots
    return result, [s['name'] for s in removed], cap


def cut_lineup(exercises, cap, rx):
    """(kept, removed slots): the day's lifts in priority order, the
    lowest-priority ones off the end until their minutes fit `cap`. The ONE
    rule: session-open runs it, and the consult says it before the user
    decides (program-plan day_trims), so a trimmed day is never a surprise."""
    import compose_rank
    slots = list(rx.order_day_exercises(list(exercises)))
    costs = []
    for slot in slots:
        candidate = compose_rank.enrich(slot)
        if slot['name'] not in compose_rank.CATALOG_FACTS:
            candidate['tags'] = [rx.movement_class(slot['name'])]
        costs.append(compose_rank.session_minutes([candidate]))
    removed = []
    while slots and sum(costs) > cap:
        removed.append(slots.pop())
        costs.pop()
    return slots, removed


def prepare(program_path, db, sid, date, verdict, rx, allow_new=True, minutes=None):
    """Snapshot once, including ample-time decisions, so reopen is stable."""
    from session_state import bind
    bind(db, sid)
    path = path_for(db, sid)
    from session_state import matches, bound
    if path.exists() and matches(json.loads(path.read_text()), db, sid):
        return str(path)
    if not allow_new:
        return program_path
    if verdict.get('provisional') or verdict.get('session_class') != 'regular':
        return program_path
    program = rx.load_yaml(program_path)
    if minutes is not None and minutes > 0:
        program = copy.deepcopy(program)
        weekday = WEEKDAYS[datetime.date.fromisoformat(date).weekday()]
        program['time_plan'] = dict(program.get('time_plan') or {},
                                    status='set', pick='shrink',
                                    lift_minutes={weekday: minutes})
    result, removed, cap = trimmed_program(
        program, verdict.get('rotation_day'), date, rx)
    if cap is None and (program.get('time_plan') or {}).get('pick') != 'shrink':
        return program_path
    result['_day_trim'] = dict(source=os.path.abspath(program_path), date=date,
                               day=verdict['rotation_day'], budget=cap,
                               removed=removed)
    # Use the existing atomic prescription writer; no DB/schema mutation.
    from free_session import save
    save(path, bound(result, db, sid))
    return str(path)
