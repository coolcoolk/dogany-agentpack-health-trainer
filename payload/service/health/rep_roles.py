"""Owner-selected rep roles, independent of main/accessory priority roles.

Catalog ids identify variants; display labels and compound class never grant
membership. Unlisted slots retain their existing doses, including holds.
"""
import copy
import owner_choices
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
            explicit = owner_choices.dose(program, day, slot['name'])
            for key in ('rep_range', 'rir_floor'):
                if key in explicit:
                    updated[key] = copy.deepcopy(explicit[key])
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


# ---------------------------------------------------------------------------
# Owner 2026-11-01 "비슷한친구들 다 그렇게 정하라그랬잖아.. 그리고 유저 커스텀
# 가능하게는 해주고": every compound free-weight lift defaults to RIR 2-3, and
# a per-lift owner override persists outside program.yaml, so regeneration
# (program-rebalance / program-init / migration) can never erase it, and wins.
# Applied at prescription time (rx-calc calc_rx / flow lift_entry), never by
# rewriting the program, so the G19 resolver and apply_slot stay unchanged.
# ---------------------------------------------------------------------------
import os as _os

COMPOUND_RIR = RULES.get('compound_freeweight_rir') or {}
SET_COUNT = RULES.get('set_count') or {}
SKELETON = RULES.get('unknown_skeleton') or {}
OVERRIDES_FILE = '.rep-role-overrides.json'
_NAME_EQUIPMENT = (('ez_bar', 'ez_bar'), ('trap_bar', 'trap_bar'),
                   ('barbell', 'barbell'), ('dumbbell', 'dumbbell'),
                   ('kettlebell', 'kettlebell'), ('cable', 'cable'),
                   ('smith', 'smith_machine'), ('machine', 'machine'),
                   ('push_up', 'bodyweight'), ('pushup', 'bodyweight'),
                   ('pull_up', 'bodyweight'), ('pullup', 'bodyweight'),
                   ('pistol', 'bodyweight'), ('bodyweight', 'bodyweight'))


def _state_dir():
    return (_os.environ.get('LIFEKIT_HEALTH_STATE_DIR')
            or _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                             '..', '..', 'files', 'program'))


def overrides_path():
    return _os.path.join(_state_dir(), OVERRIDES_FILE)


