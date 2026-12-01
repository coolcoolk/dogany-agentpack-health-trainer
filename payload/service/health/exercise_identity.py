"""Read-time exercise identities. Catalog names and stored set keys stay intact.

The semantics registry owns reviewed defaults; explicit execution facts override
them. A variant ID describes technique and load basis, never a translated name
or a load amount. Family membership alone is never progression evidence.
"""
import hashlib
import json
from functools import lru_cache
from pathlib import Path

VERSION = 1
ATTRIBUTES = ('movement_key', 'equipment', 'grip', 'grip_width', 'attachment',
              'laterality', 'implement_count', 'posture', 'loading_method',
              'load_form', 'load_basis', 'machine_ref', 'setup_key')
OPTIONAL_ATTRIBUTES = ('support_station',)


@lru_cache(maxsize=1)
def registry():
    return json.loads(Path(__file__).with_name('movement_semantics.json').read_text())


_RESOLVED = {}


def _stamps():
    import os
    from exercise_catalog import cache_path
    from exercise_warehouse import library_path
    out = []
    for path in (cache_path(), str(library_path())):
        try:
            st = os.stat(path)
            out.append((st.st_mtime_ns, st.st_size))
        except OSError:
            out.append(None)
    from ui_labels import lang
    return (tuple(out), lang())


def resolve(name, *, slot=None, row=None, execution=None, equipment=None):
    """A bare name (the compose search asks it ~17k times at live scale) is
    memoised per process while the identity cache, the library and the
    language keep their stamps; any slot/row/execution detail is computed."""
    if slot or row or execution or not isinstance(name, str) or not (equipment is None or isinstance(equipment, str)):
        return _resolve(name, slot=slot, row=row, execution=execution, equipment=equipment)
    import copy
    stamp = _stamps()
    key = (name, equipment)
    hit = _RESOLVED.get(key)
    if hit is None or hit[0] != stamp:
        if len(_RESOLVED) > 4096:
            _RESOLVED.clear()
        hit = _RESOLVED[key] = (stamp, _resolve(name, equipment=equipment))
    return copy.deepcopy(hit[1])


