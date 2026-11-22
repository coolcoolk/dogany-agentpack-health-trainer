"""Shared physical order for generated, owner-added and legacy prep data."""
import copy
from functools import lru_cache
import json
from pathlib import Path


def is_general_prep(item):
    return (item.get('live_slot') is None and item.get('card_slot') is None
            and item.get('phase', 'mat_prep') == 'mat_prep')


def dedupe_lift_primers(items):
    """A declared lift primer owns its exercise identity over opening prep."""
    from movement_catalog import drill_identity
    bound = {drill_identity(d['code']) for d in items
             if d.get('phase') == 'immediate_primer'
             and (d.get('live_slot') is not None or d.get('card_slot') is not None)}
    return [d for d in items if not (is_general_prep(d)
            and drill_identity(d['code']) in bound)]


def merge_flow_items(items, flow):
    """Merge flow and general prep once per identity, easiest mat drill first.

    Lift-bound and conditional primers stay outside the general block. Keep
    an owner's prescription when it also occurs in the flow, including its
    expanded sets; a repeated set is not a repeated exercise prescription.
    """
    from movement_catalog import drill_identity
    groups = {}
    for item in items:
        if not is_general_prep(item):
            continue
        identity = drill_identity(item['code'])
        group = groups.setdefault(identity, [])
        if not group:
            group.append(item)
        elif item.get('owner_added') and not group[0].get('owner_added'):
            groups[identity] = [item]
        elif (item['code'] == group[0]['code']
              and item.get('set_index', 1) > group[-1].get('set_index', 1)):
            group.append(item)
    # The saved rows own order; flow metadata never supplies a competing order.
    order = list(groups)
    general = order_mat_items([item for k in order for item in groups.get(k, [])])
    # Session prep precedes lift-specific entries; their bindings and order
    # are retained, so they still run immediately before their own lift.
    return general + [item for item in items if not is_general_prep(item)]


def mobility_flow(prep, day):
    blocks = (prep.get('days') or {}).get(day)
    flow = blocks.get('mobility_flow') if isinstance(blocks, dict) else None
    return flow if isinstance(flow, dict) and isinstance(flow.get('drills'), list) else {}


@lru_cache(maxsize=1)
def _drill_equipment():
    rules = json.loads(Path(__file__).with_name('compose_rank_rules.json').read_text())
    return rules['caution_policy']['drill_equipment']


def ranked_mat_item(item, catalog=None):
    """Every general mat drill, including custom drills, needs a judgment."""
    if not isinstance(item, dict) or not is_general_prep(item):
        return False
    entry = (catalog or {}).get(item.get('code')) or {}
    entry = entry if isinstance(entry, dict) else {}
    zone = item.get('zone', entry.get('zone'))
    if zone is None:
        equipment = _drill_equipment().get(item.get('code'))
        zone = 'equipment' if equipment in ('machine', 'cable', 'rack', 'bench', 'barbell') else 'mat'
    return zone == 'mat'


def assigned_difficulty(item):
    value = item.get('difficulty')
    basis = item.get('difficulty_basis')
    return (type(value) is int and value > 0 and isinstance(basis, str)
            and bool(basis.strip()) and len(basis.splitlines()) == 1)


def needs_recomposition(items, catalog=None):
    return any(not assigned_difficulty(d) for d in items if ranked_mat_item(d, catalog))


def order_mat_items(items, catalog=None):
    """Sort only by composed values; legacy/incomplete data retains saved order."""
    if needs_recomposition(items, catalog):
        return list(items)
    mats = iter(sorted((d for d in items if ranked_mat_item(d, catalog)),
                       key=lambda d: d['difficulty']))
    return [next(mats) if ranked_mat_item(d, catalog) else d for d in items]


def insert_mat_item(items, item, catalog=None):
    """Insert by the agent's judgment; final validation rejects missing values."""
    out = list(items)
    position = len(out)
    if ranked_mat_item(item, catalog) and assigned_difficulty(item):
        position = next((i for i, other in enumerate(out)
                         if ranked_mat_item(other, catalog) and assigned_difficulty(other)
                         and other['difficulty'] > item['difficulty']), position)
    out.insert(position, item)
    return out


def validate_mat_order(prep):
    """Consistency only: complete judgments and ascending written values."""
    problems = []
    for day, blocks in (prep.get('days') or {}).items():
        items = blocks if isinstance(blocks, list) else (
            blocks.get('prep', []) if isinstance(blocks, dict) else [])
        previous = None
        for item in items or []:
            if not ranked_mat_item(item, prep.get('drills')):
                continue
            if not assigned_difficulty(item):
                problems.append('PREP-MAT-DIFFICULTY: %s.prep code=%s needs a positive integer '
                                'difficulty and one-line difficulty_basis from composition'
                                % (day, item.get('code')))
                continue
            if previous is not None and item['difficulty'] < previous['difficulty']:
                problems.append('PREP-MAT-ORDER: %s.prep code=%s (%s) follows %s (%s); '
                                'written order must ascend by composed difficulty'
                                % (day, item['code'], item['difficulty'],
                                   previous['code'], previous['difficulty']))
            previous = item
    return problems


