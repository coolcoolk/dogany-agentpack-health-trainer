"""Always estimate a start weight (owner 2026-11-01 12:42: estimate as far as possible).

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

First-record calibration: rungs 2-6 seed the warm-up ramp, never a working
weight or a ceiling. Barbell lifts start with the empty bar. Reps and RIR
determine whether each subsequent check goes up, goes down, or becomes working
set 1 at its actual load. Own-history unproven-band checks keep their policy.
"""
import json
import math
import sqlite3

import live_load as LL

CALIBRATE_RUNGS = ('family', 'related_ratio', 'strength_reference', 'body_weight', 'grid_minimum')
USABLE_RIR_MAX = 4  # owner 2026-11-11: exact <=4; censored 4+ stays a bound


# ---------------------------------------------------------------- grid
def _points(rx, slot, db, sid, name, center):
    try:
        return [p for p in LL.grid_points(rx, slot, db, sid, name, center) if p > 0]
    except Exception:  # noqa: BLE001
        return []


def _all_points(rx, slot, db, sid, name, center):
    """Grid points in a wide window around `center` (heavier steps included)."""
    pts = set(_points(rx, slot, db, sid, name, max(center, 0.01)))
    pts |= set(_points(rx, slot, db, sid, name, max(center, 1.0) * 3))
    return sorted(pts)


def minimum(rx, slot, db, sid, name, kind):
    """Rung 6: the smallest sensible loading on the lift's grid/stack."""
    import implement
    if kind == implement.BARBELL:
        lattice, _ = rx.resolve_lattice(dict(slot or {}, name=name), db, sid)
        if lattice and lattice.get('type') == 'points':
            return min(lattice['points']) if lattice.get('points') else None
        if lattice and lattice.get('base') is not None:
            return float(lattice['base'])
        from exercise_identity import resolve
        return float(LL.EMPTY_BAR_KG) if resolve(name, slot=slot).get('equipment') == 'barbell' else None
    pts = _points(rx, slot, db, sid, name, 0.01)
    return float(min(pts)) if pts else None


def snap_down(rx, slot, db, sid, name, kind, raw):
    """Snap down; below the first point falls through to the minimum rung."""
    if raw is None or not math.isfinite(raw) or raw <= 0:
        return None
    floor = minimum(rx, slot, db, sid, name, kind)
    pts = _points(rx, slot, db, sid, name, raw)
    under = [p for p in pts if p <= raw + 1e-9]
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


