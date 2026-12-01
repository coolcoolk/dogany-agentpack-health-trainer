"""Read-only canonical projections for WP5 routing and parity evidence.

These readers intentionally reject pre-v2 sessions. WP5 chooses the versioned
reader before dispatch; a v2 error must never fall through to .flow or overrides.
No optional-column probing, no derived prescription, no target-as-actual.
"""
from .presentation_copy import copy_text

from copy import deepcopy
from decimal import Decimal

from .commands import CommitReceipt
from .schema import ValidationError
from .trainer_runtime import digest


def _rows(conn, sql, args):
    cur = conn.execute(sql, args)
    keys = [d[0] for d in cur.description]
    return [dict(zip(keys, row)) for row in cur.fetchall()]


def read_snapshot(conn, session_id):
    """Read the WP1 snapshot shape and its receipt in one SQLite transaction.

    Uses the caller's existing read transaction when present. This function
    never commits a caller-owned transaction and never writes domain state.
    """
    owns = not conn.in_transaction
    if owns:
        conn.execute('BEGIN')
    try:
        workouts = _rows(conn, 'SELECT * FROM workouts WHERE id=?', (session_id,))
        if not workouts or workouts[0]['session_version'] != 2:
            raise ValidationError('canonical v2 session required')
        w = workouts[0]
        state = {'workout': w}
        for key, table, order in (('lifts', 'workout_lifts', 'order_index,id'),
                ('sets', 'workout_sets', 'step_order,id'),
                ('equipment', 'session_equipment_snapshots', 'id'),
                ('evidence', 'session_evidence', 'id')):
            state[key] = _rows(conn, 'SELECT * FROM '+table+
                               ' WHERE session_id=? ORDER BY '+order, (session_id,))
        receipts = _rows(conn, 'SELECT receipt_json FROM session_commands '
            'WHERE session_id=? AND committed_revision=?', (session_id, w['revision']))
        if len(receipts) != 1:
            raise ValidationError('one committed receipt required for current revision')
        receipt = CommitReceipt.from_json(receipts[0]['receipt_json'])
        validate_snapshot(state, receipt)
        return receipt, state
    finally:
        if owns:
            conn.rollback()  # Ends this read transaction only.


def validate_snapshot(state, receipt):
    r = CommitReceipt(dict(receipt))
    w = state['workout']
    if (w['id'], w['revision'], digest(state)) != (r['session_id'], r['revision'], r['view_digest']):
        raise ValidationError('canonical snapshot and receipt disagree')
    for name in ('lifts', 'sets', 'equipment', 'evidence'):
        if any(row['session_id'] != w['id'] for row in state[name]):
            raise ValidationError('cross-session canonical row')
    if w['phase'] == 'closed' and any(w[k] is not None for k in
            ('active_set_id', 'action_token_hash', 'rest_deadline_at')):
        raise ValidationError('closed reader retains action or deadline')
    return r


def logged_rows(state):
    return [deepcopy(row) for row in state['sets'] if row['row_status'] == 'logged']


def actual_summary(state):
    """All readers use recorded rows, preserving legacy NULL as unknown.

    Pending rows remain planned and cannot affect counts/volume/e1RM.
    Completion includes holds; rep volume and unknown rep actuals do not.
    Counted prep is excluded from rep totals, even if legacy storage uses reps.
    """
    rows = logged_rows(state)
    working = [r for r in rows if r['set_kind'] == 'working']
    known = [r for r in working if r['actual_unit'] == 'reps' and
             r['reps'] is not None and r['weight_kg'] is not None]
    completed = [r for r in rows if r['set_kind'] in ('working', 'hold')]
    return {'logged_count': len(rows), 'working_count': len(completed),
        'prep_count': sum(r['set_kind'] == 'prep' for r in rows),
        'volume_kg_reps': str(sum((Decimal(str(r['weight_kg'])) * r['reps'] for r in known), Decimal(0))),
        'unknown_working_actuals': len(working) - len(known),
        'reps': sum(r['reps'] for r in rows if r['actual_unit'] == 'reps' and r['reps'] is not None),
        'row_ids': [r['id'] for r in rows]}


