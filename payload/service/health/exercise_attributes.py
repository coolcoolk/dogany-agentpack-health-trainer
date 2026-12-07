"""Exercise attribute leaves + contraction types for composition (data reader).

Owner 2026-11-16 07:34 / 10:51: the attribute classification feeds program
composition. Data lives in exercise_attributes.json (one row per placeable
exercise, each with a one-line basis and a basis grade); the 9-leaf
vocabulary and its groups live in live_load.json estimate.load_attributes
and are read from there, never restated here. No number lives in code: the
ranking weight is compose_rank_rules.json `attribute_fit` (default OFF).
stdlib only.
"""
import json
import time
from pathlib import Path

PATH = Path(__file__).with_name('exercise_attributes.json')
_CACHE = {}


def table():
    """The parsed data file (re-read when the file changes; read-only use)."""
    now = time.monotonic()
    if _CACHE.get('checked') is None or now - _CACHE['checked'] > 0.5:
        stamp = PATH.stat().st_mtime_ns
        if _CACHE.get('stamp') != stamp:
            _CACHE.update(stamp=stamp, doc=json.loads(PATH.read_text()))
        _CACHE['checked'] = now
    return _CACHE['doc']


def vocabulary():
    """(leaves, {group: [leaves]}) from live_load.json estimate.load_attributes."""
    import live_load
    spec = live_load.rules()['estimate'].get('load_attributes') or {}
    groups = {g: list(s.get('leaves') or ()) for g, s in (spec.get('groups') or {}).items()}
    return list(spec.get('vocabulary') or ()), groups


def row(name):
    return (table().get('exercises') or {}).get(name) or {}


def leaves(name):
    """The exercise's declared leaves; [] = not tagged (never guessed)."""
    return list(row(name).get('leaves') or ())


def contraction(name):
    """{muscle: [isometric|concentric|eccentric]} declared for the exercise."""
    return {m: list(t) for m, t in (row(name).get('contraction') or {}).items()}


def _expand(spec, groups):
    out = list(spec.get('leaves') or ())
    for group in spec.get('groups') or ():
        out.extend(groups.get(group) or ())
    return out


def goal_leaves(practice=(), features=(), goal_items=None):
    """Goal -> attribute leaves through `goal_map` (data).

    practice: the consult practice picks (breath_trunk, power, ...);
    features: typed goal features (size, functional, ...); goal_items:
    {axis: record} owner-sourced goal-item attributes, read only through the
    structured fields named in goal_map.goal_item_fields (an agent-recorded
    meaning, never a keyword match on the owner's words).
    Returns {leaf: [sources]} restricted to the vocabulary, ordered by it.
    """
    vocab, groups = vocabulary()
    gmap = table().get('goal_map') or {}
    found = {}

    def add(items, source):
        for leaf in items:
            if leaf in vocab:
                found.setdefault(leaf, [])
                if source not in found[leaf]:
                    found[leaf].append(source)

    for pick in practice or ():
        add(_expand((gmap.get('practice') or {}).get(pick) or {}, groups), 'practice:' + str(pick))
    for feature in features or ():
        add(_expand((gmap.get('goal_features') or {}).get(feature) or {}, groups), 'goal_feature:' + str(feature))
    fields = gmap.get('goal_item_fields') or {}
    for axis, record in sorted((goal_items or {}).items()):
        if not isinstance(record, dict):
            continue
        spec = dict(leaves=record.get(fields.get('leaves', 'attribute_leaves')) or (),
                    groups=record.get(fields.get('groups', 'attribute_groups')) or ())
        if all(isinstance(v, (list, tuple)) for v in spec.values()):
            add(_expand(spec, groups), 'goal_item:' + str(axis))
    return {leaf: found[leaf] for leaf in vocab if leaf in found}


def fit(name, wanted, rules):
    """(bonus, matched leaves) of an exercise against the goal leaves.

    rules = compose_rank_rules.json `attribute_fit`; bonus = score_per_leaf
    per matched leaf, capped at max_leaves leaves.
    """
    matched = [leaf for leaf in leaves(name) if leaf in (wanted or ())]
    if not matched:
        return 0, []
    cap = int(rules.get('max_leaves') or len(matched))
    return int(rules.get('score_per_leaf') or 0) * min(cap, len(matched)), matched


def weekly_contraction_sets(days):
    """Weekly sets per contraction type, from a program doc's days.

    days: {code: {'exercises': [{name, sets}]}} or {code: [{name, sets}]};
    each listed day counts once per week. A muscle with several types counts
    the slot's sets under each type. Returns {totals: {type: sets},
    muscles: {muscle: {type: sets}}, undeclared: [names]}.
    """
    totals, muscles, undeclared = {}, {}, []
    for day in (days or {}).values():
        items = day.get('exercises') if isinstance(day, dict) else day
        for ex in items or ():
            name, sets = ex.get('name'), int(ex.get('sets') or 0)
            con = contraction(name) if name else {}
            if not con:
                if name and name not in undeclared and not row(name).get('contraction_note'):
                    undeclared.append(name)
                continue
            for kind in sorted({k for types in con.values() for k in types}):
                totals[kind] = totals.get(kind, 0) + sets
            for muscle, types in con.items():
                bucket = muscles.setdefault(muscle, {})
                for kind in types:
                    bucket[kind] = bucket.get(kind, 0) + sets
    return dict(totals=totals, muscles=muscles, undeclared=undeclared)
