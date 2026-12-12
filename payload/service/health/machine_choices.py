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


def kind_name(k):
    """The kind's name in the user's language; no kind = the generic word."""
    import ui_labels
    return (ui_labels.i18n('health.machine_kind.%s' % (k or 'unknown'))
            or (copy()['kinds'][k]['ko'] if k else copy()['unknown_label']))


def label(machine):
    """Never expose an identifier as owner copy."""
    m = dict(machine)
    k = kind(m)
    raw = str(m.get('registered_label') or m.get('label') or '').strip()
    if not raw or re.search(r'[a-zA-Z0-9]+_[a-zA-Z0-9_]+', raw) or re.fullmatch(
            r'[0-9A-Z]{20,}', raw):
        return kind_name(k)
    return raw


def candidates(exercise, ranked, unstated_lines=False):
    """Preserve kit ranking, filter capabilities, return safe label copies."""
    from exercise_catalog import cached_identity
    registered = cached_identity(exercise) or {}
    out, seen = [], set()
    for machine, reason in ranked:
        m = dict(machine)
        if m.get('status', 'active') != 'active' or not m.get('ulid'):
            continue
        linked = (registered.get('source') == 'registered'
                  and registered.get('machine_ref') == m['ulid']
                  and exercise in (m.get('linked_exercises') or []))
        if m['ulid'] in seen or not (linked or movement_semantics.compatible(exercise, kind(m))):
            continue
        # A two-handle cable movement needs independently movable pulleys.
        if (kind(m) == 'cable_station'
                and movement_semantics.get(exercise).get('implement_count') == 2
                and m.get('cable_lines') != 'dual'
                and not (unstated_lines and not m.get('cable_lines'))):
            continue
        m['label'] = label(m)
        out.append((m, reason))
        seen.add(m['ulid'])
    return out


def choice(exercise, ranked, last=None):
    """Owner-facing question/options; unknown -> exactly one photo request."""
    matched_equipment = candidates(exercise, ranked)
    options = [(m['ulid'], m['label']) for m, _ in matched_equipment]
    from ui_labels import exercise_ko
    blocks = []
    from html import escape
    for m, _ in matched_equipment:
        body = [escape(m['label'])] + ['\u2022 ' + escape(exercise_ko(ex))
                 for ex in m.get('linked_exercises') or [exercise]]
        blocks.append('<blockquote expandable>' + '\n'.join(body) + '</blockquote>')
    details = '\n'.join(blocks)
    def question(text):
        return text + ('\n' + details if details else '')
    if len(options) == 1:
        # owner 2026-10-19 (R7): one known stack is THE stack -- silent, no question
        return dict(kind='single', ask='', options=options,
                    last=last if last and last[0] == options[0][0] else None)
    matched = next((p for p in options if last and p[0] == last[0]), None)
    if matched:
        options = [matched] + [p for p in options if p != matched]
        return dict(kind='confirm', ask=question(copy()['confirm'].format(label=matched[1])),
                    last=last, options=options)
    if options:
        key = 'pick_cable' if movement_semantics.get(exercise).get('equipment') == 'cable' else 'pick'
        return dict(kind='pick', ask=question(copy()[key]), last=None, options=options)
    return dict(kind='photo', ask=copy()['photo'], last=None, options=[])
