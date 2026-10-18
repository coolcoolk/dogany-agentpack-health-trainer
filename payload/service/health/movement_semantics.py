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


def get(name):
    return dict(load().get(name) or {})


def compatible(name, machine_kind):
    return machine_kind in get(name).get('machine_compatibility', ())
