"""Estimate a start weight unless the consult explicitly left it unmeasured.

Owner 2026-11-15: first-session-measurement program slots carry no guessed
load. Only their own performed sets can supersede that decision. The ladder
below still serves other entry/swap paths (owner 2026-11-01).

A lift with no weight basis is never answered with the retired
health.swap.weight_ask ("no basis to estimate"). The engine estimates, starting low, and
calibrates on the floor. The first rung that yields a number wins:

  1 own_history    this lift's own logged working sets
  2 family         history in the declared or ESTIMATED family
  3 related_ratio  a logged lift sharing a primary muscle, or a lower-body
                   strength anchor, carried across on the cited live_load.json
                   e1RM ratios (a curl variant from barbell/bicep curl, a press
                   variant from bench/OHP, a single-leg curl from squat)
  4 strength_reference  reported consult sets or reviewed regional anchors
  5 body_weight    the MEASURED body weight (kit body_stats_for_conn, never a
                   code default) x the conservative strength-standard ratio
                   for the region and the owner's experience band
                   (live_load.json estimate.body_weight_standards)
  6 grid_minimum   the smallest sensible loading on the lift's own grid or
                   stack (the empty bar for a barbell)

Every estimate is back-solved at the band's rep floor with the band-high RIR,
without a first-time discount, and snapped DOWN onto the grid.

An untried lift starts at its estimate (owner 2026-11-23): the ordinary warm-up
ladder, then working set 1 at the estimate with the target reps. There is no check
row; the first working set's reps and RIR answer "easier / harder than planned" the
way every working set does.
"""
import json
import math
import sqlite3

import live_load as LL

ESTIMATE_RUNGS = ('family', 'related_ratio', 'strength_reference', 'body_weight', 'grid_minimum')   # cross-lift: the basis line says "(추정)"


# ---------------------------------------------------------------- grid
def _points(rx, slot, db, sid, name, center):
    try:
        import load_space
        return [p for p in load_space.window_points(rx, slot, db, sid, name, center) if p > 0]
    except Exception:  # noqa: BLE001
        return []


def _all_points(rx, slot, db, sid, name, center):
    """Grid points in a wide window around `center` (heavier steps included)."""
    pts = set(_points(rx, slot, db, sid, name, max(center, 0.01)))
    pts |= set(_points(rx, slot, db, sid, name, max(center, 1.0) * 3))
    return sorted(pts)


def minimum(rx, slot, db, sid, name, kind):
    """Rung 6: the smallest sensible loading on the lift's grid/stack."""
    import load_space
    import implement
    if kind == implement.BARBELL:
        lattice, _ = load_space.resolve_lattice(dict(slot or {}, name=name), db, sid)
        known, kg = load_space.grid_floor(lattice)
        if known:
            return kg
        from exercise_identity import resolve
        return load_space.default_bar_kg() if resolve(name, slot=slot).get('equipment') == 'barbell' else None
    pts = _points(rx, slot, db, sid, name, 0.01)
    return float(min(pts)) if pts else None


def snap_down(rx, slot, db, sid, name, kind, raw):
    """Snap down; below the first point falls through to the minimum rung."""
    if raw is None or not math.isfinite(raw) or raw <= 0:
        return None
    floor = minimum(rx, slot, db, sid, name, kind)
    pts = _points(rx, slot, db, sid, name, raw)
    under = [p for p in pts if p <= raw + 1e-9]
    if slot.get('snap_nearest') and pts:
        # R-STACK-ASK-ON-SWAP-1116: rows pending when a photo registers pins
        # go to the nearest read pin, ties to the heavier.
        import load_space
        under = [load_space.nearest_point(raw, pts)]
    kg = max(under) if under else None
    if floor is not None and (kg is None or kg < floor):
        return None
    return float(kg) if kg is not None else None


def _band(slot):
    rr = slot.get('rep_range') or [slot.get('reps') or slot.get('target_reps') or 10]
    lo = int(rr[0])
    rir = slot.get('target_rir') or slot.get('rir_target') or [2]
    return lo, int(rir[-1])


def _backsolve(e1rm, slot):
    lo, rt = _band(slot)
    return e1rm / (1 + (lo + rt) / 30.0)


# ---------------------------------------------------------------- anchors + ONE conversion
# Table dumbbell values already mean per hand. Do not halve them a second time.
def _limb_axis(identity):
    return 0.5 if (identity.get('laterality') == 'unilateral'
                   and identity.get('load_basis') != 'per_hand') else 1.0


_KEYS = {}


def _key(db, name, kind=None, slot=None):
    """One lift's (family, equipment, primary muscles, ratio row). The answer is
    a pure function of the kit DB's content, the lift and its slot, so a probe
    that asks again (a compose fits many drafts) reuses it within the process."""
    import json
    import compose_rank
    memo = json.dumps([compose_rank._db_stamp(db), str(db), name, kind, slot],
                      sort_keys=True, default=str)
    if memo not in _KEYS:
        _KEYS[memo] = _key_derive(db, name, kind, slot)
    return _KEYS[memo]


def _key_derive(db, name, kind=None, slot=None):
    import swap_recommendation as SR
    from exercise_identity import resolve
    identity = resolve(name, slot=slot)
    fam, _ = SR._movement(identity['key'], db)
    _, primary, _ = SR._shape(db, identity['key'])
    eq = identity.get('equipment') or kind
    # The equipment entity stays specific; the reviewed prior is the existing
    # curl/machine loading class, shared by preacher stack resources.
    ratio_equipment = 'machine' if eq == 'preacher_curl_machine' else eq
    ratios = LL.rules()['estimate'].get('ratios') or {}
    # A lift whose load is far from its family cohort carries its own row.
    row = ((slot or {}).get('estimate_prior') or ratios.get(identity['key'])
           or ratios.get('%s/%s' % (fam, ratio_equipment)))
    return fam, eq, primary, row


