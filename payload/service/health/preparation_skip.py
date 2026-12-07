"""User decisions about preparation, separate from performed workout sets.

Pack-owned session sidecars follow session_day_trim's DB + session scoping.
Readers never create files; writes are locked and atomic. No kit DB migration.
"""
import datetime
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3

# Product default, not a research-derived threshold. Tune in one place.
SKIP_START_FACTOR = 0.80
SKIP_REASON = 'preparation_skipped_by_user'


def _first_unstarted(names, next_sets):
    """Return the first program-ordered lift with no logged working set."""
    return next((name for name in names if next_sets.get(name) == 1), None)


def path_for(db, sid):
    root = Path(os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or
                Path(__file__).resolve().parents[2] / 'files/program')
    key = hashlib.sha256(os.path.realpath(db).encode()).hexdigest()[:16]
    return root / '.preparation-skips' / ('%s-%s.json' % (key, int(sid)))


def records(db, sid):
    if not db or sid is None:
        return []
    try:
        from session_state import matches
        data = json.loads(path_for(db, sid).read_text())
        return data['decisions'] if matches(data, db, sid) else []
    except (OSError, ValueError, KeyError, TypeError):
        return []


def record(db, sid, kind, exercise=None, seq=None, code=None,
           session_prep=False, affected_lifts=()):
    if kind not in ('prep_drill', 'prep_block', 'warmup'):
        raise ValueError('unknown preparation skip kind')
    if kind != 'prep_block' and not exercise:
        raise ValueError('exercise required')
    if kind == 'prep_drill' and (seq is None or int(seq) > -100):
        raise ValueError('prep sequence required')
    if kind == 'prep_block':
        exercise, seq = None, None
    from session_state import bind
    bind(db, sid)
    path = path_for(db, sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prior = records(db, sid)
        identity = (kind, exercise, seq)
        for r in prior:
            if (r['kind'], r.get('exercise'), r.get('seq')) == identity:
                return r
        names = list(affected_lifts) if kind == 'prep_block' or session_prep else [exercise]
        with sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True) as conn:
            if not conn.execute('SELECT 1 FROM workouts WHERE id=?', (sid,)).fetchone():
                raise ValueError('session not found')
            next_sets = {name: conn.execute(
                'SELECT COALESCE(MAX(set_seq), 0)+1 FROM workout_sets '
                'WHERE session_id=? AND exercise_name=? AND set_seq>0',
                (sid, name)).fetchone()[0] for name in names}
        # A general-prep skip is a one-set safety adjustment, not a new load
        # for the workout.  Once a lift has begun it is too late to adapt that
        # lift; select only the first untouched lift in program order.
        if kind == 'prep_block':
            target = _first_unstarted(names, next_sets)
            targets = {target: 1} if target else {}
        else:
            targets = next_sets
        decision = dict(kind=kind, exercise=exercise, seq=seq, code=code,
                        session_prep=bool(session_prep), state='skipped_by_user',
                        reason=SKIP_REASON, targets=targets,
                        recorded_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
        from free_session import save
        from session_state import bound
        save(path, bound({'session_id': int(sid), 'decisions': prior + [decision]}, db, sid))
        return decision


def prep_skipped(db, sid, exercise, seq, drill=None):
    from prep_progress import replaced_by
    names = replaced_by(sid, exercise)
    for r in records(db, sid):
        if r['kind'] == 'prep_block':
            return True
        if r['kind'] != 'prep_drill':
            continue
        if (r['exercise'] in names and r['seq'] == seq
                and (not drill or not r.get('code') or r['code'] == drill.get('code'))):
            return True
        if (r.get('session_prep') and drill and r['seq'] == seq
                and r.get('code') == drill.get('code')):
            return True
    return False


def warmup_skipped(db, sid, exercise):
    return any(r['kind'] == 'warmup' and r['exercise'] == exercise
               for r in records(db, sid))


def adaptation(ex, db, sid):
    """Per-set prescription; never changes the performed rows or base load.

    Reducing assistance makes a lift harder, so assisted/bodyweight/unknown
    load and minimum-load cases use a shorter rep or hold-duration target.
    """
    # Individual drill and per-lift warm-up skips are bookkeeping only.  The
    # safety cut belongs exclusively to an explicit whole general-prep skip,
    # and record() binds that decision to one untouched lift and one set.
    relevant = [r for r in records(db, sid) if r['kind'] == 'prep_block'
                and ex['name'] in r.get('targets', {})]
    if not relevant:
        return None
    import implement
    kind = implement.kind_of(db, ex['name'], ex)
    kg = ex.get('weight_kg')
    reps = ex.get('target_reps') or (ex.get('rep_range') or [8])[-1]
    reduced = None
    if kg and kg > 0 and kind not in (implement.ASSISTED, implement.BODYWEIGHT):
        candidate = float(kg) * SKIP_START_FACTOR
        lattice = ex.get('lattice')
        if kind == implement.DUMBBELL:
            points = [p for p in implement.venue_dumbbell_points() if p <= candidate]
            candidate = max(points) if points else kg
        elif lattice and lattice.get('type') == 'points':
            points = [float(p) for p in lattice.get('points', []) if float(p) <= candidate]
            candidate = max(points) if points else kg
        elif lattice and lattice.get('type', 'standard') in ('standard', 'even', 'stack'):
            base = float(lattice.get('base') or 0)
            step = float(lattice.get('step') or
                         (2.0 if lattice.get('type') == 'even' else 2.5))
            known = (lattice.get('type') != 'stack' or
                     (lattice.get('base') is not None and lattice.get('step')))
            candidate = (base + math.floor((candidate - base) / step) * step
                         if known and step > 0 and candidate >= base else kg)
            if kind == implement.BARBELL and candidate < 20:
                candidate = kg
        else:
            # No known load grid: use reps instead of inventing a plate/pin.
            candidate = kg
        if candidate is not None and 0 < candidate < kg:
            reduced = candidate
    targets = sorted(set(r['targets'].get(ex['name'], 1) for r in relevant))
    return dict(reason=SKIP_REASON, state='skipped_by_user', set_seqs=targets,
                weight_kg=reduced if reduced is not None else kg,
                target_reps=reps if reduced is not None else max(1, math.floor(reps * SKIP_START_FACTOR)),
                factor=SKIP_START_FACTOR,
                copy_key='health.preparation.skip_say')


def next_work_seq(db, sid, exercise):
    with sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True) as conn:
        return conn.execute(
            'SELECT COALESCE(MAX(set_seq), 0)+1 FROM workout_sets '
            'WHERE session_id=? AND exercise_name=? AND set_seq>0',
            (sid, exercise)).fetchone()[0]


