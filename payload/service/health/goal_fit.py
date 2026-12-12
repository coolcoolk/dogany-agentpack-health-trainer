"""Final-plan goal receipts. Structured evidence only; no owner-facing copy.

The expected scope is materialized before filtering. A capacity, catalog
feature, owner edit, or missing audit row can never waive an obligation.
"""
import copy
import hashlib
import json
from collections import Counter
from functools import lru_cache
from pathlib import Path

VERSION = 2


@lru_cache(maxsize=1)
def implementation_signature():
    names = ('goal_fit.py','compose_rank.py','weekly_gap.py','time_allocation.py','program-plan','rx-calc',
             'exercise_catalog.py','exercise_identity.py','ui_labels.py','movement_semantics.json',
             'movement_catalog.py','fatigue_copy.json','i18n/ko.json','i18n/en.json',
             'exercise_warehouse.py','prep_selection.py','consult_weights.py','start_estimate.py',
             '../../knowledge/kimwog/exercise/library/exercises.json',
             '../../knowledge/kimwog/exercise/library/prep-benefits.json')
    return hashlib.sha256(b''.join((Path(__file__).parent/n).read_bytes() for n in names)).hexdigest()


def request_names(cx, api, day):
    """Owner-approved request rows placed on `day`; automatic search never
    prunes, replaces or moves them (the owner approved those exact rows)."""
    fn = api.get('composed_owner_request_placements')
    if fn is None:
        return set()
    return {row['name'] for row in fn(cx).get(day, ())}


def actual(cx, api, fd=None):
    return {d:[dict(e, sets=api['sets_for'](cx,d,e['name'],api['session_dose'](cx,d,e['name'])[0]['sets'])) for e in es]
            for d,es in (fd if fd is not None else api['final_days'](cx)).items()}


def load_evidence(rows):
    provenances = {row.get('weight_provenance') for row in rows}
    anchors = sorted(p.removeprefix('derived-from-') for p in provenances
                     if isinstance(p, str) and p.startswith('derived-from-'))
    if anchors:
        # Historical derived loads can come from a prior, grid or history;
        # their label alone does not establish an owner-reported source.
        return dict(kind='derived_load', anchors=anchors)
    reported = sorted(p.removeprefix('reported-') for p in provenances
                      if isinstance(p, str) and p.startswith('reported-'))
    if reported:
        return dict(kind='owner_reported', anchors=reported)
    if rows and all(row.get('weight_kg') is None for row in rows):
        return dict(kind='first_session_measurement', anchors=[])
    return 'current_weights_preserved_in_state'


def signature(cx, api, ranked, days):
    import compose_rank as R
    import time_allocation as A
    catalog = api['selection_catalog'](cx)
    value = [VERSION,implementation_signature(),days,A.program_signature(cx),R._db_stamp(cx.db),catalog,
             {k:cx.st.get(k) for k in ('owner_choices','owner_session_picks','core_omitted_days',
              'prep','cooldown','practice_blocks','spacing','time_receipt','fields','session_order',
              'goal_practice_targets','goal_practice_basis','goal_practice_acknowledgement')},
             api['answers_doc'](cx,api['final_days'](cx),True),
             {k:ranked['profile'].get(k) for k in ('retained_strength','weekly_floors',
               'goal_obligations','goal_coverage','session_targets')}]
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()