def _pattern_prior(db, name, slot, any_pattern=False):
    """An uncatalogued loading family uses its closest taxonomy cohort.

    Reuse reviewed movement/equipment ratios rather than assigning a load
    to an exercise code. Direct muscle overlap wins, then common ancestry
    in the muscle taxonomy; ties use the conservative existing ratio.
    `any_pattern` widens the cohort to the same equipment with shared
    primary muscles; it is only the implausible-grid-minimum re-estimate.
    """
    import swap_recommendation as SR
    from exercise_catalog import CATALOG, CLOSE_GAPS
    pattern, primary, equipment = SR._shape(db, name)
    with sqlite3.connect(db) as conn:
        parents = dict(conn.execute('SELECT node,parent FROM muscle_node'))
    def ancestors(muscles):
        out = set(muscles)
        for muscle in muscles:
            seen = {muscle}
            while parents.get(muscle) and parents[muscle] not in seen:
                muscle = parents[muscle]
                seen.add(muscle)
                out.add(muscle)
        return out
    target = ancestors(primary)
    candidates = []
    for code, entry in dict(CATALOG, **CLOSE_GAPS).items():
        if entry.get('equipment') != equipment or (entry.get('pattern') != pattern and not any_pattern):
            continue
        muscles = {m for m, role in entry['muscles'].items() if role == 'primary'}
        direct, shared = len(primary & muscles), len(target & ancestors(muscles))
        row = _key(db, code)[-1]
        if (direct or shared) and _reviewed(row):
            candidates.append((direct, shared, -float(row['ratio']), code, row))
    if not candidates:
        return None
    best = max(candidates, key=lambda c: c[:4])
    return dict(best[-1], cohort=best[3])


def lighter_variant(db, name, slot=None):
    """The lowered ratio row of a lift that is a lighter variant of another
    (estimate.lighter_variants): the basis lift's reviewed row times the
    variant's share, or None. Only a swap's conversion asks (AHLT-130)."""
    from exercise_identity import resolve
    table = LL.rules()['estimate'].get('lighter_variants') or {}
    rule = table.get(resolve(name, slot=slot).get('key') or name)
    if not isinstance(rule, dict):
        return None
    row = _key(db, rule['basis'])[-1]
    return dict(row, ratio=float(row['ratio']) * float(rule['ratio'])) if row else None


def lowered(name, ent):
    """This entry's estimate was carried down from the lighter variant's basis
    lift, not from its own record (AHLT-130)."""
    from exercise_identity import resolve
    table = LL.rules()['estimate'].get('lighter_variants') or {}
    rule = table.get(resolve(name, slot=ent).get('key') or name)
    formula = ent.get('start_formula') or {}
    return bool(isinstance(rule, dict) and formula.get('anchor_key') == rule['basis']
                and formula.get('personal_ratio') is None)


def attributes(name):
    """The lift's declared load attributes (live_load.json estimate.load_attributes)."""
    from exercise_identity import resolve
    table = LL.rules()['estimate'].get('load_attributes') or {}
    lifts = {k: v for k, v in (table.get('lifts') or {}).items() if not k.startswith('_')}
    key = resolve(name).get('key') or name
    return list(lifts.get(key) or lifts.get(name) or [])


def guide(goal):
    """The per-leaf prescription guide row (estimate.load_attributes.guide)."""
    table = LL.rules()['estimate'].get('load_attributes') or {}
    if goal not in (table.get('vocabulary') or ()):
        return None
    row = (table.get('guide') or {}).get(goal)
    return dict(row, goal=goal) if isinstance(row, dict) else None


def contraction(name):
    """{muscle: [contraction types]} declared for the lift (load_attributes.contraction)."""
    from exercise_identity import resolve
    table = (LL.rules()['estimate'].get('load_attributes') or {}).get('contraction') or {}
    vocabulary = set(table.get('vocabulary') or ())
    lifts = table.get('lifts') or {}
    row = lifts.get(resolve(name).get('key') or name) or lifts.get(name) or {}
    return {muscle: [t for t in types if t in vocabulary]
            for muscle, types in row.items() if not muscle.startswith('_') and isinstance(types, list)}


def weekly_contraction_sets(program):
    """Weekly sets per muscle split by contraction type.

    `program` is a program.yaml-shaped dict (days -> exercises with name and
    sets); each listed day counts once per week. A muscle with several types
    counts the slot's sets under each type (multi-select). Lifts without a
    declared contraction row are returned under `undeclared`.
    """
    out, undeclared = {}, []
    for day in (program.get('days') or {}).values():
        for ex in (day or {}).get('exercises') or ():
            name, sets = ex.get('name'), int(ex.get('sets') or 0)
            row = contraction(name) if name else {}
            if not row:
                if name and name not in undeclared:
                    undeclared.append(name)
                continue
            for muscle, types in row.items():
                bucket = out.setdefault(muscle, {})
                for kind in types:
                    bucket[kind] = bucket.get(kind, 0) + sets
    return dict(muscles=out, undeclared=undeclared)


def slot_scheme(name, goals=None, e1rm=None):
    """The prescription a program slot follows for its chosen goal(s).

    Owner 2026-11-16 07:43: a lift may carry several leaves, a slot trains
    one goal, or at most `slot_goals.max_goals` with a declared hybrid.
    No slot choice: a single-leaf lift uses that leaf; a multi-leaf lift
    needs the slot to choose (None, never a guessed mix). With an e1RM the
    percent band becomes a load band on the lift's own e1RM.
    """
    table = LL.rules()['estimate'].get('load_attributes') or {}
    rules = table.get('slot_goals') or {}
    declared = attributes(name)
    if goals is None:
        goals = declared if len(declared) == 1 else []
    goals = [goals] if isinstance(goals, str) else list(goals)
    if not goals:
        return None
    if len(set(goals)) != len(goals) or len(goals) > int(rules.get('max_goals') or 1):
        raise ValueError('a slot trains one goal or a declared pair: %r' % (goals,))
    vocabulary = set(table.get('vocabulary') or ())
    if not set(goals) <= vocabulary or declared and not set(goals) <= set(declared):
        raise ValueError('slot goal outside the lift attributes: %r' % (goals,))
    if len(goals) == 1:
        scheme = guide(goals[0])
    else:
        row = (rules.get('hybrids') or {}).get('+'.join(sorted(goals)))
        scheme = dict(row, goals=sorted(goals)) if isinstance(row, dict) else None
    if not scheme:
        return None
    pct = scheme.get('e1rm_pct')
    if e1rm and pct:
        scheme['load_kg'] = [float(e1rm) * float(p) / 100.0 for p in pct]
    return scheme


def attribute_factor(name):
    """Per-group load policy from rules data; no factor lives in code.

    Each declared leaf maps to its group; the group owns the policy. Only
    groups with a calibrated numeric factor take part; an unknown leaf or an
    uncalibrated group leaves the reviewed ratio unchanged.
    """
    table = LL.rules()['estimate'].get('load_attributes') or {}
    vocabulary = set(table.get('vocabulary') or ())
    group_of = {leaf: group for group, spec in (table.get('groups') or {}).items()
                for leaf in spec.get('leaves') or ()}
    policy = table.get('policy') or {}
    factors = []
    for group in {group_of.get(leaf) for leaf in attributes(name) if leaf in vocabulary} - {None}:
        value = (policy.get(group) or {}).get('factor')
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
            factors.append(float(value))
    if not factors:
        return 1.0
    return min(factors) if table.get('combine', 'min') == 'min' else math.prod(factors)