def lifecycle(state):
    w = state['workout']
    closed = w['phase'] == 'closed'
    return {'session_id': w['id'], 'revision': w['revision'], 'phase': w['phase'],
            'status': 'CLOSED' if closed else w['phase'].upper(),
            'is_open': not closed, 'active_lift_id': None if closed else w['active_lift_id'],
            'active_set_id': None if closed else w['active_set_id'],
            'closed_at': w['closed_at'], 'kcal_status': w['kcal_status']}


def legacy_compatible_status(state):
    """Compatibility projection, not a second lifecycle store."""
    return lifecycle(state)['status']


def progress(state, *, labels=None):
    w = state['workout']
    current = next((r for r in state['sets'] if r['id'] == w['active_set_id']), None)
    if current and (current['row_status'] != 'planned' or w['phase'] == 'closed'):
        raise ValidationError('active pointer is not an unperformed canonical row')
    return {'revision': w['revision'], 'next_row_id': current['id'] if current else None,
        'order': [l['id'] for l in state['lifts']],
        'lifts': [{'id': l['id'], 'name': labels.lift_name(l,state) if labels else l['exercise_name'], 'status': l['status'],
                   'logged': sum(r['lift_id'] == l['id'] and r['row_status'] == 'logged'
                                 and r['set_kind'] in ('working', 'hold') for r in state['sets']),
                   'planned': sum(r['lift_id'] == l['id'] and r['set_kind'] in ('working', 'hold')
                                  for r in state['sets'])} for l in state['lifts']]}


def table(state, *, labels=None):
    """Pure table projection: targets and actuals occupy distinct columns."""
    lines = ['SET | WT | REPS | RIR | ST']
    unit_copy = {unit: copy_text(unit)
                 for unit in ('reps', 'steps', 'breaths', 'seconds')}
    for row in state['sets']:
        if row['row_status'] in ('void', 'omitted'):
            continue
        logged = row['row_status'] == 'logged'
        load = row['weight_kg'] if logged else (None if row['target_load_g'] is None
                                               else Decimal(row['target_load_g']) / 1000)
        count = (row['actual_hold_sec'] if row['actual_unit'] == 'seconds' else row['reps']) if logged else (
            row['target_reps'] if row['target_unit'] == 'reps' else row['target_count'])
        unit = row['actual_unit'] if logged else row['target_unit']
        dose = '?' if count is None else f"{count}{unit_copy.get(unit, '')}"
        # Completed rows show only the owner's reported effort. Match the
        # approved legacy observed_rir(..., missing='-') display, including
        # an actual zero and the censoring flag on 4+. Never fill from targets.
        rir = ('-' if logged else '?') if row['rir'] is None else str(row['rir']) + ('+' if row['rir_is_lower_bound'] else '')
        mark = copy_text('logged' if logged else 'planned')
        parts = labels.set_parts(row,state,load) if labels else None
        name = parts['name'] if parts else row['exercise_name']
        weight = parts['load'] if parts else ('?' if load is None else str(load))
        lines.append(f"{name} {row['set_seq']} | {weight} | {dose} | {rir} | {mark}")
    return '\n'.join(lines)


def retro(state, *, fatigue, kcal, missing_meal):
    """Outside-session data only; the caller owns the non-session meal ask.

    Fatigue and measurements are supplied by their authoritative readers, never
    estimated from missing inputs. No entry evidence becomes session symptoms.
    """
    if state['workout']['phase'] != 'closed':
        raise ValidationError('retro requires a closed session')
    return {'session': lifecycle(state), 'sets': actual_summary(state),
            'fatigue': deepcopy(fatigue), 'kcal': kcal,
            'missing_meal_ask': bool(missing_meal), 'session_symptoms': [deepcopy(e)
                for e in state['evidence'] if e['scope'] == 'session' and e['kind'] == 'symptoms']}