def audit(cx, api, fd=None):
    import compose_rank as R
    import weekly_gap as W
    import time_allocation as A
    catalog = api['selection_catalog'](cx)
    # Old/cached plans may already contain an incomplete identity. Refuse
    # before ranking, dosing or costing can assume that identity is usable.
    raw = fd if fd is not None else cx.st.get('compose') or {}
    invalid = [(d,e,catalog.get(e['name']) or dict(admissible=False,missing=['catalog_identity']))
               for d,es in raw.items() for e in es
               if not (catalog.get(e['name']) or {}).get('admissible')]
    if invalid:
        sig = hashlib.sha256(json.dumps([VERSION,implementation_signature(),raw,catalog,
            R._db_stamp(cx.db)],sort_keys=True,default=str).encode()).hexdigest()
        result = dict(version=VERSION,implementation_signature=implementation_signature(),
            plan_signature=sig,status='blocked',terminal='catalog_identity_incomplete',
            records=[dict(goal_axis='catalog_identity',scope=dict(day=d,name=e['name']),
                condition='selection_admissibility',observed=admission,
                required='resolved_display_and_complete_catalog_metadata',evidence='shared_selection_catalog',
                status='fail',repair_candidates=[]) for d,e,admission in invalid])
        cx.st['goal_fit'] = result
        return result
    ranked = R.for_context(cx,api['candidates'](cx),api,residual=True)
    days = actual(cx,api,fd)
    sig = signature(cx,api,ranked,days)
    prior = cx.st.get('goal_fit') or {}
    if prior.get('plan_signature') == sig:
        return prior
    p = ranked['profile']
    facts = W.context(ranked)[1]
    records = []
    yielded = set(cx.st.get('cardio_yield') or ())
    def record(axis,scope,condition,observed,required,evidence,status,repairs=()):
        # Goal-dose conditions given up for the cardio ramp (owner decision:
        # request rows > cardio ramp > automatic rows) are not violations.
        if status == 'fail' and json.dumps([axis,scope,condition],sort_keys=True) in yielded:
            status, repairs = 'pass', ()
        records.append(dict(goal_axis=axis,scope=scope,condition=condition,
            observed=observed,required=required,evidence=evidence,status=status,
            repair_candidates=list(repairs)))
    if not cx.st.get('allocation_policy'):
        record('resources','week','goal_policy',None,'resolved_goal_dose_and_time_policy',
               'time_allocation.prepare','unknown')
        result = dict(version=VERSION,implementation_signature=implementation_signature(),plan_signature=sig,status='blocked',records=records,
                      terminal='goal_policy_unresolved')
        cx.st['goal_fit'] = result
        return result
    held = {e['name'] for es in days.values() for e in es}
    for d, es in days.items():
        for e in es:
            admission = catalog[e['name']]
            record('catalog_identity',dict(day=d,name=e['name']),'selection_admissibility',
                   admission,'resolved_display_and_complete_catalog_metadata',
                   'shared_selection_catalog', 'pass')
    document = api['answers_doc'](cx,api['final_days'](cx),True)
    for name in p.get('retained_strength',()):
        options = [dict(day=d,name=name) for d,slots in ranked['sessions'].items()
                   if name in R.slot_facts(slots)[0]]
        record('strength',name,'retained_identity',name in held,True,
               'goal_identity_independent_of_current_load','pass' if name in held else 'fail',options)
        row = next((r for r in (cx.st.get('current_weights') or {}).get('sets',{}).values()
                    if r.get('identity',{}).get('key')==name),None)
        load_rows = [document['days'][d]['exercises'][i]
                     for d,es in days.items() for i,e in enumerate(es) if e['name']==name]
        loads = [entry.get('weight_kg') for entry in load_rows]
        known = row is not None and p.get('goal_mode')=='cut'
        record('strength',name,'load_calibration',loads, row['kg'] if known else 'first_session_measurement',
               load_evidence(load_rows),
               ('pass' if loads and all(n==row['kg'] for n in loads) else 'fail') if known else 'pending')
    frequency = p.get('weekly_frequency',len(days))/max(1,len(days))
    volume = Counter()
    for es in days.values():
        for e in es:
            for role,w in (('primary',1),('secondary',.5)):
                for m in facts.get(e['name'],{}).get(role,()): volume[m] += e['sets']*w*frequency
    measured_audit = api['run_audit'](cx,document)
    bands = (cx.st.get('allocation_policy') or {}).get('volume_bands',{})
    for m,band in bands.items():
        offers = [dict(day=d,name=c['name']) for d,slots in ranked['sessions'].items()
                  for c in R.slot_facts(slots)[0].values()
                  if m in c.get('primary',()) or m in c.get('secondary',())]
        dose_row = measured_audit.get('per_muscle',{}).get(m)
        if dose_row is not None:
            volume[m] = dose_row['proposed_weekly_sets']
        mapping = dose_row is not None and any(m in c.get('primary',()) or m in c.get('secondary',()) for c in facts.values())
        ok = band['floor'] <= volume[m] <= band['ceiling']
        for d,es in days.items():
            for e in es:
                c = facts.get(e['name'],{})
                if (m in c.get('primary',()) or m in c.get('secondary',())) and e['sets'] < api['MAX_SETS_FIX']:
                    offers.append(dict(day=d,name=e['name'],sets=e['sets']+1))
            # A missing band can share the existing core slot. Appending a
            # second core would violate the one-core rule before it can ever
            # reach the audit; offer the exact replacement for full validation.
            if volume[m] < band['floor']:
                for candidate in R.slot_facts(ranked['sessions'][d])[0].values():
                    if m not in set(candidate.get('primary', ())) | set(candidate.get('secondary', ())):
                        continue
                    if candidate.get('pattern') != 'core':
                        continue
                    for e in es:
                        if facts.get(e['name'], {}).get('pattern') == 'core' and e['name'] != candidate['name']:
                            offers.append(dict(day=d, replace=e['name'], name=candidate['name']))
        record('maintenance',m,'weekly_dose',volume[m],band,
               dict(basis=(cx.st.get('allocation_policy') or {}).get('strength_basis',{}).get(m),
                    credit='primary=1;secondary=0.5;stabilizers_unquantified',scope='before_candidate_filtering'),
               'pass' if ok else 'fail' if mapping else 'unknown',offers)
    for d,muscles in p.get('goal_obligations',{}).items():
        primary = {m for e in days.get(d,()) for m in facts.get(e['name'],{}).get('primary',())}
        for m in muscles:
            offers = [dict(day=d,name=c['name']) for c in R.slot_facts(ranked['sessions'][d])[0].values()
                      if m in c.get('primary',())]
            if m not in primary:
                # An extra lift may not fit the day's time; exchange an
                # automatic same-pattern lift whose own primary muscles the
                # day keeps through another lift. Full validation follows.
                decision = (cx.st.get('owner_choices') or {}).get(d) or {}
                pinned = (set(decision.get('names', ())) | set(decision.get('dose', {}))
                          | set((cx.st.get('owner_session_picks') or {}).get(d, ()))
                          | request_names(cx, api, d)
                          | set(ranked['profile'].get('retained_strength', ())))
                held = {x['name'] for x in days.get(d, ())}
                for c in R.slot_facts(ranked['sessions'][d])[0].values():
                    if (m not in c.get('primary', ()) or c['name'] in held
                            or c['name'] in decision.get('omitted', ()) or c.get('pattern') == 'core'):
                        continue
                    for e in days.get(d, ()):
                        old = facts.get(e['name'], {})
                        others = {q for x in days[d] if x['name'] != e['name']
                                  for q in facts.get(x['name'], {}).get('primary', ())}
                        if (e['name'] in pinned or old.get('pattern') != c.get('pattern')
                                or not set(old.get('primary', ())) <= others):
                            continue
                        offers.append(dict(day=d, replace=e['name'], name=c['name']))
            record('maintenance',dict(day=d,muscle=m),'daily_primary',m in primary,True,
                   'goal_dose_and_split_scope', 'pass' if m in primary else 'fail',offers)
    for req in p.get('goal_coverage',()):
        matches = [e['name'] for d,es in days.items() if d.rstrip('AB') in req['families']
                   for e in es if R.coverage_match(req['match'],facts.get(e['name'],{}))]
        record('training_scope',req['id'],'required_exposure',matches,req['match'],
               'existing_goal_coverage_policy', 'pass' if matches else 'fail',
               [dict(day=d,name=c['name']) for d,ss in ranked['sessions'].items()
                if d.rstrip('AB') in req['families'] for c in R.slot_facts(ss)[0].values()
                if R.coverage_match(req['match'],c)])
    balance = R.pull_push_sets(days,facts,lambda d,n:next(e['sets'] for e in days[d] if e['name']==n))
    pull_offers = []
    if balance['deficit']:
        # Same offers every other fit rule makes: add a pull-plane lift, raise
        # an existing one, or exchange an automatic lift whose primary muscles
        # the day keeps through another lift. Owner and request rows are never
        # touched; full validation and the whole-gate check follow in repair().
        spec = R.shared_rules().get('coverage', {}).get('pull_push_sets', {})
        pulls = tuple(spec.get('pull_patterns', ()))
        for d in days:
            if d.rstrip('AB') not in spec.get('families', ()):
                continue
            decision = (cx.st.get('owner_choices') or {}).get(d) or {}
            pinned = (set(decision.get('names', ())) | set(decision.get('dose', {}))
                      | set((cx.st.get('owner_session_picks') or {}).get(d, ()))
                      | request_names(cx, api, d)
                      | set(ranked['profile'].get('retained_strength', ())))
            held = {x['name'] for x in days[d]}
            for e in days[d]:
                if e['name'] not in pinned and facts.get(e['name'], {}).get('pattern') in pulls:
                    pull_offers.append(dict(day=d, name=e['name'], sets=e['sets'] + 1))
            for c in R.slot_facts(ranked['sessions'][d])[0].values():
                if (c.get('pattern') not in pulls or c['name'] in held
                        or c['name'] in decision.get('omitted', ())):
                    continue
                pull_offers.append(dict(day=d, name=c['name']))
                for e in days[d]:
                    old = facts.get(e['name'], {})
                    others = {q for x in days[d] if x['name'] != e['name']
                              for q in facts.get(x['name'], {}).get('primary', ())}
                    if (e['name'] in pinned or old.get('pattern') in pulls or old.get('pattern') == 'core'
                            or not set(old.get('primary', ())) <= others):
                        continue
                    pull_offers.append(dict(day=d, replace=e['name'], name=c['name']))
    record('training_scope','week','pull_push_balance',balance,0,'existing_compound_plane_policy',
           'pass' if not balance['deficit'] else 'fail',pull_offers)
    current = W.goal_score(W.for_plan(ranked,days))
    baseline_constraints = set(R.validate(ranked,days))
    for d,es in days.items():
        allowed = R.slot_facts(ranked['sessions'][d])[0]
        decision = (cx.st.get('owner_choices') or {}).get(d) or {}
        named = (set(decision.get('names',())) | set((cx.st.get('owner_session_picks') or {}).get(d,()))
                 | request_names(cx,api,d))
        for e in es:
            if e['name'] in p.get('retained_strength',()): continue
            trial = copy.deepcopy(days)
            trial[d] = [x for x in trial[d] if x['name'] != e['name']]
            delta = W.goal_score(W.for_plan(ranked,trial))
            constraints = [error for error in R.validate(ranked,trial) if error not in baseline_constraints]
            reasons = []
            if delta > current: reasons.append(dict(without_lift=delta,with_lift=current))
            if constraints: reasons.append(dict(constraints=constraints))
            if e['name'] in named: reasons.append(dict(owner_selected=True))
            if e['name'] in (cx.st.get('time_fill_lifts') or {}).get(d,()): reasons.append(dict(unused_session_time=True))
            record('goal_contribution',dict(day=d,name=e['name']),'open_need',reasons,
                   'uncovered_goal_or_explicit_owner_choice','counterfactual_removal_on_final_doses',
                   'pass' if reasons else 'fail',[] if reasons else [dict(day=d,remove=e['name'])])
        omitted = set(decision.get('omitted',())) & {e['name'] for e in es}
        record('owner_choice',d,'omissions_preserved',sorted(omitted),[],decision,
               'fail' if omitted else 'pass')
        missing = named - {e['name'] for e in es}
        record('owner_choice',d,'identities_preserved',sorted(missing),[],decision,
               'fail' if missing else 'pass')
    # A repeat is actionable only if an admissible goal-equal replacement
    # exists. Test actual goal credit and hard metadata constraints first.
    exposures = [(d,i,dict(facts.get(e['name'],{}),name=e['name']))
                 for d,es in days.items() for i,e in enumerate(es)]
    for d,es in days.items():
        decision = (cx.st.get('owner_choices') or {}).get(d) or {}
        for i,e in enumerate(es):
            source = dict(facts.get(e['name'],{}),name=e['name'])
            others = [c for day,j,c in exposures if (day,j)!=(d,i)]
            repeats = sum(W.goal_variety_equivalent(source,c) for c in others)
            if not repeats: continue
            alternatives = []
            # The owner chose a request row; an equal alternative is not a violation for it.
            if (e['name'] not in request_names(cx,api,d)
                    and e['name'] not in (cx.st.get('time_fill_lifts') or {}).get(d,())
                    and e['name'] not in decision.get('names',()) and e['name'] not in decision.get('dose',{})):
                for c in R.slot_facts(ranked['sessions'][d])[0].values():
                    if (c.get('pattern') != source.get('pattern')
                            or (any(W.goal_variety_equivalent(c,other) for other in others)
                                and not (not any(W.goal_variety_facts(source).values())
                                         and any(W.goal_variety_facts(c).values())))
                            or c.get('unavailable') or c.get('substitute')
                            or c['name'] in decision.get('omitted',())
                            or not set(c.get('primary',())) & set(source.get('primary',()))): continue
                    trial = copy.deepcopy(days)
                    trial[d] = [dict(name=c['name'],sets=e['sets']) if x['name']==e['name'] else x for x in es]
                    if d not in api['owner_choices'].days(cx.st):
                        trial[d] = R.ordered(ranked,d,trial[d])
                    errors = api['owner_choices'].check(copy.deepcopy(cx.st),R.validate(ranked,trial))
                    if W.goal_score(W.for_plan(ranked,trial)) <= current and not errors:
                        alternatives.append(dict(day=d,replace=e['name'],name=c['name']))
            record('variety',dict(day=d,name=e['name']),'goal_equal_alternative',repeats+1,
                   'complementary_exposure_when_feasible','catalog_action_and_known_position_laterality_grip;equipment_ignored',
                   'fail' if alternatives else 'pass',alternatives)
    minutes = R.program_minutes(cx,api['candidates'](cx),api)
    cap = (cx.st.get('allocation_policy') or {}).get('T')
    for d,n in minutes.items():
        record('resources',d,'time_cap',n,cap,'final_fitted_minutes',
               'pass' if cap is None or n<=cap else 'fail')
        bad = [e['name'] for e in days[d] if e['sets']<api['set_level'](cx)]
        record('strength',d,'working_dose',bad,api['set_level'](cx),'final_prescription',
               'fail' if bad else 'pass')
    receipt = cx.st.get('time_receipt') or {}
    if receipt:
        cardio = A.weekly_minutes(receipt,(r['cardio'] for r in receipt['days'].values()))
        required = receipt['cardio_ramp']['weekly_minutes']
        # the user declined cardio at setup: the plan is theirs, nothing owed
        required = cardio_required(cx, required)
        # A short week is repaired from the strength work that crowds the
        # shortest day's cardio. Only automatic, unretained lifts are offered;
        # each removal is still refitted and audited by the repair loop.
        reduce_by = []
        if cardio < required:
            cap_minutes = (cx.st.get('allocation_policy') or {}).get('cardio_cap', {}).get('minutes')
            for d, row in receipt['days'].items():
                if cap_minutes is None or row['cardio'] >= cap_minutes or d not in days:
                    continue
                decision = (cx.st.get('owner_choices') or {}).get(d) or {}
                pinned = (set(decision.get('names', ())) | set(decision.get('dose', {}))
                          | set((cx.st.get('owner_session_picks') or {}).get(d, ()))
                          | request_names(cx, api, d)
                          | set(ranked['profile'].get('retained_strength', ())))
                # Move automatic work to days with spare minutes first.
                reduce_by.append(dict(day=d, transfer=True))
                owner_dose = decision.get('dose', {})
                reduce_by += [dict(day=d, name=e['name'], sets=e['sets'] - 1) for e in days[d]
                              if e['name'] not in pinned and e['name'] not in owner_dose
                              and e['sets'] - 1 >= api['set_level'](cx)]
                reduce_by += [dict(day=d, remove=e['name']) for e in days[d] if e['name'] not in pinned]
        record('conditioning','week','cardio_ramp',cardio,required,'owner_ramp_after_strength',
               'pass' if cardio>=required else 'fail',reduce_by)
    checks = R.validate_blocks(api['chosen_practices'](cx),cx.st.get('practice_blocks') or {},
                               weekly_days=api['weekly_days'](cx))
    checks += api['owner_choices'].check(copy.deepcopy(cx.st),R.validate(ranked,days))
    record('care_and_practice','week','final_constraints',checks,[],
           'existing_caution_time_and_practice_validators','fail' if checks else 'pass')
    failures = [r for r in records if r['status'] in ('fail','unknown')]
    result = dict(version=VERSION,implementation_signature=implementation_signature(),plan_signature=sig,status='blocked' if failures else 'pass',records=records)
    cx.st['goal_fit'] = result
    return result


