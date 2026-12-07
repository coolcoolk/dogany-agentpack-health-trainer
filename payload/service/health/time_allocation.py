"""Goal-first resource receipts. No user copy and no live writes.

The reference ranges already live in the evidence warehouse: maintenance
1/9..1/3 of acquisition volume (071), health cardio 150..300 moderate minutes.
The owner ramp determines cardio; guideline minima are never dose ceilings.
These are inferred recommendations, not owner-set goals.
"""
import math


def phase(value):
    normalized = {'grow':'gain', 'bulk':'gain', 'lean_bulk':'gain', 'recomp':'maintain'}.get(value, value)
    return normalized if normalized in ('cut','gain','maintain') else 'maintain'


def window(st, minutes_between):
    values = [minutes_between(w['start'], w['end']) for w in (st.get('daytime') or {}).get('windows', [])
              if w.get('start') and w.get('end')]
    if st.get('available_minutes'):
        values.append(st['available_minutes'])
    return min(values) if values else None


def policy(cx, api):
    """Read-only policy inputs; completed receipts are separate."""
    T = window(cx.st, api['_minutes'])
    if T is None:
        return None
    mode = phase(cx.st.get('allocation_phase') or api['config_value'](cx.db, 'goal_mode') or api['goal_phase'](cx.db)[0])
    from volume_reference import GROUP_MUSCLE_BANDS, MINOR_BAND, NO_FLOOR_MUSCLES
    n = max(1, len((cx.st.get('days') or {}).get('weekdays') or (cx.st.get('daytime') or {}).get('weekdays') or
                 range(cx.st.get('frequency') or len((cx.st.get('structure') or {}).get('rotation') or [1]))))
    # Completed working sets only. An empty calendar placeholder and planned,
    # warm-up, omitted or void rows do not establish tolerated volume.
    from session_history import actual_predicate
    import sqlite3
    con = sqlite3.connect('file:'+cx.db+'?mode=ro', uri=True)
    try:
        columns = {r[1] for r in con.execute('PRAGMA table_info(workout_sets)')}
        working = "s.set_kind='working'" if 'set_kind' in columns else 's.set_seq>0'
        rows = con.execute("SELECT em.muscle, SUM(CASE em.role WHEN 'primary' THEN 1.0 ELSE 0.5 END)/4.0 "
            "FROM workout_sets s JOIN workouts w ON w.id=s.session_id JOIN exercise_muscle_map em ON em.exercise_name=s.exercise_name "
            "WHERE w.date BETWEEN date(?,'-28 days') AND date(?,'-1 day') AND " + working + ' AND ' + actual_predicate(con,'s') +
            ' GROUP BY em.muscle', (cx.today,cx.today)).fetchall()
        recorded = dict(rows)
        # Distinct training days behind those averages: a thin history shows
        # what was logged, not what the user tolerates.
        history_days = con.execute(
            "SELECT COUNT(DISTINCT w.date) FROM workout_sets s JOIN workouts w ON w.id=s.session_id "
            "WHERE w.date BETWEEN date(?,'-28 days') AND date(?,'-1 day') AND " + working + ' AND ' + actual_predicate(con,'s'),
            (cx.today,cx.today)).fetchone()[0]
    except sqlite3.Error:
        recorded, history_days = {}, 0
    try:
        activity = con.execute("SELECT minutes,note,type FROM workouts WHERE date BETWEEN date(?,'-28 days') AND date(?,'-1 day') AND minutes>0 AND "
            "(type IN ('cardio','walking','running','cycling','swimming') OR note LIKE '%cardio-watch:%' OR note LIKE '%cardio-estimate:%' "
            "OR EXISTS(SELECT 1 FROM workout_classifications wc JOIN workout_types wt ON wt.id=wc.type_id "
            "WHERE wc.workout_id=workouts.id AND wt.category IN ('유산소','cardio')))", (cx.today,cx.today)).fetchall()
    except sqlite3.Error:
        activity = []
    finally:
        con.close()
    import re
    cardio, unknown_activity, inferred_activity = 0, 0, 0
    for minutes,note,_kind in activity:
        # Duration and modality alone cannot establish moderate intensity.
        # Do not credit all gym minutes, duplicate classifications, or steps.
        intensity = re.search(r'intensity[:=](moderate|vigorous)\b',note or '',re.I)
        if intensity:
            cardio += minutes * (2 if intensity[1].lower() == 'vigorous' else 1) / 4.0
        else:
            stamp=re.search(r'cardio-(?:watch|estimate):([a-z_]+)',note or '',re.I)
            modality=stamp[1].lower() if stamp else {'cycling':'bike','running':'run'}.get(_kind)
            if modality in api['MC'].CARDIO_CATALOG:
                # Use recorded duration at the lower moderate edge, never
                # double it from a vigorous catalog MET without measured
                # intensity. Preserve this inference separately.
                cardio += minutes/4.0
                inferred_activity += minutes/4.0
            else:
                unknown_activity += minutes / 4.0
    bands, provenance = {}, {}
    deficit = ((cx.st.get('calorie') or {}).get('result') or {}).get('deficit')
    recovery = dict(inferred=True, basis='unknown_recovery_lower_evidence_edge',
                    diet_deficit=deficit, deficit_evidence='exercise/maintenance-vs-growth-volume-cut-071',
                    preserve_load=True, increase_sets=mode=='gain')
    references=dict(GROUP_MUSCLE_BANDS)
    for roles in cx.muscle_map().values():
        for m,role in roles:
            if role in ('primary','secondary') and m not in NO_FLOOR_MUSCLES:
                references.setdefault(m,MINOR_BAND)
    for m, (growth, target, ceiling) in references.items():
        if mode == 'gain':
            floor = max(10,growth) if m in GROUP_MUSCLE_BANDS else growth
        else:
            floor = math.ceil((recorded.get(m) or growth) / 3.0)
        bands[m] = dict(floor=floor, target=max(floor,target) if mode=='gain' else floor,
                        ceiling=ceiling)
        provenance[m] = dict(inferred=not bool(recorded.get(m)), basis='recorded_28d_weekly_sets' if recorded.get(m) else 'existing_growth_band',
                             reference=recorded.get(m) or growth, maintenance_fraction=None if mode=='gain' else '1/3',
                             evidence='exercise/maintenance-vs-growth-volume-cut-071')
    ramp = cardio_ramp(cx.st, cx.today, n)
    unit = api['_compose_rules']()['budget']['base_sets']
    return dict(version=3, T=T, phase=mode, weekly_days=n, volume_bands=bands, recovery=recovery,
                thin_history=history_days < THIN_HISTORY_DAYS,
                windows={d:api['_minutes'](w['start'],w['end']) for w in (cx.st.get('daytime') or {}).get('windows',[])
                         if w.get('start') and w.get('end') for d in w['weekdays']},
                required_strength_dose={m:b['target'] for m,b in bands.items()},
                strength_basis=provenance, residual_strength_bounds=residual_bounds(
                    references, bands, recorded, unit, history_days), intensity='preserve_recorded_load_and_rir',
                cardio_health=dict(reference=150, recorded_moderate_equivalent=round(cardio,2),
                    remaining=max(0,150-cardio), uncredited_unknown_intensity=unknown_activity,
                    intensity_inferred_minutes=inferred_activity, basis='recorded_duration_explicit_intensity_or_catalog_lower_edge_28d',
                    inferred=bool(inferred_activity) or not bool(cardio)),
                cardio_ramp=ramp,
                cardio_cap=dict(minutes=max(ramp['days']), weekly_minutes=ramp['weekly_minutes'],
                    inferred=False, basis='owner_2026_10_07_ramp'),
                shortage='cardio_first',
                source='chosen_slot_length')


