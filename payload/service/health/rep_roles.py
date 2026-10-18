"""Owner-selected rep roles, independent of main/accessory priority roles.

Catalog ids identify variants; display labels and compound class never grant
membership. Unlisted slots retain their existing doses, including holds.
"""
import copy
import json
from pathlib import Path

RULES = json.loads(Path(__file__).with_name('rep_role_rules.json').read_text())
STRENGTH = RULES['strength']


def role_for(name):
    return (STRENGTH['role'] if name in STRENGTH['movement_ids']
            else RULES['default_role'])


def apply_slot(slot):
    """Apply the approved range and G19 floor; preserve stricter floors."""
    out = copy.deepcopy(slot)
    if role_for(out.get('name')) == 'STRENGTH':
        out['rep_range'] = list(STRENGTH['rep_range'])
        out['rir_floor'] = max(out.get('rir_floor') or 0, STRENGTH['rir_floor'])
    return out


def reconcile(program):
    """Pure regeneration proposal, including a field-level reviewable diff."""
    out = copy.deepcopy(program)
    changes = []
    for day, data in out.get('days', {}).items():
        for index, slot in enumerate(data.get('exercises', [])):
            updated = apply_slot(slot)
            for key in ('rep_range', 'rir_floor'):
                if updated.get(key) != slot.get(key):
                    changes.append(dict(day=day, exercise=slot['name'],
                                        field=key, before=slot.get(key),
                                        after=updated[key]))
            data['exercises'][index] = updated
    return out, changes


def active_strength_slot(slot):
    """A migrated strength prescription, not a historical hypertrophy card."""
    return (role_for(slot.get('name')) == 'STRENGTH'
            and slot.get('rep_range') == STRENGTH['rep_range'])