def cardio_required(cx, required):
    # the user declined cardio at setup: the plan is theirs, nothing is owed
    declined = (cx.st.get('time_plan') or {}).get('cardio_declined') or cx.st.get('cardio_declined')
    return 0 if declined else required


def blocked_move(receipt):
    # There is no approved general infeasibility copy. Keep the candidate
    # and structured options reviewable without emitting a workout card.
    return dict(kind='needs_data',stage='sessions',say=None,readback=[],choices=[],
        goal_fit=receipt, facts=[dict(kind='goal_fit',copy_status='candidate_required')],
        for_model='Goal-fit is blocked. Do not show workout cards or claim the goal is met. '
                  'Use the scoped records and repair candidates; new disclosure copy requires owner review.')


def amendment_can_review(receipt, state):
    """Accepted policy gaps may be reviewed; hard failures never inherit that.

    Reuse the same scope-aware hard/policy partition as the edit writer. A
    later resource, safety or catalog change cannot borrow an earlier edit's
    permission and quietly publish an invalid plan.
    """
    if not state.get('session_amendment'):
        return False
    import owner_choices
    for row in receipt.get('records', ()):
        if row['status'] not in ('fail', 'unknown'):
            continue
        if row['goal_axis'] in ('catalog_identity', 'resources', 'owner_choice'):
            return False
        if row['goal_axis'] == 'care_and_practice' and owner_choices.partition(
                row.get('observed') or [], state, []):
            return False
    return True