def _defect(sid, name, reason):
    import flow_adapter
    import inplace_delivery
    inplace_delivery.record_defect(flow_adapter._state_dir(),
        'start-estimate:%s:%s' % (sid, name), 'developer-only: ' + reason)


def _reviewed(row):
    if not row:
        return False
    value = float(row['ratio'])
    lo, hi = LL.rules()['estimate']['reviewed_ratio_range']
    return math.isfinite(value) and lo <= value <= hi


def convert(db, sid, name, slot, anchor, *, first_time=True, gate=None):
    """All rungs use e1RM * target/source ratio * limb, without a first-time discount.

    Personal ratios already include limb/load-basis differences. An identical
    execution (own history or grid anchor) has an explicit identity ratio of 1.
    No raw-load transfer or unreviewed same-equipment exception is allowed.
    """
    from exercise_identity import resolve, compatible
    target = resolve(name, slot=slot)
    source = anchor['anchor_identity']
    if source.get('load_form') != target.get('load_form'):
        return None
    _, _, _, dest = _key(db, name, slot=slot)
    _, _, _, src = _key(db, source['key'], slot=source)
    same = compatible(source, target)
    personal = anchor.get('personal_ratio')
    per_limb = target.get('load_basis') == 'per_hand' or target.get('laterality') == 'unilateral'
    equivalent = (float(anchor['anchor_e1rm']) / float(src['ratio']) /
                  _limb_axis(source)) if src and _reviewed(src) else None
    equivalent_load = (float(anchor['anchor_kg']) / float(src['ratio']) / _limb_axis(source)
                       if anchor.get('anchor_kg') is not None and src and _reviewed(src)
                       else _backsolve(equivalent, slot) if equivalent is not None else None)
    ceiling = equivalent_load * 0.5 if per_limb and equivalent_load is not None else None
    if gate is not None and ceiling is not None:
        gate.append(ceiling)
    if not same and (not src or personal is None and not dest):
        return None
    reviewed_rows = (src,) if personal is not None else (src, dest)
    if not same and any(row and not _reviewed(row) for row in reviewed_rows):
        _defect(sid, name, 'ratio outside reviewed table range')
        return None
    limb = _limb_axis(target) / _limb_axis(source)
    # Owner 2026-11-16: a cross-lift transfer follows the target's load
    # attributes (e.g. balance-limited single-leg hinge). Identical execution
    # and a measured personal ratio are already the lift's own evidence.
    attr_factor = attribute_factor(name) if not same and personal is None else 1.0
    table_ratio = (float(dest['ratio']) / float(src['ratio']) * attr_factor
                   if not same and personal is None else 1.0)
    ratio = float(personal) if personal is not None else table_ratio * limb
    # The personal ratio replaces the COMPLETE conversion: no double halving.
    if not math.isfinite(ratio) or ratio <= 0:
        _defect(sid, name, 'invalid conversion ratio')
        return None
    if personal is not None:
        lo, hi = LL.rules()['estimate']['reviewed_ratio_range']
        implied_target = ratio * float(src['ratio']) / limb
        if not lo <= implied_target <= hi:
            _defect(sid, name, 'personal ratio outside reviewed table range')
            return None
    # Owner 2026-11-11: uncertainty belongs in the warm-up/check lane.
    # The working estimate itself never gets a first-record discount.
    factor = 1.0
    import load_policy as LP
    capacity = float(anchor['anchor_e1rm'])
    confidence = anchor.get('confidence', 1.0)
    if anchor.get('anchor_reps') is not None and not anchor.get('confidence_applied'):
        capacity, confidence = LP.confidence(capacity, anchor['anchor_reps'],
                                            anchor.get('anchor_rir'), slot.get('rep_range') or [_band(slot)[0]] * 2, _band(slot)[1])
    raw = _backsolve(capacity * ratio * factor, slot)
    # Cross-implement extrapolation to an untried heavier band cannot claim
    # more than the converted load actually performed by the source lift.
    transfer_ceiling = None
    if not same and anchor.get('anchor_kg') and anchor.get('anchor_reps', 0) > (slot.get('rep_range') or [0])[-1]:
        transfer_ceiling = float(anchor['anchor_kg']) * ratio * factor
        raw = min(raw, transfer_ceiling)
    # R-STACK-ASK-ON-SWAP-1116: with no registered stack there is no pin top to
    # bound the guide, so a cross-implement conversion may not exceed the
    # existing next-weight search window (live_load.json next.search_high)
    # around the load actually performed. The photo replaces it with the pins.
    if slot.get('stack_pending') and not same and anchor.get('anchor_kg'):
        raw = min(raw, float(anchor['anchor_kg']) * float(LL.rules()['next']['search_high']))
    envelope = None
    if same:
        raw, envelope = LP.limit(raw, slot, dict(anchor, e1rm=capacity), db, name,
                                require_success=not anchor.get('unproven_band'))
    # A grid anchor has no bilateral measured strength of its own. The ladder
    # retains ceilings from real anchors so even this final fallback is gated.
    if anchor.get('grid_anchor'):
        ceiling = None
    if ceiling is not None and raw > ceiling + 1e-9:
        _defect(sid, name, 'per-limb estimate exceeds half bilateral barbell-equivalent')
        return None
    return dict(anchor, raw=raw, ratio=ratio, limb_factor=limb,
                attribute_factor=attr_factor, attributes=attributes(name) if attr_factor != 1.0 else [],
                conservative=factor, target_identity=target, sanity_ceiling=ceiling,
                confidence=confidence, effective_e1rm=capacity, load_envelope=envelope,
                transfer_ceiling=transfer_ceiling, target_band=slot.get("rep_range"))


def history_anchor(name, identity, point):
    return dict(anchor=name, anchor_key=identity['key'], anchor_identity=identity,
                anchor_e1rm=float(point['e1rm']), anchor_kg=float(point['weight_kg']),
                anchor_reps=point.get('reps'), anchor_rir=point.get('rir'),
                date=point.get('date'), anchor_session=point.get('session_id'),
                **{key: point[key] for key in ('confidence_applied', 'confidence',
                   'proved_load', 'unproven_band', 'history_window', 'latest_sets', 'evidence_sets') if key in point})


