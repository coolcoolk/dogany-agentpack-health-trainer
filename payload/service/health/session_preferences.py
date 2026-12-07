"""Per-user session preferences, stored with the existing plan answers.

Absent keys preserve the historical lifts-first / ask-or-import behavior.
The state lives beside the user's program, never in shared pack rules.
"""
import os
import json
from pathlib import Path
import sqlite3
import subprocess
import sys


import request_cache


@request_cache.memoized
def read(program):
    from post_blocks import plan_state
    if program and Path(program).parent.name == '.free-sessions':
        program = json.loads(Path(program).read_text()).get('_source') or program
    return plan_state(program)


def cardio_first(state):
    return state.get("session_order") == "cardio_first"


def order_line(state, code=None):
    from per_split_plan import cardio_for_split
    cardio = cardio_for_split(state, code)
    if cardio_first(state) and cardio.get("pick") not in (None, "none"):
        from ui_labels import i18n
        return i18n("health.preference.order_line")
    return ""


def before_lifts(sid, name, db, program, dry_run=False):
    """Offer the early cardio through the existing block runner after prep.

    Returns True while its completion/skip is owed. Already-started lifts are
    never interrupted by a preference changed during a session.
    """
    import post_blocks as PB
    if not cardio_first(read(program)):
        return False
    with sqlite3.connect(db) as conn:
        started = conn.execute("SELECT 1 FROM workout_sets WHERE session_id=? "
                               "AND set_seq > -100 LIMIT 1", (sid,)).fetchone()
    if started:
        return False
    import flow_adapter as FA
    sa = FA._script("set-arm")
    rx = sa.load_rx_calc()
    ready, _, _, _ = sa.prep_lane_open(rx, program, db, sid, name, next_seq=0)
    if not ready:
        return False
    code = sa.find_day_code(rx.load_yaml(program), db, sid, name)
    if not code:
        return False
    st = PB.ensure(sid, code, program, db_path=db)
    b = PB.block(st, "cardio")
    if not b or b.get("status") in PB.FINAL:
        return False
    st["blocks"].sort(key=lambda block: block["key"] != "cardio")
    st["before_lifts"] = {"name": name, "db": db, "program": program}
    # The session's snapshot, not a mutable preference, controls the handoff.
    PB.write(st)
    args = [sys.executable, os.path.join(os.path.dirname(__file__), "session-post"),
            "next", str(sid), "--code", code, "--db", db, "--program", program]
    if dry_run:
        args.append("--dry-run")
    p = subprocess.run(args, capture_output=True, text=True, timeout=120)
    if p.returncode:
        raise RuntimeError("early cardio could not be presented: " + p.stderr)
    print(p.stdout, end="")
    return True


def controls(program):
    state = read(program)
    return dict(skip_mode=state.get('skip_mode', 'typed'),
                stretch_switch=state.get('stretch_switch', 'auto'),
                increase_floor=state.get('increase_floor') or {})


def auto_switch(program):
    return controls(program)['stretch_switch'] != 'wait'
