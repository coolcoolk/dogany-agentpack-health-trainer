"""Owner-quoted, open goal-item attributes; no placement schema or enums.

The agent records the meaning of the quote in an extensible JSON object.
`items` can relate any session sections with before/after, and `alternate`
can name any practice blocks. Unrecognised attributes survive unchanged.
No Korean keyword classifier and no power-specific placement default.
"""
import copy


def resolve(value, axes, labels):
    """Resolve exact, unambiguous display labels; persist only known axis keys."""
    out = {}
    for supplied, attrs in records(value).items():
        matches = {supplied} if supplied in axes else set(labels.get(supplied, ()))
        if len(matches) != 1:
            raise ValueError('unknown or ambiguous goal item %r; use axis key: %s'
                             % (supplied, ', '.join(sorted(axes))))
        axis = matches.pop()
        if axis in out and out[axis] != attrs:
            raise ValueError('conflicting attributes for goal item ' + axis)
        out[axis] = attrs
    return out


def records(value):
    if not isinstance(value, dict):
        raise ValueError('goal item attributes must be an object keyed by goal item')
    for axis, attrs in value.items():
        if not isinstance(axis, str) or not axis or not isinstance(attrs, dict):
            raise ValueError('each goal item needs an attribute object')
        if not all(isinstance(attrs.get(k), str) and attrs[k].strip()
                   for k in ('words', 'source')):
            raise ValueError('keep the exact owner words and their source')
    return copy.deepcopy(value)


def alternations(attrs):
    for record in attrs.values():
        group = record.get('alternate')
        if isinstance(group, list) and len(group) > 1 and all(isinstance(k, str) for k in group):
            yield list(dict.fromkeys(group))


def arrange(blocks, attrs):
    """Apply owner alternation after deterministic composition, never fill back."""
    result = copy.deepcopy(blocks)
    for index, found in enumerate(result.values()):
        omitted = []
        reserved_minutes = 0
        for group in alternations(attrs):
            # Only apply a group when all of its selected practices exist.
            # A blocked option (minutes=0) still exists: validation reports it.
            if not all(key in found for key in group):
                continue
            keep = group[index % len(group)]
            for key in group:
                if key != keep:
                    omitted.append(key)
                    reserved_minutes += found.pop(key).get('minutes', 0)
        if omitted:
            found['_owner_arrangement'] = dict(attributes=copy.deepcopy(attrs),
                                              index=index, omitted=omitted,
                                              reserved_minutes=reserved_minutes)
    return result


def alternated_out(key, found):
    note = found.get('_owner_arrangement') or {}
    if key not in note.get('omitted', []):
        return False
    for group in alternations(note.get('attributes') or {}):
        selected = group[note.get('index', 0) % len(group)]
        if key in group and key != selected and selected in found:
            return True
    return False


def _names(value):
    return [value] if isinstance(value, str) else value if isinstance(value, list) else []


def section_order(default, attrs):
    """Stable topological ordering of the owner's section relationships."""
    edges = {key: set() for key in default}
    for record in attrs.values():
        for item, properties in (record.get('items') or {}).items():
            if item not in edges or not isinstance(properties, dict):
                continue
            for earlier in _names(properties.get('after')):
                if earlier in edges:
                    edges[item].add(earlier)
            for later in _names(properties.get('before')):
                if later in edges:
                    edges[later].add(item)
    out = []
    while len(out) < len(default):
        available = [key for key in default if key not in out and edges[key] <= set(out)]
        if not available:
            raise ValueError('owner goal attributes contain contradictory session order')
        out.append(available[0])
    return out
