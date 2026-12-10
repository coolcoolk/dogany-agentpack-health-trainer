"""Swap anchor selection and the shared, gated start-estimate conversion."""
import os
import e1rm_rx as E
import live_load as LL
import session_history
from ui_labels import i18n, exercise_ko


def _movement(name, db):
    """Declared family/laterality first (DB, semantics, catalog, registered
    identity); a lift with none gets the family ESTIMATED from its pattern and
    primary muscles (item 19, estimate_family) -- never from its name."""
    from movement_semantics import get
    from exercise_catalog import CATALOG, CLOSE_GAPS
    facts = get(name)
    catalog = CATALOG.get(name) or CLOSE_GAPS.get(name) or {}
    family, _equipment = LL._movement_equipment(db, name)
    family = (family or facts.get('movement') or catalog.get('movement')
              or (_declared_family(db, name) if db else None))
    if not family:
        family = (estimate_family(db, name) or {}).get('family')
    return family, facts.get('laterality')


# ---------------------------------------------------------------------------
# Item 19 (owner 2026-11-01: the button wall; a barbell curl WAS logged): a lift whose
# family is not declared gets one ESTIMATED from its pattern + primary
# muscles against the families the taxonomy already declares (shipped
# catalog, kit rows, registered identities). The answer is cached so the
# next surface reads it instead of re-deriving it. A unique match only: two
# families with the same pattern/muscles is no basis, and no basis is said.
# ---------------------------------------------------------------------------
def _declared_family(db, name):
    from movement_semantics import get
    from exercise_catalog import CATALOG, CLOSE_GAPS, cached_identity
    family, _equipment = LL._movement_equipment(db, name)
    rec = CATALOG.get(name) or CLOSE_GAPS.get(name) or cached_identity(name) or {}
    return family or get(name).get('movement') or rec.get('movement')


def _family_cache_path():
    import exercise_catalog as C
    import os
    return os.path.join(C._state_dir(), '.exercise-family-cache.json')