def _key(db, name, kind=None, slot=None):
    import swap_recommendation as SR
    from exercise_identity import resolve
    identity = resolve(name, slot=slot)
    fam, _ = SR._movement(identity['key'], db)
    _, primary, _ = SR._shape(db, identity['key'])
    eq = identity.get('equipment') or kind
    # The equipment entity stays specific; the reviewed prior is the existing
    # curl/machine loading class, shared by preacher stack resources.
    ratio_equipment = 'machine' if eq == 'preacher_curl_machine' else eq
    row = (LL.rules()['estimate'].get('ratios') or {}).get('%s/%s' % (fam, ratio_equipment))
    return fam, eq, primary, row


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
    table_ratio = (float(dest['ratio']) / float(src['ratio'])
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
    identity = resolve(name, slot=slot)
    import load_policy as LP
    point = LP.history(db, name, sid, slot, identity, machine=machine)
    return convert(db, sid, name, slot, history_anchor(name, identity, point),
                   first_time=False, gate=gate) if point else None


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
    # Match the related-history reader: the same posture is a closer
    # execution than today's record in another posture (seated vs standing).
    candidates.sort(key=lambda a: (bool(target.get('posture') and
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
            if not (primary & a_primary) and not lower_strength:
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


def related_ratio(db, sid, name, slot, kind=None, gate=None):
    return _history_candidates(db, sid, name, slot, family_only=False, gate=gate)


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
    if band in (None, '', 'lt1', 'under1') or exp in ('beginner', 'returner', 'first', 'returning'):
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
def ladder(db, sid, rx, name, slot, kind, display=None, skip=(), preferred=None, reported=None):
    """Rungs choose an anchor; convert() owns every numerical conversion."""
    from exercise_identity import resolve
    slot = dict(slot or {}, name=name)
    if not slot.get('target_rir') and hasattr(rx, 'resolve_prescribed_rir'):
        slot['target_rir'] = rx.resolve_prescribed_rir(slot, db)
    gate = []
    steps = (('own_history', lambda: own_history(db, sid, name, slot, gate)),
             ('family', lambda: family(db, sid, name, slot, preferred, gate)),
             ('related_ratio', lambda: related_ratio(db, sid, name, slot, kind, gate)),
             ('strength_reference', lambda: strength_reference(db, sid, name, slot, reported, gate)),
             ('body_weight', lambda: body_weight(db, sid, name, slot, kind, gate)))
    # Both latest sessions give a measured conversion for a swap, ahead of the
    # table prior (and ahead of simply replaying the substitute's old load).
    if preferred and preferred.get('personal_ratio') is not None:
        steps = (('family', lambda: convert(db, sid, name, slot, preferred, gate=gate)),) + steps
    from exercise_catalog import registered_plate_machine
    own_only = registered_plate_machine(name)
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
        kg = snap_down(rx, slot, db, sid, name, kind, found['raw'])
        ceiling = found.get('sanity_ceiling')
        if kg and ceiling is not None and kg > ceiling + 1e-9:
            _defect(sid, name, 'snapped grid minimum exceeds per-limb ceiling')
            continue
        if kg:
            return dict(found, kg=kg, rung=rung, calibrate=rung in CALIBRATE_RUNGS or bool(found.get('unproven_band')))
    if own_only or 'grid_minimum' in skip:
        return None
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
    return dict(found, kg=snapped, rung='grid_minimum', calibrate=True)


def evidence(ent, found, display):
    """Persist the actual formula terms; all card readers use the same line."""
    rung = found['rung']
    ent.update(kg=float(found['kg']), est=True, start_rung=rung,
               start_formula=dict(found), calibrating=found['calibrate'],
               estimate_confidence='calibration' if found['calibrate'] else 'check_set')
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
    """Approved one-line calculation; no other card copy changes."""
    from ui_labels import exercise_parts, lang
    formula = ent.get('start_formula')
    if not formula:
        return None
    ko = lang() == 'ko'
    ramp = formula['rung'] in CALIBRATE_RUNGS
    target = formula['target_identity']
    label = ('한 손 ' if ko else 'per hand ') if target.get('load_basis') == 'per_hand' else (
        ('한쪽 ' if ko else 'per side ') if target.get('laterality') == 'unilateral' else '')
    if formula.get('anchor_kg') is not None and formula.get('anchor_reps') is not None:
        name = exercise_parts(formula['anchor_key'], execution=formula['anchor_identity'])['name']
        band = formula.get('target_band') or ent.get('rep_range') or [ent.get('reps') or 10] * 2
        reps = '%s-%s' % (band[0], band[-1])
        first = formula.get('unproven_band') or formula['rung'] != 'own_history'
        if ramp:
            if ko:
                return '%s %skg × %s회 기준' % (name, LL.kg_txt(formula['anchor_kg']), formula['anchor_reps'])
            return '%s %skg × %s reps' % (name, LL.kg_txt(formula['anchor_kg']), formula['anchor_reps'])
        if ko:
            reason = ('처음 ' if first else '') + reps + '회라 '
            return '%s %skg × %s회 기준 → %s%s%skg부터' % (
                name, LL.kg_txt(formula['anchor_kg']), formula['anchor_reps'],
                reason, label, LL.kg_txt(ent['kg']))
        return '%s %skg × %s reps → %s%s%skg for %s reps' % (
            name, LL.kg_txt(formula['anchor_kg']), formula['anchor_reps'],
            'first ' if first else '', label, LL.kg_txt(ent['kg']), reps)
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
        return '%s × %s' % (anchor, ratio)
    return '%s × %s → %s%skg' % (anchor, ratio, label, LL.kg_txt(ent['kg']))


# ---------------------------------------------------------------- calibration
def first_record_ramp(ent):
    """A ratio/fallback seed is not a working target; named loads still win."""
    return bool(ent.get('calibrating')
                and (ent.get('start_formula') or {}).get('rung') in CALIBRATE_RUNGS
                and (ent.get('projection_override') or {}).get('by') != 'owner')


def calibration_result(ent, kg, reps, rir, lower_bound=False):
    """Classify a planned probe using implied reps at the slot's target RIR.

    This applies only before a working row exists. It never reclassifies a
    performed working set. Censored RIR can prove a climb, not a working load.
    """
    if rir is None or reps is None or not kg:
        return 'missing'
    censored = lower_bound or str(rir).endswith('+')
    reserve = float(str(rir).rstrip('+'))
    target = float((ent.get('target_rir') or [LL.rules()['band']['rir_default']])[-1])
    implied = LL.implied_reps(reps, reserve, target)
    lo, hi = LL.band(ent)
    if implied < lo and not censored:
        return 'down'
    if not censored and reserve <= USABLE_RIR_MAX and lo <= implied <= hi:
        return 'working'
    return 'up'


def ramp_set_kind(st, name, kg, reps, rir, lower_bound=False):
    """Resolve a first-record response before the writer allocates its lane."""
    ent = (st.get('plan') or {}).get(name) or {}
    if not first_record_ramp(ent) or any(r['kind'] == 'working' for r in st['logs'].get(name, [])):
        return None
    done = sum(r['kind'] == 'warmup' for r in st['logs'].get(name, []))
    rows = ent.get('warmups') or []
    current = rows[min(done, len(rows) - 1)] if rows else {}
    probe = current.get('check') or float(kg or 0) >= float((ent.get('start_formula') or {}).get('kg') or ent['kg'])
    if probe and calibration_result(ent, kg, reps, rir, lower_bound) == 'working':
        return 'working'
    return 'warmup'


def check_rows(ent, warmups=None):
    """First-record seeds start probes; own-history checks keep their ladder."""
    kg = float(ent['kg'])
    if first_record_ramp(ent):
        # Replace percentage warm-ups with the seed. Only a barbell has an
        # unloaded start; reuse the existing ladder when a large jump needs
        # intermediates. The seed remains on the actual loading grid.
        rows = []
        if ent.get('kind') == 'barbell' and ent.get('loading_method') != 'fixed':
            base = float(ent.get('bar_kg') or (ent.get('lattice') or {}).get('base') or LL.EMPTY_BAR_KG)
            kg = max(base, kg)
            rows = [dict(w) for w in (warmups or []) if base <= float(w.get('kg') or 0) < kg]
            from light_load import RULES as light_rules
            loaded = [w for w in rows if float(w['kg']) > base]
            # The bar replaces the first light rung. Keep intermediates only
            # when the loaded start is far enough away to retain a light rung
            # under the existing activation policy's first-load fraction.
            if loaded and float(loaded[0]['kg']) > kg * light_rules['warmup']['first_max_fraction']:
                rows = [w for w in rows if float(w['kg']) == base]
            if kg > base and not any(abs(float(w['kg']) - base) < 1e-9 for w in rows):
                rows.insert(0, dict(kg=base, reps=10))
        reps = max(10, int((ent.get('rep_range') or [ent.get('reps') or 10])[-1]))
        for i, row in enumerate(rows):
            row.update(reps=max(2, reps - i), seq=-(i + 1))
        rows.append(dict(kg=kg, reps=max(2, reps - len(rows)), check=True, seq=-(len(rows) + 1)))
        return rows
    if ent.get('kind') == 'barbell' and ent.get('loading_method') != 'fixed':
        step = float(LL.rules()['load_progression']['check']['easy_barbell_step_kg'])
        base = float(ent.get('bar_kg', LL.EMPTY_BAR_KG))
        kg = max(base, base + math.floor((kg - base + 1e-9) / step) * step)
    rows = [dict(w) for w in (warmups or [])
            if float(ent.get('bar_kg') or 0) <= float(w.get('kg') or 0) < kg - 1e-9]
    lo = int((ent.get('rep_range') or [ent.get('reps') or 10])[0])
    reps = min(lo, int(rows[-1]['reps'])) if rows else lo
    rows.append(dict(kg=kg, reps=reps, check=True))
    for i, r in enumerate(rows):
        r['seq'] = -(i + 1)
    return rows


def _finish_check(st, name, ent):
    """Persist the calibration on the same target surface as set-arm/table.

    This is a code decision from a warm-up, never an owner-named override or
    a working-set observation. Subsequent refreshes must retain this load.
    """
    import flow_adapter
    ent['reps'] = _band(ent)[0]
    ent.pop('targets', None)
    st['facts']['weights'].pop(name, None)
    override = dict(weight_kg=ent['kg'], reps=ent['reps'], by='coach', source='flow',
                    decision='calibration', reason='last_warmup_calibration',
                    reason_source='code', load_choice_required=True)
    flow_adapter._script('set-arm').write_override(st['sid'], name, override)
    ent.update(projection_override=override, external_weight=ent['kg'], load_from_seq=None)
    return 'calibrated'


def after_check(st, name, row=None, rx=None):
    """A warm-up/check row of a calibrating lift was logged. A usable RIR
    (<= USABLE_RIR_MAX) on the last check sets the working weight from that set
    and drops the rows still owed; otherwise, once every planned row is done,
    the next, heavier check set is added. Returns 'calibrated', 'next_check'
    or None (not calibrating / rows still owed)."""
    ent = (st.get('plan') or {}).get(name) or {}
    if not ent.get('calibrating'):
        return None
    warms = list(ent.get('warmups') or [])
    done = [r for r in st['logs'].get(name, []) if r.get('kind') == 'warmup']
    if not done:
        return None
    row = done[-1]
    # Only a check row can calibrate. Ordinary lighter ramps have no RIR row.
    index = len(done) - 1
    if index >= len(warms) or not warms[index].get('check'):
        return None
    env = st.get('env') or {}
    db = env.get('db')
    if rx is None:
        import flow_adapter
        rx = flow_adapter._script('rx-calc')
    slot = dict(name=name, loading_method=ent.get('loading_method'), lattice=ent.get('lattice'), rep_range=ent.get('rep_range'),
                reps=ent.get('reps'), target_rir=ent.get('target_rir'))
    kind = ent.get('kind')
    if not slot['lattice'] and ent.get('step'):
        # A flow entry can declare its reachable step without a lattice.
        # Preserve that grid when persisting calibration, just as decide()
        # does; the generic increment can otherwise write an unloadable kg.
        slot['lattice'] = dict(type='standard', step=float(ent['step']),
                               base=float(ent.get('base', 20 if kind == 'barbell' else 0)))
    kg, reps, rir = float(row.get('kg') or 0), int(row.get('reps') or 0), row.get('rir')
    if first_record_ramp(ent):
        return _after_ramp_check(st, name, ent, row, warms, done, slot, rx)
    censored = row.get('rir_is_lower_bound') or str(rir).endswith('+')
    rir = None if rir is None else int(str(rir).rstrip('+'))
    if rir is not None and not censored and rir <= USABLE_RIR_MAX and reps > 0 and kg > 0:
        raw = _backsolve(LL.set_e1rm(kg, reps, rir), slot)
        work = snap_down(rx, slot, db, st.get('sid'), name, kind, raw)
        ent.update(kg=float(work or kg), est=True, calibrating=False,
                   estimate_confidence='calibrated',
                   calibrated_from=dict(kg=kg, reps=reps, rir=rir))
        ent['warmups'] = warms[:len(done)]
        return _finish_check(st, name, ent)
    if len(done) < len(warms):
        return None
    last = max([kg] + [float(w.get('kg') or 0) for w in warms])
    pts = _all_points(rx, slot, db, st.get('sid'), name, last)
    if kind == 'barbell' and ent.get('loading_method') != 'fixed':
        coarse = LL.rules()['load_progression']['check']['easy_barbell_step_kg']
        pts = [p for p in pts if abs(p / coarse - round(p / coarse)) < 1e-9]
    heavier = [p for p in pts if p > last + 1e-9]
    if not heavier:
        ent.update(kg=min(float(ent['kg']),kg), calibrating=False, estimate_confidence='lower_bound',
                   calibrated_from=dict(kg=kg, reps=reps, rir=rir))
        return _finish_check(st, name, ent)
    ceiling = _backsolve(LL.set_e1rm(kg, reps, rir), slot)
    reach = [p for p in heavier if p <= ceiling + 1e-9]
    if not reach:
        # 4+ is a lower bound: hold the estimate when the next loadable point
        # exceeds measured capacity at the band floor and target RIR.
        ent.update(calibrating=False, estimate_confidence='lower_bound',
                   calibrated_from=dict(kg=kg, reps=reps, rir=rir))
        ent['kg'] = float(snap_down(rx, slot, db, st.get('sid'), name, kind,
                                    min(float(ent['kg']), ceiling,
                                        _backsolve(LL.set_e1rm(kg,reps,rir),slot))) or kg)
        return _finish_check(st, name, ent)
    nxt = min(reach)
    lo = int((ent.get('rep_range') or [ent.get('reps') or 10])[0])
    warms.append(dict(kg=float(nxt), reps=lo, check=True, seq=-(len(warms) + 1)))
    ent['warmups'] = warms
    ent['kg'] = float(nxt)
    return 'next_check'


def _after_ramp_check(st, name, ent, row, warms, done, slot, rx):
    """Keep probing on the reachable grid until an actual set fits the band."""
    kg, reps, rir = float(row['kg']), int(row['reps']), row.get('rir')
    result = calibration_result(ent, kg, reps, rir, row.get('rir_is_lower_bound'))
    if result == 'missing':
        ent['calibration_rir_pending'] = row.get('seq')
        return None
    ent.pop('calibration_rir_pending', None)
    db, sid = (st.get('env') or {}).get('db'), st['sid']
    pts = _all_points(rx, slot, db, sid, name, kg)
    region = (_key(db, name, slot=ent)[-1] or {}).get('region', 'upper')
    cfg = LL.rules()['calibration']
    if result == 'down':
        # The measured set, rather than the seed, owns the step-down.
        lower = [p for p in pts if p < kg - 1e-9]
        raw = _backsolve(LL.set_e1rm(kg, reps, int(str(rir).rstrip('+'))), slot)
        goal = min(raw, kg * (1 - cfg['step_down'][region][-1]))
        nxt = max((p for p in lower if p <= goal + 1e-9), default=min(lower) if lower else kg)
        next_reps = max(2, min(int(warms[-1]['reps']), int((slot.get('rep_range') or [reps])[0])))
    else:
        higher = [p for p in pts if p > kg + 1e-9]
        goal = kg * (1 + cfg['step_up'][region][-1])
        nxt = max((p for p in higher if p <= goal + 1e-9), default=min(higher) if higher else kg)
        next_reps = max(2, int(warms[-1]['reps']) - (nxt > kg))
    # At a grid edge keep the check lane open; an unmeasured seed cannot
    # become working just because no further pin is available.
    used = [int(w.get('seq') or 0) for w in warms]
    pending = dict(kg=float(nxt), reps=next_reps, check=True, seq=min([0] + used) - 1)
    ent['warmups'] = warms[:len(done)] + [pending]
    ent.update(kg=float(nxt))
    ent.pop('targets', None)
    return 'next_check'
