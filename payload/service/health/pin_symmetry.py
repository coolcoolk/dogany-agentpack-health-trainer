"""Closing artifacts, rendered by the original pin composers.

Rendering has no delivery side effects.
"""
import datetime as dt
import json
import sqlite3
from pathlib import Path


def session_pin(closeout, session_id, code, row, records, db, program,
                post_state=None):
    """The in-session lineup at its durable final state; never an invented list."""
    ee = closeout._sibling('closeout_exercise_enter', 'exercise-enter')
    records, owed = closeout.with_owed(records, session_id)
    slots = closeout._close_slots(records, program, code)
    cs = ee.gather_card_state(db, program, session_id, slots, rotation_day=code)
    # Session end has a measured duration. Wall-clock elapsed keeps growing
    # after close and must not appear on a finished session's card.
    cs['elapsed_min'] = int(round(row[1])) if row[1] is not None else None
    try:
        with sqlite3.connect('file:%s?mode=ro' % db, uri=True) as conn:
            span = conn.execute("SELECT start_at,end_at FROM timeblock WHERE note=? "
                                "AND settled_outcome='done' AND settled_by='workout-session'",
                                ('session-ensure sid=%d' % session_id,)).fetchall()
        if len(span) == 1 and all(span[0]):
            start, end = (dt.datetime.fromisoformat(t.replace('Z', '+00:00')) for t in span[0])
            cs['elapsed_min'] = max(0, int(round((end-start).total_seconds()/60)))
    except (sqlite3.Error, ValueError, TypeError):
        pass                             # older kit: recorded minutes stand
    cs['remain_min'] = None
    cs['closed'] = True
    cs['owed'] = owed
    try:
        with sqlite3.connect('file:%s?mode=ro' % db, uri=True) as conn:
            cs['day_burn_line'] = closeout.day_burn_line(conn, row[0])
    except (sqlite3.Error, ValueError, TypeError):
        pass
    cs.pop('session_prep_active', None)
    for idx, slot in enumerate(slots):
        progress = cs['progress'].get(idx) or {}
        done = progress.get('done') or 0
        total = progress.get('total') or slot.get('sets') or 0
        # reported sets whose reps are not in yet were still performed
        done_all = done + (owed.get(slot.get('name')) or {}).get('sets', 0)
        cs['states'][idx] = ('done' if done_all and (not total or done_all >= total)
                             else 'paused' if done_all else 'upcoming')
        # With no planned count, the latest lift was current and is absent
        # from the live done_order. It finishes after the already-done rows.
        order = cs.setdefault('done_order', {})
        if cs['states'][idx] == 'done' and idx not in order:
            order[idx] = max(order.values(), default=0) + 1
        if done and progress.get('weight') is not None:
            progress['weight_cell'] = closeout.weight_cell(
                progress.get('weight_min'), progress['weight'])
    if post_state:
        cs['post_rows'] = closeout._post_blocks().card_rows(
            post_state, (ee.CARD_DONE_MARK, ee.CARD_PASSED_MARK,
                         ee.CARD_PASSED_MARK))
    improved = closeout.close_improvements(db, session_id, slots)
    if improved:
        cs['close_improvements'] = [closeout.CLOSE_IMPROVED_HEAD] + improved
    lines = ee.render_lineup_card(code, slots, card_state=cs)
    if not lines:
        raise ValueError('completed session lineup is unavailable')
    return ee.pin_card_body(lines)


def session_candidate(closeout, session_id, code, row, records, db, program, variant,
                      post_state=None):
    if variant not in ('pin', 'pin-summary'):
        return None
    body = session_pin(closeout, session_id, code, row, records, db, program,
                       post_state=post_state)
    if variant == 'pin-summary':
        body += '\n\n' + closeout._close_title(code, row)
    return body


def day_pin(db, state_path, day):
    """The morning/day composer, re-read at retro time; never cached morning text."""
    import workbench
    state_path = Path(state_path)
    state = json.loads(state_path.read_text())
    at = dt.datetime.combine(day, dt.time(21))
    with workbench._read_conn(db) as conn:
        return workbench.render(conn, state, at, workbench.program_of(state_path))