def own_history(db, sid, name, slot, gate=None, machine=None):
    from exercise_identity import resolve
    # AHLT-166: the lift's own log is keyed by the lift, never by the caller's slot (a swap's
    # slot carries the outgoing lift's equipment); the load it opens at is that log's latest.
    from session_history import own_latest
    own = own_latest(db, name, sid, machine)
    identity = own['identity'] if own else resolve(name, slot=slot)
    import load_policy as LP
    point = LP.history(db, name, sid, slot, identity, machine=machine)
    found = convert(db, sid, name, slot, history_anchor(name, identity, point),
                    first_time=False, gate=gate) if point else None
    if found and own:
        found['last_kg'] = own['kg']
    return found


def own_found(db, sid, name, planned, machine=None):
    """A ladder-shaped 'own_history' result for a lift opened from its own log: the load is
    `planned['weight_kg']` (the planned slot's open, or the logged load itself), the anchor is
    the lift's own latest logged top set (AHLT-166)."""
    from session_history import own_latest
    own = own_latest(db, name, sid, machine)
    # AHLT-94: the hardest set and its e1RM are on the effective load; anchor_kg is that set
    # as set on the machine (an assist row's counterweight, named in the stack's unit on the
    # card), anchor_effective_kg the load the e1RM stands on. One axis per field.
    eff = (lambda r: r.get('effective_kg', r['weight_kg']))
    top = max(own['sets'], key=lambda r: (eff(r), r['reps'] or 0))
    kg = float(planned['weight_kg'])
    reps = top['reps']
    e1 = LL.set_e1rm(eff(top), reps, top.get('rir'))
    found = dict(anchor=name, anchor_key=own['identity']['key'], anchor_identity=own['identity'],
                 anchor_e1rm=e1, anchor_kg=float(top['weight_kg']), anchor_reps=reps,
                 anchor_rir=top.get('rir'), date=own['date'], anchor_session=own['session_id'],
                 target_identity=own['identity'], raw=kg, last_kg=kg, kg=kg, rung='own_history',
                 ratio=1.0, confidence='logged')
    if 'effective_kg' in top:
        found['anchor_effective_kg'] = float(top['effective_kg'])
    if planned.get('rep_range'):
        found['target_band'] = [int(x) for x in planned['rep_range']]
    return found


# What a caller may hand planned_open: the dose of the open, never the lift's identity.
_DOSE_KEYS = ('rep_range', 'reps', 'target_rir', 'sets', 'lattice')


def planned_open(rx, program_path, db, sid, name, today, dose=None):
    """AHLT-166 (owner 2026-12-09 "아니증량로직왜이러냐고진짜"): the open a PLANNED slot of this lift
    would get -- rx-calc's plan_slot, fed by the lift's own latest log (own_latest). The dose
    (rep range, RIR, sets, lattice override) is the program slot's that names this lift on any
    day; when no slot names it, the caller's `dose` (rep_roles skeleton for an add, swap_dose
    for a swap). The identity is never taken from the caller. None when the lift has no log of
    its own (the ladder's estimate rungs serve it) or the slot cannot plan."""
    from session_history import own_latest
    if not own_latest(db, name, sid):
        return None
    from free_session import effective_path
    eff = effective_path(program_path, db, int(sid))
    prog = rx.load_yaml(eff)
    raw = code = None
    for day, plan in (prog.get('days') or {}).items():
        for ex in (plan or {}).get('exercises') or []:
            if isinstance(ex, dict) and ex.get('name') == name:
                code, raw = day, ex
                break
        if raw:
            break
    if raw is None:
        raw = {k: v for k, v in (dose or {}).items() if k in _DOSE_KEYS}
    type_id = rx.resolve_session_type_id(db, code) if code else None
    out, _ = rx.plan_slot(dict(raw, name=name), db, today, sid, type_id, prog, eff)
    if not out.get('weight_kg') or out.get('calibration'):
        return None
    return out


def last_session_topped(db, sid, name, identity, slot, machine=None):
    """AHLT-110: the lift's last session on this machine put its top set at the top of the rep range
    at or under the target RIR -> the next session opens on the next achievable load above it."""
    import e1rm_rx as E
    rr = (slot or {}).get('rep_range')
    rir = (slot or {}).get('target_rir')
    if not (isinstance(rr, (list, tuple)) and len(rr) >= 2 and rir):
        return False
    points = E.session_points(db, name, exclude_session_id=sid,
                              machine=machine or identity.get('machine_ref'), target=identity)
    for point in points:
        if point.get('weight_kg') and (point.get('reps') or 0) > 0:
            return point['reps'] >= rr[-1] and point.get('rir') is not None and point['rir'] <= rir[-1]
    return False


def last_working_load(db, sid, name, identity, machine=None):
    """History-first (AHLT-152): the top working load of this lift's last session
    on this machine (sibling names per AHLT-141 come with session_points). It was
    done there, so it is a load the machine can make; None when there is none."""
    import e1rm_rx as E
    points = E.session_points(db, name, exclude_session_id=sid,
                              machine=machine or identity.get('machine_ref'), target=identity)
    for point in points:
        kg = point.get('weight_kg')
        if kg and kg > 0 and (point.get('reps') or 0) > 0:
            return float(kg)
    return None


def machine_history(db, sid, name, slot, machine):
    """The picked machine's own record: this lift's rows on it, else the rows
    of the same movement family logged on it under another name (a one-leg
    machine's sets are stored as the single-leg lift). Either way the number is
    what that machine did, never a cross-machine or per-limb conversion."""
    from session_history import own_latest
    own = own_latest(db, name, sid, machine)
    if own:     # AHLT-166: the lift's own latest sets on this machine, before any family row
        return own_found(db, sid, name, dict(weight_kg=own['kg'], rep_range=(slot or {}).get('rep_range')),
                         machine)
    fam = _key(db, name, slot=slot)[0]
    if not fam:
        return None
    with sqlite3.connect(db) as conn:
        others = [r[0] for r in conn.execute(
            'SELECT ws.exercise_name FROM workout_sets ws JOIN workouts w '
            'ON w.id=ws.session_id WHERE ws.machine_ref=? AND ws.exercise_name!=? '
            'GROUP BY ws.exercise_name ORDER BY MAX(w.date) DESC', (machine, name))]
    plan = {k: slot.get(k) for k in ('rep_range', 'reps', 'target_rir', 'sets', 'lattice')}
    for other in others:
        own = dict(plan, name=other)
        if _key(db, other, slot=own)[0] == fam:
            found = own_history(db, sid, other, own, machine=machine)
            if found:
                return found
    return None


