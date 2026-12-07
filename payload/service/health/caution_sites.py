"""One semantic identity per caution site, independent of kit storage spelling.

Rule tables and warehouse benefits use ``plantar``. Keep an existing ledger
key as a storage reference when normalizing an item; never rename kit rows.
"""

ALIASES = {'plantar_fascia': 'plantar'}


def canonical(site):
    return ALIASES.get(site, site)


def parse_key(key):
    if not isinstance(key, str) or not key.startswith('injury_'):
        return None, None
    site = key[len('injury_'):]
    side = None
    if site[-2:] in ('_l', '_r'):
        site, side = site[:-2], site[-1]
    return canonical(site), side


def key(site, side=None):
    return 'injury_%s%s' % (canonical(site), '_' + side if side else '')


def key_variants(stored):
    """Canonical config first, then legacy spellings, for either input key."""
    site, side = parse_key(stored)
    if site is None:
        return [stored]
    suffix = '_' + side if side else ''
    return list(dict.fromkeys([key(site, side), stored] + [
        'injury_' + alias + suffix for alias, target in ALIASES.items()
        if target == site]))


def item(value):
    out = dict(value)
    site = value.get('site')
    out['site'] = canonical(site)
    if site != out['site']:
        out.setdefault('constraint_key', 'injury_%s%s' % (
            site, '_' + value['side'] if value.get('side') else ''))
    return out


def items(values):
    return [item(value) for value in values or ()]


def record_key(value):
    value = item(value)
    stored = value.get('constraint_key')
    if stored and parse_key(stored) == (canonical(value['site']), value.get('side')):
        return stored
    return key(value['site'], value.get('side'))


def normalize_state(state):
    """Normalize loaded state in memory; read-only callers never rewrite it."""
    if isinstance(state, dict):
        if isinstance(state.get('safety_items'), list):
            state['safety_items'] = items(state['safety_items'])
        if isinstance(state.get('care_ask'), dict):
            state['care_ask'] = item(state['care_ask'])
    return state
