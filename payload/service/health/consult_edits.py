"""Typed consultation amendments. The agent interprets words; code preserves scope.

No phrase matching, implicit replacements, durable preferences or invented cues.
Legacy custom facts remain readable; new names resolve through the shared catalog.
"""
import copy

from exercise_identity import ATTRIBUTES

SLOT_FIELDS = tuple(dict.fromkeys((*ATTRIBUTES, 'display_grip', 'setup_evidence',
                                  'owner_variant', 'custom_exercise')))


def validate_scope(state, payload):
    """Validate the agent's declared intent, never interpret the owner's words.

    Raw words require an explicit day scope, including [] for approval alone.
    A failed request remains open until one change covers its declared days.
    """
    planned = set(state.get('compose') or {})
    scope = payload.get('owner_edit_days')
    if 'owner_words' in payload:
        if not isinstance(payload['owner_words'], str) or scope is None:
            raise ValueError('owner_words requires owner_edit_days for the entire turn')
    if scope is not None and (not isinstance(scope, list)
            or any(not isinstance(d, str) for d in scope)
            or len(set(scope)) != len(scope)
            or set(scope) - planned):
        raise ValueError('owner_edit_days must list distinct planned days')
    changed = set()
    for key in ('edits', 'days', 'prep', 'cooldown'):
        part = payload.get(key)
        if part is not None:
            if not isinstance(part, dict):
                raise ValueError(key + ' must be a day map')
            changed.update(part)
    intent = payload.get('owner_intent') or {}
    if not isinstance(intent, dict) or set(intent) - changed:
        raise ValueError('every owner_intent day needs an applied edit')
    if scope is not None and set(scope) != changed:
        raise ValueError('apply every owner_edit_days entry in one change')
    # A malformed earlier request is diagnostic context, not a queue lock.
    # Validate this call on its own scope: an unrelated, well-shaped owner edit
    # must be able to land without first repairing the earlier request.
    if changed or scope:
        if payload.get('pick') != 'change':
            raise ValueError('apply owner edits with pick change before approval')


def prepare(state, payload, db):
    """Return a complete changed-day payload without rebuilding untouched lifts.

    add inserts after an explicitly named lift, or appends. replace/remove/variant
    require an exact existing target. Each operation is interpreted once, in order.
    """
    from exercise_catalog import resolve_name
    out = copy.deepcopy(payload)
    edits = out.pop('edits', None)
    if edits is None:
        return out
    if not isinstance(edits, dict) or out.get('days'):
        raise ValueError('use edits or complete days, never both')
    days, intents = {}, copy.deepcopy(out.get('owner_intent') or {})
    for day, operations in edits.items():
        if day not in state.get('compose', {}) or not isinstance(operations, list) or not operations:
            raise ValueError('edits require an existing day and operations')
        items = copy.deepcopy(state['compose'][day])
        named = []
        aliases = {e['name']: e['name'] for e in items}
        conflicts = []
        for op in operations:
            if not isinstance(op, dict) or set(op) - {'op', 'target', 'exercise', 'after'}:
                raise ValueError('invalid amendment fields')
            action = op.get('op')
            if action not in ('add', 'replace', 'remove', 'variant'):
                raise ValueError('unresolved amendment action')
            if action == 'add' and 'target' in op or action != 'add' and 'after' in op:
                raise ValueError('target belongs to replace/remove/variant; after belongs to add')
            requested_target = resolve_name(op.get('target'), db) or op.get('target')
            target = aliases.get(requested_target, requested_target)
            positions = [i for i, e in enumerate(items) if e['name'] == target]
            if action != 'add' and len(positions) != 1:
                raise ValueError('amendment target must identify one existing lift')
            if action == 'remove':
                if set(op) != {'op', 'target'}:
                    raise ValueError('remove takes only a target')
                removed = items.pop(positions[0])
                aliases.pop(requested_target, None)
                aliases.pop(removed['name'], None)
                continue
            ex = op.get('exercise')
            if not isinstance(ex, dict):
                raise ValueError('amendment requires an exercise object')
            if action == 'variant':
                if set(ex) - set(SLOT_FIELDS) - {'display', 'unilateral', 'tempo'}:
                    raise ValueError('variant may change identity facts, never the catalog ID')
                ex = dict(items[positions[0]], **copy.deepcopy(ex))
            elif not isinstance(ex.get('name'), str) or not ex['name']:
                raise ValueError('amendment requires an exercise ID')
            else:
                ex = copy.deepcopy(ex)
                ex['name'] = resolve_name(ex['name'], db) or ex['name']
            if action == 'add':
                if any(e['name'] == ex['name'] for e in items):
                    raise ValueError('add already exists; use variant for its identity facts')
                after = resolve_name(op.get('after'), db) or op.get('after')
                if after is None:
                    items.append(ex)
                else:
                    anchors = [i for i, e in enumerate(items) if e['name'] == after]
                    if len(anchors) != 1:
                        raise ValueError('after must identify one existing lift')
                    items.insert(anchors[0] + 1, ex)
            else:
                previous = items[positions[0]]['name']
                items[positions[0]] = ex
                if requested_target in aliases and aliases[requested_target] != requested_target:
                    conflicts.append(dict(kind='edit_conflict', day=day,
                        slot=requested_target, replaced=previous, applied=ex['name'],
                        resolution='later_edit_wins'))
                for original, current in list(aliases.items()):
                    if current == previous:
                        aliases[original] = ex['name']
                aliases[ex['name']] = ex['name']
            # A volunteered execution choice is evidence, not an old generated
            # unilateral marker. Preserve that distinction through publication
            # so reviewed_generated_slot cannot revert the owner's variant.
            if action == 'variant' and out.get('owner_words'):
                ex.setdefault('setup_evidence', ' '.join(out['owner_words'].split()))
            validate_identity(ex)
            named.append(ex['name'])
        days[day] = items
        intent = intents.setdefault(day, {})
        final_names = {e['name'] for e in items}
        intent['names'] = [n for n in dict.fromkeys(intent.get('names', []) + named)
                           if n in final_names]
        intent['owner_words'] = out.get('owner_words')
        if conflicts:
            out.setdefault('edit_conflicts', []).extend(conflicts)
    out.update(days=days, owner_intent=intents)
    return out


def facts(record):
    # Unknown technique stays unknown. No fabricated joint grades, cues or load.
    return dict(equipment=record['equipment'], pattern=None, movement=None,
                source='owner_defined')


def validate_identity(ex):
    from exercise_catalog import EQUIPMENT
    if ex.get('custom_exercise'):
        raise ValueError('resolve the exercise through the catalog before editing')
    enums = {'laterality': {'bilateral', 'unilateral', 'diagonal', 'alternating'},
             'load_form': {'assist', 'bodyweight', 'bodyweight_plus', 'external'},
             'load_basis': {'total', 'per_hand', 'per_side'},
             'equipment': EQUIPMENT}
    for key, allowed in enums.items():
        if key in ex and (not isinstance(ex[key], str) or ex[key] not in allowed):
            raise ValueError('unresolved identity fact: ' + key)
    for key in SLOT_FIELDS:
        value = ex.get(key)
        if value is None or key in ('custom_exercise', 'implement_count'):
            continue
        if not isinstance(value, str) or not value.strip() or any(c in value for c in '\r\n'):
            raise ValueError('identity text required: ' + key)
    if 'implement_count' in ex and (type(ex['implement_count']) is not int or ex['implement_count'] < 1):
        raise ValueError('positive implement count required')
