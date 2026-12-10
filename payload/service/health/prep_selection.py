"""Stable prep choice from warehouse claims and the user's scoped notes.

Ordinal claims are compared within one site or pattern, never summed as
effect sizes. Equipment filters belong to the caller; owning a tool adds
neither a score nor a preference.
"""


def avoided(benefits, code, sites=()):
    return any(n['drill'] == code and n['stance'] == 'avoid'
               and (n.get('site') is None or n['site'] in sites)
               for n in benefits.get('notes', ()))


def rank(benefits, candidates, axis, key, preferred=()):
    """Current candidates first on ties; explicit care preferences lead."""
    sites = (key,) if axis == 'sites' else ()
    preferred = set(preferred) | {
        n['drill'] for n in benefits.get('notes', ())
        if n['stance'] == 'prefer' and n.get('site') in (None, *sites)}
    pool = list(dict.fromkeys(c for c in candidates
                            if not avoided(benefits, c, sites)))

    def score(code):
        return (benefits['drills'].get(code, {}).get(axis, {})
                .get(key, {}).get('score', 0))

    return sorted(pool, key=lambda c: (c not in preferred, -score(c)))


def site_weights(profiles, intensity):
    """056 closes triage sites; remaining sites weigh 1 + their rung weight."""
    out = {}
    for site, profile in profiles.items():
        rung = intensity(profile)
        if rung['prep'] and not rung['triage']:
            out[site] = 1 + rung['factor']
    return out
