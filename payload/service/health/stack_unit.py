# -*- coding: utf-8 -*-
"""stack_unit.py -- which unit a weight stack is read in (AHLT-119).

A cable stack labelled in pounds (5, 12, 19 ... 103) shows its own number
with "lb" everywhere the owner reads a weight for it: card, table WT column,
weight buttons, the logged-set echo, the pin. Storage stays kg
(lb x 0.45359237); the progression math never sees the unit.

The unit belongs to the STACK, identified by its grid (the numbers printed
on it), not to the session or to the machine record: the kit reuses one record
when another stack is photographed in its place. Stored beside the program
state: the machine refs whose grid is a pound stack now, and the pound grids
ever stated, so the same stack is lb again when it comes back and any other
grid is kg. A stack with no entry is kg and renders exactly as before.
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
KG_PER_LB = 0.45359237
KG_DIGITS = 2                       # the decimals the load pipeline keeps
FILE = 'stack_units.json'
GRIDS = '_grids'                    # pound grids, as printed
LOADS = '_loads'                    # pound numbers said off those grids
LIFTED = '_lifted'                  # [session, exercise, kg] shown in lb


def _path():
    base = (os.environ.get('LIFEKIT_HEALTH_STATE_DIR')
            or os.path.join(HERE, '..', '..', 'files', 'program'))
    return os.path.join(base, FILE)


def normalize(raw):
    """'lb'/'lbs'/'pound(s)'/'파운드' -> 'lb'; anything else -> None (kg)."""
    t = str(raw or '').strip().lower().replace(' ', '')
    return 'lb' if t in ('lb', 'lbs', 'pound', 'pounds', '파운드', '파운') else None


def heard(raw):
    """The unit the owner actually named, 'lb' or 'kg'; None for neither."""
    if normalize(raw):
        return 'lb'
    t = str(raw or '').strip().lower().replace(' ', '')
    return 'kg' if t in ('kg', 'kgs', 'kilo', 'kilos', 'kilogram', 'kilograms',
                         '킬로', '킬로그램') else None


def _load():
    try:
        with open(_path(), encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def unit_of(machine):
    """'lb' for a machine stated as a pound stack, else None."""
    return 'lb' if machine and _load().get(str(machine)) == 'lb' else None


def _save(data):
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, sort_keys=True)
    os.replace(tmp, path)


def remember(machine, unit, grid=None):
    """Persist what was stated about the stack on `machine` (and its grid).
    Returns the unit now held (None = kg)."""
    if not machine:
        return None
    data = _load()
    grids = [g for g in data.get(GRIDS) or [] if g != grid]
    if normalize(unit) == 'lb':
        data[str(machine)] = 'lb'
        grids += [grid] if grid else []
    else:
        data.pop(str(machine), None)
    data.pop(GRIDS, None)
    if grids:
        data[GRIDS] = grids
    _save(data)
    return unit_of(machine)


def release(machine):
    """Another stack now stands on this record: it is no longer a pound one.
    The pound grid itself stays known."""
    data = _load()
    if data.pop(str(machine), None) is not None:
        _save(data)


def printed(values):
    """The numbers a pound stack shows, handed as printed or as stored kg."""
    values = sorted(float(v) for v in values)
    if values and is_converted(values):
        return [round(v / KG_PER_LB * 2) / 2 for v in values]
    return values


def _nearest(kg, pins=None, step=None):
    """The stack's own number (lb) nearest a stored load."""
    import load_space
    return load_space.nearest_pin(kg / KG_PER_LB, pins, step)


def read_lb(session_id, exercise, kg, lattice=None, on_this_stack=False):
    """The number the user reads for a load on a pound stack: its own pound
    number, else the nearest one the stack (`lattice`) prints. A printed number
    stored as kg for a set done `on_this_stack` was that number (a misread)."""
    kg = shown_kg(session_id, exercise, float(kg))
    if kg and not lb_value(kg):
        lattice = lattice or {}
        pins = lattice.get('points') or ([lattice['step']] if lattice.get('step') else [])
        if pins and is_converted(pins):
            numbers = printed(pins)
            points = lattice.get('points')
            import load_space
            if on_this_stack and load_space.on_pins(
                    abs(kg), numbers if points else None, numbers[0]):
                return int(round(abs(kg)))
            kg = _stored(_nearest(abs(kg), numbers if points else None,
                                  numbers[0]))
    return lb_num(abs(kg))