def prescription(ex, seq):
    adj = ex.get('preparation_adaptation') or {}
    if seq in adj.get('set_seqs', []):
        return adj.get('weight_kg'), adj.get('target_reps')
    return ex.get('weight_kg'), ex.get('target_reps')


def skip(db, sid, program, kind, exercise=None, seq=None, code=None):
    """Shared service for CLI and button actions; one choice, no confirmation."""
    from free_session import effective_path, module
    rx, sa, st = module('rx-calc'), module('set-arm'), module('set-table')
    program = effective_path(program, db, sid)
    prog = rx.load_yaml(program)
    day = sa.find_day_code(prog, db, sid, exercise)
    names = [e['name'] for e in (prog.get('days', {}).get(day) or {}).get('exercises', [])]
    drill = {}
    if kind == 'prep_drill':
        slot = sa.find_slot(prog, db, sid, exercise) or {}
        drills = st.live_prep_drills(rx, program, day, slot.get('slot'), db_path=db, session_id=sid)
        plan = st.prep_plan_ordered(drills)
        if code is not None:
            matches = [(s, d) for s, d in plan if d.get('code') == code]
        elif seq is not None:
            # Public p1/--seq 1 and durable negative identities name the same drill.
            wanted = plan[seq - 1][0] if 0 < seq <= len(plan) else seq
            matches = [(s, d) for s, d in plan if s == wanted]
        else:
            pending = sa.prep_next_tap(rx, program, db, sid, exercise)
            matches = [(s, d) for s, d in plan if pending and s == pending[1]]
        if len(matches) != 1 or exercise not in names:
            raise ValueError('PREPARATION_NOT_PLANNED: unmatched prep identity')
        if code is not None and seq is not None:
            wanted = plan[seq - 1][0] if 0 < seq <= len(plan) else seq
            if matches[0][0] != wanted:
                raise ValueError('PREPARATION_NOT_PLANNED: unmatched prep identity')
        seq, drill = matches[0]
    if kind == 'prep_block':
        declared = [e for e in (prog.get('days', {}).get(day) or {}).get('exercises', [])]
        if not any(st.live_prep_drills(rx, program, day, e.get('slot'),
                                      db_path=db, session_id=sid) for e in declared):
            raise ValueError('PREPARATION_NOT_PLANNED: no prep block to skip; '
                             'completed preparation is not a skip. Enter the lift normally.')
    decision = record(db, sid, kind, exercise, seq, drill.get('code'),
                      st.is_session_prep(drill), names)
    import session_flow as F
    with F._Lock(sid):
        state = F.load(sid)
        if state is not None:
            declared = {e['name']: e for e in
                        (prog.get('days', {}).get(day) or {}).get('exercises', [])}
            cut_applied = False
            for name, ent in state['plan'].items():
                ex = dict(declared.get(name) or {}, name=name,
                          weight_kg=ent.get('kg'), target_reps=ent.get('reps'))
                lattice, _source = rx.resolve_lattice(ex, db, sid)
                ex['lattice'] = lattice
                adj = adaptation(ex, db, sid)
                if adj:
                    ent['preparation_adaptation'] = adj
                    cut_applied = True
                else:
                    ent.pop('preparation_adaptation', None)
                if warmup_skipped(db, sid, name):
                    ent['warmups'] = []
            # Invalidate the old completion button without logging it.
            state['prep'] = None
            if cut_applied:
                state['preparation_skip_notice'] = True
            else:
                state.pop('preparation_skip_notice', None)
            state['version'] += 1
            F.save(sid, state)
    return decision
