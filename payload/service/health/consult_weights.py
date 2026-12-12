"""Current sets reported during this consult, distinct from logged workouts."""
import json
import math
import re

from exercise_identity import resolve
import e1rm_rx
import training_gear


# The consult is deliberately independent of the composed exercise variants.
BIG3 = (
    ('back_squat', 'weights_big3_squat'),
    ('bench_press', 'weights_big3_bench'),
    ('deadlift', 'weights_big3_deadlift'),
)


def _said_number(said, value):
    """True when `value` is one of the numbers written in the owner's answer."""
    return any(abs(float(tok) - float(value)) < 1e-9
               for tok in re.findall(r'\d+(?:\.\d+)?', said or ''))


def lifts(cx, plan):
    out, seen = [], set()
    if not cx.st.get('compose') or not (cx.st.get('structure') or {}).get('rotation'):
        return out
    for code, items in plan.final_days(cx).items():
        for ex, kind in zip(items, plan.lift_kinds(cx, items)):
            identity = resolve(ex['name'], slot=ex)
            if (kind != plan.KIND_MAIN or
                    cx.facts().get(ex['name'], {}).get('movement') != 'compound' or
                    identity['load_form'] != 'external' or
                    plan.session_dose(cx, code, ex['name'])[0]['unit'] != 'reps'):
                continue
            token = identity['variant_id']
            if token not in seen:
                seen.add(token)
                out.append(dict(ex, identity=identity))
    return out


def asked(cx, plan):
    # Asked once the split is known, BEFORE the compose: the draft is built
    # with the reported loads and no later answer recomposes it.
    if not (cx.st.get('structure') or {}).get('rotation'):
        return []
    return [dict(name=name, display=plan.T(label), identity=resolve(name))
            for name, label in BIG3]


def scope(cx, plan):
    # These reference lifts are independent of a draft being rebuilt.
    return [resolve(name) for name, _label in BIG3]


def answered(cx, plan):
    return (cx.st.get('current_weights') or {}).get('scope') == scope(cx, plan)


def question(cx, plan):
    return '\n'.join([plan.T('weights_ask')] + [
        plan.T('weights_lift', lift=ex['display']) for ex in asked(cx, plan)] +
        [plan.T('weights_derived_note')])


def approved_question(text, plan):
    expected = '\n'.join([plan.T('weights_ask')] + [
        plan.T('weights_lift', lift=plan.T(label)) for _, label in BIG3] +
        [plan.T('weights_derived_note')])
    return text == expected


def stage(cx, plan):
    if not asked(cx, plan) or answered(cx, plan):
        return None
    return plan.move('ask', 'weights', say=question(cx, plan),
        answer={'stage': 'weights', 'payload': {
            'sets': [{'name': 'draft exercise key', 'variant_id': 'optional; required when this key has multiple variants',
                      'kg': 'reported kg', 'reps': 'reported reps',
                      'words': 'the owner words that named this lift and set'}],
            'said': 'verbatim answer'}},
        lifts=[dict(name=ex['name'], display=ex['display'], variant_id=ex['identity']['variant_id'])
               for ex in asked(cx, plan)],
        interpretation='Map every lift the owner names, including lifts outside the three asked, to its canonical key. '
                       'Keep every named, answered lift as a reference observation and copy its exact owner words into '
                       'that set\'s words field; never discard an extra lift. Dumbbell kg is per hand. Never infer a '
                       'missing load, reps or RIR. Use sets: [] when none are known. Write no text of your own: your next output is the answer call.')


