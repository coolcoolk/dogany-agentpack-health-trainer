"""Read-only v1 preservation capture and explicit migration attribution.

This producer keeps v1 grids/lattices/observations as assumptions with from_v1
provenance. It never turns an unbounded lattice into counted inventory or a
machine guess into a registration. The /2 kit must support these source facts
before this bundle can be admitted.
"""
from contextlib import closing
from copy import deepcopy
import json
import os
import tempfile
import hashlib
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from v1_bridge import fingerprint, reader, attribution_source

FILES = ('program.yaml', 'prep.yaml', '.program-plan.json', '.machine-addon.json',
         '.venue-grid-gaps.json', '.venue-dumbbells.json', 'program-history.json',
         '.exercise-identity-cache.json')
STATIC_TABLES = frozenset(('config', 'routine', 'routine_def', 'session_type', 'workout_types',
    'ax_machine', 'ax_exercise', 'ax_projection_rule', 'metric_log', 'ledger_goal'))


def capture(root, agent, timezone=None, *, roster_root=None):
    from session_instance_members import read_instance_roster
    root = Path(root).resolve()
    if timezone is not None:
        ZoneInfo(timezone)
    roster = read_instance_roster(roster_root or root)
    db = root/'database/kit_life.db'
    wal = Path(str(db)+'-wal')
    if wal.exists() and wal.stat().st_size:
        raise ValueError('nonempty WAL: immutable v1 capture would omit committed rows')
    db_digest = hashlib.sha256(db.read_bytes()).hexdigest()
    files = {name: (p.read_text() if (p := root/'files/program'/name).is_file() else None)
             for name in FILES}
    if files['program.yaml'] is None:
        raise ValueError('v1 program.yaml is missing')
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro&immutable=1', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        conn.execute('BEGIN')
        objects = list(conn.execute("SELECT name,type,sql FROM sqlite_master WHERE type IN ('table','view') "
                                    "AND name NOT LIKE 'sqlite_%' ORDER BY type,name"))
        schema = [r['sql'] for r in objects if r['sql']]
        tables = {}
        for r in objects:
            name = r['name']
            if r['type'] != 'table' or not (name in STATIC_TABLES or name.startswith(('exercise_', 'muscle_'))):
                continue
            records = [dict(row) for row in conn.execute('SELECT * FROM "'+name+'"')]
            if records and 'owning_agent' in records[0] and name not in ('ax_exercise','ax_machine'):
                records = [r for r in records if r['owning_agent'] == agent]
            if name == 'metric_log':
                records = [r for r in records if r['metric'] in ('body_weight','weight_kg')]
            tables[name] = sorted(records, key=lambda r: json.dumps(r, sort_keys=True))
        workouts = {str(w['id']):dict(w) for w in conn.execute('SELECT * FROM workouts WHERE owning_agent=?', (agent,))}
        sets = {str(s['id']):dict(s) for s in conn.execute('SELECT * FROM workout_sets')
                if str(s['session_id']) in workouts}
    if hashlib.sha256(db.read_bytes()).hexdigest()!=db_digest or (wal.exists() and wal.stat().st_size):
        raise ValueError('v1 database changed during immutable capture')
    for name, raw in files.items():
        path = root/'files/program'/name
        if (path.read_text() if path.is_file() else None)!=raw:
            raise ValueError('v1 source changed during capture: '+name)
    rx = reader('rx-calc')
    raw = files['program.yaml']
    program = rx.apply_slot_priority_order(json.loads(raw) if raw.lstrip().startswith('{')
        else rx._parse_yaml_lines(raw.splitlines(keepends=True)))
    slots = {}
    for code in program['rotation']:
        for occurrence, ex in enumerate(program['days'][code]['exercises']):
            sid = fingerprint(dict(split=code, slot=ex['slot'], occurrence=occurrence)).split(':')[1][:20]
            slots[sid] = dict(split_id=code, source=ex, occurrence_index=occurrence)
    return dict(schema='v1_preservation_context/1', agent=agent, files=files,
        table_schema=schema, tables=tables, legacy_workouts=workouts, legacy_sets=sets,
        slots=slots, provenance='from_v1', timezone=timezone, instance_roster=roster,
        timezone_provenance='explicit_instance_environment' if timezone else None,
        source_digest=fingerprint(dict(files=files, tables=tables, timezone=timezone, instance_roster=roster,
            legacy_workouts=workouts, legacy_sets=sets)))


