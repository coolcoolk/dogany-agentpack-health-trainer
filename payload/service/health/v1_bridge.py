"""Run the original v1 readers on a value-projected, disposable database.

No v1 prescription arithmetic is duplicated here. Legacy row identities retain
set_seq, exercise association, note/condition, date and creation order. Request
actuals replace source actuals; source metadata never supplies hidden history.
"""
from contextlib import closing
from decimal import Decimal
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def fingerprint(value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'),
                     ensure_ascii=False, allow_nan=False).encode()
    return 'sha256:' + hashlib.sha256(raw).hexdigest()


def grams(value):
    if value is None:
        return None
    value = Decimal(str(value)) * 1000
    if value < 0 or not value.is_finite() or value != value.to_integral_value():
        raise ValueError('v1 load is not integral nonnegative grams')
    return int(value)


def rule_files():
    return sorted(p for p in HERE.rglob('*') if p.is_file()
                  and not {'tests','v2','__pycache__'}.intersection(p.relative_to(HERE).parts)
                  and (p.suffix in ('.py','.json') or p.name in ('rx-calc','set-table','set-arm')))


def rule_digest():
    return fingerprint({p.relative_to(HERE).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in rule_files()})


def reader(filename):
    loader = importlib.machinery.SourceFileLoader('preserve_' + filename.replace('-', '_'), str(HERE/filename))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def occurrence(context, slot_id):
    source = context['slots'].get(slot_id)
    if source is None or 'projection' not in source:
        raise ValueError('new v2 history requires pinned occurrence projection metadata')
    meta = source['projection']
    if meta['version'] != 'v1_occurrence/1' or meta['source_digest'] != context['source_digest']:
        raise ValueError('stale occurrence projection')
    return source, meta


def native_stream(context, records, metadata=None):
    """Use row bindings from the prior pinned native plan, never infer seqs.

    The kit must forward these bindings plus the original session timestamp.
    Allocation/recording order and a display name are not source metadata.
    """
    metadata = metadata or {}
    output, seen_streams = [], set()
    for h in records:
        if h['row_status'] != 'logged':
            continue
        source, meta = occurrence(context, h['slot_id'])
        identity = meta['source_identity']
        if (h['routine_id'] != identity['routine_id'] or h['split_id'] != identity['split_id']
                or h['load_basis'] != source['working']['load_basis']):
            raise ValueError('native history occurrence/basis changed')
        if h['owning_agent'] != context['agent']:
            raise ValueError('history belongs to another owning agent')
        if h['attribution_digest'] != fingerprint(dict(member_id=h['member_id'], session_id=h['session_id'])):
            raise ValueError('native history attribution changed')
        binding = metadata.get(str(h['row_id']))
        if binding is None:
            raise ValueError('native history requires prior pinned row projection and session metadata')
        projection = binding['projection']
        if (binding['session_id'] != h['session_id'] or binding['row_id'] != h['row_id']
                or projection['version'] != 'v1_occurrence_row/1'
                or projection['source_digest'] != context['source_digest']
                or projection['slot_id'] != h['slot_id'] or projection['source_identity'] != identity):
            raise ValueError('native row projection changed')
        seq = projection['source_set_seq']
        if type(seq) is not int or ((h['set_kind']=='ramp') != (seq <= 0)):
            raise ValueError('native row kind/sequence requires reviewed reconciliation')
        if h['set_kind'] not in ('ramp','working','hold'):
            raise ValueError('native history contains a block row in a lifting occurrence')
        key = (h['session_id'], source['source']['name'], seq)
        if key in seen_streams:
            raise ValueError('native source stream identity collision')
        seen_streams.add(key)
        from datetime import datetime
        datetime.fromisoformat(binding['session_created_at'])
        value = dict(h, session_created_at=binding['session_created_at'])
        output.append((value, dict(id=h['row_id'], session_id=h['session_id'],
            exercise_name=source['source']['name'], slot_num=source['source']['slot'], set_seq=seq)))
    return output


