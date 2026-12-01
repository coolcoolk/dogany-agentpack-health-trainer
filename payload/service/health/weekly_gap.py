"""One lexicographic weekly objective for selection and floor repair.

Subregion credit is catalog data, never a daily exercise quota. Constraints
are checked by callers before comparing this score; owner scopes are frozen.
"""
from collections import Counter
import math


def score(days, facts, floors, subregions, sets=3):
    volume, detail = Counter(), Counter()
    overlap = 0
    week_names = Counter()
    variety = set()
    # Catalog weights establish regional credit, not a measured regional
    # maintenance dose. No unchosen 50/50 regional ratio becomes a quota.
    nodes={node for rows in subregions.values() for node,parent,credit in rows
           if node != parent and parent in floors and credit>0}
    for items in days.values():
        held = {}
        for e in items:
            c = facts.get(e['name'], {})
            from compose_rank import weekly_isolation_key
            week_names[weekly_isolation_key(dict(c,name=e['name'])) or e['name']] += 1
            dose = e.get('sets', sets)
            for m in c.get('primary', []):
                volume[m] += dose
            for m in c.get('secondary', []):
                volume[m] += dose * .5
            for node, parent, credit in subregions.get(e['name'], []):
                detail[node] += dose * credit
            signature = ((c.get('movement'),tuple(sorted(c.get('primary', []))))
                         if c.get('pattern') in ('isolation','core') else (c.get('pattern'),))
            from fatigue_overlap import GRADE_RANK
            weight = 1+GRADE_RANK.get(c.get('fatigue'),1)+max(0,GRADE_RANK.get(c.get('safety_load'),-1)+1)
            held.setdefault(signature,[]).append(weight)
            variety.update((key, str(c.get(key))) for key in ('pattern', 'posture', 'laterality') if c.get(key))
            variety.update(('tag', t) for t in c.get('tags', []) if t in ('unilateral', 'anti_rotation', 'carry'))
        overlap += sum((left+right)/2 for weights in held.values() for i,left in enumerate(weights) for right in weights[i+1:])
    overlap += sum(n * (n-1) / 2 for n in week_names.values())
    base = sum(max(0, floor-volume[m]) / floor for m, floor in floors.items() if floor > 0)
    regional = sum(1 for node in nodes if detail[node]<=0)
    return (round(base, 8), round(regional, 8), overlap, -len(variety))


_CONTEXTS = {}


def action(c):
    """Compound plane, or the catalog action for an unplaned accessory.

    Equipment, posture and coverage-pair variants do not make a new action.
    """
    pattern = c.get('pattern')
    return (pattern, c.get('movement')) if pattern in ('isolation', 'core') else (pattern,)




def goal_variety_facts(candidate):
    from movement_semantics import get
    semantic = get(candidate['name'])
    return {key:candidate.get(key) or semantic.get(key) or
            ((semantic.get('identity') or {}).get('grip_orientation') if key=='grip' else None)
            for key in ('posture','laterality','grip')}


def goal_variety_equivalent(left, right):
    """Equipment alone is not complementary exposure; missing facts earn no variety.

    Known posture, laterality and grip can distinguish the same catalog action.
    Coarse action data never invents a new anatomical position from a lift name.
    """
    if left.get('pattern') not in ('isolation','core') or left.get('pattern') != right.get('pattern'):
        return False
    if set(left.get('primary',())) != set(right.get('primary',())):
        return False
    if left.get('pattern') == 'core':
        from compose_rank import weekly_isolation_key
        return weekly_isolation_key(left) == weekly_isolation_key(right)
    if left.get('movement') != right.get('movement'):
        return False
    left_facts,right_facts = goal_variety_facts(left),goal_variety_facts(right)
    for key,a in left_facts.items():
        b = right_facts[key]
        if a is not None and b is not None and a != b:
            return False
    return True


def isolation_repeats(ranked, days):
    """Repeated isolation actions per day, independent of catalog variants.

    This is a residual-search preference, not a veto: a repeat can supply
    remaining dose once all feasible distinct-action options are exhausted.
    """
    _, facts, _, _, _, _, _ = context(ranked)
    return sum(n-1 for es in days.values()
               for n in Counter(action(facts[e['name']]) for e in es
                                if facts.get(e['name'], {}).get('pattern') == 'isolation').values()
               if n > 1)