def _history_candidates(db, sid, name, slot, *, family_only, preferred=None, gate=None):
    import swap_recommendation as SR
    import execution_identity as EI
    from exercise_identity import resolve
    target = resolve(name, slot=slot)
    fam, _, primary, dest = _key(db, name, slot=slot)
    candidates = []
    if preferred:
        candidates.append(preferred)
    for recorded in EI.history_executions(db, name):
        identity = recorded['identity']
        import load_policy as LP
        # A different source lift already performed today is measured history
        # for this substitute. Only the target's own-history rung excludes
        # this open session; excluding it here loses the squat anchor on swap.
        point = LP.history(db, recorded['name'], None, slot, identity)
        if point:
            candidates.append(history_anchor(recorded['name'], identity, point))
    # A row uses a logged row on the same implement before a pulldown or
    # another loading axis. Posture and recency break ties within that cohort.
    target_pattern = SR._shape(db, name)[0]
    candidates.sort(key=lambda a: (bool(target_pattern and
        SR._shape(db, a['anchor_identity']['key'])[0] == target_pattern),
        a['anchor_identity'].get('equipment') == target.get('equipment'),
        bool(target.get('posture') and
        a['anchor_identity'].get('posture') == target['posture']),
        a.get('anchor_session') == sid, a.get('date') or ''), reverse=True)
    for anchor in candidates:
        identity = anchor['anchor_identity']
        af, _, a_primary, src = _key(db, identity['key'], slot=identity)
        if family_only:
            if not fam or af != fam:
                continue
        else:
            if not src or not dest or src['region'] != dest['region']:
                continue
            # Owner 2026-10-30: after same-family history, a lower-body
            # strength anchor can seed a substitute even without muscle
            # overlap (e.g. squat -> single-leg curl). The reviewed ratios
            # and the single per-limb conversion still apply below.
            lower_strength = (dest['region'] == 'lower'
                              and identity.get('equipment') == 'barbell'
                              and af in ('squat', 'hip_hinge_deadlift'))
            if not (primary & a_primary) and (slot.get('pattern_estimate') or not lower_strength):
                continue
        # Calf knee/limb variants have no reviewed transfer.
        if fam == 'calf_raise' and identity.get('laterality') != target.get('laterality'):
            continue
        found = convert(db, sid, name, slot, anchor, gate=gate)
        if found:
            found.update(family=fam, family_basis='declared' if SR._declared_family(db, identity['key'])
                         else 'estimated:pattern+primary_muscles', region=(dest or {}).get('region'))
            return found
    return None


def family(db, sid, name, slot, preferred=None, gate=None):
    return _history_candidates(db, sid, name, slot, family_only=True, preferred=preferred, gate=gate)


def related_ratio(db, sid, name, slot, kind=None, gate=None, preferred=None):
    return _history_candidates(db, sid, name, slot, family_only=False, preferred=preferred, gate=gate)


def reported_weights(db):
    """Read the latest active consult resource, never manufacture workout sets.

    An empty latest answer means unknown; older answers must not resurrect
    loads the current consult explicitly left blank.
    """
    try:
        with sqlite3.connect(db) as conn:
            row = conn.execute("SELECT detail FROM ledger_resource WHERE kind='strength' "
                               "AND name='program_current_weights' AND status='active' "
                               "ORDER BY id DESC LIMIT 1").fetchone()
        record = json.loads(row[0]) if row else {}
        return record if isinstance(record, dict) else {}
    except (sqlite3.Error, TypeError, ValueError):
        return {}


def strength_reference(db, sid, name, slot, record=None, gate=None):
    """Consult observations and reviewed regional anchors share convert().

    Bench is the table's upper-body reference, including pulling movements;
    muscle overlap is not required for these explicitly reviewed anchors.
    Other reported lifts still need the family/related-movement gate.
    """
    from exercise_identity import resolve, compatible
    import load_policy as LP
    target = resolve(name, slot=slot)
    fam, _, primary, dest = _key(db, name, slot=slot)
    if not dest:
        return None
    regional = {r['exercise'] for r in LL.rules()['estimate']['anchors'].get(dest['region'], [])}
    candidates = []
    record = reported_weights(db) if record is None else record
    sets = record.get('sets') or {}
    for source in (sets.values() if isinstance(sets, dict) else ()):
        try:
            identity = source['identity']
            if not isinstance(identity, dict):
                continue
            kg, reps, rir = source['kg'], source['reps'], source.get('rir')
            if (isinstance(kg, bool) or not isinstance(kg, (int, float)) or not math.isfinite(kg) or kg <= 0
                    or isinstance(reps, bool) or not isinstance(reps, int) or not 1 <= reps <= 100
                    or rir is not None and (isinstance(rir, bool) or not isinstance(rir, int) or not 0 <= rir <= 10)):
                continue
            e1rm = LL.set_e1rm(kg, reps, rir)
            a = history_anchor(identity['key'], identity,
                dict(weight_kg=kg, reps=reps, rir=rir, e1rm=e1rm, date=record.get('date')))
            a['reported'] = True
            candidates.append(a)
        except (KeyError, TypeError, ValueError):
            continue
    # Logged regional evidence also reaches pulls without a shared primary
    # muscle. The own/family/related-history rungs retain their priority.
    for key in sorted(regional):
        identity = resolve(key)
        import session_history
        with session_history.other_lift_rows():
            point = LP.history(db, key, sid, slot, identity)
        if point:
            candidates.append(history_anchor(key, identity, point))
    candidates.sort(key=lambda a: (compatible(a['anchor_identity'], target),
                                   _key(db, a['anchor_key'], slot=a['anchor_identity'])[0] == fam,
                                   a.get('date') or ''), reverse=True)
    for a in candidates:
        af, _, ap, src = _key(db, a['anchor_key'], slot=a['anchor_identity'])
        if not src or src['region'] != dest['region']:
            continue
        if not (compatible(a['anchor_identity'], target) or af == fam or primary & ap
                or a['anchor_key'] in regional):
            continue
        found = convert(db, sid, name, slot, a, gate=gate)
        if found:
            return found
    return None