def obligation_gaps(receipt):
    """Project failed goal duties into owner-edit soft-gap facts.

    The full receipt remains the audit source of truth.  This smaller shape is
    carried beside volume gaps so an accepted owner amendment cannot make a
    per-day goal/practice obligation disappear merely because repair respected
    the owner's omission.
    """
    gaps = []
    for record in receipt.get('records', ()):
        if record.get('status') not in ('fail', 'unknown'):
            continue
        axis, condition = record.get('goal_axis'), record.get('condition')
        if not (axis in ('training_scope', 'care_and_practice', 'conditioning') or
                axis == 'maintenance' and condition == 'daily_primary'):
            continue
        scope = copy.deepcopy(record.get('scope'))
        day = scope.get('day') if isinstance(scope, dict) else None
        repairs = copy.deepcopy(record.get('repair_candidates') or [])
        observed = copy.deepcopy(record.get('observed'))
        # The aggregate practice validator retains its exact constraint rows.
        # Parse only their declared path; never interpret human text.
        constraints = observed if (axis == 'care_and_practice' and
                                   isinstance(observed, list)) else []
        rows = constraints or [None]
        for constraint in rows:
            code = None
            row_day = day
            if isinstance(constraint, str):
                parts = constraint.split('\t')
                code = parts[0] or None
                path = parts[1] if len(parts) > 1 else ''
                if path and path not in ('days', 'week'):
                    row_day = path.removeprefix('days.').split('.', 1)[0]
            satisfies = repairs or [dict(required=copy.deepcopy(record.get('required')),
                                          constraint=constraint or condition)]
            gap = dict(kind='goal_obligation_gap', obligation=code or condition,
                       day=row_day, satisfies=satisfies, goal_axis=axis)
            if axis == 'conditioning':
                gap.update(scope=scope, observed=observed,
                           required=copy.deepcopy(record.get('required')))
            if gap not in gaps:
                gaps.append(gap)
    return gaps