def apply(cx, payload, plan):
    previous = cx.st.get('current_weights') or {}
    # Clearing a reported capacity is an owner correction, never recovery
    # from a failed compose. Require both the explicit intent and its words.
    clear = (payload.get('clear') is True and
             isinstance(payload.get('said'), str) and bool(payload['said'].strip()) and
             payload.get('sets') == [])
    if not asked(cx, plan) or (answered(cx, plan) and not clear):
        raise plan.Refused('E-STAGE\tweights\tanswer the open weights question after the gear inventories')
    rows = payload.get('sets')
    if not isinstance(rows, list):
        raise plan.Refused('E-WEIGHTS\tsets\texpected a list; [] leaves every lift blank')
    offered = [dict(ex, identity=resolve(ex['name'], slot=ex))
               for items in (plan.final_days(cx).values() if cx.st.get('compose') else ())
               for ex in items]
    sets, seen = {}, set()
    said = payload.get('said') if isinstance(payload.get('said'), str) else ''
    for row in rows:
        if not isinstance(row, dict):
            raise plan.Refused('E-WEIGHTS\tsets\texpected reported set objects')
        name = row.get('name')
        if not isinstance(name, str) or not name:
            raise plan.Refused('E-WEIGHTS\tname\tidentify every observed lift')
        variants = {ex['identity']['variant_id']: ex['identity'] for ex in offered
                    if ex['name'] == name}
        if variants:
            variant = row.get('variant_id')
            if variant is None and len(variants) == 1:
                variant = next(iter(variants))
            if variant not in variants:
                raise plan.Refused('E-WEIGHTS\tname\tidentify the observed program variant')
            identity = variants[variant]
        else:
            identity = resolve(name, slot=row)
            if not identity.get('equipment'):
                raise plan.Refused('E-WEIGHTS\tname\tidentify a known reference lift')
        variant = identity['variant_id']
        if row.get('variant_id', variant) != variant or variant in seen:
            raise plan.Refused('E-WEIGHTS\tname\tidentify each observed variant at most once')
        seen.add(variant)
        # A partially filled line remains unknown, including a typed null.
        kg, reps, rir = row.get('kg'), row.get('reps'), row.get('rir')
        if kg is None or reps is None:
            continue
        if (isinstance(kg, bool) or not isinstance(kg, (float, int)) or not math.isfinite(kg) or kg <= 0 or
                isinstance(reps, bool) or not isinstance(reps, int) or not 1 <= reps <= 100 or
                rir is not None and (isinstance(rir, bool) or not isinstance(rir, int) or not 0 <= rir <= 10)):
            raise plan.Refused('E-WEIGHTS\tsets\tpositive finite kg, integer reps 1..100, optional RIR 0..10')
        if not (_said_number(said, kg) and _said_number(said, reps)):
            # AHLT-67: a load the owner never typed (a guide example, another
            # user's numbers) must not become this owner's reference set.
            raise plan.Refused('E-WEIGHTS\tsets\tkg and reps must be numbers in the owner answer (said); '
                               'a lift the owner did not number stays blank')
        sets[variant] = dict(kg=kg, reps=reps, rir=rir, identity=identity,
                             words=str(row.get('words') or ''))
    if previous.get('sets') and not clear and not previous['sets'].keys() <= sets.keys():
        # Also protect answers from older engines whose scope was invalidated
        # during a rebuild. Reject before either the ledger or state is touched.
        raise plan.Refused('E-STAGE\tweights\tanswer the open weights question after the gear inventories')
    record = dict(scope=scope(cx, plan), sets=sets, date=cx.today.isoformat(), said=str(payload.get('said') or ''))
    # A resource represents the owner's reported capacity; it is neither a
    # synthetic workout nor a config copy. The answer and anchor land together.
    landed = plan.kit_land(cx, ['resource-add', '--kind', 'strength', '--name', 'program_current_weights',
        '--detail', json.dumps(record, ensure_ascii=False), '--source', 'program'] +
        plan.anchor_args('weights', record['said']), 'weights')
    if getattr(cx, 'side_effects', True) and not landed:
        raise plan.Refused('E-KIT\tweights\tthe anchored answer could not be recorded')
    cx.st['current_weights'] = record


def prescription(cx, ex, d, plan, code=None):
    """Memoised per context: compose, fit and repair re-ask the same
    (lift, dose, record, place) thousands of times, each a ladder of SQL
    reads. The key holds every input; the db does not change inside a call."""
    record = cx.st.get('current_weights') or {}
    if not record.get('sets'):
        return None
    if not cx.db:
        return _prescription(cx, ex, d, plan, code)
    import db_memo
    import exercise_catalog
    import execution_identity
    args = [ex, d.get('rep_range'), d.get('unit'), code, record.get('sets'),
            cx.st.get('place'), plan.owner_choices.dose(cx.st, code, ex['name']),
            cx.st.get('safety_items')]
    sides = (str(training_gear._path(cx.db)), exercise_catalog.cache_path(),
             str(execution_identity._root()), str(getattr(cx, 'program', '') or ''))
    return db_memo.get('prescription', cx.db, args, lambda: _prescription(cx, ex, d, plan, code), sides=sides)