def measured_body_weight(db):
    """The owner's MEASURED body weight in kg from the kit's
    body_stats_for_conn, or None (a code default is never a measurement)."""
    try:
        import brief_lib
        life = brief_lib.kit_life()
        reader = getattr(life, 'body_stats_for_conn', None)
        if reader is None:
            return None
        conn = sqlite3.connect(db)
        try:
            with brief_lib.quiet():
                stats = reader(conn)
                used = set(life.body_stats_defaults_used(stats))
        finally:
            conn.close()
    except BaseException:  # noqa: BLE001 -- no kit, no measurement
        return None
    if 'weight_kg' in used:
        return None
    try:
        kg = float(stats.get('weight_kg'))
    except (TypeError, ValueError):
        return None
    return kg if math.isfinite(kg) and kg > 0 else None


# profile training_experience answers that start from the novice band
_NOVICE_EXPERIENCE = ('beginner', 'returner', 'first', 'returning')


def experience_band(db):
    """novice | intermediate | advanced from the profile config. Unknown is
    novice: the start is conservative (the lower end)."""
    values = {}
    try:
        with sqlite3.connect(db) as conn:
            for key in ('training_years_band', 'training_experience'):
                row = conn.execute('SELECT value FROM config WHERE key=?', (key,)).fetchone()
                values[key] = row[0] if row else None
    except (sqlite3.Error, TypeError):
        pass
    band, exp = values.get('training_years_band'), values.get('training_experience')
    if band in (None, '', 'lt1', 'under1') or exp in _NOVICE_EXPERIENCE:
        return 'novice'
    if band == '3plus' and exp == 'continuous':
        return 'advanced'
    return 'intermediate'


def body_weight(db, sid, name, slot, kind=None, gate=None):
    """Rung 5: measured body weight x the region's strength-standard ratio for
    the experience band, then the lift's cited ratio. A lift with no ratio key
    (no family) has no standard."""
    from exercise_identity import resolve
    _, _, _, dest = _key(db, name, kind, slot)
    if not dest:
        return None
    bw = measured_body_weight(db)
    if bw is None:
        return None
    band = experience_band(db)
    standards = LL.rules()['estimate'].get('body_weight_standards') or {}
    std = (standards.get(dest['region']) or {}).get(band)
    if not std:
        return None
    anchor_name = 'bench_press' if dest['region'] == 'upper' else 'back_squat'
    anchor = dict(anchor=anchor_name, anchor_key=anchor_name,
                  anchor_identity=resolve(anchor_name), anchor_e1rm=bw * float(std),
                  body_weight=bw, band=band, standard=float(std), region=dest['region'])
    return convert(db, sid, name, slot, anchor, gate=gate)


# ---------------------------------------------------------------- ladder
def ladder(db, sid, rx, name, slot, kind, display=None, skip=(), preferred=None, reported=None, intent='working', transfer=False, live=False):
    """Rungs choose an anchor; convert() owns every numerical conversion.
    live=True (a live session, AHLT-177): the consult's first-session-measurement
    mark stays on the program review card and never blanks the floor."""
    from exercise_identity import resolve
    slot = dict(slot or {}, name=name)
    if kind == 'bodyweight':
        # A bodyweight lift has no start load: only what the user already
        # added on this lift may be served back.
        found = None if 'own_history' in skip else own_history(db, sid, name, slot)
        kg = (found.get('last_kg') or snap_down(rx, slot, db, sid, name, kind, found['raw'])) if found else None
        return dict(found, kg=kg, rung='own_history') if kg else None
    if slot.get('weight_provenance') == 'first-session-measurement' and not live:
        # The consult explicitly left this execution unweighed. Only its own
        # performed sets can replace that decision, never a strength prior.
        if 'own_history' in skip:
            return None
        found = own_history(db, sid, name, slot)
        if not found:
            return None
        kg = found.get('last_kg') or snap_down(rx, slot, db, sid, name, kind, found['raw'])
        return dict(found, kg=kg, rung='own_history', calibrate=bool(found.get('unproven_band'))) if kg else None
    unknown_stack = kind == 'stack' and (intent == 'prep' or slot.get('stack_pending')
                                        or not _key(db, name, slot=slot)[-1])
    if unknown_stack:
        slot['pattern_estimate'] = True
        skip = tuple(set(skip) | {'strength_reference', 'grid_minimum'})
    # Any implement without its own movement/equipment row reuses the closest
    # reviewed cohort (e.g. a dumbbell single-leg hinge -> dumbbell RDL);
    # without it every cross-lift rung is blind and only the grid remains.
    if not _key(db, name, slot=slot)[-1]:
        prior = _pattern_prior(db, name, slot)
        if prior:
            slot['estimate_prior'] = prior
    if not slot.get('target_rir') and hasattr(rx, 'resolve_prescribed_rir'):
        slot['target_rir'] = rx.resolve_prescribed_rir(slot, db)
    gate = []
    steps = (('own_history', lambda: own_history(db, sid, name, slot, gate)),
             ('family', lambda: family(db, sid, name, slot, preferred, gate)),
             ('related_ratio', lambda: related_ratio(db, sid, name, slot, kind, gate, preferred)),
             ('strength_reference', lambda: strength_reference(db, sid, name, slot, reported, gate)),
             ('body_weight', lambda: body_weight(db, sid, name, slot, kind, gate)))
    # Both latest sessions give a measured conversion for a swap, ahead of the
    # table prior (and ahead of simply replaying the substitute's old load).
    if preferred and preferred.get('personal_ratio') is not None:
        steps = (('family', lambda: convert(db, sid, name, slot, preferred, gate=gate)),) + steps
    from exercise_catalog import registered_plate_machine
    # A swap always opens with a marked estimate, even onto a registered plate
    # lever (AHLT-79); everywhere else only its own history names a load.
    own_only = registered_plate_machine(name) and not transfer
    for rung, fn in steps:
        if rung in skip or own_only and rung != 'own_history':
            continue
        try:
            found = fn()
        except (ValueError, TypeError, KeyError, sqlite3.Error) as exc:
            _defect(sid, name, '%s: %s' % (rung, exc))
            found = None
        if not found:
            continue
        raw = found['raw']
        if intent == 'prep':
            from light_load import RULES
            raw *= RULES['warmup']['fractions'][0]
        kg = found.get('last_kg') if rung == 'own_history' and intent != 'prep' else None
        if kg and found.get('topped'):
            import load_space
            kg = load_space.space(db, sid, name, slot).raised(kg) or kg    # AHLT-110: the one raise rule
        if kg is None:
            kg = snap_down(rx, slot, db, sid, name, kind, raw)
        ceiling = found.get('sanity_ceiling')
        if kg and ceiling is not None and kg > ceiling + 1e-9:
            _defect(sid, name, 'snapped grid minimum exceeds per-limb ceiling')
            continue
        if kg:
            if kind == 'barbell':
                from light_load import plate_sizes
                found['warmup_plates'] = plate_sizes(db, sid, slot.get('lattice'))
            return dict(found, kg=kg, rung=rung)
    if own_only or 'grid_minimum' in skip:
        return None
    # The grid minimum is a synthetic self-anchor, never this lift's history.
    # With real related strength on record it is implausible: re-estimate
    # once on the wider reviewed cohort before falling back to it.
    related = _related_anchors(db, sid, reported)
    if related and not slot.get('reestimated'):
        wider = _pattern_prior(db, name, slot, any_pattern=True)
        if wider and wider != slot.get('estimate_prior'):
            _defect(sid, name, 'grid minimum implausible with related anchors; re-estimating on cohort ' + wider['cohort'])
            again = dict(slot, estimate_prior=wider, reestimated=True)
            return ladder(db, sid, rx, name, again, kind, display, skip, preferred, reported, intent, transfer, live)
    if related:
        _defect(sid, name, 'grid minimum implausible: related anchors exist but no reviewed ratio reaches this lift')
    kg = minimum(rx, slot, db, sid, name, kind)
    if not kg:
        return None
    # Grid minimum is a synthetic anchor on the target axis, not an exception
    # that transfers an unconverted load from another implement.
    lo, rir = _band(slot)
    anchor = dict(anchor=name, anchor_key=name, anchor_identity=resolve(name, slot=slot),
                  anchor_e1rm=kg * (1 + (lo + rir) / 30.0), grid_anchor=True)
    found = convert(db, sid, name, slot, anchor)
    if not found:
        return None
    snapped = snap_down(rx, slot, db, sid, name, kind, found['raw'])
    if not snapped or gate and snapped > min(gate) + 1e-9:
        _defect(sid, name, 'grid minimum exceeds per-limb ceiling')
        return None
    return dict(found, kg=snapped, rung='grid_minimum', implausible=bool(related))