def prune_unsupported(cx, api):
    """Prune cascading automatic surplus as part of the same repair.

    Removing a redundant push can make an old balancing pull redundant too.
    Judge the atomic fitted result, rather than rejecting the first removal
    because its obsolete companion no longer has a reason to remain.
    """
    import compose_rank as R
    import weekly_gap as W
    while True:
        ranked = R.for_context(cx,api['candidates'](cx),api,residual=True)
        days = actual(cx,api)
        current = W.goal_score(W.for_plan(ranked,days))
        baseline = set(R.validate(ranked,days))
        removed = False
        for d,es in days.items():
            decision = (cx.st.get('owner_choices') or {}).get(d) or {}
            protected = set(decision.get('names',())) | set(decision.get('dose',{}))
            protected |= set((cx.st.get('owner_session_picks') or {}).get(d,()))
            protected |= request_names(cx,api,d)
            protected |= set(ranked['profile'].get('retained_strength',()))
            # Lifts the unused-time fill added stay: they carry the day's minutes.
            protected |= set((cx.st.get('time_fill_lifts') or {}).get(d,()))
            # A request row is an addition: the main lift sharing its movement
            # pattern is not pruned as redundant.
            facts_d = R.slot_facts(ranked['sessions'][d])[0]
            pats = {facts_d.get(n,{}).get('pattern') for n in request_names(cx,api,d)} - {None,'isolation'}
            for e in es:
                if e['name'] in protected or facts_d.get(e['name'],{}).get('pattern') in pats: continue
                trial = copy.deepcopy(days)
                trial[d] = [x for x in trial[d] if x['name']!=e['name']]
                score = W.goal_score(W.for_plan(ranked,trial))
                if (all(a<=b for a,b in zip(score,current))
                        and not (set(R.validate(ranked,trial))-baseline)):
                    cx.st['compose'][d] = [x for x in cx.st['compose'][d] if x['name']!=e['name']]
                    cx.st.setdefault('set_adjust',{}).pop(d+'/'+e['name'],None)
                    if decision:
                        decision['order'] = [x['name'] for x in cx.st['compose'][d]]
                    removed = True; break
            if removed: break
        if not removed: return



