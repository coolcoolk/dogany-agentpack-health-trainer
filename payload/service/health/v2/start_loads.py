"""V2 consult facts: stated loads are evidence, never performed workout rows.

The caller owns authorization and the transaction. These entry handlers only
write the supplied connection; they do not open a database or send a message.
"""
from copy import deepcopy
from decimal import Decimal
import json
import re

KEY = 'health.v2.start_loads'
BIG_THREE = ('back_squat', 'bench_press', 'deadlift')
ASK_KO = ('🏋️ 시작 무게를 잡으려고 하나만 여쭤볼게요.\n'
          '스쿼트, 벤치, 데드리프트를 최근에 몇 kg으로 몇 회 하셨어요?\n'
          '예) 스쿼트 80kg 8회 / 벤치 70kg 7회 / 데드 100kg 5회\n'
          '다른 운동도 기억나시면 같이 말씀해 주셔도 돼요.\n'
          '안 해 본 건 빼셔도 돼요.')


def parse_answer(raw):
    """Resolve complete named clauses; reject partial/ambiguous input atomically."""
    if type(raw) is not str:
        raise ValueError('text answer required')
    from exercise_catalog import resolve_name
    from exercise_identity import resolve
    result = []
    for clause in re.split(r'[/,\n]+', raw.strip()):
        clause = clause.strip()
        if not clause:
            continue
        if re.fullmatch(r'(?:안\s*해\s*봤(?:어(?:요)?|음)|없(?:어(?:요)?|음))\.?', clause):
            continue
        match = re.fullmatch(r'(.+?)\s*(\d+(?:\.\d+)?)\s*(?:kg|킬로그램|키로그램|킬로|키로)'
                             r'(?:\s*(\d+)\s*(?:회|reps?))?', clause, re.I)
        if not match:
            raise ValueError('named recent load and optional reps required')
        label = match[1].strip()
        name = {'스쿼트': 'back_squat', '벤치': 'bench_press', '데드': 'deadlift',
                '데드리프트': 'deadlift'}.get(label) or resolve_name(label)
        if not name:
            raise ValueError('unknown or ambiguous exercise')
        load = Decimal(match[2]) * 1000
        reps = int(match[3]) if match[3] else None
        if not 0 < load < 600000 or load != load.to_integral_value() or (
                reps is not None and not 1 <= reps <= 30):
            raise ValueError('stated load/reps outside supported range')
        identity = resolve(name)
        if any(row['variant_id'] == identity['variant_id'] for row in result):
            raise ValueError('duplicate stated execution')
        result.append(dict(exercise_id=name, variant_id=identity['variant_id'],
            load_g=int(load), reps=reps, source='user_stated', said=clause))
    if not result and not raw.strip():
        raise ValueError('empty answer')
    return result


def read(conn):
    row = conn.execute('SELECT value FROM config WHERE key=?', (KEY,)).fetchone()
    return json.loads(row[0]) if row else {}