def implement_default(db, sid, rx, name, slot, kind):
    """Last rung of a live start (owner 2026-12-11 08:01/08:02, AHLT-177): the
    lightest start of the lift's implement, read from light_load_rules
    gym_default.start_floor_kg (one place; never a gym equipment fact) and
    fitted onto the lift's own grid when one is known. The first logged
    total recalibrates (session_flow._observe_bar_load)."""
    from exercise_identity import resolve
    from light_load import RULES
    identity = resolve(name, slot=slot)
    floors = RULES['gym_default'].get('start_floor_kg') or {}
    equipment = identity.get('equipment')
    floor = floors.get(equipment)
    if floor is None:
        floor = floors.get({'barbell': 'barbell', 'dumbbell': 'dumbbell', 'stack': 'machine'}.get(kind))
    if not floor:
        return None
    import equipment_registry as ER
    bar = equipment in ER.FREE_BARS or equipment == 'trap_bar'
    kg = None
    if bar:
        try:
            kg = minimum(rx, slot, db, sid, name, kind)
        except Exception:  # noqa: BLE001 -- the offer stands without a known bar
            kg = None
    else:
        pts = _points(rx, slot, db, sid, name, floor)
        above = [p for p in pts if p >= floor - 1e-9]
        kg = min(above) if above else (max(pts) if pts else None)
    kg = float(kg or floor)
    return dict(kg=kg, raw=kg, rung='implement_default', anchor=name, anchor_key=name,
                anchor_identity=identity, target_identity=identity, start_floor=float(floor),
                empty_bar=bar)


def assist_default(db, sid, name, slot):
    """An assisted lift with no record opens on an assist start (AHLT-94):
    implement.assist_estimate (records or stated facts, else its default),
    fitted onto the machine's own counterweight pins, never 0 or None."""
    import implement
    from exercise_identity import resolve
    pins = []
    try:
        import load_space
        lattice, _ = load_space.resolve_lattice(slot, db, sid)
        pins = [float(p) for p in load_space.grid_pins(lattice) or [] if float(p) > 0]
    except Exception:  # noqa: BLE001 -- no machine grid: the estimate's own step
        pins = []
    found = implement.assist_estimate(db, name, slot, pins=pins)
    kg = float(found['kg'])
    identity = dict(resolve(name, slot=slot), load_form='assist')
    return dict(kg=kg, raw=kg, rung='implement_default', anchor=name, anchor_key=name,
                anchor_identity=identity, target_identity=identity, start_floor=kg,
                empty_bar=False, assist=True, assist_source=found.get('source'))


def live_start(db, sid, rx, name, slot, kind, display=None, preferred=None, transfer=False):
    """The one live-session start (AHLT-177): the ladder in live mode, then the
    implement default. A weighted lift never comes back without a load."""
    found = ladder(db, sid, rx, name, slot, kind, display=display, preferred=preferred,
                   transfer=transfer, live=True)
    if not found and (preferred or (slot or {}).get('stack_pending')):
        # The swap's own anchor (or the unread-stack mark) did not reach this
        # lift; the planned lift's other rungs (related ratio, family) still
        # may, ahead of the implement default -- the same start the in-session
        # estimate gave before AHLT-177, so a lift with squat history keeps
        # its working range. The photo ask stays a card line.
        found = ladder(db, sid, rx, name, {k: v for k, v in (slot or {}).items() if k != 'stack_pending'},
                       kind, display=display, transfer=transfer, live=True)
    if kind == 'assisted' and (found or {}).get('rung') != 'own_history':
        # Assist is a counterweight axis: an external-load rung (grid minimum,
        # family, ratio) would open on the HARDEST setting (AHLT-94).
        return assist_default(db, sid, name, dict(slot or {}, name=name))
    if found or kind == 'bodyweight':
        return found
    return implement_default(db, sid, rx, name, dict(slot or {}, name=name), kind)


def _related_anchors(db, sid, reported=None):
    """True when consult sets or logged regional anchor lifts exist."""
    import load_policy as LP
    from exercise_identity import resolve
    record = reported_weights(db) if reported is None else reported
    if record.get('sets'):
        return True
    for rows in LL.rules()['estimate']['anchors'].values():
        for row in rows:
            key = row['exercise']
            try:
                if LP.history(db, key, sid, {}, resolve(key)):
                    return True
            except (ValueError, TypeError, KeyError, sqlite3.Error):
                continue
    return False


