"""Pure movement-compatible machine choices at the pack/kit boundary."""
import json
import os
import re
from functools import lru_cache

import movement_semantics


@lru_cache(maxsize=1)
def copy():
    with open(os.path.join(os.path.dirname(__file__), 'machine_choices.json'),
              encoding='utf-8') as fh:
        return json.load(fh)


def kind(machine):
    """Use explicit capability first, then an unambiguous registered label.

    kit 062 stores no machine kind. Its loading_method='stack' is not evidence
    of a movement. Unknown/mixed labels require a photo; no fuzzy name menu.
    """
    m = dict(machine)
    kinds = copy()['kinds']
    explicit = m.get('machine_kind') or m.get('kind')
    if explicit:
        return explicit if explicit in kinds else None
    label = str(m.get('label') or '').strip().casefold()
    if label in kinds:
        return label
    found = {k for k, v in kinds.items()
             if label == v['ko'].casefold() or any(
                 re.search(r'(?<![a-z])' + re.escape(a.casefold()) + r'(?![a-z])',
                           label) for a in v['aliases'])}
    if len(found) == 1:
        return next(iter(found))
    if not found and m.get('cable_lines') in ('single', 'dual'):
        return 'cable_station'
    return None


def label(machine):
    """Never expose an identifier as owner copy."""
    m = dict(machine)
    k = kind(m)
    raw = str(m.get('label') or '').strip()
    if not raw or re.search(r'[a-zA-Z0-9]+_[a-zA-Z0-9_]+', raw) or re.fullmatch(
            r'[0-9A-Z]{20,}', raw):
        return copy()['kinds'][k]['ko'] if k else copy()['unknown_label']
    return raw


def candidates(exercise, ranked):
    """Preserve kit ranking, filter capabilities, return safe label copies."""
    out, seen = [], set()
    for machine, reason in ranked:
        m = dict(machine)
        if m.get('status', 'active') != 'active' or not m.get('ulid'):
            continue
        if m['ulid'] in seen or not movement_semantics.compatible(exercise, kind(m)):
            continue
        # A two-handle cable movement needs independently movable pulleys.
        if (kind(m) == 'cable_station'
                and movement_semantics.get(exercise).get('implement_count') == 2
                and m.get('cable_lines') != 'dual'):
            continue
        m['label'] = label(m)
        out.append((m, reason))
        seen.add(m['ulid'])
    return out


def choice(exercise, ranked, last=None):
    """Owner-facing question/options; unknown -> exactly one photo request."""
    options = [(m['ulid'], m['label']) for m, _ in candidates(exercise, ranked)]
    matched = next((p for p in options if last and p[0] == last[0]), None)
    if matched:
        options = [matched] + [p for p in options if p != matched]
        return dict(kind='confirm', ask=copy()['confirm'].format(label=matched[1]),
                    last=last, options=options)
    if options:
        key = 'pick_cable' if movement_semantics.get(exercise).get('equipment') == 'cable' else 'pick'
        return dict(kind='pick', ask=copy()[key], last=None, options=options)
    return dict(kind='photo', ask=copy()['photo'], last=None, options=[])