def attribute_legacy(context, members):
    """Exactly one real instance member: bind null legacy workouts mechanically.

    members is the instance's enumerated member roster, never inferred from an
    owning_agent, a contact/address book, or the first policy to be encountered.
    This returns evidence only; it does not rewrite workouts or other live rows.
    """
    from session_instance_members import single_member_binding
    roster = context['instance_roster']
    if members and sorted(set(members)) != roster['members']:
        raise ValueError('supplied members differ from the captured instance roster')
    binding = single_member_binding(roster, context['agent'],
                                    [int(key) for key in context['legacy_workouts']])
    member = next(iter(binding))
    for key, w in context['legacy_workouts'].items():
        if w.get('member_id') not in (None, member) or w.get('session_version', 1) != 1:
            raise ValueError('legacy workout ownership/version differs: ' + key)
    return binding


def equipment_evidence(context, calculated):
    """Import exactly what the original grid resolver knows, without expansion."""
    output = {}
    machines = context['tables'].get('ax_machine', [])
    exercises = context['tables'].get('ax_exercise', [])
    for sid, source in context['slots'].items():
        name = source['source']['name']
        refs = {e['machine_ref'] for e in exercises if e['exercise_name']==name and e.get('machine_ref')
                and e.get('status','active')=='active'}
        data = calculated[sid]
        observed = [dict(row_id=int(key), session_id=s['session_id'], weight_kg=s['weight_kg'],
                         machine_ref=s.get('machine_ref')) for key,s in context['legacy_sets'].items()
                    if s['exercise_name']==name and s.get('weight_kg') is not None
                    and (s.get('set_seq') or 0)>0 and s.get('set_kind','working') in (None,'working')
                    and s.get('row_status','logged') in (None,'logged')]
        resolved_machine = (data['lattice'] or {}).get('machine') or (
            (data.get('prescription',{}).get('rx_basis') or {}).get('machine') or {}).get('ulid')
        refs.update(r['machine_ref'] for r in observed if r['machine_ref'])
        if resolved_machine:
            refs.add(resolved_machine)
        legacy = reader('rx-calc')
        evidence = dict(provenance='from_v1', source_lattice=source['source'].get('lattice'),
            resolved_lattice=data['lattice'], lattice_source=data['lattice_source'],
            source_loading=source['source'].get('loading'),
            machine_registrations=[m for m in machines if m['ulid'] in refs],
            resolved_machine_ref=resolved_machine, observed_loads=observed,
            fallback_increment_kg=(source['source']['inc_override'] if source['source'].get('inc_override') is not None
                                   else legacy.default_inc(name)),
            registration_owner_semantics='from_v1: preserve original registration owner; not a new physical verification',
            sidecars={k:context['files'].get(k) for k in ('.machine-addon.json', '.venue-grid-gaps.json', '.venue-dumbbells.json')},
            inventory_per_side=None, mounted_load_g=None)
        evidence['digest'] = fingerprint(evidence)
        output[sid] = evidence
    return output