def insert_companion(cx, ranked, day, item):
    """Insert by region without changing the owner's surviving sequence."""
    import compose_rank as R
    es = cx.st['compose'][day]
    if day not in (cx.st.get('owner_choices') or {}):
        es.append(item)
        cx.st['compose'][day] = R.ordered(ranked,day,es)
        return
    facts = R.slot_facts(ranked['sessions'][day])[0]
    region = facts.get(item['name'],{}).get('region')
    positions = [i for i,e in enumerate(es) if facts.get(e['name'],{}).get('region')==region]
    at = positions[-1]+1 if positions else next((i for i,e in enumerate(es)
        if facts.get(e['name'],{}).get('pattern')=='core'),len(es))
    es.insert(at,item)


def fit_resource_transfers(cx, api):
    """Move automatic work, rather than sacrificing a passed goal to time.

    Every transfer preserves goal credit and strictly reduces resource excess.
    The caller then runs the real whole-week fitter and the shared gate.
    """
    import compose_rank as R
    import weekly_gap as W
    p = cx.st.get('allocation_policy')
    if not p: return
    def excess(context):
        times = R.program_minutes(context,api['candidates'](context),api,include_cardio=False)
        return {d:max(0,n+p['cardio_ramp']['days'][i % len(p['cardio_ramp']['days'])]-p['T'])
                for i,(d,n) in enumerate(times.items())}
    while any(excess(cx).values()):
        limits = excess(cx)
        ranked = R.for_context(cx,api['candidates'](cx),api,residual=True)
        before = W.goal_score(W.for_plan(ranked,actual(cx,api)))
        moved = False
        for source,es in cx.st['compose'].items():
            if not limits[source]: continue
            decision = (cx.st.get('owner_choices') or {}).get(source) or {}
            protected = set(decision.get('names',())) | set(decision.get('dose',{}))
            protected |= set((cx.st.get('owner_session_picks') or {}).get(source,()))
            protected |= request_names(cx,api,source)
            protected |= set(ranked['profile'].get('retained_strength',()))
            for item in es:
                if item['name'] in protected: continue
                for destination,slots in ranked['sessions'].items():
                    dest = cx.st['compose'][destination]
                    omitted = ((cx.st.get('owner_choices') or {}).get(destination) or {}).get('omitted',())
                    if (source==destination or item['name'] not in R.slot_facts(slots)[0]
                            or item['name'] in omitted or any(e['name']==item['name'] for e in dest)): continue
                    trial = copy.copy(cx); trial.st = copy.deepcopy(cx.st)
                    trial.st['compose'][source] = [e for e in trial.st['compose'][source] if e['name']!=item['name']]
                    insert_companion(trial,ranked,destination,copy.deepcopy(item))
                    n = api['sets_for'](cx,source,item['name'],api['session_dose'](cx,source,item['name'])[0]['sets'])
                    trial.st.setdefault('set_adjust',{}).pop(source+'/'+item['name'],None)
                    trial.st['set_adjust'][destination+'/'+item['name']] = n
                    for d in (source,destination):
                        if d in trial.st.get('owner_choices',{}):
                            trial.st['owner_choices'][d]['order'] = [e['name'] for e in trial.st['compose'][d]]
                    score = W.goal_score(W.for_plan(ranked,actual(trial,api)))
                    if (not all(a<=b for a,b in zip(score,before))
                            or sum(excess(trial).values())>=sum(limits.values())): continue
                    errors = api['owner_choices'].check(copy.deepcopy(trial.st),R.validate(ranked,trial.st['compose']))
                    if errors: continue
                    cx.st.clear();cx.st.update(trial.st)
                    moved = True; break
                if moved: break
            if moved: break
        if not moved: return