def loaded(c):
    """An external resistance lift, rather than an unloaded hold/practice.

    builds_size is the candidate's existing rep-vs-hold fact; apparatus is
    catalog data. Dynamic bodyweight lifts still earn plane/action credit.
    """
    return c.get('builds_size', True) and c.get('equipment') not in (None, 'bodyweight', 'none')


def context(ranked):
    key = id(ranked)
    if key not in _CONTEXTS:
        if len(_CONTEXTS) > 128:
            _CONTEXTS.clear()
        facts = dict(ranked['profile'].get('catalog_facts',{}))
        facts.update({c['name']: c for slots in ranked['sessions'].values() for s in slots for c in s['shortlist']})
        p = ranked['profile']
        floors = dict(p.get('weekly_floors',{}))
        offered, credit, practice = {}, {}, {}
        from exercise_catalog import PLANNING_STIMULUS
        for code, slots in ranked['sessions'].items():
            family = code.rstrip('AB')
            offered.setdefault(family,set())
            practice.setdefault(family,set()).update(tuple(f) for f in p.get('practice_coverage',{}).get(code,()))
            for c in {c['name']:c for s in slots for c in s['shortlist']}.values():
                features = {(k,str(c[k])) for k in ('posture','laterality') if c.get(k)}
                features.update(('stimulus',t) for t in c.get('stimulus',()))
                credit[code,c['name']] = features
                offered[family].update(features)
            offered[family].update(('stimulus',t) for name in p.get('practice_offers',{}).get(code,())
                                   for t in PLANNING_STIMULUS.get(name,()))
        _CONTEXTS[key] = (ranked, facts, floors, offered, credit, practice, {})
    return _CONTEXTS[key]


def session_work(ranked, days):
    """Principle 3: each day's offered muscles get that day's goal share.

    Weekly recovery is shared by all eligible sessions before selection.
    Regional credit belongs to each session; there is no daily lift quota.
    """
    p = ranked['profile']
    targets = p.get('session_targets') or {}
    if not targets:
        return (0,0,0,0,0)
    _, facts, _, _, _, _, cache = context(ranked)
    from compose_rank import trained_lifter
    trained = trained_lifter(p)
    data = cache.get('session_context')
    if data is None:
        offered = {d:{m for s in slots if s['slot'] != 'weekly_gap'
                        for c in s['shortlist'] for m in c.get('primary',()) if m in targets}
                   for d,slots in ranked['sessions'].items()}
        frequency = p.get('weekly_frequency',len(offered)) / max(1,len(offered))
        counts = Counter(m for muscles in offered.values() for m in muscles)
        shares = {d:{m:max(p.get('sets',3),targets[m]/(counts[m]*frequency)) for m in muscles}
                  for d,muscles in offered.items()}
        nodes = {d:{node for s in slots if s['slot'] != 'weekly_gap'
                    for c in s['shortlist'] for node,parent,weight in p.get('subregion_credit',{}).get(c['name'],())
                    if parent in offered[d] and weight>0 and node != parent}
                 for d,slots in ranked['sessions'].items()}
        actions = {d:{m:{action(c) for s in slots for c in s['shortlist']
                         if not c.get('unavailable') and not c.get('substitute')
                         and m in c.get('primary',())}
                      for m in shares[d]}
                   for d,slots in ranked['sessions'].items()}
        planes = {d:{c.get('pattern') for s in slots for c in s['shortlist']
                     if not c.get('unavailable') and not c.get('substitute') and c.get('pattern')}
                  for d,slots in ranked['sessions'].items()}
        loaded_goals = {d:{m for s in slots for c in s['shortlist']
                           if not c.get('unavailable') and not c.get('substitute') and loaded(c)
                           for m in c.get('primary',()) if m in shares[d]}
                        if trained else set()
                        for d,slots in ranked['sessions'].items()}
        data = shares, nodes, actions, planes, loaded_goals, {}
        cache['session_context'] = data
    shares,nodes,actions,planes,loaded_goals,local = data
    total,regional,missing_actions,missing_muscles,missing_planes = 0,0,0,0,0
    for d,goals in shares.items():
        key = d,tuple((e['name'],e.get('sets',p.get('sets',3))) for e in days.get(d,()))
        if key not in local:
            volume, detail, held, held_planes = Counter(), set(), set(), set()
            pattern_doses = {}
            loaded_muscles = set()
            for name,n in key[1]:
                c = facts.get(name,{})
                if loaded(c):
                    loaded_muscles.update(c.get('primary',()))
                # A hold is preparation/dose, not the dynamic action that
                # happens to share its catalog plane.
                dynamic = c.get('builds_size', True) or not trained
                if dynamic:
                    held_planes.add(c.get('pattern'))
                for role,weight in (('primary',1),('secondary',.5)):
                    for m in c.get(role,()):
                        signature = m,action(c)
                        # Base selection favors distinct exposures. Actual
                        # remaining dose is valued by residual refinement.
                        pattern_doses[signature] = max(pattern_doses.get(signature,0),n*weight)
                        if role == 'primary' and dynamic: held.add(signature)
                detail.update(node for node,parent,weight in p.get('subregion_credit',{}).get(name,()) if weight>0)
            for (m,_),n in pattern_doses.items(): volume[m] += n
            # Direct muscle coverage, then planes, then accessory detail.
            # Catalog variants never multiply an action's first-exposure
            # value. These are soft preferences, never daily lift quotas.
            muscles = {m for m,a in held}
            missing = sum((sum((m,a) not in held for a in offered)/len(offered))**2
                          for m,offered in actions[d].items() if offered)
            local[key] = (len(goals.keys()-muscles)+len(loaded_goals[d]-loaded_muscles),len(planes[d]-held_planes),missing,
                          sum((max(0,target-volume[m])/target)**2 for m,target in goals.items()),len(nodes[d]-detail))
        missing_muscles += local[key][0]
        missing_planes += local[key][1]
        missing_actions += local[key][2]
        total += local[key][3]
        regional += local[key][4]
    return missing_muscles,missing_planes,round(missing_actions,8),round(total,8),regional