def evidence(ent, found, display):
    """Persist the actual formula terms; all card readers use the same line."""
    rung = found['rung']
    ent.update(kg=float(found['kg']), est=True, start_rung=rung,
               start_formula=dict(found), estimate_confidence='estimate')
    if found.get('personal_ratio') is not None:
        ent.update(estimate_source='personal_ratio', personal_ratio=found['personal_ratio'],
                   source_old=found['anchor'])
    elif rung == 'own_history':
        ent.update(estimate_source='exercise_history:' + found['anchor'])
    elif rung == 'family':
        ent.update(estimate_source='same_family', source_old=found.get('anchor_key', found['anchor']),
                   source_kg=found.get('anchor_kg'), limb_factor=found['limb_factor'],
                   family=found.get('family'), family_basis=found.get('family_basis'))
    elif rung == 'related_ratio':
        ent.update(estimate_source='related_history:' + found['anchor'])
    else:
        ent.update(estimate_source=rung)
    return ent


def basis_line(ent):
    """The same approved, explicit reference on the table and set card."""
    from ui_labels import exercise_parts, lang
    formula = ent.get('start_formula')
    if not formula or (formula['rung'] == 'grid_minimum'
                       and ent.get('kind') in ('bodyweight', 'assisted')):
        return None
    if formula['rung'] == 'implement_default':
        return default_line(ent)
    ko = lang() == 'ko'
    line = _basis_line(ent)
    if formula['rung'] == 'grid_minimum':
        name = exercise_parts(formula['target_identity']['key'], execution=formula['target_identity'])['name']
        source = name + (' 최소 눈금' if ko else ' minimum loading')
    elif formula['rung'] == 'body_weight':
        source = '체중' if ko else 'measured body weight'
    else:
        source = exercise_parts(formula['anchor_key'], execution=formula['anchor_identity'])['name']
    if line.startswith(source + ' '):
        # The calculation already opens with the exercise: name it once.
        return ('참고: %s' if ko else 'Reference: %s') % line
    if ko:
        return '참고: %s 기준 · %s' % (source, line)
    return 'Reference: %s · %s' % (source, line)


def default_line(ent):
    """Owner-approved 2026-12-11 08:09: the reason first, then the start."""
    from ui_labels import i18n
    formula = ent['start_formula']
    kg = LL.kg_txt(ent.get('kg') or formula['kg'])
    if formula.get('empty_bar'):
        start = i18n('health.start.empty_bar', kg=kg)
    elif formula.get('assist'):
        from ui_labels import exercise_load
        start = exercise_load({'load_form': 'assist'}, ent.get('kg') or formula['kg'])
        return i18n('health.start.no_log_assist', start=start)
    elif formula['target_identity'].get('load_basis') == 'per_hand':
        start = i18n('health.impl.display.dumbbell', kg=kg)
    else:
        start = kg + 'kg'
    return i18n('health.start.no_log', start=start)


def _basis_line(ent):
    """Approved one-line calculation; no other card copy changes."""
    from ui_labels import exercise_parts, lang
    formula = ent.get('start_formula')
    if not formula:
        return None
    ko = lang() == 'ko'
    ramp = formula['rung'] in ESTIMATE_RUNGS
    target = formula['target_identity']
    label = ('한 손 ' if ko else 'per hand ') if target.get('load_basis') == 'per_hand' else (
        ('한쪽 ' if ko else 'per side ') if target.get('laterality') == 'unilateral' else '')
    if formula.get('anchor_kg') is not None and formula.get('anchor_reps') is not None:
        name = exercise_parts(formula['anchor_key'], execution=formula['anchor_identity'])['name']
        band = formula.get('target_band') or ent.get('rep_range') or [ent.get('reps') or 10] * 2
        reps = '%s-%s' % (band[0], band[-1])
        first = formula.get('unproven_band') or formula['rung'] != 'own_history'
        # AHLT-94 (owner 2026-12-11 13:30): an assist number reads as assist, so a smaller
        # one reads as harder. The words come from i18n; a non-assist line is unchanged.
        from ui_labels import i18n
        mark = lambda load, on: i18n('health.start.assist_load', load=load) if on else load
        a_kg = mark(LL.kg_txt(formula['anchor_kg']) + 'kg', 'anchor_effective_kg' in formula)
        t_on = ent.get('kind') == 'assisted' or ent.get('load_form') == 'assist'
        t_kg = mark(label + LL.kg_txt(ent['kg']) + 'kg', t_on)
        if ramp:
            if ko:
                return '%s %s × %s회 기준 → 처음 %s회라 %s부터 (추정)' % (
                    name, a_kg, formula['anchor_reps'], reps, t_kg)
            return '%s %s × %s reps → %s start (estimate)' % (
                name, a_kg, formula['anchor_reps'], t_kg)
        if ko:
            reason = ('처음 ' if first else '') + reps + '회라 '
            return '%s %s × %s회 기준 → %s%s부터' % (
                name, a_kg, formula['anchor_reps'], reason, t_kg)
        return '%s %s × %s reps → %s%s for %s reps' % (
            name, a_kg, formula['anchor_reps'],
            'first ' if first else '', t_kg, reps)
    if formula['rung'] == 'grid_minimum':
        anchor = ('최소 눈금 e1RM ' if ko else 'grid minimum e1RM ') + LL.kg_txt(
            round(formula['anchor_e1rm'], 2)) + 'kg'
        ratio = '1'
    elif formula['rung'] == 'body_weight':
        anchor = ('체중 ' if ko else 'body weight ') + LL.kg_txt(formula['body_weight']) + 'kg'
        ratio = LL.kg_txt(round(formula['standard'] * formula['ratio'], 2))
    else:
        name = exercise_parts(formula['anchor_key'], execution=formula['anchor_identity'])['name']
        equivalent_load = _backsolve(formula['anchor_e1rm'], ent)
        if formula.get('anchor_kg') is not None and abs(equivalent_load - formula['anchor_kg']) < 1e-6:
            anchor = name + ' ' + LL.kg_txt(formula['anchor_kg']) + 'kg'
        else:
            anchor = name + ' e1RM ' + LL.kg_txt(round(formula['anchor_e1rm'], 2)) + 'kg'
        ratio = LL.kg_txt(round(formula['ratio'], 2))
    if formula.get('personal_ratio') is not None:
        ratio = ('내 기록 비율 ' if ko else 'my logged ratio ') + ratio
    if ramp:
        return '%s × %s → %s%skg%s' % (anchor, ratio, label, LL.kg_txt(ent['kg']),
                                      '부터 (추정)' if ko else ' start (estimate)')
    return '%s × %s → %s%skg' % (anchor, ratio, label, LL.kg_txt(ent['kg']))