def mark_lifted(session_id, exercise, loads, pins=None, step=None):
    """Sets done on this stack before it was known as pounds keep their stored
    kg and are shown as its nearest printed number (AHLT-128). `pins` or
    `step` are the stack's own numbers, in lb."""
    marks = [[str(session_id), exercise, float(kg),
              float(_nearest(float(kg), pins, step))] for kg in loads]
    data = _load()
    held = data.get(LIFTED) or []
    kept = [m for m in held if m[:3] not in [n[:3] for n in marks]] + marks
    if marks and kept != held:
        data[LIFTED] = kept
        _save(data)


def unmark_lifted(session_id, exercise):
    """The stack was stated to be kg after all."""
    data = _load()
    kept = [m for m in data.get(LIFTED) or [] if m[:2] != [str(session_id), exercise]]
    if kept != (data.get(LIFTED) or []):
        data[LIFTED] = kept
        _save(data)


def shown_kg(session_id, exercise, kg):
    """The load a logged set is SHOWN as: for display only, never for storage
    or arithmetic."""
    if kg is None:
        return kg
    for mark in _load().get(LIFTED) or []:
        if mark[:3] == [str(session_id), exercise, float(kg)]:
            return _stored(mark[3])
    return kg


def grid_key(points=None, step=None):
    """One stack's identity: its printed pins, else its printed step."""
    values = list(points or []) or ([step] if step else [])
    if not values:
        return None
    return '%s:%s' % ('points' if points else 'step',
                      ','.join('%g' % v for v in printed(values)))


def is_pound_grid(points=None, step=None):
    return grid_key(points, step) in (_load().get(GRIDS) or [])


def lb_to_kg(lb):
    """THE stored kg of a pound number: one value on every write path, at the
    load pipeline's own precision, so it never compares unequal to itself."""
    _note_load(float(lb))
    return _stored(lb)


def _stored(lb):
    return round(float(lb) * KG_PER_LB, KG_DIGITS)


def _note_load(lb):
    """A load said off the pins (add-on, no grid read) is still a pound one."""
    data = _load()
    if 'lb' in data.values() and not _on_pound_grid(abs(lb)):
        data[LOADS] = sorted(set(data.get(LOADS) or []) | {abs(lb)})
        _save(data)


def canonical(kg):
    """`kg` as the stored value of its pound number; any other load as given."""
    if not lb_value(kg):
        return kg
    return _stored(round(float(kg) / KG_PER_LB * 2) / 2)


def grid_point(kg):
    """One generated point of a pound lift's grid as its stored value."""
    if not is_converted([kg]):
        return kg
    return _stored(round(kg / KG_PER_LB * 2) / 2)


def step_kg(values):
    """A pound stack's step in kg, unrounded enough for its multiples."""
    return round(printed(values)[0] * KG_PER_LB, 4)


def is_converted(values):
    """True when every value already is a pound pin held in kg (it reads
    back as a whole or half pound), False for numbers copied off the stack."""
    return all(abs(v / KG_PER_LB * 2 - round(v / KG_PER_LB * 2)) <= 0.03
               for v in map(float, values))


_LB_LABEL = re.compile(r'\d\s*(?:lb|lbs|파운드)(?![A-Za-z])', re.I)


def stated_by_label(db_path, machine, points):
    """'lb' when the machine's own record says its stack is in pounds (its
    label, as the owner named it: '... 5-103lb') AND its stored pins are
    exactly those pounds in kg; else None. Nothing else is read as pounds
    (AHLT-94 r3: a stack registered that way before AHLT-119 showed 5.44kg)."""
    if not (machine and db_path and points) or not is_converted(points):
        return None
    try:
        import sqlite3
        with sqlite3.connect('file:%s?mode=ro' % db_path, uri=True) as conn:
            row = conn.execute('SELECT label FROM ax_machine WHERE ulid=?',
                               (str(machine),)).fetchone()
    except Exception:  # noqa: BLE001 -- unreadable record: kg, as before
        return None
    return 'lb' if row and _LB_LABEL.search(str(row[0] or '')) else None


def adopt_label(db_path, machine, points):
    """The unit of `machine`, holding a pound stack its record states
    (stated_by_label) the way a said 'lb' is held. Returns 'lb' or None."""
    held = unit_of(machine)
    if held or not stated_by_label(db_path, machine, points):
        return held
    return remember(machine, 'lb', grid_key(points=points))