THIN_HISTORY_DAYS = 8  # two training days a week over the 28-day window


def residual_bounds(references, bands, recorded, unit, history_days):
    """Weekly sets optional goal work may reach per muscle.

    A recorded 28-day average is a tolerance only when the history holds
    enough training days. A thin history (a new or reset log) says nothing
    about what the user can recover from, so the evidence band's target
    sets, within its weekly ceiling, bound the time-filling work instead
    of the few sets that happen to be logged (owner 2026-11-16: a 120-minute
    day left unused).
    """
    thin = history_days < THIN_HISTORY_DAYS
    out = {}
    for m, (growth, target, ceiling) in references.items():
        bound = max(bands[m]['floor'], min(ceiling, math.ceil((recorded.get(m) or growth or target)/unit)*unit))
        if thin:
            bound = max(bound, min(ceiling, math.ceil(target/unit)*unit))
        out[m] = bound
    return out


def cardio_ramp(st, today, n):
    """Owner 2026-10-07, principles 1/5: duration follows the ramp, not energy.

    Anchor to the accepted program start; an unstarted program is week one.
    Whole-minute rounding is stable in calendar order and totals the ramp.
    """
    import datetime
    import compose_rank
    rule = compose_rank.shared_rules()['cardio_ramp']
    start = (st.get('start_anchor') or {}).get('date')
    elapsed = max(0, (datetime.date.fromisoformat(str(today)) -
                      datetime.date.fromisoformat(start)).days) if start else 0
    weekly = min(rule['maximum_weekly_minutes'], rule['start_weekly_minutes'] +
                 elapsed // (7 * rule['step_weeks']) * rule['step_weekly_minutes'])
    return dict(weekly_minutes=weekly, start=start, elapsed_days=elapsed,
                days=[weekly // n + (i < weekly % n) for i in range(n)],
                basis='owner_2026_10_07_ramp')


def resource(st, minutes_between):
    """Pure owner-fact derivation shared by state and time-only readers."""
    return window(st, minutes_between)


def prepare(cx, api):
    """Signature checked on reads and after accepted answers, including patches."""
    import json
    st = cx.st
    if api.get('goal_preference_facts'):
        api['goal_preference_facts'](cx)
    T = resource(st, api['_minutes'])
    p = st.get('allocation_policy')
    if T is None:
        st.pop('allocation_policy', None)
        st.pop('time_receipt', None)
        plan = st.get('time_plan') or {}
        if plan.pop('allocation', None) is not None:
            st.pop('time_plan', None)
        if st.get('day_minutes') is None or p:
            st['day_minutes'] = api['day_minutes_rec'](cx)['rec']
        return None
    facts = {k:st.get(k) for k in ('daytime','available_minutes','days','frequency',
             'allocation_phase','calorie','start_anchor','goal_attributes','handoff')}
    facts['current_weights'] = known_lifts(st)
    facts['rotation'] = (st.get('structure') or {}).get('rotation')
    facts['planner_revision'] = 6
    facts['today'] = str(cx.today)
    import compose_rank
    facts['db_revision'] = compose_rank._db_stamp(cx.db)
    signature = json.dumps(facts, sort_keys=True, default=str)
    st['day_minutes'] = T
    if not p or p.get('input_signature') != signature:
        st.pop('time_receipt', None)
        p = policy(cx, api)
        p['input_signature'] = signature
        st['allocation_policy'] = p
    plan = st.setdefault('time_plan', {})
    plan.update(total=T, cardio=0 if plan.get('cardio_declined') else plan.get('cardio_owned') or max(p['cardio_ramp']['days']))
    if not plan.get('decided'):
        plan.pop('keep', None)
    if not plan.get('allocation') or plan['allocation'].get('input_signature') != signature:
        plan['allocation'] = dict(p)
    return p


def known_lifts(st):
    """What the exercise choice reads of the reported weights: which lifts are
    known (compose_rank retained_strength), never their kg. A kg-only change
    re-prices the kept draft; a changed known set still reopens the compose."""
    cw = st.get('current_weights')
    if not cw:
        return None
    return dict(scope=cw.get('scope'), known=sorted(
        (str(v), str((r.get('identity') or {}).get('key'))) for v, r in (cw.get('sets') or {}).items()))


def program_signature(cx):
    """Semantic resource/goal identity, independent of a DB copy's path/mtime."""
    import json
    p = {k:v for k,v in (cx.st.get('allocation_policy') or {}).items() if k != 'input_signature'}
    return json.dumps([p,known_lifts(cx.st),
        cx.st.get('handoff'),cx.st.get('goal_attributes')],sort_keys=True,default=str)


def weekly_minutes(policy, minutes):
    """Average weekly minutes for a rotation, including repeated templates."""
    values = list(minutes)
    total = round(sum(values) * policy.get('weekly_days', len(values)) / len(values), 8) if values else 0
    return int(total) if total == int(total) else total


def finalize(cx, api):
    """Audit actual fitted work and reserve cardio only after strength.

    No explicit owner dose is reduced. Callers roll back the complete edit
    when fixed care + owner's strength alone is infeasible.
    """
    p = cx.st.get('allocation_policy')
    import compose_rank as R
    if not p:
        # Legacy edits still obey the actual slot including restored doses.
        if api['owner_choices'].days(cx.st):
            T = window(cx.st, api['_minutes']) or R.time_budget(cx, api['_minutes'])['minutes']
            for code, used in R.program_minutes(cx, api['candidates'](cx), api).items():
                if used > T:
                    raise api['Refused']('E-SESSION-BUDGET\tdays.%s\tlifts exceed available time' % code)
        return
    prior = cx.st.pop('time_receipt', None)
    # Cost without cardio to avoid counting a previous receipt twice.
    measured = R.program_minutes(cx, api['candidates'](cx), api, include_cardio=False)
    days = {}
    n = p['weekly_days']
    templates = len(measured)
    # A repeated rotation uses its actual weekly frequency, never the number
    # of templates as an independent cardio multiplier.
    weekly = p['cardio_ramp']['weekly_minutes']
    for index, (code, used) in enumerate(measured.items()):
        remaining = math.floor(p['T'] - used)
        if remaining < 0:
            if prior:
                cx.st['time_receipt'] = prior
            raise api['Refused']('E-SESSION-BUDGET\tdays.%s\tlifts exceed available time' % code)
        wanted = 0 if cx.st.get('time_plan', {}).get('cardio_declined') else weekly // n + (index % n < weekly % n)
        cardio = min(remaining, wanted)
        sites = [site for site,lift in api['caution_lifts'](cx,[e['name'] for e in cx.st['compose'][code]]) if lift]
        care = api['session_preparation'](cx,code,cx.st['compose'][code])[1] + api['COOLDOWN_MINUTES']
        blocks = (cx.st.get('practice_blocks') or {}).get(code) or {}
        block_minutes = sum(b.get('minutes',0) for key,b in blocks.items() if key != 'flow')
        days[code] = dict(T=p['T'], fixed_care=care, loaded_sites=sites, practice_minutes=block_minutes,
            strength_minutes=used-care-block_minutes, fixed_and_strength=used, cardio=cardio,
            cardio_requested=wanted, total=used+cardio, residual=p['T']-used-cardio,
            health_shortage=max(0,wanted-cardio), phase=p['phase'],
            intensity=p['intensity'], cardio_intensity='low', cardio_placement='after_strength',
            shortage='cardio_first', proportional=None,
            binding_bounds=dict(cardio='T' if cardio < wanted else 'owner_ramp',
                strength_and_practice='see_residual_search'),
            residual_destination='goal_work_only')
    owed = sum(d['health_shortage'] for d in days.values()) * n / templates
    ranked=R.for_context(cx,api['candidates'](cx),api)
    applicable={m for slots in ranked['sessions'].values() for s in slots for c in s['shortlist'] for m in c.get('primary',())}
    receipt = dict(p, days=days, weekly_health_shortage=owed, residual_search=cx.st.get('residual_search'), required_muscles=sorted(applicable & p['volume_bands'].keys()))
    cx.st['time_receipt'] = receipt
    cx.st.setdefault('time_plan', {})['allocation'] = receipt
    cx.st['time_plan']['cardio'] = 0 if cx.st['time_plan'].get('cardio_declined') else cx.st['time_plan'].get('cardio_owned') or max(d['cardio'] for d in days.values())
    if cx.st.get('cardio'):
        cx.st['cardio']['minutes'] = cx.st['time_plan']['cardio']


def reserve_health(cx, api):
    """Reserve the health floor before spending on optional acquisition work.

    Internal floor probes do not call this pass. Every candidate retains
    exact load/RIR, passes the real fitter/audit, and preserves accepted
    numeric owner values. Reviewed owner sessions are never trimmed.
    """
    p=cx.st.get('allocation_policy')
    if not p or p['phase']=='maintain' or api['owner_choices'].days(cx.st):
        return
    import copy
    import compose_rank as R
    import weekly_gap as W
    ranked=R.for_context(cx,api['candidates'](cx),api)
    required={m for slots in ranked['sessions'].values() for s in slots for c in s['shortlist'] for m in c.get('primary',())}
    required &= p['volume_bands'].keys()
    owed=p['cardio_ramp']['weekly_minutes']
    before_coverage=api['program_metric_coverage'](cx,api['answers_doc'](cx,api['final_days'](cx),True))
    for index,code in enumerate(list(cx.st['compose'])):
        health=p['cardio_ramp']['days'][index % p['weekly_days']]
        while True:
            measured=R.program_minutes(cx,api['candidates'](cx),api,include_cardio=False)
            shortage=measured[code]+health>p['T']
            if not shortage:
                break
            # Principle 2: trim working sets to the floor before discarding
            # a lift; this pass never changes the recorded load.
            trimmed = False
            for ex in cx.st['compose'][code]:
                name = ex['name']
                n = api['sets_for'](cx,code,name,api['dose'](cx,name)[0]['sets'])
                if n <= api['set_level'](cx):
                    continue
                trial = copy.copy(cx); trial.st = copy.deepcopy(cx.st)
                trial.st.setdefault('set_adjust',{})[code+'/'+name] = n-1
                audit = api['run_audit'](trial,api['answers_doc'](trial,api['final_days'](trial),True))
                if all(audit['per_muscle'].get(m,{}).get('proposed_weekly_sets',0) >= p['volume_bands'][m]['floor'] for m in required):
                    cx.st['set_adjust'] = trial.st['set_adjust']
                    trimmed = True
                    break
            if trimmed:
                continue
            actual={d:[dict(e,sets=api['sets_for'](cx,d,e['name'],api['dose'](cx,e['name'])[0]['sets'])) for e in es] for d,es in cx.st['compose'].items()}
            current_score=W.for_plan(ranked,actual)
            before_coverage=api['program_metric_coverage'](cx,api['answers_doc'](cx,api['final_days'](cx),True))
            options=[]
            for i,ex in enumerate(cx.st['compose'][code]):
                trial=copy.copy(cx);trial.st=copy.deepcopy(cx.st)
                trial.st['compose'][code].pop(i)
                if not trial.st['compose'][code] or R.validate(ranked,trial.st['compose']):
                    continue
                adjust,left,_capped=api['fit_volume'](trial,api['final_days'](trial))
                if left:
                    continue
                trial.st['set_adjust']=adjust
                doc=api['answers_doc'](trial,api['final_days'](trial),True)
                audit=api['run_audit'](trial,doc)
                if any(audit['per_muscle'].get(m,{}).get('proposed_weekly_sets',0)<p['volume_bands'][m]['floor'] for m in required):
                    continue
                coverage=api['program_metric_coverage'](trial,doc)
                if any(before_coverage[m].get('basis_accepted') and row['missing_sets']>before_coverage[m]['missing_sets'] for m,row in coverage.items()):
                    continue
                minutes=R.program_minutes(trial,api['candidates'](trial),api,include_cardio=False)
                if any(t>p['T'] for t in minutes.values()):
                    continue
                if shortage and minutes[code]>=measured[code] or not shortage and minutes[code]+health>p['T']:
                    continue
                actual={d:[dict(e,sets=api['sets_for'](trial,d,e['name'],api['dose'](trial,e['name'])[0]['sets'])) for e in es] for d,es in trial.st['compose'].items()}
                value=W.for_plan(ranked,actual)
                if not shortage and value>=current_score:
                    continue
                options.append((value,minutes[code],trial))
            if not options:
                break
            chosen=min(options,key=lambda row:(row[0],row[1]))[2]
            cx.st['compose']=chosen.st['compose']
            cx.st['set_adjust']=chosen.st['set_adjust']


def recovery_shares(bounds, volumes, eligible, capacities, frequency=1):
    """Apportion remaining weekly allowance before searching any session.

    Existing fitted work is the baseline. No session can consume another's
    allowance because it sorts first; shares use their usable time capacity.
    """
    shares = {d:{} for d in eligible}
    for m,limit in bounds.items():
        used = sum(v.get(m,0) for v in volumes.values()) * frequency
        room = max(0,limit-used) / frequency
        weights = {d:max(0,capacities[d]) for d,offered in eligible.items() if m in offered}
        # Complete the less-covered eligible sessions first. Only the
        # remaining optional allowance follows their spare time capacity.
        target = limit / max(1,len(weights)*frequency)
        deficits = {d:max(0,target-volumes.get(d,{}).get(m,0)) for d,w in weights.items() if w>0}
        owed = sum(deficits.values())
        paid = min(room,owed)
        remaining = room-paid
        total = sum(weights.values())
        for d in eligible:
            shares[d][m] = volumes.get(d,{}).get(m,0) + (paid*deficits.get(d,0)/owed if owed else 0) + (remaining*weights.get(d,0)/total if total else 0)
    return shares


def session_allowance(share, fitted, unit):
    """A whole working slot, preserving work already accepted in this day."""
    return max(fitted,math.ceil(share/unit)*unit)


def residual_balance(minutes, reserved, total):
    """Equal goal work should leave less usable time stranded in one day."""
    return sum(max(0,total-t-reserved.get(d,0))**2 for d,t in minutes.items())


def recovery_limit(policy, muscle, completing=False):
    """Recorded tolerance stays binding. An inferred acquisition lower edge
    is not an observed recovery ceiling for missing primary session work.
    Such work may use the existing evidence band's ceiling; optional dose
    continues to use the conservative allowance.
    """
    band = policy['volume_bands'][muscle]
    if policy['phase'] == 'gain' or (completing and policy['strength_basis'][muscle]['inferred']):
        return band['ceiling']
    return policy['residual_strength_bounds'][muscle]


def time_fill_limit(policy, muscle):
    """Weekly sets the unused-time fill may reach for a muscle.

    A thin or missing history is no observed recovery tolerance (see
    residual_bounds), so time-filling work may use the evidence band's
    weekly ceiling, like missing primary work in recovery_limit; a recorded
    tolerance over a full history stays binding (owner 2026-11-17: a lower
    day ended with 40 minutes unused at the conservative edge).
    """
    if policy.get('thin_history') or policy['strength_basis'][muscle]['inferred']:
        return policy['volume_bands'][muscle]['ceiling']
    return recovery_limit(policy, muscle)


def companion_exchanges(ranked, days, code):
    """Same-action alternatives for automatic work at a dose bound.

    Retained strength identities are fixed. These are proposals only: actual
    weekly ceilings, direct work, goal score and minutes still validate.
    """
    import compose_rank as R
    import weekly_gap as W
    facts = R.slot_facts(ranked['sessions'][code])[0]
    held = {e['name'] for e in days[code]}
    retained = set(ranked['profile'].get('retained_strength', ()))
    for old in days[code]:
        if old['name'] in retained:
            continue
        source = facts.get(old['name'], {})
        for candidate in facts.values():
            if (candidate['name'] not in held and not candidate.get('unavailable')
                    and not candidate.get('substitute')
                    and W.action(candidate) == W.action(source)):
                yield old['name'], candidate


def fill_residual(cx, api):
    """Spend residual on actual weekly goal gaps, with a terminal proof.

    Internal accept probes skip this pass. Owner identities/doses/omissions
    constrain proposals; a reviewed day never waives an uncovered goal.
    Cut preserves feasible weekly cardio. Gain uses cardio-first shortage
    only for missing coverage; marginal extra volume preserves health work.
    """
    p = cx.st.get('allocation_policy')
    if not p or p.get('version',1) < 2:
        return
    import copy
    import compose_rank as R
    import weekly_gap as W

    def actual(context):
        return {d:[dict(e,sets=api['sets_for'](context,d,e['name'],api['dose'](context,e['name'])[0]['sets']))
                   for e in es] for d,es in context.st['compose'].items()}

    def audit(context):
        return api['run_audit'](context,api['answers_doc'](context,api['final_days'](context),True))

    def capacity_bound(minutes,required):
        oversized = {d:t for d,t in minutes.items() if t>p['T']}
        capacity = weekly_minutes(p, (min(p['cardio_cap']['minutes'],max(0,p['T']-t)) for t in minutes.values()))
        if oversized or capacity < required:
            return dict(bound='T_after_priority_cardio',days=oversized,T=p['T'],
                        weekly_cardio_capacity=capacity,protected_weekly_cardio=required)
        return None

    rx = api['init_mod']()._load_rx()
    muscle_map = rx.get_muscle_map(cx.db)
    vocab = rx.muscle_vocab(cx.db)

    def lower_recovery_bound(context,before,completing=False):
        program,_ = api['init_mod']().derive_program(
            api['answers_doc'](context,api['final_days'](context),True),context.facts())
        proposed,unmapped,_,_ = rx.proposed_sets(program,muscle_map,vocab)
        if unmapped:
            return dict(bound='constraint',errors=['E-UNMAPPED: '+','.join(unmapped)])
        breached = {m:dict(minimum_sets=n,limit=limit)
                    for m,n in proposed.items() if m in p['volume_bands']
                    for limit in [recovery_limit(p,m,completing)]
                    if n>max(limit,before.get(m,{}).get('proposed_weekly_sets',0))}
        return dict(bound='conservative_strength_recovery_edge',muscles=breached) if breached else None

    base_ranked = R.for_context(cx,api['candidates'](cx),api,residual=True)
    eligible = {d:{m for slot in slots for c in slot['shortlist']
                   for m in c.get('primary',())+c.get('secondary',())}
                for d,slots in base_ranked['sessions'].items()}
    def day_volumes(context):
        from collections import Counter
        facts = {c['name']:c for slots in base_ranked['sessions'].values() for slot in slots for c in slot['shortlist']}
        volumes = {}
        for d,es in actual(context).items():
            volume = Counter()
            for e in es:
                c = facts.get(e['name'],{})
                for m in c.get('primary',()): volume[m] += e['sets']
                for m in c.get('secondary',()): volume[m] += e['sets']*.5
            volumes[d] = volume
        return volumes
    measured = R.program_minutes(cx,api['candidates'](cx),api,include_cardio=False)
    shares = recovery_shares(p['residual_strength_bounds'],day_volumes(cx),eligible,
        {d:max(0,p['T']-t-p['cardio_ramp']['days'][i % p['weekly_days']])
         for i,(d,t) in enumerate(measured.items())},p['weekly_days']/len(measured))

    # Owner-approved request rows are never exchanged or moved by this search.
    placements = api.get('composed_owner_request_placements')
    requested = {d:{row['name'] for row in rows}
                 for d,rows in (placements(cx).items() if placements else ())}
    additions = []

    def raise_sets(trial, facts, weekly, within, loads, reserved):
        """Add working sets to automatic lifts of days with unused time.

        Most-unused day first, one set per round; a lift stops at its slot
        cap (set_caps, the experience floor's cap, a knee precedent). Owner
        doses and owner-reviewed days are never raised. Returns the prior
        set counts of the raised slots so a failed audit can undo them.
        """
        rules = R.load_rules()
        floor = R.set_floor(R.experience_facts(trial, api['config_value']), rules)
        reviewed = api['owner_choices'].days(trial.st)
        adjust = trial.st.setdefault('set_adjust', {})
        prior = {}
        for _round in range(64):
            minutes = R.program_minutes(trial, api['candidates'](trial), api, include_cardio=False)
            moved = False
            for code in sorted(minutes, key=lambda d: minutes[d] + reserved.get(d, 0)):
                if code in reviewed or p['T'] - minutes[code] - reserved.get(code, 0) < 1:
                    continue
                for e in trial.st['compose'][code]:
                    name, c = e['name'], facts.get(e['name'])
                    dose = api['dose'](trial, name)[0]
                    if (c is None or dose.get('unit') == 'sec'
                            or 'sets' in api['owner_choices'].dose(trial.st, code, name)):
                        continue
                    key = code + '/' + name
                    cur = api['sets_for'](trial, code, name, dose['sets'])
                    compound = 'compound' in c.get('tags', ())
                    cap = min(api['MAX_SETS_FIX'], max(rules['set_caps'].values()),
                              rules['knee_precedents'].get(name, {}).get('max_sets', api['MAX_SETS_FIX']),
                              R.slot_set_cap(floor, compound) or api['MAX_SETS_FIX'])
                    if cur >= cap or not within(c, 1):
                        continue
                    had = adjust.get(key)
                    adjust[key] = cur + 1
                    after = R.program_minutes(trial, api['candidates'](trial), api, include_cardio=False)
                    if (after[code] + reserved.get(code, 0) > p['T']
                            or capacity_bound(after, weekly_minutes(p, reserved.values()))):
                        if had is None:
                            adjust.pop(key)
                        else:
                            adjust[key] = had
                        continue
                    prior.setdefault(key, had if had is not None else cur)
                    for m, v in loads(c, 1).items():
                        weekly[m] = weekly.get(m, 0) + v
                    moved = True
                    break
                if moved:
                    break
            if not moved:
                break
        return prior

    def time_fill_option(ranked, measured, before, reserved, additions):
        """Spend a day's unused working time on goal-muscle work.

        The score search above only adds lifts that close a coverage gap.
        When minutes still remain after floors, cardio and prep, add one more
        lift for the least-served goal muscle of that session, never an
        excluded or owner-omitted lift, inside the same recovery, volume
        ceiling, lift-cap and time checks (owner 2026-11-16).
        """
        import exercise_preferences
        excluded = set(exercise_preferences.excluded(cx.db))
        bands = p['volume_bands']
        weekly = {m:row['proposed_weekly_sets'] for m,row in before.items()}

        def loads(c, n):
            """Weekly sets n working sets of c add (audit credit: primary 1,
            secondary 0.5)."""
            out = {m:float(n) for m in c.get('primary', ()) if m in bands}
            for m in c.get('secondary', ()):
                if m in bands and m not in out:
                    out[m] = n * .5
            return out

        def within(c, n):
            return all(weekly.get(m, 0) + v <= max(time_fill_limit(p, m), before.get(m, {}).get('proposed_weekly_sets', 0)) + 1e-9
                       for m, v in loads(c, n).items())
        spare = {d:p['T'] - measured[d] - reserved.get(d, 0) for d in measured}
        options = []
        for code in sorted(spare, key=lambda d:-spare[d]):
            if spare[code] < 1:
                continue
            held = {e['name'] for e in cx.st['compose'][code]}
            omitted = set((api['owner_choices'].decisions(cx.st).get(code) or {}).get('omitted', ()))
            for c in {c['name']:c for slot in ranked['sessions'][code] for c in slot['shortlist']}.values():
                if (c['name'] in held or c['name'] in omitted or c['name'] in excluded
                        or c.get('unavailable') or c.get('substitute')):
                    continue
                goals = [m for m in c.get('primary', ()) if m in bands]
                if not goals:
                    continue
                ratio = min(weekly.get(m, 0) / max(1, bands[m]['target']) for m in goals)
                isolation = 0 if c.get('pattern') == 'isolation' else 1
                options.append((ratio, isolation, -spare[code], code, c['name'], c))
        # One batched pass (a fit per added lift made compose 4-7x slower):
        # pick lifts greedily by the cheap checks (lift cap via validate,
        # session minutes, weekly capacity), then fit and audit the whole
        # batch once; a failed audit drops the last pick and refits.
        ordered = sorted(options, key=lambda o:o[:5])
        trial = copy.copy(cx); trial.st = copy.deepcopy(cx.st)
        trial.st.pop('residual_search', None)
        rules = R.load_rules()
        plain = R.for_context(cx, api['candidates'](cx), api)
        facts = {}
        for slots in ranked['sessions'].values():
            facts.update(R.slot_facts(slots)[0])
        picked = []
        used = set()
        best = None
        for _attempt in range(1):
            for _round in range(40):
                minutes = (R.program_minutes(trial, api['candidates'](trial), api, include_cardio=False)
                           if picked else measured)
                rows = []
                for _ratio, _iso, _spare, code, name, c in ordered:
                    if (code, name) in used:
                        continue
                    goals = [m for m in c.get('primary', ()) if m in bands]
                    ratio = min(weekly.get(m, 0) / max(1, bands[m]['target']) for m in goals)
                    # A lift another day of the week already holds is the
                    # last resort: an alternative for the same muscle keeps
                    # upper A and B from repeating accessories (owner
                    # 2026-11-17, plan 0.38.8 "상체A·B 보조 종목 반복").
                    elsewhere = int(any(name in {e['name'] for e in es}
                                        for d, es in trial.st['compose'].items() if d != code))
                    # The day with the most unused time picks first, so days
                    # sharing a weekly muscle limit split it instead of the
                    # first one taking it all (owner 2026-11-17 "하체 40분 남음").
                    rows.append((elsewhere, -(p['T'] - minutes[code] - reserved.get(code, 0)), ratio, _iso, code, name, c))
                rows.sort(key=lambda o:o[:6])
                added = None
                tried = 0
                for _e, _s, _r, _i, code, name, c in rows:
                    if tried >= 8:
                        break
                    if p['T'] - minutes[code] - reserved.get(code, 0) < 1:
                        continue
                    # An isolation action the day already holds is a repeat; a
                    # repeat is only a bounded residual dose of the score
                    # search, never time filler.
                    key = R.isolation_key(rules, c)
                    if key and any(R.isolation_key(rules, facts[e['name']]) == key
                                   for e in trial.st['compose'][code] if e['name'] in facts):
                        used.add((code, name))
                        continue
                    if not within(c, api['dose'](cx, name)[0]['sets']):
                        used.add((code, name))
                        continue
                    tried += 1
                    prior = list(trial.st['compose'][code])
                    trial.st['compose'][code] = R.ordered(ranked, code, prior + [dict(name=name, display=api['UL'].exercise_ko(name))])
                    # the residual and the plain ranking must agree on the order
                    # (validate_compose and the repair audit each use one)
                    if (R.validate(ranked, trial.st['compose'])
                            or [e['name'] for e in trial.st['compose'][code]]
                            != [e['name'] for e in R.ordered(plain, code, trial.st['compose'][code])]):
                        trial.st['compose'][code] = prior
                        used.add((code, name))
                        continue
                    after_minutes = R.program_minutes(trial, api['candidates'](trial), api, include_cardio=False)
                    if (after_minutes[code] + reserved.get(code, 0) > p['T']
                            or capacity_bound(after_minutes, weekly_minutes(p, reserved.values()))):
                        trial.st['compose'][code] = prior
                        used.add((code, name))
                        continue
                    added = (code, name, c, prior)
                    break
                if added is None and not tried:
                    break
                if added is None:
                    continue
                code, name, c, prior = added
                used.add((code, name))
                picked.append(added)
                for m, v in loads(c, api['dose'](cx, name)[0]['sets']).items():
                    weekly[m] = weekly.get(m, 0) + v
            # Time a whole lift no longer fits: one more working set on the
            # day's lifts, inside the slot set cap, the session minutes and
            # the same weekly limits (owner 2026-11-17: sets, then lifts).
            raised = raise_sets(trial, facts, weekly, within, loads, reserved)
            popped = False
            while picked:
                fit = copy.copy(trial); fit.st = copy.deepcopy(trial.st)
                try:
                    api['accept_compose'](fit, dict(days=fit.st['compose'], prep=fit.st['prep'],
                        cooldown=fit.st['cooldown']), constrain_goals=False,
                        seed_adjust=fit.st.get('set_adjust'),
                        baseline=(dict(days=cx.st['compose'], prep=cx.st['prep'], cooldown=cx.st['cooldown'])
                                  if api['owner_choices'].days(cx.st) else None))
                    after = audit(fit)['per_muscle']
                    worse = [m for m, row in after.items()
                             if row['proposed_weekly_sets'] > before.get(m, {}).get('proposed_weekly_sets', 0)
                             and (row['proposed_weekly_sets'] > row['band']['ceiling'])]
                    over = [m for m, row in after.items() if m in bands
                            and row['proposed_weekly_sets'] > max(time_fill_limit(p, m), before.get(m, {}).get('proposed_weekly_sets', 0))]
                    offenders = set(worse) | set(over)
                    bad = bool(offenders)
                except api['Refused']:
                    bad = True
                    offenders = set()
                if not bad and raised:
                    # Fixed care the fit adds can leave less time than the
                    # pre-fit minutes showed: a raised set never takes the
                    # day's cardio. Undo that day's latest raise and refit.
                    fitted = R.program_minutes(fit, api['candidates'](fit), api, include_cardio=False)
                    late = [key for key in raised
                            if fitted[key.split('/', 1)[0]] + reserved.get(key.split('/', 1)[0], 0) > p['T']]
                    if late:
                        key = late[-1]
                        trial.st['set_adjust'][key] = raised.pop(key)
                        continue
                if not bad:
                    best = (fit, list(picked))
                    break
                if raised:
                    for key, n in raised.items():
                        trial.st['set_adjust'][key] = n
                    raised = {}
                    continue
                # Drop the latest pick that loads an over-limit muscle (else
                # the last pick) and refit.
                pick = next((q for q in reversed(picked) if offenders & set(q[2].get('primary', ()))), picked[-1])
                picked.remove(pick)
                trial.st['compose'][pick[0]] = [e for e in trial.st['compose'][pick[0]] if e['name'] != pick[1]]
                used.add((pick[0], pick[1]))
                popped = True
            # A dropped pick leaves time: offer the next candidates once more.
            if not popped or not picked:
                break
        if best is None:
            return None
        fit, picked = best
        for code, name, c, _prior in picked:
            additions.append(dict(day=code, name=name, reason='unused_session_time',
                                  spare_minutes=spare[code]))
        # Canonical order under the fitted context's own scores (the batch was
        # ordered under the pre-fit ranking), in the residual (full-catalog)
        # context the final goal-fit audit validates E-ORDER in: score ties
        # between same-region accessories otherwise sort differently there
        # and block the sessions step (0.38.8 r2).
        fit_ranked = R.for_context(fit, api['candidates'](fit), api, residual=True)
        for code in fit.st['compose']:
            if code not in api['owner_choices'].days(cx.st):
                fit.st['compose'][code] = R.ordered(fit_ranked, code, fit.st['compose'][code])
        # The later goal-fit repair prunes automatic lifts that add no goal
        # score; the fill's lifts exist only to use session time, so they are
        # recorded and protected there (dev.10 r2). A lift the score search
        # placed can turn redundant once the fill's lifts exist; removing it
        # would strand its minutes, so every lift of a day the fill touched
        # stays through repair.
        kept = fit.st.setdefault('time_fill_lifts', {})
        for code in {pick[0] for pick in picked}:
            for e in fit.st['compose'].get(code, ()):
                kept.setdefault(code, [])
                if e['name'] not in kept[code]:
                    kept[code].append(e['name'])
        return fit

    # Every retained fitted plan strictly improves the common score. The
    # finite catalog/doses bound the search without a daily lift quota.
    while True:
        finalize(cx, api)
        ranked = base_ranked
        current_plan = actual(cx)
        current = W.for_plan(ranked, current_plan)
        def plan_copy():
            return {d:list(es) for d,es in current_plan.items()}
        measured = R.program_minutes(cx, api['candidates'](cx), api, include_cardio=False)
        before = audit(cx)['per_muscle']
        fitted_volumes = day_volumes(cx)
        reserved = {d:r['cardio'] for d,r in cx.st['time_receipt']['days'].items()}
        # Protect the actual feasible weekly allocation, not artificial
        # equal day shares: cardio can move to another admissible day.
        options = []
        for code, slots in ranked['sessions'].items():
            held = {e['name'] for e in cx.st['compose'][code]}
            for c in {c['name']:c for s in slots for c in s['shortlist']}.values():
                if c['name'] in held or c['name'] in (api['owner_choices'].decisions(cx.st).get(code) or {}).get('omitted',()):
                    continue
                plan = plan_copy()
                plan[code].append(dict(name=c['name'],sets=api['dose'](cx,c['name'])[0]['sets']))
                value = W.for_plan(ranked,plan)
                # Compare marginal goal credit after base/detail/movement gaps and
                # overlap, while recovery and minutes remain infeasible bounds.
                if W.goal_score(value) < W.goal_score(current) and all(a<=b for a,b in zip(W.goal_score(value),W.goal_score(current))):
                    options.append((value,code,c))
                # Move existing work across eligible sessions atomically;
                # additive recovery bounds cannot discover this exchange.
                for source,es in current_plan.items():
                    if source == code or source in api['owner_choices'].days(cx.st):
                        continue
                    moved = next((e for e in es if e['name'] == c['name']),None)
                    if moved is None or c['name'] in requested.get(source,()):
                        continue
                    transferred = plan_copy()
                    transferred[source] = [e for e in transferred[source] if e['name'] != c['name']]
                    transferred[code].append(moved)
                    value = W.for_plan(ranked,transferred)
                    if W.goal_score(value) <= W.goal_score(current):
                        options.append((value,code,dict(c,transfer_from=source,transfer_sets=moved['sets'])))
                # At a dose/time bound, an automatic redundant lift may
                # yield its resources to a missing weekly action/subregion.
                # Owner-reviewed days never enter this pass.
                for old in cx.st['compose'][code]:
                    if code in api['owner_choices'].days(cx.st) or old['name'] in requested.get(code,()):
                        continue
                    swapped = plan_copy()
                    swapped[code] = [e for e in swapped[code] if e['name'] != old['name']]
                    swapped[code].append(dict(name=c['name'],sets=api['dose'](cx,c['name'])[0]['sets']))
                    value = W.for_plan(ranked,swapped)
                    if W.residual_score(value) < W.residual_score(current) and all(a<=b for a,b in zip(W.goal_score(value),W.goal_score(current))):
                        options.append((value,code,dict(c,replace_lift=old['name'])))
        for code,names in ranked['profile'].get('practice_offers',{}).items():
            flow = cx.st['practice_blocks'][code]['flow']
            for name in names:
                if name in flow['drills']:
                    continue
                from exercise_catalog import PLANNING_STIMULUS
                offered = copy.deepcopy(ranked)
                offered['profile']['practice_coverage'][code].extend(
                    ('stimulus',t) for t in PLANNING_STIMULUS.get(name,()))
                value = W.for_plan(offered,current_plan)
                if W.goal_score(value) < W.goal_score(current):
                    # A redundant mobility drill can give its existing minute
                    # to the missing action. All chosen flow effects still
                    # validate; otherwise the real extra minute is reserved.
                    for old in flow['drills']:
                        options.append((value,code,dict(name=name,kind='practice',replace=old)))
                    options.append((value,code,dict(name=name,kind='practice')))
        def option_key(row):
            value, code, candidate = row
            plan = plan_copy()
            if candidate.get('kind') != 'practice':
                if candidate.get('replace_lift'):
                    plan[code] = [e for e in plan[code] if e['name'] != candidate['replace_lift']]
                if candidate.get('transfer_from'):
                    source = candidate['transfer_from']
                    plan[source] = [e for e in plan[source] if e['name'] != candidate['name']]
                plan[code].append(dict(name=candidate['name']))
            # Try useful distinct actions before extra dose of an already
            # covered isolation. Each option still faces the same actual
            # dose, recovery, owner and time checks below; infeasible distinct
            # work cannot block the repeat as a last resort.
            return W.isolation_repeats(ranked, plan), value, code, candidate['name']

        rejected = []
        chosen = None
        for _value,code,c in sorted(options,key=option_key):
            trial = copy.copy(cx); trial.st = copy.deepcopy(cx.st)
            trial.st.pop('residual_search',None)
            practice = c.get('kind') == 'practice'
            if practice:
                flow = trial.st['practice_blocks'][code]['flow']
                if c.get('replace'):
                    flow['drills'][flow['drills'].index(c['replace'])] = c['name']
                    flow.setdefault('goal_gap_replacements',{})[c['replace']] = c['name']
                else:
                    flow['drills'].append(c['name'])
                    flow.setdefault('goal_gap_drills',{})[c['name']] = 1
                    flow['minutes'] += 1
            else:
                if c.get('transfer_from'):
                    source = c['transfer_from']
                    trial.st['compose'][source] = [e for e in trial.st['compose'][source] if e['name'] != c['name']]
                    trial.st.setdefault('set_adjust',{}).pop(source+'/'+c['name'],None)
                    trial.st['set_adjust'][code+'/'+c['name']] = c['transfer_sets']
                if c.get('replace_lift'):
                    trial.st['compose'][code] = [e for e in trial.st['compose'][code] if e['name'] != c['replace_lift']]
                trial.st['compose'][code].append(dict(name=c['name'],display=api['UL'].exercise_ko(c['name'])))
                trial.st['compose'][code] = R.ordered(ranked,code,trial.st['compose'][code])
            # Direct loaded muscles/planes/actions are session obligations,
            # distinct from marginal dose/detail after first exposure.
            completing = _value[1:4] < current[1:4]
            required_cardio = weekly_minutes(p, reserved.values())
            # Gain's confirmed shortage rule reduces cardio first. Only a
            # missing weekly subregion/action can invoke that trade; marginal
            # volume after coverage still preserves all feasible health work.
            if p['phase']=='gain' and W.weekly_coverage_score(_value) < W.weekly_coverage_score(current):
                required_cardio = 0
            errors = R.validate(ranked,trial.st['compose'])
            errors += R.validate_blocks(api['chosen_practices'](trial),trial.st['practice_blocks'],weekly_days=api['weekly_days'](trial))
            reason = None
            if errors:
                reason = dict(bound='constraint', errors=errors)
            else:
                # An optimistic dose/time bound rejects impossible additions
                # before the expensive history/fatigue audit. Existing fitted
                # raises may shrink to the session floor; owner doses never
                # enter this automatic-only path.
                lower = copy.copy(trial); lower.st = copy.deepcopy(trial.st)
                lower.st['set_adjust'] = {d+'/'+e['name']:min(
                    api['sets_for'](trial,d,e['name'],api['dose'](trial,e['name'])[0]['sets']),
                    api['set_level'](trial)) for d,es in trial.st['compose'].items() for e in es}
                minimum = R.program_minutes(lower,api['candidates'](lower),api,include_cardio=False)
                reason = capacity_bound(minimum,required_cardio) or lower_recovery_bound(lower,before,completing)
                if reason and reason['bound'] == 'conservative_strength_recovery_edge':
                    # A missing action may need a different companion variant,
                    # rather than extra weekly muscle dose. Refit the two slots
                    # atomically; a greedy addition alone cannot see this plan.
                    exchanges = []
                    lower_days = actual(lower)
                    facts = R.slot_facts(ranked['sessions'][code])[0]
                    for old, replacement in companion_exchanges(ranked, current_plan, code):
                        previous = next((e for e in lower_days[code] if e['name'] == old), None)
                        if (previous is None or old in requested.get(code,())
                                or replacement['name'] in {e['name'] for e in lower_days[code]}):
                            continue
                        def credit(candidate, muscle):
                            return (1 if muscle in candidate.get('primary', ()) else 0) + (.5 if muscle in candidate.get('secondary', ()) else 0)
                        # Reject exchanges that cannot clear the known bound
                        # before copying state or performing another audit.
                        if any(row['minimum_sets'] - previous['sets']*credit(facts[old],m)
                               + api['set_level'](lower)*credit(replacement,m)
                               > max(row['limit'],before.get(m,{}).get('proposed_weekly_sets',0))
                               for m,row in reason['muscles'].items()):
                            continue
                        changed = copy.copy(lower); changed.st = copy.deepcopy(lower.st)
                        changed.st['compose'][code] = [
                            dict(name=replacement['name'], display=api['UL'].exercise_ko(replacement['name']))
                            if e['name'] == old else e for e in changed.st['compose'][code]]
                        changed.st['compose'][code] = R.ordered(ranked, code, changed.st['compose'][code])
                        changed.st['set_adjust'].pop(code+'/'+old, None)
                        changed.st['set_adjust'][code+'/'+replacement['name']] = api['set_level'](changed)
                        value = W.for_plan(ranked, actual(changed))
                        if (any(a>b for a,b in zip(W.goal_score(value),W.goal_score(current)))
                                or W.residual_score(value) >= W.residual_score(current)
                                or W.isolation_repeats(ranked,actual(changed)) > W.isolation_repeats(ranked,actual(lower))
                                or R.validate(ranked,changed.st['compose'])):
                            continue
                        changed_minutes = R.program_minutes(changed,api['candidates'](changed),api,include_cardio=False)
                        if (capacity_bound(changed_minutes,required_cardio)
                                or lower_recovery_bound(changed,before,completing)):
                            continue
                        exchanges.append((value, old, replacement['name'], changed))
                    if exchanges:
                        _score, old, replacement, trial = min(exchanges,key=lambda row:row[:3])
                        lower = trial
                        c = dict(c, companion_exchange=dict(removed=old,added=replacement))
                        reason = None
                if reason is None and p['phase'] != 'gain' and not completing and not c.get('transfer_from'):
                    # A slot is indivisible at the working-set floor.
                    # Fractional fair shares cannot strand a whole remaining
                    # dose; the weekly recovery audit still caps the sum.
                    unit = api['set_level'](trial)
                    limits = {m:session_allowance(n,fitted_volumes[code].get(m,0),unit)
                              for m,n in shares[code].items()}
                    breached = {m:dict(sets=n,limit=limits[m])
                        for m,n in day_volumes(lower)[code].items() if m in limits
                        and n>limits[m]+1e-9}
                    if breached:
                        reason = dict(bound='shared_session_recovery_allowance',muscles=breached)
            if reason is None and not practice:
                try:
                    api['accept_compose'](trial,dict(days=trial.st['compose'],prep=trial.st['prep'],
                        cooldown=trial.st['cooldown']),constrain_goals=False,seed_adjust=trial.st.get('set_adjust'),
                        baseline=(dict(days=cx.st['compose'],prep=cx.st['prep'],cooldown=cx.st['cooldown'])
                                  if api['owner_choices'].days(cx.st) else None))
                except api['Refused'] as exc:
                    reason = dict(bound='constraint',errors=str(exc).splitlines())
            if reason is None:
                after = audit(trial)['per_muscle']
                value = W.for_plan(base_ranked,actual(trial))
                # A companion refit may trade primary/secondary credit while
                # retaining its action. Keep the new exposure's recovery lane;
                # the actual weekly ceiling and fitted goal score still bind.
                completing = (value[1:4] < current[1:4] or bool(c.get('companion_exchange')
                              and _value[1:4] < current[1:4]))
                breached = {m:dict(before=before.get(m,{}).get('proposed_weekly_sets',0),
                    after=row['proposed_weekly_sets'],limit=limit)
                    for m,row in after.items() if m in p['volume_bands']
                    for limit in [recovery_limit(p,m,completing)]
                    if row['proposed_weekly_sets'] >
                       max(limit,before.get(m,{}).get('proposed_weekly_sets',0))}
                if breached:
                    reason = dict(bound='conservative_strength_recovery_edge',muscles=breached)
                minutes = R.program_minutes(trial,api['candidates'](trial),api,include_cardio=False)
                time_bound = capacity_bound(minutes,required_cardio)
                if time_bound:
                    reason = time_bound
                if api['dose_violations'](dict(per_muscle=after)):
                    reason = dict(bound='weekly_volume_band',muscles=[m for m,row in api['dose_violations'](dict(per_muscle=after))])
                fitted, previous = W.residual_score(value), W.residual_score(current)
                balanced = (fitted == previous and residual_balance(minutes,reserved,p['T']) <
                            residual_balance(measured,reserved,p['T']))
                if fitted >= previous and not balanced:
                    reason = dict(bound='no_fitted_weekly_goal_improvement')
            if reason:
                rejected.append(dict(day=code,name=c['name'],**reason))
            else:
                chosen = trial
                additions.append(dict(day=code,name=c['name'],replaced_practice=c.get('replace'),
                    replaced_lift=c.get('replace_lift'),
                    transferred_from=c.get('transfer_from'),
                    companion_exchange=c.get('companion_exchange'),
                    completes_primary_work=completing,
                    shortage_rule='cardio_first' if required_cardio == 0 else None,
                    before_score=current,after_score=value))
                break
        if chosen is None:
            chosen = time_fill_option(ranked, measured, before, reserved, additions)
            if chosen is not None:
                # the one time-fill pass ends the search: the score search
                # is not rerun after it (compose wall time)
                cx.st.clear()
                cx.st.update(chosen.st)
                chosen = None
        if chosen is None:
            cx.st['residual_search'] = dict(additions=additions,weekly_score=current,recovery_shares=shares,
                movement_gaps=W.movement_gaps(ranked,actual(cx)),blocked_additions=rejected,
                terminal='all_improving_catalog_additions_bounded' if options else 'weekly_goal_gaps_closed',
                strength_bound_basis='recorded_or_growth_reference_rounded_to_working_dose_within_weekly_ceiling',
                score_order=['base_floor','session_muscle','session_plane','session_action','session_work','session_subregion','uncovered_subregion','selected_movement_gap','actual_session_dose','overlap','diminishing_catalog_detail_credit','variety'],
                owner_goals=ranked['profile'].get('program_metrics',[]))
            finalize(cx,api)
            return
        cx.st.clear()
        cx.st.update(chosen.st)
