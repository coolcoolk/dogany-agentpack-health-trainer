"""Explicit movement facts shared by catalogs, weight labels and machine picks.

No database writes or session state. Unknown capabilities fail closed; sharing
muscles, a load_type, or a pin grid does not make two machines interchangeable.
"""
import json
import os
from functools import lru_cache


@lru_cache(maxsize=1)
def load():
    with open(os.path.join(os.path.dirname(__file__),
                           'movement_semantics.json'), encoding='utf-8') as fh:
        return json.load(fh)['movements']


@lru_cache(maxsize=1)
def equipment_variants():
    with open(os.path.join(os.path.dirname(__file__), 'movement_semantics.json'), encoding='utf-8') as fh:
        return json.load(fh).get('equipment_variants', {})


def get(name):
    variant = equipment_variants().get(name)
    if not variant:
        return dict(load().get(name) or {})
    base = dict(load()[variant['base']])
    base.update({key: value for key, value in variant.items() if key not in ('base', 'identity')})
    base['identity'] = dict(base.get('identity') or {}, **variant.get('identity', {}))
    return base


def compatible(name, machine_kind):
    """The listed stations decide. A cable movement that lists none (or is known
    only to the exercise library, or by an alias) is done on a cable station."""
    from exercise_identity import resolve      # it imports this module
    facts = resolve(name)
    listed = (get(name) or get(facts.get('key'))).get('machine_compatibility')
    if listed:
        return machine_kind in listed
    return machine_kind == 'cable_station' and facts.get('equipment') == 'cable'


@lru_cache(maxsize=1)
def historical_variants():
    with open(os.path.join(os.path.dirname(__file__), 'movement_semantics.json'), encoding='utf-8') as fh:
        return json.load(fh).get('historical_variants', {})


def history_facts(name):
    """Explicit legacy identity only; never infer execution mode from prose."""
    rec = historical_variants().get(name)
    return dict(get(name), **rec) if rec else get(name)


def equipment_load_type(equipment, loading_method=None):
    """Loading is an equipment attribute; a support station has no load type.

    Keep the kit's storage enum (freeweight/machine/cable) at its adapter.
    This projection describes physical loading, including plate machines.
    """
    if equipment in ('barbell', 'ez_bar', 't_bar', 'trap_bar', 'dumbbell',
                     'kettlebell', 'medicine_ball'):
        return 'free_weight'
    if equipment == 'smith_machine' or loading_method == 'plate_loaded':
        return 'plate'
    if equipment in ('cable', 'machine', 'stack', 'selectorized', 'bodyweight_assist') or (
            equipment or '').endswith('_machine'):
        return 'pin' if loading_method in (None, 'stack', 'cable', 'assisted') else None
    return None
