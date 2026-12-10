"""AHLT-107: one mat drill per tired / signalled region, today's session only.

A light day's start text names only what this module really planned. The rows
ride fatigue-brief's session state; session_day_trim projects them into the
session's prescription and rx-calc.load_prep appends them to the opening mat
warm-up. The user's program.yaml and prep.yaml are never written.
"""
import copy
import json
import sqlite3

# Loosening drills only, stretches first; a strength drill never "loosens".
CATEGORIES = ('stretch', 'mobility')
_AREA = {'shoulders': 'shoulder'}        # taxonomy muscle -> catalog area


def _candidates(muscle, benefits):
    # A recorded caution site never removes a loosening drill: it prepares, it
    # does not swap (compose_rank_rules caution_policy). Avoid notes still do.
    from movement_catalog import MOVEMENTS
    from prep_selection import avoided
    from prep_sequence import _drill_equipment
    area = _AREA.get(muscle, muscle)
    mat = _drill_equipment()
    out = [k for k, row in MOVEMENTS.items()
           if row.get('category') in CATEGORIES and row['areas'][0] == area
           and mat.get(k) == 'none'              # floor / wall / bodyweight only
           and not avoided(benefits, k, row['areas'])]
    return sorted(out, key=lambda k: CATEGORIES.index(MOVEMENTS[k]['category']))


def started(db, sid):
    """A set or drill is already recorded: the warm-up no longer changes."""
    conn = sqlite3.connect('file:%s?mode=ro' % db, uri=True)
    try:
        return conn.execute('SELECT 1 FROM workout_sets WHERE session_id=? LIMIT 1',
                            (sid,)).fetchone() is not None
    finally:
        conn.close()


def plan(db, program, sid, day, muscles):
    """Choose drills for `muscles` (in order). None when nothing can be added;
    else {'day', 'muscles': served ones, 'rows', 'drills'}."""
    import free_session as FS
    import session_day_trim as DT
    from exercise_warehouse import prep_benefits_view
    from movement_catalog import MOVEMENTS, drill_identity
    from prep_band import prescription
    from prep_sequence import needs_recomposition, ranked_mat_item, is_general_prep
    if FS.is_local(db, sid):
        return None
    path = DT.path_for(db, sid)
    from session_state import matches
    base = (str(path) if path.is_file()
            and matches(json.loads(path.read_text()), db, sid) else program)
    rx = FS.module('rx-calc')
    if day not in (rx.load_yaml(base).get('days') or {}):
        return None
    prep = rx.load_prep(base)
    items = rx.prep_day_items(prep, day)
    catalog = prep.get('drills') or {}
    mats = [d for d in items if is_general_prep(d) and ranked_mat_item(d, catalog)]
    taken = {drill_identity(d['code']) for d in items}
    # A day whose mat drills are all rated stays sorted: the added drill takes
    # the hardest rating, so it follows the existing ones in their order.
    rank = {}
    if mats and not needs_recomposition(items, catalog):
        rank = dict(difficulty=max(d['difficulty'] for d in mats),
                    difficulty_basis='Added for today after the composed mat drills.')
    benefits = prep_benefits_view()
    served, rows, drills = [], [], {}
    for muscle in muscles:
        code = next((k for k in _candidates(muscle, benefits)
                     if drill_identity(k) not in taken), None)
        if code is None:
            continue
        taken.add(drill_identity(code))
        row = MOVEMENTS[code]
        served.append(muscle)
        rows.append(dict(prescription(code), phase='mat_prep', **rank))
        drills[code] = dict(name=code, display=row['ko'], howto=row['how'],
                            zone='mat', load='bodyweight')
    if not rows:
        return None
    return dict(day=day, muscles=served, rows=rows, drills=drills)


def apply(prep, added):
    """A copy of `prep` with today's added rows at the end of the mat block."""
    out = copy.deepcopy(prep)
    day = added['day']
    block = (out.setdefault('days', {})).get(day)
    if block is None:
        block = out['days'][day] = {'prep': []}
    rows = block if isinstance(block, list) else block.setdefault('prep', [])
    have = {d.get('code') for d in rows if isinstance(d, dict)}
    rows.extend(dict(d) for d in added['rows'] if d['code'] not in have)
    for code, drill in added['drills'].items():
        out.setdefault('drills', {}).setdefault(code, dict(drill))
    return out