def _prescription(cx, ex, d, plan, code=None):
    import load_space
    record = cx.st.get('current_weights') or {}
    identity = resolve(ex['name'], slot=ex)
    row = record.get('sets', {}).get(identity['variant_id'])
    if row is None and not cx.db:
        return None
    # Owner-approved 2026-11-10 principle 2: a cut retains the known
    # big-three working load. Fatigue changes sets before this reference.
    from compose_rank import goal_mode
    if row and row['identity']['key'] in {name for name,_label in BIG3} and goal_mode(cx,plan.config_value,plan.goal_phase)=='cut':
        return dict(weight_kg=row['kg'],target_reps=min(row['reps'],d['rep_range'][1]),
                    provenance='reported-' + row['identity']['key'],
                    rx_basis=dict(statistic='owner_reported_preserve_load'))
    rx = getattr(cx,'_consult_weights_rx',None)
    if rx is None:
        # Reuse code within one consult; every data query still uses cx.db.
        rx = cx._consult_weights_rx = plan.init_mod()._load_rx()
    slot = dict(ex, rep_range=d['rep_range'], bar_gym=(cx.st.get('place') or {}).get('place_id'))
    explicit = plan.owner_choices.dose(cx.st, code, ex['name'])
    slot.update({k: v for k, v in explicit.items() if k in ('rir_floor', 'rir_target')})
    slot['lattice'], _source = load_space.resolve_lattice(slot, cx.db)
    # Without a workout yet, resolve the just-answered gym inventory explicitly.
    eq = row['identity']['equipment'] if row else identity['equipment']
    if eq in ('barbell', 'ez_bar', 't_bar', 'trap_bar'):
        step = training_gear.load_step(cx.db, plan.place_key(cx.st.get('place')))
        lat = slot['lattice']
        if step and lat and lat.get('type') == 'standard' and step < lat.get('step', step):
            slot['lattice'] = dict(lat, step=step)
    if not load_space.usable(slot['lattice']):
        return None
    if not row:
        # An answer about another execution is not a measurement of this lift:
        # only the lift's own logged sets may price it; otherwise it stays
        # blank until the first session measures it (no guessed weight).
        import start_estimate
        slot['target_rir'] = rx.resolve_prescribed_rir(slot, cx.db)
        slot['weight_provenance'] = 'first-session-measurement'
        found = start_estimate.ladder(cx.db, 0, rx, ex['name'], slot,
                                     identity['equipment'], reported=record)
        if not found:
            return None
        return dict(weight_kg=found['kg'], target_reps=d['rep_range'][0],
                    provenance='derived-from-own_history', rx_basis=found)
    e1rm, basis = e1rm_rx.set_e1rm(row['kg'], row['reps'], row['rir'])
    estimate = dict(sufficient=True, e1rm=e1rm, sessions=0, statistic='owner_reported',
                    window=[], rir_known=int(row['rir'] is not None))
    sp = load_space.space(cx.db, None, ex['name'], slot)
    if sp.kind == 'plate_machine' and sp.plates:   # a bar keeps its own grid rounding
        # a derived weight is a load this lift's space can make, never a raw ratio value
        grid = (lambda v: sp.snap(v, 'estimate'), sp.below)
    else:
        grid = __import__('load_space').grid_fns(slot, rx.default_inc(slot.get('name', '')))
    result = e1rm_rx.prescribe(slot, estimate, rx.resolve_prescribed_rir(slot, cx.db), *grid)
    if result:
        kg, reps, detail = result
        return dict(weight_kg=kg, target_reps=reps,
                    provenance='reported-' + row['identity']['key'],
                    rx_basis=dict(detail, reported_basis=basis))
    return None


def tail(cx, ex, d, plan, code=None):
    explicit = plan.owner_choices.dose(cx.st, code, ex['name'])
    seed = ({'weight_kg': explicit['weight_kg']} if explicit.get('weight_kg') is not None else
            prescription(cx, ex, d, plan, code))
    # Session tables show measured lifts only (owner 2026-11-14). Keep
    # estimated prescriptions available to first-session coaching/calibration.
    # Own history can still need a band check, so calibrate alone is not proof
    # that a lift is unmeasured.
    measured = seed and (seed.get('provenance', '').startswith('reported-') or
                         seed.get('rx_basis', {}).get('rung') == 'own_history')
    if seed and (explicit.get('weight_kg') is not None or measured):
        return ' · ' + plan.UL.exercise_parts(ex['name'], slot=dict(ex, weight_kg=seed['weight_kg']))['load']
    return plan.T('day_review_measure')