def session_dose(ranked, days):
    """Marginal actual dose after a fitted session's primary actions.

    Base selection caps repeated actions; after fitting, real remaining goal
    dose can use a spare working slot without inventing another action.
    """
    _,facts,_,_,_,_,cache = context(ranked)
    data = cache.get('session_context')
    if data is None:
        return 0
    total = 0
    for day,goals in data[0].items():
        volume = Counter()
        for e in days.get(day,()):
            c = facts.get(e['name'],{})
            n = e.get('sets',ranked['profile'].get('sets',3))
            for role,weight in (('primary',1),('secondary',.5)):
                for m in c.get(role,()): volume[m] += n*weight
        total += sum((max(0,target-volume[m])/target)**2 for m,target in goals.items())
    return round(total,8)


def _pair_equivalent(cache, a, b):
    """goal_variety_equivalent, kept per ranked context: the pair's facts are
    fixed there and the residual search asks about the same pairs thousands
    of times."""
    key = ('variety-pair', a['name'], b['name'])
    hit = cache.get(key)
    if hit is None:
        hit = cache[key] = goal_variety_equivalent(a, b)
    return hit


def for_plan(ranked, days):
    _,facts,floors,offered,credit,practice,cache = context(ranked)
    signature = tuple((d,tuple((e['name'],e.get('sets',ranked['profile'].get('sets',3))) for e in es))
                      for d,es in days.items())
    if signature not in cache and 'goal_obligations' in ranked['profile']:
        p = ranked['profile']
        frequency = p.get('weekly_frequency',len(days)) / max(1,len(ranked['sessions']))
        counts = Counter(m for ms in p['goal_obligations'].values() for m in ms)
        volume = Counter()
        missing, deficit, exposures = 0, 0, []
        for d, es in days.items():
            local, primary = Counter(), set()
            for e in es:
                c = facts.get(e['name'],{})
                n = e.get('sets',p.get('sets',3))
                primary.update(c.get('primary',()))
                for role,w in (('primary',1),('secondary',.5)):
                    for m in c.get(role,()):
                        local[m] += n*w
                        volume[m] += n*w*frequency
                if c.get('pattern') in ('isolation','core'):
                    exposures.append(dict(c,name=e['name']))
            for m in p['goal_obligations'].get(d,()):
                missing += m not in primary
                target = p['session_targets'][m] / (counts[m]*frequency)
                deficit += (max(0,target-local[m])/target)**2
        base = sum(max(0,n-volume[m])/n for m,n in floors.items() if n>0)
        held = {e['name'] for es in days.values() for e in es}
        base += len(set(p.get('retained_strength',()))-held)*(len(floors)+1)
        from compose_rank import coverage_match, pull_push_sets
        # A retained plan may still contain lifts filtered out at a new place.
        # Missing candidate facts earn no coverage; they are not named matches.
        coverage = sum(not any(facts.get(e['name']) and coverage_match(req['match'],facts[e['name']])
                          for d,es in days.items() if d.rstrip('AB') in req['families'] for e in es)
                       for req in p.get('goal_coverage',()))
        balance = pull_push_sets(days,facts,lambda d,n: next(
            e.get('sets',p.get('sets',3)) for e in days[d] if e['name']==n))
        # Goal equality first, then least work and complementary identities.
        # Uncertain detail credit cannot create a reason to add an accessory.
        result = (round(base,8),missing,coverage,balance['deficit'],round(deficit,8),0,0,0,
                  sum(map(len,days.values())),sum(_pair_equivalent(cache,a,b)
                      for i,a in enumerate(exposures) for b in exposures[i+1:]),
                  sum(not any(goal_variety_facts(c).values()) for c in exposures if c.get('pattern')=='isolation'))
        cache[signature] = result
        return result
    if signature not in cache:
        value = score(days, facts, floors, ranked['profile'].get('subregion_credit',{}),ranked['profile'].get('sets',3))
        gaps = movement_gaps(ranked,days)
        # Variety means different postures over the week, not an obligation
        # to perform every catalog posture. Named actions and laterality
        # remain individual gaps; a supported hinge is not a new owner goal.
        movement = sum(kind != 'posture' for family,kind,label in gaps)
        _,_,_,offered,credit,practice,_ = context(ranked)
        for family,features in offered.items():
            possible = {v for k,v in features if k=='posture'}
            absent = {label for f,k,label in gaps if f==family and k=='posture'}
            movement += max(0,min(2,len(possible))-len(possible-absent))
        held = {e['name'] for es in days.values() for e in es}
        retained_missing = len(set(ranked['profile'].get('retained_strength',()))-held)
        # Principle 2: preserving known strength precedes optional volume.
        result = (value[0] + retained_missing*(len(floors)+1),*session_work(ranked,days),value[1], movement, *value[2:])
        if ranked['profile'].get('residual_catalog'):
            # Marginal credit remains useful after first exposure. Diminishing
            # returns favor less-covered detail without inventing equal shares
            # or a measured regional set quota. Redundant overlap still loses.
            detail = Counter()
            for es in days.values():
                for e in es:
                    for node,parent,weight in ranked['profile'].get('subregion_credit',{}).get(e['name'],()):
                        if weight > 0:
                            detail[node] += e.get('sets',ranked['profile'].get('sets',3))*weight
            utility = -round(sum(math.log1p(n) for n in detail.values()),8)
            result = (*result[:8],session_dose(ranked,days),result[8],utility,*result[9:])
        cache[signature] = result
        if len(cache) > 10000:
            cache.clear()
            return result
    return cache[signature]


def goal_score(value):
    """Coverage and session work, before optional overlap/detail/variety."""
    return value[:8]


def residual_score(value):
    """Residual search also improves overlap and diminishing detail credit."""
    return value[:11]


def weekly_coverage_score(value):
    """Weekly base, regional and selected-goal gaps for gain's tradeoff."""
    return value[0],*value[6:8]


def movement_gaps(ranked, days):
    p = ranked['profile']
    if not (p.get('functional') or p.get('practice') or p.get('program_metrics')):
        return []
    _,facts,floors,offered,credit,practice,cache = context(ranked)
    held = {family:set(features) for family,features in practice.items()}
    for code,es in days.items():
        family = code.rstrip('AB')
        held.setdefault(family,set()).update(f for e in es for f in credit.get((code,e['name']),()))
    return sorted((family,*f) for family in offered for f in offered[family]-held.get(family,set()))


def candidate_key(ranked, days, code, candidate):
    trial = {d: list(es) for d, es in days.items()}
    trial.setdefault(code, []).append(dict(name=candidate['name']))
    return (*for_plan(ranked, trial), -candidate.get('score', 0), candidate['name'])