def _resolve(name, *, slot=None, row=None, execution=None, equipment=None):
    from exercise_catalog import CATALOG, CLOSE_GAPS, cached_identity, resolve_name, named_axes
    from movement_semantics import history_facts, equipment_load_type
    from exercise_warehouse import catalog_entry
    from movement_catalog import MOVEMENTS
    known = registry()['movements']
    shipped = (name in known or name in registry().get('historical_variants', {})
               or name in CATALOG or name in CLOSE_GAPS or name in MOVEMENTS)
    registered = None if shipped else (cached_identity(name) or catalog_entry(name))
    # Custom and warehouse drills are in the movement name index too. Resolve
    # stored codes directly so building that index cannot recurse through the UI.
    key = name if shipped or registered and registered.get('code') == name else resolve_name(name) or name
    legacy = history_facts(key)
    canonical = legacy.get('canonical')
    if canonical:
        key = canonical
        facts = dict(history_facts(key), **legacy)
    else:
        facts = legacy
    catalog = CATALOG.get(key) or CLOSE_GAPS.get(key) or cached_identity(key) or catalog_entry(key) or {}
    defaults = facts.get('identity', {})
    out = dict(facts, **defaults)
    for attr in (*ATTRIBUTES, *OPTIONAL_ATTRIBUTES):
        if catalog.get(attr) is not None:
            out.setdefault(attr, catalog[attr])
    out.update(key=key, movement_key=defaults.get('movement_key', catalog.get('movement_key', key)),
               equipment=equipment or facts.get('equipment') or catalog.get('equipment'),
               provenance={'default': defaults.get('provenance', 'catalog')})
    if canonical:
        out['provenance']['alias'] = legacy.get('source', 'reviewed_legacy_alias')
    if not out.get('names') and catalog.get('ko'):
        out['names'] = {'ko': catalog['ko']}
    if catalog.get('prep_variant'):
        out.update(plain_drill=True, names={k: catalog[k] for k in ('ko', 'en') if catalog.get(k)})
    elif catalog.get('dose') and catalog.get('cue'):
        out.update(plain_drill=True, names={
            code: (catalog_entry(key, locale=code) or {}).get('display')
                  or catalog.get(code) or catalog['ko'] for code in ('ko', 'en')})
    slot, row, execution = dict(slot or {}), dict(row or {}), dict(execution or {})
    axes = named_axes(name)
    if axes.get('loading_method'):
        execution.setdefault('loading_method', axes['loading_method'])
        if axes.get('equipment') in ('barbell', 'ez_bar'):
            execution.setdefault('equipment', axes['equipment'])
    if slot.get('unilateral') and not slot.get('laterality'):
        slot['laterality'] = 'unilateral'
    for exception in registry().get('legacy_row_exceptions', []):
        if (row.get('id') in exception['set_ids'] and
                row.get('session_id') == exception['session_id'] and
                row.get('exercise_name') == exception['exercise_name']):
            out.update({k: v for k, v in exception.items()
                        if k not in ('set_ids', 'session_id', 'exercise_name', 'provenance')})
            out['provenance']['exception'] = exception['provenance']
    if 'grip_orientation' in defaults:
        out['grip'] = defaults['grip_orientation']
    eq = out.get('equipment')
    # Legacy assist keys describe the existing recorded convention. An explicit
    # bodyweight/bodyweight_plus execution always wins over that default.
    out['load_form'] = ('assist' if eq == 'bodyweight_assist' else
                        'bodyweight' if eq == 'bodyweight' else 'external')
    out['load_basis'] = 'per_hand' if eq == 'dumbbell' and facts.get('grip') != 'goblet' else 'total'
    for source, values in (('slot', slot), ('recorded_row', row), ('execution', execution)):
        for attr in (*ATTRIBUTES, *OPTIONAL_ATTRIBUTES, 'display_grip', 'setup_evidence', 'owner_variant', 'custom_exercise'):
            if values.get(attr) is not None or attr == 'display_grip' and attr in values:
                out[attr] = values[attr]
                out['provenance'][attr] = source
    custom = out.get('custom_exercise')
    if custom and not catalog.get('muscles'):
        out.update(names={'ko': custom['name']}, equipment=custom['equipment'],
                   source='owner_defined')
        out['provenance']['custom'] = 'owner_defined'
    if not any(values.get('load_form') is not None for values in (slot,row,execution)):
        eq = out.get('equipment')
        out['load_form'] = ('assist' if eq == 'bodyweight_assist' or slot.get('assisted') else
                            'bodyweight' if eq == 'bodyweight' else 'external')
    if not any(values.get('load_basis') is not None for values in (slot,row,execution)):
        shared = out.get('implement_count') == 1 and out.get('laterality') == 'bilateral'
        out['load_basis'] = (defaults.get('load_basis') if out.get('equipment') ==
            (facts.get('equipment') or catalog.get('equipment')) else None) or (
            'per_hand' if out.get('equipment') == 'dumbbell' and not shared else 'total')
    if out['load_form'] == 'bodyweight' and (row.get('weight_kg') or slot.get('weight_kg') or 0) > 0:
        out['load_form'] = 'bodyweight_plus'
    if out.get('owner_variant') and not out.get('setup_key'):
        # Preserve unresolved owner setup prose without equating its old load.
        out['setup_key'] = 'owner:' + hashlib.sha256(out['owner_variant'].strip().encode()).hexdigest()[:24]
    out['load_type'] = equipment_load_type(out.get('equipment'), out.get('loading_method'))
    semantic = {k: out.get(k) for k in ATTRIBUTES if k != 'setup_key' or out.get(k) is not None}
    # Existing receipts already imply the catalog's support. Adding its named
    # default must not invalidate that performed execution's stable ID.
    semantic.update({k: out[k] for k in OPTIONAL_ATTRIBUTES if out.get(k) is not None
                     and out[k] != defaults.get(k, catalog.get(k))})
    out['variant_id'] = 'health:v1:' + hashlib.sha256(
        json.dumps(semantic, sort_keys=True, ensure_ascii=True).encode()).hexdigest()[:24]
    out['registry_version'] = VERSION
    return out


def compatible(left, right):
    from movement_semantics import get
    def support(value, key):
        return value[key] if key in value else (get(value.get('key')).get('identity') or {}).get(key)
    return (all(left.get(k) == right.get(k) for k in ATTRIBUTES) and
            all(support(left, k) == support(right, k) for k in OPTIONAL_ATTRIBUTES))


def same_family(left, right):
    return left['movement_key'] == right['movement_key']