def compile_facts(context, calculated, members, policy_ref):
    """Produce /2 source facts without laundering inherited assumptions.

    consumer_gaps describe representation/execution refusals in kit ccaf486;
    source_refusals describe only facts v1 itself does not hold.
    """
    from v2.v1_prescription import CALCULATOR_VERSION, RULE_DIGEST
    from v1_bridge import grams
    from v2.trainer_runtime import PRESERVATION_REQUIRED_FEATURES
    here = Path(__file__).resolve().parent
    public = json.loads((here/'v2/program-catalog.json').read_text())
    catalog = {c['exercise_id']:c for c in public['catalog']}
    semantics = json.loads((here/'movement_semantics.json').read_text())['movements']
    # The current health agent may use exact legacy seed identities absent from the old
    # public catalog. Export the source resolver's result and captured taxonomy;
    # never substitute a nearby catalog exercise. Unknown grip remains explicit.
    for sid, source_slot in context['slots'].items():
        ex = source_slot['source']; name = ex['name']
        if name in catalog:
            continue
        resolved = calculated[sid]['prescription']['execution_identity']
        taxonomy = next((r for r in context['tables'].get('exercise_movement_grip', [])
                         if r['exercise_name'] == name), {})
        equip = resolved.get('equipment') or taxonomy.get('equipment')
        if not equip:
            raise ValueError('source equipment unresolved: ' + name)
        multi = reader('rx-calc').movement_class(name) == 'compound'
        count = resolved.get('implement_count')
        if count is None:
            # Keep the original equipment convention as inherited metadata,
            # never an observed physical inventory count.
            count = 0 if equip == 'bodyweight' else 2 if equip == 'dumbbell' else 1
        kind = {'ez_bar':'barbell', 'trap_bar':'barbell', 'cable':'machine',
                'smith_machine':'machine', 'bodyweight_assist':'machine'}.get(equip, equip)
        entry = dict(exercise_id=name, variant_id=resolved['variant_id'],
            movement=taxonomy.get('movement') or name, grip=resolved.get('grip') or 'unknown',
            implement_kind=kind, implement_count=count, load_basis=resolved['load_basis'],
            laterality=resolved.get('laterality') or ex.get('laterality') or
                ('unilateral' if ex.get('unilateral') else 'bilateral'),
            compatible_machine_capabilities=resolved.get('machine_compatibility', []),
            cue_version=public['catalog_version'], catalog_version=public['catalog_version'],
            review_status='approved', multi_joint=multi, free_weight=equip in
                ('barbell','dumbbell','kettlebell','ez_bar','trap_bar'),
            display_name=ex['display'])
        catalog[name] = entry
        public['catalog'].append(entry)
    source = dict(source_ids=['from_v1:program.yaml', 'from_v1:database'],
        source_digest=context['source_digest'], normalization=['from_v1'], evidence_digest=context['source_digest'])
    facts = dict(schema='session_program_facts/2', catalog=public['catalog'],
        catalog_version=public['catalog_version'], timezone=context['timezone'],
        capability_max_age_ms=public['capability_max_age_ms'], machines={}, program_slots={},
        splits={}, free_start=[], free_blocks=[], equipment={}, calculators={},
        provenance={'from_v1':source}, history_bindings={}, required_features=sorted(PRESERVATION_REQUIRED_FEATURES))
    gaps, refusals = [], []
    if not context.get('timezone'):
        raise ValueError('captured IANA timezone required')
    def gap(field, reason):
        value = dict(field=field, reason=reason)
        if value not in gaps:
            gaps.append(value)
    try:
        facts['history_bindings'] = attribute_legacy(context, members)
    except ValueError as error:
        refusals.append(dict(field='history_bindings', reason=str(error)))
    assumed = equipment_evidence(context, calculated)
    for ref, family in (('v1_progression','v1_progression'), ('v1_ramps','v1_ramps'), ('v1_hold','maintenance_hold')):
        facts['calculators'][ref] = dict(family=family, version=CALCULATOR_VERSION,
            artifact_path='COMPILER/v1_prescription.py',
            code_digest='sha256:'+hashlib.sha256((here/'v2/v1_prescription.py').read_bytes()).hexdigest(),
            rule_digest=RULE_DIGEST, policy_ref=policy_ref,
            request_version='prescription_request/1', response_version='prescription_response/1',
            required_inputs=['today','command_args','source_identity','calculator_phase'])
    for sid, source_slot in context['slots'].items():
        ex = source_slot['source']; rx = calculated[sid]['prescription']
        c = catalog[ex['name']]
        unit = calculated[sid].get('working_unit') or ('seconds' if ex.get('rep_unit') in ('sec','seconds') else 'reps')
        load = grams(rx['weight_kg'])
        state = 'known' if load is not None else 'unloaded' if c['implement_kind']=='bodyweight' else 'calibration_required'
        target = rx['target_reps']
        band = list(ex.get('rep_range') or rx['rep_range'])
        laterality = dict(side_order=[], repetitions_per_side=None, hold_repetitions=None, recording_mode='bilateral')
        unilateral = ex.get('unilateral') or {}
        if unilateral or ex.get('laterality') == 'unilateral':
            if unilateral.get('mode', 'both_one_record') != 'both_one_record':
                raise ValueError('unsupported source side recording: ' + sid)
            laterality.update(recording_mode='both_one_record',
                              repetitions_per_side=1 if unit == 'seconds' else target)
        working = dict(repeat_sets=rx['sets'], unit=unit, range=band, initial_target=target,
            load_state=state, load_g=load, load_basis=c['load_basis'], laterality=laterality,
            rir_band=rx['target_rir'], rir_floor=rx['rir_floor'], designated_rest_ms=rx['rest_sec']*1000,
            provenance_ref='from_v1',
            effort_semantics=dict(version='v1_effort/1', rule_digest=RULE_DIGEST))
        # Pin the rule before it is needed: a later history-driven start can
        # choose reps-first even when today's target is inside the source band.
        if (unit == 'reps' and ex.get('progression', 'double') != 'hold'
                and ex.get('inc_override') is None and not ex.get('assisted')):
            working['effective_target_envelope'] = dict(version='v1_reps_first/1',
                source_range=band, effective_range=[band[0],band[1]+reader('rx-calc').step_rules()['reps_first']['extra_reps']],
                rule_digest=RULE_DIGEST)
        eqref = 'equipment:'+sid
        source_slot.update(working=deepcopy(working), equipment_ref=eqref)
        facts['program_slots'][sid] = dict(variant_id=c['variant_id'], equipment_ref=eqref,
            source_identity=dict(routine_id='from_v1:'+context['source_digest'], split_id=source_slot['split_id'],
                                 slot_number=ex['slot'], occurrence_index=source_slot['occurrence_index']),
            role=ex.get('role') or 'from_v1', working=working,
            progression_ref='v1_hold' if ex.get('progression')=='hold' else 'v1_progression',
            ramp_ref='v1_ramps', provenance_ref='from_v1')
        # Native row allocation order is pinned independently of display names
        # and actual recording order. Keep the original source seq labels.
        types = [t for t in context['tables'].get('session_type', [])
                 if t['code'] == source_slot['split_id'] and any(
                     r['id']==t['routine_id'] and r.get('status')=='active'
                     for r in context['tables'].get('routine', []))]
        if len(types) != 1:
            refusals.append(dict(field='program_slots.'+sid+'.projection',
                reason='source session type is not uniquely bound to the active routine'))
        else:
            source_slot['projection'] = dict(version='v1_occurrence/1',
                source_digest=context['source_digest'],
                source_identity=deepcopy(facts['program_slots'][sid]['source_identity']),
                routine_id=types[0]['routine_id'], session_type_id=types[0]['id'],
                ramp_seqs=[0 if r['label']=='bw' else -int(r['label'].removeprefix('r'))
                           for r in calculated[sid]['ramps']['rows']])
        facts['splits'].setdefault(source_slot['split_id'], dict(slot_ids=[],blocks=[]))['slot_ids'].append(sid)
        evidence = assumed[sid]
        points = calculated[sid].get('points', [])
        machine = evidence['resolved_machine_ref']
        registrations = evidence['machine_registrations']
        if machine and points:
            import machine_choices
            record = next((m for m in context['tables'].get('ax_machine',[]) if m['ulid']==machine),None)
            capability = machine_choices.kind(record) if record else None
            if capability:
                facts['machines'][machine] = dict(capabilities=[capability],available_loads_g=[grams(p) for p in points])
            else:
                machine = None
        else:
            machine = None
        eq = dict(variant_id=c['variant_id'], machine_ref=machine,
            available_loads_g=[grams(p) for p in points], grid_version='from_v1:'+evidence['digest'],
            inventory_version='from_v1:unknown_count', mounted_load_g=None, provenance_ref='from_v1',
            inherited=dict(schema='from_v1_equipment/1', source_digest=context['source_digest'],
                rule_digest=RULE_DIGEST, available_loads_g=[grams(p) for p in points], evidence=evidence),
            verification=dict(status='from_v1', observation_id='from_v1:'+evidence['digest'],
                owning_agent=context['agent'], venue_ref=None, machine_ref=machine, implement_ref=None,
                basis=c['load_basis'], confirmed_at=None, valid_until=None, supersedes=None, digest=evidence['digest']))
        # Unknown grids/registrations retain the v1 calibration path. The
        # inherited class cannot support measured inventory/plate operations.
        facts['equipment'][eqref] = eq
    compile_blocks(facts, context, calculated, catalog, gap)
    return facts, dict(schema='v1_preservation_evidence/1', provenance='from_v1',
        equipment=assumed, source_refusals=refusals, consumer_gaps=gaps,
        policy_sources={ref:'calculator:'+ref+':'+RULE_DIGEST for ref in facts['calculators']})