def project(context, history, destination, member_id, session_id, current=(), history_metadata=None):
    """Project authorized history and explicit current actuals, never targets."""
    with closing(sqlite3.connect(destination)) as conn:
        for sql in context['table_schema']:
            if not sql.lstrip().upper().startswith(('CREATE TABLE', 'CREATE VIEW')):
                raise ValueError('only source table/view declarations may be projected')
            conn.execute(sql)
        def insert(table, value):
            columns = {r[1] for r in conn.execute('PRAGMA table_info("' + table + '")')}
            data = {k:v for k,v in value.items() if k in columns}
            conn.execute('INSERT INTO "' + table + '" (' + ','.join('"'+k+'"' for k in data) +
                         ') VALUES (' + ','.join('?' for _ in data) + ')', list(data.values()))
        for table, records in context['tables'].items():
            for record in records:
                insert(table, record)
        seen, sessions, legacy, native = set(), set(), [], []
        for h in history:
            if h['row_id'] in seen or h['session_id'] == session_id:
                raise ValueError('duplicate or current-session history')
            seen.add(h['row_id'])
            if h['member_id'] != member_id:
                raise ValueError('history requires mechanical member attribution')
            original = context['legacy_sets'].get(str(h['row_id']))
            if original is None:
                if str(h['session_id']) in context['legacy_workouts']:
                    raise ValueError('unmapped row in legacy session')
                native.append(h)
            else:
                if original['session_id'] != h['session_id']:
                    raise ValueError('legacy row/session identity changed')
                legacy.append((h, dict(original)))
        for h, original in legacy + native_stream(context, native, history_metadata) + list(current):
            if h['row_status'] != 'logged':
                continue
            if h['session_id'] not in sessions:
                workout = context['legacy_workouts'].get(str(h['session_id']))
                if workout is None:
                    slot, meta = occurrence(context, h['slot_id'])
                    workout = dict(id=h['session_id'], owning_agent=context['agent'],
                        member_id=member_id, date=h['session_date'],
                        routine_id=meta['routine_id'], session_type_id=meta['session_type_id'],
                        created_at=h['session_created_at'], note=h.get('condition'))
                if workout['owning_agent'] != h['owning_agent']:
                    raise ValueError('history belongs to another owning agent')
                if workout.get('member_id') not in (None,member_id):
                    raise ValueError('source workout belongs to another member')
                insert('workouts', workout)
                sessions.add(h['session_id'])
            source = dict(original)
            source.update(weight_kg=h['load_g']/1000 if h['load_g'] is not None else None,
                reps=h.get('reps'), hold_sec=h.get('hold_sec'), rir=h['rir'],
                machine_ref=h['machine_ref'], recorded_at=h['recorded_at'],
                set_kind=h['set_kind'], row_status='logged',
                rir_is_lower_bound=int(h.get('rir_is_lower_bound', False)))
            insert('workout_sets', source)
        conn.commit()


def current_stream(context, request):
    """Current targets carry identities only; actuals come from command_args."""
    actuals = request['inputs'].get('command_args', {}).get('current_actuals', [])
    if not actuals:
        return []
    source, meta = occurrence(context, request['slot_id'])
    rows = request['current_rows']
    by_ref = {r['row_ref']:r for r in rows}
    if len(by_ref) != len(rows) or len({a['row_id'] for a in actuals}) != len(actuals):
        raise ValueError('duplicate current row identity')
    ramps = [r for r in rows if r['set_kind']=='ramp']
    work = [r for r in rows if r['set_kind'] in ('working','hold')]
    seqs = {r['row_ref']:seq for r,seq in [*zip(ramps,meta['ramp_seqs']), *zip(work,range(1,len(work)+1))]}
    for binding in rows:
        reason = json.loads(binding['basis']['reason']) if 'basis' in binding else {}
        pinned = reason.get('v1_projection')
        if pinned:
            if (pinned['version'] != 'v1_occurrence_row/1' or
                    pinned['source_digest'] != context['source_digest'] or pinned['slot_id'] != request['slot_id']
                    or pinned['source_identity'] != meta['source_identity']):
                raise ValueError('current row source projection changed')
            seqs[binding['row_ref']] = pinned['source_set_seq']
        elif len(ramps) != len(meta['ramp_seqs']):
            raise ValueError('current ramp topology requires explicit reconciliation')
    output = []
    for a in actuals:
        if a['row_ref'] not in by_ref or a['row_ref'] not in seqs:
            raise ValueError('current actual has no pinned row binding')
        session = request['inputs'].get('current_session', {})
        h = dict(a, session_id=request['session_id'], slot_id=request['slot_id'],
            member_id=request['member_id'], owning_agent=context['agent'],
            session_date=session.get('date') or request['inputs']['today'],
            session_created_at=session.get('created_at') or a['recorded_at'],
            condition=session.get('note'),
            reps=a['count'] if a['unit']=='reps' else None,
            hold_sec=a['count'] if a['unit']=='seconds' else None)
        output.append((h, dict(id=a['row_id'],session_id=request['session_id'],
            exercise_name=source['source']['name'],slot_num=source['source']['slot'],set_seq=seqs[a['row_ref']])))
    return output