def refit_spare_sets(cx, api, day):
    """Free automatic extra sets before a repair trades away goal work.

    The shared gate judges the resulting full dose. Owner doses and reported
    working loads are fixed; only automatically fitted sets above the existing
    working floor can yield time for an uncovered need.
    """
    import compose_rank as R
    p = cx.st.get('allocation_policy')
    if not p: return
    index = list(cx.st['compose']).index(day)
    reserve = p['cardio_ramp']['days'][index % len(p['cardio_ramp']['days'])]
    while R.program_minutes(cx,api['candidates'](cx),api,include_cardio=False)[day] > p['T']-reserve:
        choices = []
        for e in cx.st['compose'][day]:
            if 'sets' in api['owner_choices'].dose(cx.st,day,e['name']): continue
            n = api['sets_for'](cx,day,e['name'],api['session_dose'](cx,day,e['name'])[0]['sets'])
            if n > api['set_level'](cx): choices.append((n,e['name']))
        if not choices: return
        n,name = max(choices)
        cx.st.setdefault('set_adjust',{})[day+'/'+name] = n-1


YIELDABLE = {'daily_primary','weekly_dose','required_exposure','pull_push_balance'}

def repair(cx, api):
    """Finite descent on scoped failures, refitting every proposal on a copy.

    Accepted identities, omissions and doses constrain every trial. No owner
    edit grants a cycle-wide waiver. An exhausted search remains blocked.
    """
    import compose_rank as R
    visited, attempts = set(), []
    while True:
        receipt = audit(cx,api)
        if receipt.get('terminal') in ('admissible_repairs_exhausted','goal_policy_unresolved','catalog_identity_incomplete'):
            return receipt
        if receipt['status']=='pass':
            if attempts:
                receipt['repair_attempts'] = attempts
            else:
                receipt.setdefault('repair_attempts',[])
            return receipt
        sig = receipt['plan_signature']
        if sig in visited:
            receipt['terminal'] = 'fixed_point'
            receipt['repair_attempts'] = attempts
            return receipt
        visited.add(sig)
        failures = [r for r in receipt['records'] if r['status'] in ('fail','unknown')]
        def identity(r): return json.dumps([r['goal_axis'],r['scope'],r['condition']],sort_keys=True)
        def deficits(rows):
            total = 0
            for r in rows:
                if r['condition']=='weekly_dose':
                    band = r['required']; n = r['observed']
                    total += max(0,band['floor']-n)+max(0,n-band['ceiling'])
                else: total += 1
            return len(rows),round(total,8)
        old_fail = {identity(r) for r in failures}
        options = {json.dumps(o,sort_keys=True):o for r in failures for o in r['repair_candidates']}
        # Per-day primary duties are repaired before weekly dose and cardio:
        # the later repairs only remove/exchange work, so fixing time first
        # can leave an uncovered day with no room for its missing primary.
        def priority(r): return 0 if r['condition'] == 'daily_primary' else 2 if r['condition'] == 'cardio_ramp' else 1
        urgency = {}
        for r in failures:
            for o in r['repair_candidates']:
                k = json.dumps(o,sort_keys=True); urgency[k] = min(urgency.get(k,9),priority(r))
        # Owner decision: the cardio ramp target stays; automatic rows give way
        # to it even when the goal score drops. Other repairs keep the score bound.
        cardio_options = {json.dumps(o,sort_keys=True) for r in failures
                          if r['condition']=='cardio_ramp' for o in r['repair_candidates']}
        import weekly_gap as W
        ranked = R.for_context(cx,api['candidates'](cx),api,residual=True)
        current_days = actual(cx,api)
        current_score = W.for_plan(ranked,current_days)
        def option_score(row):
            option = row[1]; d = option['day']
            if option.get('transfer'):
                return current_score,row[0]
            trial = copy.deepcopy(current_days)
            removed = option.get('remove') or option.get('replace')
            if removed:
                trial[d] = [dict(name=option['name'],sets=e['sets'])
                            if e['name']==removed and option.get('name') else e
                            for e in trial[d] if e['name']!=removed or option.get('name')]
            elif option.get('sets'):
                trial[d] = [dict(e,sets=option['sets']) if e['name']==option['name'] else e for e in trial[d]]
            else:
                trial[d].append(dict(name=option['name'],sets=api['set_level'](cx)))
            return W.for_plan(ranked,trial),row[0]
        chosen = None
        for _key, option in sorted(options.items(),key=lambda row: (urgency[row[0]],) + option_score(row)):
            if (_key not in cardio_options
                    and W.goal_score(option_score((_key,option))[0]) > W.goal_score(current_score)):
                continue
            d = option['day']; name = option.get('name')
            decision = (cx.st.get('owner_choices') or {}).get(d) or {}
            protected = set(decision.get('names',())) | set(decision.get('dose',{}))
            protected |= set((cx.st.get('owner_session_picks') or {}).get(d,()))
            protected |= request_names(cx,api,d)
            removed = option.get('remove') or option.get('replace')
            if removed in protected or name in decision.get('omitted',()): continue
            # A cardio yield never drops a main compound of the day, and a
            # request row is an addition, never an implicit swap of the main
            # lift that shares its movement pattern.
            if option.get('remove'):
                mains = {c['name'] for sl in ranked['sessions'][d]
                         if sl['slot']=='main' for c in sl['shortlist']}
                pats = {R.slot_facts(ranked['sessions'][d])[0].get(n,{}).get('pattern')
                        for n in request_names(cx,api,d)} - {None}
                facts_d = R.slot_facts(ranked['sessions'][d])[0]
                if ((option['remove'] in mains and _key in cardio_options)
                        or facts_d.get(option['remove'],{}).get('pattern') in pats - {'isolation'}):
                    continue
            if name and not option.get('sets') and any(e['name']==name for e in cx.st['compose'][d]): continue
            if option.get('sets') and name in decision.get('dose',{}): continue
            trial = copy.copy(cx); trial.st = copy.deepcopy(cx.st)
            # Repair probes never persist state or send any output.
            trial.save = lambda: None
            es = trial.st['compose'][d]
            if removed:
                es[:] = [dict(name=name,display=api['UL'].exercise_ko(name))
                         if e['name']==removed and name else e for e in es
                         if e['name']!=removed or name]
            elif name and not option.get('sets'):
                es.append(dict(name=name,display=api['UL'].exercise_ko(name)))
            ranked = R.for_context(trial,api['candidates'](trial),api,residual=True)
            if d not in api['owner_choices'].days(cx.st):
                trial.st['compose'][d] = R.ordered(ranked,d,es)
            elif name and not removed and not option.get('sets'):
                es.pop()
                insert_companion(trial,ranked,d,dict(name=name,display=api['UL'].exercise_ko(name)))
            if decision:
                trial.st['owner_choices'][d]['order'] = [e['name'] for e in trial.st['compose'][d]]
            prune_unsupported(trial,api)
            fit_resource_transfers(trial,api)
            refit_spare_sets(trial,api,d)
            ranked = R.for_context(trial,api['candidates'](trial),api,residual=True)
            errors = R.validate(ranked,trial.st['compose'])
            errors = api['owner_choices'].check(trial.st,errors)
            if errors:
                attempts.append(dict(option=option,bound='constraints',errors=errors)); continue
            try:
                api['accept_compose'](trial,dict(days=trial.st['compose'],prep=trial.st['prep'],
                    cooldown=trial.st['cooldown']),defer_floors=True,constrain_goals=False,
                    baseline=(dict(days=cx.st['compose'],prep=cx.st['prep'],cooldown=cx.st['cooldown'])
                              if api['owner_choices'].days(cx.st) else None),
                    seed_adjust=trial.st.get('set_adjust'))
                if option.get('sets'):
                    trial.st.setdefault('set_adjust',{})[d+'/'+name] = option['sets']
                # Recompute preparation from the actual repaired lifts while
                # retaining every previously selected care drill.
                for code,items in trial.st['compose'].items():
                    trial.st['prep'][code] = list(dict.fromkeys(trial.st['prep'][code]+
                        api['prep_for_lifts'](trial,items)))
                import time_allocation as A
                A.finalize(trial,api)
                after = audit(trial,api)
            except api['Refused'] as exc:
                attempts.append(dict(option=option,bound='fit',errors=str(exc).splitlines())); continue
            new_failures = [r for r in after['records'] if r['status'] in ('fail','unknown')]
            new_fail = {identity(r) for r in new_failures}
            # No previously satisfied condition may be broken by a repair.
            def cardio_of(rows):
                return next((r['observed'] for r in rows if r['condition']=='cardio_ramp'),None)
            # A cardio repair counts as progress when the week's cardio rises without a new failure.
            cardio_up = (_key in cardio_options and cardio_of(failures) is not None
                         and cardio_of(new_failures) is not None
                         and cardio_of(new_failures) > cardio_of(failures))
            if (cardio_up and not new_fail <= old_fail
                    and all(json.loads(k)[2] in YIELDABLE and json.loads(k)[2] != 'cardio_ramp'
                            for k in new_fail - old_fail)):
                trial.st['cardio_yield'] = sorted(set(trial.st.get('cardio_yield') or ()) | (new_fail - old_fail))
                trial.st.pop('goal_fit',None)
                after = audit(trial,api)
                new_failures = [r for r in after['records'] if r['status'] in ('fail','unknown')]
                new_fail = {identity(r) for r in new_failures}
            if new_fail <= old_fail and (deficits(new_failures) < deficits(failures) or cardio_up):
                attempts.append(dict(option=option,result='repaired',before=sig,after=after['plan_signature']))
                chosen = trial; break
            attempts.append(dict(option=option,bound='no_whole_gate_improvement'))
        if chosen is None:
            receipt['terminal'] = 'admissible_repairs_exhausted'
            receipt['repair_attempts'] = attempts
            return receipt
        cx.st.clear(); cx.st.update(chosen.st)