def compile_blocks(facts, context, calculated, catalog, gap):
    """Translate original resolved block order and independent stage budgets."""
    from v2.v1_prescription import RULE_DIGEST
    for split, roster in facts['splits'].items():
        first = calculated[roster['slot_ids'][0]]
        import program_start
        state = program_start.in_force(
            json.loads(context['files'].get('.program-plan.json') or '{}'))
        def block_row(code, block_id, order, count, unit, per_side=False):
            c = catalog[code]
            eqref = 'block-equipment:'+code
            if eqref not in facts['equipment']:
                old = dict(provenance='from_v1', movement=code,
                    source='original resolved block', inventory_per_side=None, mounted_load_g=None)
                facts['equipment'][eqref] = dict(variant_id=c['variant_id'], machine_ref=None,
                    available_loads_g=[], grid_version='from_v1:block', inventory_version='from_v1:unknown_count',
                    mounted_load_g=None, provenance_ref='from_v1',
                    inherited=dict(schema='from_v1_equipment/1', source_digest=context['source_digest'],
                        rule_digest=RULE_DIGEST, available_loads_g=[], evidence=old),
                    verification=dict(status='from_v1', observation_id='from_v1:block:'+code,
                        owning_agent=context['agent'], venue_ref=None, machine_ref=None, implement_ref=None,
                        basis=c['load_basis'], confirmed_at=None, valid_until=None, supersedes=None,
                        digest=fingerprint(old)))
            return dict(row_ref=block_id+':'+str(order), source_ref='from_v1',slot_id=None,
                block_id=block_id,set_kind='prep' if block_id.endswith(':prep') else 'post',step_order=order,
                unit=unit,target_reps=count if unit=='reps' else None,
                target_count=count if unit!='reps' else None,target_hold_sec=count if unit=='seconds' else None,
                load_state='unloaded' if c['implement_kind']=='bodyweight' else 'unprescribed',
                load_g=None,load_basis=c['load_basis'],equipment_ref=eqref,rir_band=None,rir_floor=None,
                target_rest_ms=0,target_mode='fixed',laterality=dict(side_order=[],
                    repetitions_per_side=(1 if unit=='seconds' else count) if per_side else None,
                    hold_repetitions=1 if unit=='seconds' else None,
                    recording_mode='both_one_record' if per_side else 'bilateral'),
                basis=dict(decision='from_v1',reason='original resolved block row',evidence_digest=context['source_digest']))
        def block(key, rows, duration=None, rest=0, rounds=None):
            bid = split+':'+key
            return dict(block_id=bid,kind=key,anchor='session_start' if key=='prep' else 'after_lifts',
                anchor_slot_id=None,required=True,provenance_ref='from_v1',
                stages=[dict(stage_id=bid+':stage',duration_ms=duration,rest_ms=rest,rounds=rounds,rows=rows)])
        groups = {}
        for index, drill in enumerate(first['prep']):
            live_slot = drill.get('live_slot')
            anchor = next((sid for sid in roster['slot_ids']
                           if context['slots'][sid]['source']['slot'] == live_slot), None)
            if live_slot is not None and anchor is None:
                raise ValueError('prep references an absent source slot: ' + str(live_slot))
            rows = groups.setdefault(anchor, [])
            unit = drill.get('target_unit','reps')
            count = drill.get('target_reps')
            if unit=='hold_sets':
                unit, count = 'seconds', drill['hold_sec']
            bid = split + (':' + anchor if anchor else '') + ':prep'
            output=block_row(drill['code'],bid,len(rows),count,
                'reps' if unit=='per_side' else unit,unit=='per_side')
            load = drill.get('load_kg', (drill.get('equipment') or {}).get('load_kg'))
            if load is not None:
                from v1_bridge import grams
                output.update(load_state='known', load_g=grams(load))
            output['basis']['reason']=json.dumps(dict(v1_drill=drill),ensure_ascii=True,sort_keys=True)
            rows.append(output)
        for anchor, rows in groups.items():
            value = block('prep',rows)
            value['block_id'] = rows[0]['block_id']
            value['stages'][0]['stage_id'] = value['block_id'] + ':stage'
            if anchor:
                value.update(anchor='before_slot', anchor_slot_id=anchor)
            roster['blocks'].append(value)
        for post in first['post']:
            key = post['key']; bid = split+':'+key
            if key=='cooldown':
                rows = [block_row(r['code'],bid,i,r['sec'],'seconds',r.get('per_side',False))
                        for i,r in enumerate(post['rows'])]
                roster['blocks'].append(block(key,rows))
            else:
                chosen = (state.get('practice_blocks',{}).get(split) or {}).get(key,{})
                codes = chosen.get('keys') or [post.get('pick') or chosen.get('key')]
                count = post.get('work_sec') or post['minutes']*60
                rows = [block_row(code,bid,i,count,'seconds') for i,code in enumerate(codes)]
                roster['blocks'].append(block(key,rows,duration=post['minutes']*60000,
                    rest=(post.get('rest_sec') or 0)*1000,rounds=post.get('rounds')))