def calculate(context, request, directory):
    """Original rotation/progression/e1RM and ladder/taper, with source state."""
    # The projected DB belongs to the captured source tenant, not the worker.
    os.environ['LIFEKIT_OWNING_AGENT'] = context['agent']
    os.environ['LIFEKIT_HEALTH_AGENT'] = context['agent']
    directory = Path(directory)
    os.environ['LIFEKIT_HEALTH_STATE_DIR'] = str(directory)
    program_path = directory/'program.yaml'
    for name, raw in context['files'].items():
        if raw is not None:
            if '/' in name or name in ('.', '..'):
                raise ValueError('invalid source sidecar name')
            (directory/name).write_text(raw)
    project(context, request['history'], directory/'v1.db', request['member_id'], request['session_id'],
            current_stream(context, request), request['inputs'].get('history_occurrences'))
    rx, st = reader('rx-calc'), reader('set-table')
    rx._use_tax_db(str(directory/'v1.db'))
    st._use_tax_db(str(directory/'v1.db'))
    source = context['slots'][request['slot_id']]
    code = source['split_id']
    ex = source['source']
    result = rx.calc_rx(str(program_path), request['inputs']['today'], str(directory/'v1.db'),
                        exclude_session_id=request['session_id'], rotation_day_override=code)
    matches = [e for e in result['exercises'] if e['name'] == ex['name'] and e['slot'] == ex['slot']]
    if len(matches) != 1:
        raise ValueError('v1 occurrence is not uniquely resolved')
    prescription = matches[0]
    if prescription.get('lattice_unstamped'):
        raise ValueError('v1 machine grid remains unknown')
    slot = dict(ex)
    args = request['inputs'].get('command_args', {})
    transition = None
    probe_rungs=args.get('v1_probe_rungs')
    if request['reason'] != 'start':
        import live_load
        sa = reader('set-arm')
        db = str(directory/'v1.db'); sid = request['session_id']; name = ex['name']
        current = current_stream(context, request)
        live = [(h, r) for h,r in current if h['row_status']=='logged' and h['unit']=='reps']
        existing = [r for r in request['current_rows'] if r['set_kind'] in ('working','hold')]
        # Retain the last applied coach target unless a source reader decides a change.
        planned = [r for r in existing if not any(h['row_ref']==r['row_ref'] and h['row_status']=='logged' for h,_ in current)]
        if planned:
            prescription['weight_kg'] = None if planned[0]['load_g'] is None else planned[0]['load_g']/1000
            prescription['target_reps'] = planned[0]['target_reps'] or planned[0]['target_count']
        override = dict(weight_kg=prescription['weight_kg'], target_reps=prescription['target_reps'], by='coach')
        classified = None; probe = None
        if live:
            last, original = max(live, key=lambda pair: (pair[0].get('recorded_revision') or 0,pair[0]['row_id']))
            weight = None if last['load_g'] is None else last['load_g']/1000
            working = [(h,r) for h,r in live if r['set_seq']>=1]
            if (original['set_seq']>=1 and len(working)==1 and live_load.calibrating(db,sid,name,slot)):
                # Same source gate as set-add: classify only the first working
                # attempt; keep it working when there is no better grid point.
                view = live_load.view(rx,slot,db,sid,name)
                verdict, implied = live_load.classify(weight,last['count'],last['rir'],
                    live_load.band(view),live_load.rir_target(rx,view))
                nxt = live_load.next_load(rx,view,db,sid,name,weight,last['count'],last['rir'])
                if verdict=='calibration' and nxt and nxt['move']!='hold':
                    seq = min([-0] + [r['set_seq'] for _,r in current if -100<r['set_seq']<0])-1
                    classified = dict(row_ref=last['row_ref'],source_set_seq=seq,implied=implied)
                    with sqlite3.connect(db) as conn:
                        conn.execute("UPDATE workout_sets SET set_seq=?,set_kind='ramp' WHERE id=?",(seq,last['row_id']))
                    prescription['weight_kg'] = nxt['kg']
            if not classified and original['set_seq']<=0:
                # Preserve prior probe rungs in the source ladder's own input.
                probe_rungs=[]
                for r in request['current_rows']:
                    reason=json.loads(r['basis']['reason'])
                    if reason.get('source_probe'):
                        probe_rungs.append(r['load_g']/1000)
                override['probe_rungs']=probe_rungs
                probe=sa.probe_decision(rx,str(program_path),db,sid,name,original['set_seq'],slot,override)
                if probe and probe[0]=='calibrated':
                    prescription['weight_kg']=probe[1]
                elif probe and probe[0]=='probe':
                    probe_rungs.append(probe[1])
            if not classified and original['set_seq']>=1:
                down=sa.calibration_step_down(rx,str(program_path),db,sid,name,original['set_seq'],slot,override)
                if down:
                    prescription.update(weight_kg=down['to_kg'],target_reps=down['target_reps'])
                elif live_load.calibrating(db,sid,name,slot):
                    nxt=live_load.next_load(rx,slot,db,sid,name,weight,last['count'],last['rir'])
                    if nxt: prescription['weight_kg']=nxt['kg']
            transition=dict(classified=classified,probe=probe)
        if request['reason']=='load_change':
            prescription['weight_kg'] = args['load_g']/1000
        if request['reason']=='reps_change':
            prescription['target_reps'] = args['target_reps']
        if request['reason']=='machine_change':
            raise ValueError('machine changes require a reviewed occurrence/equipment reconciliation')
    import load_space
    sp = load_space.space(str(directory/'v1.db'), request['session_id'], ex['name'], ex)
    lattice, lattice_source = sp.lattice, sp.source
    # Keep the same ladder entry point as the v1 table. The caller supplies
    # calibration only when the v1 session itself has captured that state.
    decision = st.ramp_decision(str(directory/'v1.db'), ex['name'], prescription['weight_kg'],
        slot=slot, e1rm=st.ramp_e1rm_for(str(directory/'v1.db'), ex['name'], slot, request['session_id']),
        calibration=args.get('v1_calibration', st.calibration_state(str(directory/'v1.db'), ex['name'])),
        probe_rungs=probe_rungs)
    tapered = st.ramp_taper_reps(decision['rows'], prescription['weight_kg'], prescription.get('target_reps'))
    if transition and transition['probe'] and transition['probe'][0]=='probe':
        matches=[dict(row=r,reps=n) for r,n in zip(decision['rows'],tapered)
                 if r['weight_kg']==transition['probe'][1]]
        if len(matches)!=1:raise ValueError('source probe dose is not uniquely resolved')
        transition['probe_prescription']=matches[0]
    import post_blocks
    prep = rx.load_prep(str(program_path))
    return dict(calibration_state=st.calibration_state(str(directory/'v1.db'),ex['name'],request['session_id']),
                transition=transition, prescription=prescription, ramps=decision, ramp_reps=tapered,
                lattice=lattice, lattice_source=lattice_source, points=sp.lattice_points(),
                working_unit='seconds' if rx._is_isometric_hold(ex, str(directory/'v1.db')) else 'reps',
                ramp_rir=st.ramp_rir(),
                prep=rx.prep_day_items(prep, code), cooldown=rx.cooldown_day_items(prep, code),
                post=post_blocks.plan(str(program_path), code))