def load_overrides():
    try:
        data = json.loads(Path(overrides_path()).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _valid_band(band):
    return (isinstance(band, (list, tuple)) and len(band) == 2
            and all(isinstance(x, int) and not isinstance(x, bool) for x in band)
            and 0 <= band[0] <= band[1] <= 5)


def set_override(name, rir=None, clear=False):
    """Persist (or clear) the owner's per-lift RIR band. Atomic replace."""
    data = load_overrides()
    if clear:
        data.pop(name, None)
    else:
        rir = [int(x) for x in rir]
        if not _valid_band(rir):
            raise ValueError('rir band must be [lo, hi] with 0 <= lo <= hi <= 5')
        data[name] = dict(rir=rir, by='owner')
    path = overrides_path()
    _os.makedirs(_os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    Path(tmp).write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + '\n')
    _os.replace(tmp, path)
    return data.get(name)


def owner_rir(name):
    band = (load_overrides().get(name) or {}).get('rir')
    return list(band) if _valid_band(band) else None


def _facts(name):
    try:
        import exercise_catalog as catalog
        key = catalog.resolve_name(name) or name
        return catalog.CATALOG.get(key) or catalog.CLOSE_GAPS.get(key) or {}
    except Exception:  # noqa: BLE001 -- a copied engine tree may not carry it
        return {}


def equipment_of(name, db_path=None):
    """Declared equipment (kit taxonomy, then catalog), else the id's own token."""
    eq = None
    if db_path:
        try:
            import implement
            eq = implement.taxonomy_equipment(db_path, name)
        except Exception:  # noqa: BLE001
            eq = None
    eq = eq or _facts(name).get('equipment')
    if not eq:
        try:
            import movement_semantics
            eq = (movement_semantics.get(name) or {}).get('equipment')
        except Exception:  # noqa: BLE001
            eq = None
    if eq:
        return eq
    low = (name or '').lower()
    return next((e for token, e in _NAME_EQUIPMENT if token in low), None)


def is_compound(name, movement_class=None):
    cls = _facts(name).get('rep_class')
    if cls:
        return cls == 'compound'
    return bool(movement_class and movement_class(name) == 'compound')


def compound_freeweight(name, db_path=None, movement_class=None):
    if not name or name in COMPOUND_RIR.get('excluded', ()):
        return False
    return (equipment_of(name, db_path) in COMPOUND_RIR.get('equipment', ())
            and is_compound(name, movement_class))


def rir_slot(slot, db_path=None, movement_class=None):
    """The slot as prescribed: owner override first, else the compound
    free-weight floor. Holds and slots with no rep band are returned as-is."""
    if not isinstance(slot, dict) or not slot.get('name'):
        return slot
    name = slot['name']
    if slot.get('isometric') or slot.get('rep_unit') in ('sec', 'seconds', 's'):
        return slot
    band = owner_rir(name)
    if band:
        # The owner's band is the target AND its own floor, so G19's shift
        # cannot move it: the owner's custom value wins.
        return dict(slot, rir_target=band, rir_floor=band[0], rir_source='owner_override')
    floor = COMPOUND_RIR.get('rir_floor')
    if floor is None or not compound_freeweight(name, db_path, movement_class):
        return slot
    try:
        current = int(slot.get('rir_floor')) if slot.get('rir_floor') is not None else None
    except (TypeError, ValueError):
        current = None
    if current is not None and current >= floor:
        return slot
    return dict(slot, rir_floor=floor, rir_source='compound_freeweight_default')


def swap_set_count(old_ent=None, owner_sets=None):
    """Item 23: owner's count, else the slot's count, else the role default."""
    for value in (owner_sets, (old_ent or {}).get('slot_sets'), (old_ent or {}).get('sets')):
        try:
            n = int(value)
        except (TypeError, ValueError):
            continue
        if n >= 1:
            return n
    return int(SET_COUNT.get('role_default') or 3)


def swap_dose(name, db_path, sid, program_days=None, movement_class=None):
    """A swapped-in lift's own sets and reps (owner 2026-12-05 "전부 새 종목
    것"): its last record, else its own program slot, else its default range.
    Returns (sets, rep_range, basis)."""
    default = apply_slot(skeleton_slot(name, movement_class, db_path))
    own = next((ex for day in (program_days or {}).values()
                for ex in (day or {}).get('exercises') or []
                if ex.get('name') == name and ex.get('rep_range')), None)
    base = own or default
    sets, rr = int(base.get('sets') or default['sets']), list(base['rep_range'])
    reps = _last_reps(name, db_path, sid)
    if not reps:
        return sets, rr, 'default'
    # Item 23: one recorded set is no set count to repeat.
    return (len(reps) if len(reps) > 1 else sets), [min(reps), max(reps)], 'history'


def _last_reps(name, db_path, sid):
    """Working reps of the latest earlier session that trained this execution."""
    if not db_path:
        return []
    import sqlite3
    from db_pool import connect_readonly
    from session_history import actual_predicate, working_predicate, exact_variant_predicate
    try:
        with connect_readonly(db_path) as cx:
            eligible = ' AND '.join((working_predicate(cx, 'ws'), actual_predicate(cx, 'ws'),
                                     exact_variant_predicate(cx, name, 'ws')))
            rows = cx.execute(
                'SELECT ws.session_id, ws.reps FROM workout_sets ws JOIN workouts w '
                'ON w.id=ws.session_id WHERE ws.exercise_name=? AND ' + eligible +
                ' AND ws.reps>0 AND w.id!=? ORDER BY w.date DESC, w.id DESC, ws.set_seq',
                (name, int(sid))).fetchall()
    except (sqlite3.Error, TypeError, ValueError):
        return []
    return [int(r[1]) for r in rows if r[0] == rows[0][0]]


def skeleton_slot(name, movement_class=None, db_path=None):
    """Item 25: the default skeleton for a lift no program slot names."""
    compound = is_compound(name, movement_class)
    rr = (SKELETON.get('rep_range') or {}).get('compound' if compound else 'isolation') or [8, 12]
    slot = dict(name=name, sets=int(SET_COUNT.get('role_default') or 3),
                rep_range=list(rr), target_reps=int(rr[-1]), skeleton=True)
    eq = equipment_of(name, db_path)
    if eq:
        slot['equipment'] = eq
    return slot


def _main(argv):
    """rep_roles.py rir set <lift> <lo> <hi> | rir clear <lift> | rir show"""
    if len(argv) >= 2 and argv[0] == 'rir':
        if argv[1] == 'show':
            print(json.dumps(load_overrides(), ensure_ascii=False, indent=2))
            return 0
        if argv[1] == 'set' and len(argv) == 5:
            print(json.dumps(set_override(argv[2], [argv[3], argv[4]]), ensure_ascii=False))
            return 0
        if argv[1] == 'clear' and len(argv) == 3:
            set_override(argv[2], clear=True)
            print('{}')
            return 0
    print(_main.__doc__)
    return 2


if __name__ == '__main__':
    import sys as _sys
    _sys.exit(_main(_sys.argv[1:]))