def prepare(root, context, calculated, members, policy_ref):
    """Write a private, fully pinned /2 candidate. Admission remains kit-owned.

    The candidate is explicit and opt-in: callers cannot silently replace the
    existing /1 installation with a source shape the installed kit refuses.
    """
    import v1_bridge
    root = Path(root).resolve()
    facts, evidence = compile_facts(context, calculated, members, policy_ref)
    code = Path(__file__).resolve().parent
    compiler_digest=fingerprint({p.name:hashlib.sha256(p.read_bytes()).hexdigest()
        for p in (code/'v2').iterdir() if p.suffix in ('.py','.json')})
    identity = fingerprint(dict(source=context['source_digest'], rules=v1_bridge.rule_digest(),compiler=compiler_digest,
                                members=members, policy_ref=policy_ref)).split(':')[1]
    relative = 'config/health/session-v2/'+identity
    directory = root/relative
    for path in (root/'config',root/'config/health',root/'config/health/session-v2',directory,directory/'compiler'):
        private_dir(path,parent=path==root/'config')
    compiler = relative+'/compiler'
    context_bytes = encoded(context)
    outputs = {directory/'compiler/source-context.json':context_bytes}
    for path in sorted((code/'v2').iterdir()):
        if path.suffix in ('.py','.json'):
            outputs[directory/'compiler'/path.name] = path.read_bytes()
    for calc in facts['calculators'].values():
        calc.update(artifact_path=compiler+'/v1_prescription.py',
                    code_digest='sha256:'+hashlib.sha256((code/'v2/v1_prescription.py').read_bytes()).hexdigest())
    manifest = dict(id='pack_health',session_configuration=dict(schema='kit_session_configuration/2',
        pack_v2_path=compiler,templates_path=compiler+'/trainer_copy.ko.json',facts_path=relative+'/facts.json',
        activation=dict(authority_id='recovery',pack='pack_health',engine='v2',generation=1),
        artifact_files=dict(pack=sorted({str(p.relative_to(root)) for p in outputs} |
            {relative+'/facts.json',relative+'/evidence.json',relative+'/manifest.json'} |
            {'service/health/'+p.relative_to(code).as_posix() for p in v1_bridge.rule_files()}),framework=['bridge/pack_transition.py'])))
    evidence['facts_digest'] = fingerprint(facts)
    outputs.update({directory/'facts.json':encoded(facts),directory/'evidence.json':encoded(evidence),
                    directory/'manifest.json':encoded(manifest)})
    for path,raw in outputs.items():
        if path.exists() and path.read_bytes()!=raw:
            raise ValueError('content-addressed preserved bundle changed: '+str(path))
        if not path.exists():
            write_private(path,raw)
    return relative+'/manifest.json', evidence