def attribution_source(context, member_id):
    return dict(member_id=member_id, legacy_session_ids=sorted(int(k) for k in context['legacy_workouts']),
        owning_agent=context['agent'], provenance='from_v1', method='single_instance_member', member_roster=[member_id])


def history(context, member_id):
    """The explicit legacy binding projection, retaining all source streams."""
    output = []
    semantics = json.loads((HERE/'movement_semantics.json').read_text())['movements']
    for key, s in context['legacy_sets'].items():
        w = context['legacy_workouts'][str(s['session_id'])]
        definition = semantics.get(s['exercise_name'], {})
        basis = ('assistance' if definition.get('equipment')=='bodyweight_assist' else
                 'per_hand' if definition.get('implement_count')==2 else 'total')
        output.append(dict(session_id=s['session_id'], row_id=int(key), routine_id=None,
            split_id=None, slot_id=None, owning_agent=w['owning_agent'], member_id=member_id,
            machine_ref=s.get('machine_ref'), recorded_at=s['recorded_at'], row_status=s.get('row_status') or 'logged',
            set_kind=s.get('set_kind') or 'working', unit='seconds' if s.get('hold_sec') else 'reps',
            load_basis=basis, load_g=grams(s.get('weight_kg')), reps=s.get('reps'), count=None,
            hold_sec=s.get('hold_sec'), rir=s.get('rir'),
            rir_is_lower_bound=bool(s.get('rir_is_lower_bound', False)),
            condition=w.get('note'), stop_reason=s.get('stop_reason'),
            session_date=w['date'], attribution_digest=fingerprint(attribution_source(context,member_id))))
    return output


if __name__ == '__main__':
    # Executed by the hook in a fresh interpreter so v1 module caches and
    # environment-based sidecar readers cannot leak between requests.
    data = json.load(sys.stdin)
    with tempfile.TemporaryDirectory(prefix='v1-prescription-') as scratch:
        os.environ['LIFEKIT_HEALTH_STATE_DIR'] = scratch
        os.environ['WARG_DATA_DIR'] = scratch
        print(json.dumps(calculate(data['context'], data['request'], scratch), ensure_ascii=True))