def _read_family_cache():
    import json
    try:
        with open(_family_cache_path(), encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_family_cache(data):
    import json
    import os
    path = _family_cache_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        pass


def _shape(db, name):
    """(pattern, frozenset(primary muscles), equipment) from the kit rows, the
    shipped catalog or a registered identity; (None, frozenset(), None)."""
    import exercise_catalog as C
    rec = C.CATALOG.get(name) or C.CLOSE_GAPS.get(name) or {}
    kit = C.kit_identity(db, name) if db else C.cached_identity(name)
    kit = kit or {}
    pattern = kit.get('pattern') or rec.get('pattern')
    muscles = kit.get('muscles') or rec.get('muscles') or {}
    equipment = kit.get('equipment') or rec.get('equipment')
    if not pattern or not muscles:
        # A catalog lift the shipped tables do not carry and the kit has not
        # registered yet still has reviewed library facts (AHLT-78): without
        # them no logged lift can seed its start weight.
        from exercise_warehouse import catalog_entry
        found = catalog_entry(str(name)) or {}
        pattern = pattern or found.get('pattern')
        muscles = muscles or found.get('muscles') or {}
        equipment = equipment or found.get('equipment')
    if not equipment:
        from movement_semantics import get
        equipment = get(name).get('equipment')
    return pattern, frozenset(m for m, r in muscles.items() if r == 'primary'), equipment


def estimate_family(db, name):
    """{family, basis, pattern, primary} for a lift with no declared family,
    from the unique declared family sharing its pattern and primary muscles.
    Cached in .exercise-family-cache.json. None when there is no unique basis."""
    cache = _read_family_cache()
    if name in cache:
        return dict(cache[name])
    pattern, primary, _eq = _shape(db, name)
    if not pattern or not primary:
        return None
    import exercise_catalog as C
    families = {}
    for table in (C.CATALOG, C.CLOSE_GAPS):
        for code, e in table.items():
            prim = frozenset(m for m, r in e['muscles'].items() if r == 'primary')
            if code != name and e['pattern'] == pattern and prim == primary:
                families.setdefault(e['movement'], []).append(code)
    for code, rec in C._read_cache().items():
        prim = frozenset(m for m, r in (rec.get('muscles') or {}).items() if r == 'primary')
        if code != name and rec.get('pattern') == pattern and prim == primary and rec.get('movement'):
            families.setdefault(rec['movement'], []).append(code)
    if len(families) != 1:
        return None
    family, peers = next(iter(families.items()))
    out = dict(family=family, basis='pattern+primary_muscles', pattern=pattern,
               primary=sorted(primary), peers=sorted(peers)[:5])
    cache[name] = out
    _write_family_cache(cache)
    return dict(out)


def _history_lifts(db, exclude):
    """Logged lifts with a weighted working set, newest session first."""
    import sqlite3
    try:
        conn = LL._db_connect(db)
        try:
            rows = conn.execute(
                "SELECT exercise_name, MAX(session_id) AS last FROM workout_sets "
                "WHERE set_seq >= 1 AND weight_kg > 0 AND reps > 0 AND exercise_name != ? "
                "GROUP BY exercise_name ORDER BY last DESC", (exclude,)).fetchall()
        finally:
            conn.close()
        return [r[0] for r in rows]
    except (sqlite3.Error, TypeError):
        return []


def _ratio(family, equipment):
    return ((LL.rules()['estimate'].get('ratios') or {}).get('%s/%s' % (family, equipment))
            or {}).get('ratio')


def family_transfer(db, sid, new, new_family, new_laterality, ent):
    """Compatibility entrypoint: the shared start formula owns conversion."""
    import start_estimate as SE
    return SE.family(db, sid, new, dict(ent, name=new)) if new_family else None


def _snap_down(rx, lat, raw):
    import load_space
    return load_space.floor_on(lat, raw)


@session_history.recorded_loading_only()
def apply(ent, old_ent, old, new, db, sid, machine, rx, slot, snap_nearest=False, program=None):
    """Swaps use the same anchor ladder, formula, grid and sanity gate."""
    import machine_capture
    import start_estimate as SE
    from exercise_identity import resolve
    old_identity = resolve(old, slot=old_ent)
    # slot is built for NEW; old identity must never become conversion target.
    target_slot = dict(slot)
    if ent.get('target_rir') is not None:
        target_slot['target_rir'] = ent['target_rir']
    new_identity = resolve(new, slot=target_slot)
    for key in ('equipment', 'laterality', 'load_form', 'load_basis', 'implement_count',
                'load_type', 'loading_method', 'posture', 'support_station'):
        if new_identity.get(key) is not None:
            ent[key] = new_identity[key]
    # A photo can pause the swap before conversion. Keep the prescribed
    # reps/RIR axis with its load so resuming does not invent a 10-rep anchor
    # and discount it as evidence distant from the real target band.
    anchor_fields = ('kg', 'est', 'reps', 'target_reps', 'rep_range', 'target_rir', 'rir_target',
                     'swap_origin')
    ent['swap_origin'] = dict(old=old, entry={k: old_ent[k] for k in anchor_fields if k in old_ent})
    if ent.get('provisional_start_say'):
        ov = LL.read_override(sid, new)
        if (ov.get('decision') == LL.DECISION_ESTIMATE
                and ov.get('by') == 'coach'
                and ov.get('weight_kg') == ent.get('kg')
                and ov.get('say') == ent['provisional_start_say']):
            # The photo replaces this exact entry estimate. Never let its
            # shared override overwrite the registered-grid result on refresh.
            try:
                os.unlink(LL.override_path(sid, new))
            except FileNotFoundError:
                pass
    for key in ('estimate', 'estimate_source', 'provisional_start_say',
                'personal_ratio', 'targets', 'start_formula',
                'start_rung', 'calibrating', 'projection_override', 'estimate_confidence'):
        ent.pop(key, None)
    ent.update(kg=None, est=False, swap_check=True, warmups=[])
    import load_space
    lat = load_space.space(db, sid, new, target_slot).lattice
    if machine_capture.stack_entry_pending(ent, db, sid, new, rx):
        # R-STACK-ASK-ON-SWAP-1116 (owner 2026-11-16 07:50): an unregistered
        # stack no longer pauses the swap. The same conversion gives the
        # estimate guide now; the resolved grid only shapes that estimate and
        # is never stored as the machine's pins. The photo re-applies this.
        load_space.attach_lattice(None, ent)
        if lat:
            load_space.attach_lattice(lat, target_slot)
    else:
        if new_identity.get('load_type') == 'pin':
            lat = load_space.card_lattice(ent)
        if lat:
            load_space.attach_lattice(lat, ent, target_slot)
    target_slot['stack_pending'] = bool(ent.get('stack_pending'))
    if snap_nearest:
        target_slot['snap_nearest'] = True
    old_machine = machine_capture.session_machine(db, sid, old)
    source = E.session_points(db, old, exclude_session_id=sid,
        machine=old_machine[0] if old_machine else None, target=old_identity)
    current = E.session_points(db, old,
        machine=old_machine[0] if old_machine else None, target=old_identity)
    top = next((p for p in current if p['session_id'] == sid), source[0] if source else None)
    import load_policy as LP
    robust = LP.history(db, old, sid, target_slot, old_identity)
    preferred = SE.history_anchor(old, old_identity, robust or top) if (robust or top) else None
    # A swap of a swap: an outgoing estimate is no evidence, so walk back to
    # the nearest lift of this chain that carried a prescribed load (AHLT-78).
    base_name, base_ent, base_identity = old, old_ent, old_identity
    while (base_ent.get('est') or not base_ent.get('kg')) and base_ent.get('swap_origin'):
        back = base_ent['swap_origin']
        base_name, base_ent = back['old'], back.get('entry') or {}
        base_identity = resolve(base_name, slot=base_ent)
    if preferred is None and base_ent.get('kg') and not base_ent.get('est'):
        # An explicit prescribed load remains an anchor; give it the slot's
        # reps/RIR axis, then run the SAME conversion (never copy its raw kg).
        reps, rir = SE._band(base_ent)
        kg = float(base_ent['kg'])
        preferred = SE.history_anchor(base_name, base_identity,
            dict(weight_kg=kg, e1rm=LL.set_e1rm(kg, reps, rir), reps=reps, rir=rir))
    target = E.session_points(db, new, exclude_session_id=sid,
                              machine=machine, target=new_identity)
    if preferred and source and target:
        preferred['personal_ratio'] = target[0]['e1rm'] / source[0]['e1rm']
    lighter = SE.lighter_variant(db, new, target_slot)
    if lighter:
        target_slot['estimate_prior'] = lighter
    planned = None
    if program:
        try:    # AHLT-166: a substitute with a log of its own opens as its planned slot would
            import flow_adapter
            planned = SE.planned_open(rx, program, db, sid, new,
                                      flow_adapter._session_date(db, sid), dose=target_slot)
        except Exception:  # noqa: BLE001 -- the ladder below still serves the swap
            planned = None
    own = session_history.own_latest(db, new, sid)
    if planned or own:     # the substitute's own log is the open; the ladder serves only a lift with none
        found = SE.own_found(db, sid, new, planned or dict(weight_kg=own['kg']))
    else:
        found = SE.ladder(db, sid, rx, new, target_slot, ent.get('kind'), preferred=preferred,
                          transfer=True)
    if not found:
        ent['estimate_source'] = 'no_basis'
        return
    if found['rung'] == 'own_history' and new_identity.get('load_type') == 'pin' and not own:
        # The converted record takes the nearest pin of whatever stack is
        # known, before a read as after it: rounding down handed back the old
        # record's own load under the new reps (AHLT-130).
        kg = SE.snap_down(rx, dict(target_slot, name=new, snap_nearest=True), db, sid,
                          new, ent.get('kind'), found['raw'])
        found = dict(found, kg=kg or found['kg'])
    if planned and planned.get('rep_range'):   # the planned slot's band, not the outgoing slot's
        ent['rep_range'] = [int(x) for x in planned['rep_range']]
    SE.evidence(ent, found, ent.get('display'))
    if planned and planned.get('target_reps'):
        ent['reps'] = int(planned['target_reps'])


def lines(ent):
    import start_estimate as SE
    basis = SE.basis_line(ent)
    if basis:
        return [i18n('health.swap.changed', name=ent['display']), basis, i18n('health.swap.ask')]
    src = ent['estimate_source']
    if src == 'personal_ratio':
        source = i18n('health.swap.personal_source', old=exercise_ko(ent['source_old']),
                      new=exercise_ko(ent['source_new']), ratio=LL.kg_txt(ent['personal_ratio']))
    elif src == 'same_family':
        source = i18n('health.swap.per_limb_source' if ent['limb_factor'] == 0.5
                      else 'health.swap.same_family_source',
                      name=exercise_ko(ent['source_old']), kg=LL.kg_txt(ent['source_kg']))
    elif src.startswith('related_history:'):
        estimate = ent['estimate']
        source = i18n('health.swap.related_source', name=estimate['anchor_disp'],
                      e1rm=LL.kg_txt(round(estimate['anchor_e1rm'])))
    elif src.startswith('exercise_history:'):
        source = i18n('health.swap.history_source', name=ent['display'])
    else:
        # Rungs 4-5 of start_estimate (body weight, grid minimum) have no
        # approved basis wording yet (open item): the weight is the card's own
        # line and buttons; the existing calibration ask follows.
        if (ent.get('kg') and src in ('body_weight', 'grid_minimum')
                and ent.get('kind') not in ('bodyweight', 'assisted')):
            return [i18n('health.swap.changed', name=ent['display']),
                    i18n('health.swap.ask')]
        return [i18n('health.swap.changed', name=ent['display'])]
    return [i18n('health.swap.changed', name=ent['display']),
            i18n('health.swap.weight', kg=LL.kg_txt(ent['kg']), source=source),
            i18n('health.swap.ask')]
