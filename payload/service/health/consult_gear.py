"""Read known inventories for one combined consult confirmation.

An omitted tool stays unknown. Missing tools are collected at first need;
an existing partial inventory is never expanded into another full sweep.
"""
import json

import training_gear as gear


def snapshot(cx, api):
    location = api['place_key'](cx.st.get('place'))
    stored = gear.read(cx.db)['facts']
    tools = cx.st.get('tools') or {}
    lists = {'gym': (tools.get('place') or {}).get(location),
             'carry': tools.get('carry')}
    lists = {scope: values if isinstance(values, list) else None
             for scope, values in lists.items()}
    for kind, name, detail in api['_q'](cx.db,
            "SELECT kind,name,detail FROM ledger_resource WHERE status='active' "
            "AND kind IN ('env','equipment') ORDER BY id"):
        try:
            detail = json.loads(detail or '{}')
        except (ValueError, TypeError):
            continue
        if not isinstance(detail, dict):
            continue
        if kind == 'env' and name == location and isinstance(detail.get('equipment'), list):
            lists['gym'] = list(dict.fromkeys((lists['gym'] or []) + detail['equipment']))
        elif kind == 'equipment' and detail.get('carry') is True and gear.item(name):
            lists['carry'] = list(dict.fromkeys((lists['carry'] or []) + [name]))
    result = {}
    for scope, key in (('gym', location), ('carry', 'carry')):
        facts = {gear.item(value)['id']: {'answer': True}
                 for value in lists[scope] or [] if gear.item(value)}
        facts.update(stored.get(key, {}))
        known = {name: fact for name, fact in facts.items()
                 if gear.item(name) and fact.get('answer') is not None}
        if known:
            result[scope] = known
    return result


def lines(known, location, translate):
    groups = []
    for scope, order in (('gym', gear.GYM_TOOLS), ('carry', gear.CARRY_TOOLS)):
        facts = known.get(scope, {})
        names = []
        ids = list(dict.fromkeys(gear.item(value)['id'] for value in order))
        for name in ids + sorted(set(facts) - set(ids)):
            fact = facts.get(name, {})
            if fact.get('answer') is not True:
                continue
            inventory = fact.get('plate_inventory')
            if inventory:
                plates = ' / '.join(translate('health.plan.gear_card_plate_count',
                    kg=weight, n=count) for weight, count in inventory.items())
                label = translate('health.plan.gear_card_plates', plates=plates)
            else:
                label = translate('health.gear.item.' + name)
                if not label:
                    label = translate('health.exercise.equipment.' + name)
            names.append(translate('health.plan.gear_card_item', item=label))
        if names:
            groups.append(translate('health.plan.gear_card_' + scope)
                          + '\n' + '\n'.join(names))
    return '\n'.join(groups)


def card(known, location, translate):
    groups = lines(known, location, translate)
    return translate('health.plan.gear_card', groups='\n' + groups if groups else '')


def confirmation_pending(known, answers):
    return bool(known and not answers.get('known_confirmed')
                and (answers.get('known_open')
                     or not answers.get('gym') and not answers.get('carry')))


def stage(cx, known, api):
    location = api['place_key'](cx.st.get('place'))
    answers = cx.st.setdefault('gear_answers', {}).setdefault(location, {})
    if not confirmation_pending(known, answers):
        return None
    answers['known_open'] = True
    translate = api['UL'].i18n
    say = card(known, location, translate)
    return api['move']('ask', 'place:known_tools',
        say=say, approved_gear_card=say,
        choices=[api['choice']('keep', translate('health.plan.gear_same')),
                 api['choice']('change', translate('health.plan.gear_changed'))],
        answer={'stage': 'place', 'payload': {
            'known_tools': 'keep | change',
            'on_change': 'gear_changes for stated item changes; tools/carry_tools for an explicit whole-scope inventory; carry_plates for counts',
            'gear_changes': [{'scope': 'gym | carry', 'item': 'canonical gear id',
                              'present': 'boolean exactly matching the stated change',
                              'plates': 'optional plate weights and counts as typed'}]}},
        known_gear=known,
        interpretation='Show this card verbatim with only its two buttons. '
        'Reuse recorded gear and plate counts. On change preserve unrelated scopes '
        'and show the corrected card once. Never add an inventory question for a known scope.')


def apply(cx, records, payload, api):
    import copy
    before = copy.deepcopy(cx.st)
    pick = payload.get('known_tools', 'change')
    changes = [key for key in ('tools', 'carry_tools', 'carry_plates', 'gear_changes') if key in payload]
    if not records or pick not in ('keep', 'change') or len(changes) > 1 or pick == 'keep' and changes:
        raise api['Refused']('E-TOOLS\tknown_tools\tconfirm known equipment')
    if pick == 'change' and not changes:
        # The approved card stays open until the owner states what changed.
        # There is no second gear question or invented change screen.
        answers = cx.st.setdefault('gear_answers', {}).setdefault(
            api['place_key'](cx.st.get('place')), {})
        answers.pop('known_confirmed', None)
        answers['known_open'] = True
        return
    try:
        accept(cx, records, api)
        answers = cx.st['gear_answers'][api['place_key'](cx.st.get('place'))]
        if changes:
            if changes[0] == 'gear_changes':
                try:
                    gear.record_changes(cx.db, api['place_key'](cx.st.get('place')),
                                        payload['gear_changes'], cx.today)
                except ValueError as exc:
                    raise api['Refused']('E-TOOLS\tgear_changes\t' + str(exc))
                accept(cx, snapshot(cx, api), api)
            elif changes[0] == 'carry_plates':
                try:
                    gear.record_changes(cx.db, api['place_key'](cx.st.get('place')),
                        [dict(scope='carry', item='light_plates', present=True,
                              plates=payload['carry_plates'])], cx.today)
                except ValueError as exc:
                    raise api['Refused']('E-PLATES\tcarry_plates\t' + str(exc))
                accept(cx, snapshot(cx, api), api)
            else:
                answers.pop('carry' if changes[0] == 'carry_tools' else 'gym', None)
                api['apply_consult_tools'](cx, {k: v for k, v in payload.items() if k != 'known_tools'},
                                           correction=True)
                if changes[0] == 'tools' and not gear.read(cx.db)['facts'].get('carry'):
                    # A carry list held only in the session (no recorded
                    # answer) cannot consume the owner's carry question.
                    answers.pop('carry', None)
                    answers.pop('carry_plates_pending', None)
                    cx.st.get('tools', {}).pop('carry', None)
                    answers.pop('known_confirmed', None)
                    return
            answers.pop('known_confirmed', None)
            answers['known_open'] = True
    except api['Refused']:
        cx.st.clear()
        cx.st.update(before)
        raise


def accept(cx, known, api):
    location = api['place_key'](cx.st.get('place'))
    rec = cx.st.setdefault('tools', {})
    answers = cx.st.setdefault('gear_answers', {}).setdefault(location, {})
    for scope, facts in known.items():
        selected = [name for name, fact in facts.items() if fact['answer'] is True]
        if scope == 'carry':
            rec['carry'] = selected
            answers.pop('carry_plates_pending', None)
        else:
            rec.setdefault('place', {})[location] = selected
        answers[scope] = True
    answers.pop('known_open', None)
    answers['known_confirmed'] = True
    gear.normalize_tools(rec)