def prepare_upgrade(root, agent, timezone, policy_ref, today=None):
    """Production migration producer. Existing v1 programs always preserve.

    The installer supplies the recorded runtime timezone and the materialized
    owner-approved source policy reference; neither is a new equipment fact.
    Admission, schema migrations and activation remain the kit/framework's act.
    """
    import datetime
    import os
    import subprocess
    import sys
    import tempfile
    import v1_bridge
    if not timezone or not policy_ref:
        raise ValueError('v1 preservation requires runtime timezone and approved source policy reference')
    context = capture(root, agent, timezone)
    binding = attribute_legacy(context, [])
    member = next(iter(binding))
    history = v1_bridge.history(context, member)
    today = today or datetime.datetime.now(ZoneInfo(timezone)).date().isoformat()
    calculated = {}
    for sid in context['slots']:
        request = dict(slot_id=sid, history=history, member_id=member,
            session_id=max([int(k) for k in context['legacy_workouts']]+[0])+1,
            reason='start', current_rows=[], inputs=dict(today=today, command_args={}))
        with tempfile.TemporaryDirectory(prefix='preserve-upgrade-') as scratch:
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', WARG_PUSH='/usr/bin/false',
                WARG_DATA_DIR=scratch, LIFEKIT_HEALTH_STATE_DIR=scratch,
                WARG_CH2_LOG=scratch+'/ch2', WARG_COUNTDOWN_DIR=scratch+'/countdown',
                WARG_DASHBOARD_FILE=scratch+'/dashboard')
            result = subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('v1_bridge.py'))],
                input=json.dumps(dict(context=context,request=request)),text=True,
                capture_output=True,env=env,timeout=90)
            if result.returncode:
                raise ValueError('v1 source reader refused: '+result.stderr[-2000:])
            calculated[sid] = json.loads(result.stdout)
    manifest, evidence = prepare(root, context, calculated, [member], policy_ref)
    if evidence['source_refusals'] or evidence['consumer_gaps']:
        raise ValueError('v1 preservation has unresolved source/consumer evidence: '+
                         str((Path(root)/manifest).with_name('evidence.json')))
    return manifest


def encoded(value):
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2) + "\n").encode("ascii")


def private_dir(path, parent=False):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & (0o022 if parent else 0o077):
        raise ValueError('instance facts directory must be owner-private')


def write_private(path, raw):
    fd, temporary = tempfile.mkstemp(prefix='.instance-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