def general_last(code):
    """Compatibility shim: rx-calc.prep_day_items owns served general order."""
    return False


def station_fields(code, zone, program, day):
    """Fields for a drill added to the day's general prep block.

    Zone says where the drill is performed, not when it is performed.  Only
    explicit same-station live_slot/card_slot data may bind prep to a lift.
    """
    return dict(phase='mat_prep')


def _station(value):
    """Compare recorded implements, including the owner's Korean labels."""
    if not isinstance(value, str) or not value.strip():
        return None
    key = value.strip().casefold().replace(' ', '_').replace('-', '_')
    return {'풀업_바': 'pullup_bar', 'pull_up_bar': 'pullup_bar',
            '바벨': 'barbell', '케이블': 'cable', '케이블_스테이션': 'cable',
            '덤벨': 'dumbbell', '케틀벨': 'kettlebell'}.get(key, key)


def _station_keys(row, code=None, drill=False):
    # A machine reference is stronger than a shared equipment class: two
    # machines are not the same station just because both are machines.
    keys = set()
    if row.get('machine_ref'):
        keys.add(('machine_ref', str(row['machine_ref'])))
        if drill:
            return keys
    if row.get('implement'):
        keys.add(_station(row['implement']))
        if drill:
            return keys
    requires = row.get('requires')
    if isinstance(requires, list):
        hard = {_station(r) for r in requires
                if r not in ('band', 'mat', 'bodyweight', 'seat')}
        if hard:
            keys.update(hard - {None})
            if drill:
                return keys
    if drill:
        rules = json.loads(Path(__file__).with_name('compose_rank_rules.json').read_text())
        kind = rules['caution_policy']['drill_equipment'].get(code)
        # A generic machine class cannot equate different machines. The
        # composed drill's catalog key identifies that particular station.
        return {code} if kind == 'machine' else {'cable'} if kind == 'cable' else set()
    from exercise_catalog import display_equipment
    equipment = row.get('equipment') or display_equipment(code)
    keys.update({_station(code), _station(equipment)} - {None, 'machine'})
    return keys


def _separate_station(item, catalog, exercises):
    drill = dict(catalog.get(item.get('code')) or {})
    drill.update({k: v for k, v in item.items() if v is not None})
    if drill.get('zone') != 'equipment':
        return False
    station = _station_keys(drill, item.get('code'), drill=True)
    if not station:
        # Opaque legacy lift primers carry no station facts; a zone alone
        # cannot prove that they require a walk to another station.
        return False
    bindings = {str(item[k]) for k in ('live_slot', 'card_slot')
                if item.get(k) is not None}
    lifts = [e for i, e in enumerate(exercises, 1) if isinstance(e, dict)
             and str(e.get('slot', i)) in bindings]
    return not lifts or any(not station.intersection(
        _station_keys(e, e.get('name'))) for e in lifts)


def normalize_document(prep, program):
    """Project placement on a copy; a slot cannot bind a separate station.

    The loader supplies the program at serve time. The shared day reader then
    orders these session rows with the other general prep, mat before station.
    Neither the stored prep nor its cooldown is rewritten by serving it.
    """
    out = copy.deepcopy(prep)
    for day, blocks in (out.get('days') or {}).items():
        exercises = ((program.get('days') or {}).get(day) or {}).get('exercises') or []
        rows = blocks if isinstance(blocks, list) else (
            blocks.get('prep', []) if isinstance(blocks, dict) else [])
        for item in rows or []:
            if not isinstance(item, dict):
                continue
            live = item.get('live_slot')
            card = item.get('card_slot')
            if item.get('phase') == 'immediate_primer' and (live is not None or card is not None):
                if live is None:
                    item['live_slot'] = card
                continue
            if ((live is not None or card is not None)
                    and _separate_station(item, out.get('drills') or {}, exercises)):
                item.pop('live_slot', None)
                item.pop('card_slot', None)
                item['phase'] = 'mat_prep'
                continue
            if live is None and card is None:
                # A general-prep row remains in the general block even when its
                # catalog zone is equipment. rx-calc projects mat before
                # station rows when serving this general block.
                item['phase'] = 'mat_prep'
            else:
                # A same-station binding stays at its lift. A card-only
                # binding also drives the live surface for that same slot.
                if live is None:
                    item['live_slot'] = card
                if item.get('phase') == 'mat_prep':
                    item['phase'] = 'equipment_prep'
    return out