def cli_kg(raw):
    """A command-line weight as stored kg: '47lb' converts, a bare number or
    'kg' is kg (the code's own commands pass kg)."""
    text = str(raw).strip().lower()
    if text.endswith('lb'):
        return lb_to_kg(text[:-2])
    return canonical(float(text[:-2] if text.endswith('kg') else text))


def from_lb_key(values):
    """An agent's {"lb": 47, ...} as the {"kg": ...} the code reads."""
    if not isinstance(values, dict) or 'lb' not in values or 'kg' in values:
        if isinstance(values, dict) and isinstance(values.get('kg'), (int, float)):
            return dict(values, kg=canonical(values['kg']))
        return values
    out = {k: v for k, v in values.items() if k != 'lb'}
    out['kg'] = lb_to_kg(values['lb'])
    return out


def pins_to_kg(values):
    """A pound stack's pins as stored kg. Takes the printed numbers (5, 12,
    19) or the same pins already in kg; the caller never converts."""
    values = [float(v) for v in values]
    if is_converted(values):
        values = [round(v / KG_PER_LB * 2) / 2 for v in values]
    return [_stored(v) for v in values]


def unit_for(db_path, session_id, exercise):
    """The unit of the stack this exercise is on in this session: 'lb' or
    None. Any lookup trouble reads as kg -- a render must never fail on it."""
    try:
        if not any_pound():
            return None
        import session_flow
        ent = ((session_flow.load(session_id) or {}).get('plan') or {}).get(exercise) or {}
        if ent.get('weight_unit') == 'lb':
            return 'lb'
    except Exception:  # noqa: BLE001
        pass
    try:
        import machine_capture as MC
        hit = MC.machine_for(db_path, session_id, exercise) if db_path else None
        return unit_of(hit[0]) if hit else None
    except Exception:  # noqa: BLE001
        return None


_KG = re.compile(r'(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?:([-\u2013])(\d+(?:\.\d+)?))?\s?kg(?![A-Za-z])')


def any_pound():
    """False on an install that never named a pound stack: no lookups."""
    return 'lb' in _load().values()


def to_lb(text):
    """Every `<n>kg` (or `<a>-<b>kg`) in copy about a pound stack, as lb."""
    def one(raw):
        return lb_num(float(raw.replace(',', '')))

    def repl(m):
        head = '{:,}'.format(one(m[1])) if ',' in m[1] else str(one(m[1]))
        return head + ('%s%d' % (m[2], one(m[3])) if m[3] else '') + 'lb'
    return _KG.sub(repl, text) if isinstance(text, str) else text


def lift_copy(text, db_path, session_id, exercise):
    """A kg-template sentence about ONE lift, in that stack's display unit."""
    return to_lb(text) if unit_for(db_path, session_id, exercise) == 'lb' else text


def lb_value(kg):
    """True for a stored load that is a pound-stack number: the mark each set
    carries of the stack it was done on, whatever stack stands there now.
    Pound numbers are stored as lb_to_kg (47 lb -> 21.32), which counts for a
    number on a pound grid that was named, or said in pounds. Otherwise a
    quarter-kg load is a kg stack's own. An install that never named a pound
    stack has none."""
    if kg is None:
        return False
    kg = abs(float(kg))
    half = round(kg / KG_PER_LB * 2) / 2
    if half and abs(kg - _stored(half)) < 1e-9 and _on_pound_grid(half):
        return True
    if abs(kg * 4 - round(kg * 4)) < 1e-9:
        return False
    return abs(kg - half * KG_PER_LB) <= 0.001 and os.path.exists(_path())


def _on_pound_grid(lb):
    data = _load()
    if lb in (data.get(LOADS) or []):
        return True
    for key in data.get(GRIDS) or []:
        kind, _, values = key.partition(':')
        values = [float(v) for v in values.split(',')]
        import load_space
        if load_space.on_pins(lb, values if kind == 'points' else None, values[0]):
            return True
    return False


def kg_text(kg):
    """A load that was lifted, in its own stack's numbers."""
    return '%dlb' % lb_num(kg) if lb_value(kg) else '%gkg' % float(kg)


def lb_num(kg):
    """kg held in storage -> the whole pounds the stack shows."""
    return int(round(float(kg) / KG_PER_LB))