def consult(conn, member_id, event, *, raw=None, history=(), language='ko'):
    """In-process consult entry. Persist only anchors and the once-only question.

    history contains canonical recorded rows for this member, supplied by the
    authenticated reader. A skipped lift is allowed; it is not a zero load.
    Reopening a failed send must reuse its durable outbox, not call begin again.
    """
    from exercise_identity import resolve
    if type(member_id) is not str or not member_id or not conn.in_transaction:
        raise ValueError('member and caller-owned transaction required')
    data = read(conn)
    state = deepcopy(data.get(member_id, dict(asked=False, anchors={})))
    if event == 'begin':
        known = {row['exercise_id'] for row in history
                 if row.get('member_id') == member_id and row.get('row_status') == 'logged'
                 and row.get('set_kind') == 'working' and row.get('load_g') is not None}
        missing = [name for name in BIG_THREE if name not in known and
                   resolve(name)['variant_id'] not in state['anchors']]
        if not missing or state['asked']:
            return dict(trainer_text=None, keyboard=None, missing=missing)
        if language != 'ko':
            raise ValueError('English consult copy awaits owner approval')
        state['asked'] = True
        screen = dict(trainer_text=ASK_KO, keyboard=None, missing=missing)
    elif event == 'answer':
        anchors = parse_answer(raw)
        for anchor in anchors:
            state['anchors'][anchor['variant_id']] = anchor
        state['asked'] = True
        screen = dict(trainer_text=None, keyboard=None, anchors=deepcopy(anchors))
    else:
        raise ValueError('unknown start-load consult event')
    data[member_id] = state
    conn.execute('INSERT INTO config(key,value) VALUES(?,?) '
                 'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                 (KEY, json.dumps(data, ensure_ascii=False, sort_keys=True)))
    return screen


def captured_anchor(context, member_id, slot):
    """Only an exact execution in the captured member's consult can override load."""
    from exercise_identity import resolve
    rows = [r for r in context['tables'].get('config', []) if r['key'] == KEY]
    if not rows:
        return None
    data = json.loads(rows[0]['value'])
    anchor = data.get(member_id, {}).get('anchors', {}).get(resolve(slot['name'], slot=slot)['variant_id'])
    if anchor is None:
        return None
    # Validate persisted facts too; malformed config must not enter a prescription.
    parsed = parse_answer(anchor['said'])
    if len(parsed) != 1 or parsed[0] != anchor:
        raise ValueError('stale or malformed stated anchor')
    return deepcopy(anchor)


def estimated_prescription(actual, context, member_id, slot, db_path, session_id):
    """Transfer stated anchors with the existing reviewed conversion and grid.

    Consult facts are never projected into workout history. Exact/history
    prescriptions retain priority. Cross-lift estimates carry their formula
    and a calibration check, just like the approved start_estimate ladder.
    Missing reps or an unsupported conversion falls through to the reviewed
    grid-minimum calibration rung, never a fabricated transfer ratio.
    """
    import implement
    import live_load
    import start_estimate as estimate
    from exercise_identity import resolve
    import v1_bridge as bridge
    if actual['prescription']['weight_kg'] is not None:
        return actual
    states = [json.loads(row['value']) for row in context['tables'].get('config', [])
              if row['key'] == KEY]
    if not states or not states[0].get(member_id, {}).get('asked'):
        return actual
    kind = implement.kind_of(str(db_path), slot['name'], slot=slot)
    if kind == implement.BODYWEIGHT:
        return actual
    rx = bridge.reader('rx-calc')
    if rx._is_isometric_hold(slot, str(db_path)):
        return actual
    if kind == implement.BARBELL and slot.get('bar_kg') not in (None, 20):
        raise ValueError('stated-anchor estimate ramp for this bar weight is not ported')
    target = dict(slot, target_rir=actual['prescription']['target_rir'])
    # Assistance is a counterweight, not an external-load conversion. Reuse
    # the reviewed bodyweight/pull-capacity estimate on its own load axis.
    if kind == implement.ASSISTED:
        found = implement.assist_estimate(str(db_path), slot['name'], target)
        import load_space
        sp = load_space.space(str(db_path), session_id, target['name'], target)
        kg = sp.lattice_snap(found['kg']) if sp.lattice else found['kg']
        result = deepcopy(actual)
        result['prescription'].update(weight_kg=kg, progression_applied='assistance_estimate',
            rx_basis=dict(source='assistance_estimate', formula=found))
        # External-load ramp/check rules must never invert this axis.
        result.update(ramps=dict(rows=[], suppressed=True, reason='assisted'),
                      ramp_reps=[], calibration_state='estimate', transition=None)
        return result
    ratio = estimate._key(str(db_path), slot['name'], slot=target)[3]
    ceilings = []
    for candidate in live_load.rules()['estimate']['anchors'].get((ratio or {}).get('region'), []):
        anchor = captured_anchor(context, member_id, dict(name=candidate['exercise']))
        if not anchor or anchor['reps'] is None:
            continue
        source = dict(anchor=anchor['exercise_id'], anchor_key=anchor['exercise_id'],
            anchor_identity=resolve(anchor['exercise_id']), anchor_kg=anchor['load_g']/1000,
            anchor_reps=anchor['reps'], anchor_rir=None,
            anchor_e1rm=live_load.set_e1rm(anchor['load_g']/1000, anchor['reps']),
            source='user_stated', said=anchor['said'])
        converted = estimate.convert(str(db_path), session_id, slot['name'], target, source,
                                     gate=ceilings)
        if converted is None:
            continue
        kg = estimate.snap_down(rx, target, str(db_path), session_id, slot['name'], kind, converted['raw'])
        if kg is None or (converted['sanity_ceiling'] is not None and kg > converted['sanity_ceiling']):
            continue
        return _estimated_result(actual, target, db_path, kind,
            dict(converted, kg=kg, rung='related_ratio'),
            'user_stated_estimate', anchor=deepcopy(anchor))
    # Falling below a grid, or lacking a reviewed cross-lift ratio, is not
    # permission to invent one. The existing final rung uses an identity
    # conversion on this movement's minimum and requires a check set.
    found = estimate.ladder(str(db_path), session_id, rx, slot['name'], target, kind,
        skip=('own_history', 'family', 'related_ratio', 'body_weight'))
    if found and (not ceilings or found['kg'] <= min(ceilings) + 1e-9):
        return _estimated_result(actual, target, db_path, kind, found, 'grid_minimum')
    return actual


def _estimated_result(actual, target, db_path, kind, found, source, **basis):
    import start_estimate as estimate
    import v1_bridge as bridge
    result = deepcopy(actual)
    ent = dict(target, kind=kind, reps=result['prescription']['target_reps'])
    estimate.evidence(ent, found, target.get('display'))
    result['prescription'].update(weight_kg=found['kg'], progression_applied=source,
        rx_basis=dict(source=source, formula=found, **basis))
    table = bridge.reader('set-table')
    ramp = table.ramp_decision(str(db_path), target['name'], found['kg'], slot=target)
    tapered = table.ramp_taper_reps(ramp['rows'], found['kg'], result['prescription']['target_reps'])
    # an untried lift starts at its estimate as working set 1 (owner 2026-11-23): the ordinary ramp
    # below it, no check row
    rows = [dict(weight_kg=r['weight_kg'], label='r'+str(i+1), reps=n, check=False)
            for i, (r, n) in enumerate(zip(ramp['rows'], tapered))]
    result.update(ramps=dict(ramp, rows=rows), ramp_reps=[r['reps'] for r in rows],
                  calibration_state='estimate', transition=None)
    return result


def anchored_prescription(actual, anchor, slot, db_path):
    """Use the stated working load verbatim and the approved legacy ramp rules.

    No history or layoff factor is inferred from a consult answer. The ramp
    starts at the known bar even for a high-rep anchor (no known-load shortcut).
    """
    import v1_bridge as bridge
    if slot.get('bar_kg') is not None and slot['bar_kg'] != 20:
        raise ValueError('stated-anchor ramp for this bar weight is not ported')
    table = bridge.reader('set-table')
    result = deepcopy(actual)
    rx = result['prescription']
    rx['weight_kg'] = anchor['load_g'] / 1000
    rx['progression_applied'] = 'user_stated'
    rx['rx_basis'] = dict(source='user_stated', anchor=deepcopy(anchor))
    ramp = table.ramp_decision(str(db_path), slot['name'], rx['weight_kg'], slot=slot)
    result.update(ramps=ramp, ramp_reps=table.ramp_taper_reps(
        ramp['rows'], rx['weight_kg'], rx['target_reps']), calibration_state='known', transition=None)
    return result
