"""Instance-local fractional plate evidence; the kit DB is strictly read-only.

Only performed free-bar working/warmup/ramp sets with known total-load basis
count. Exact decimal arithmetic rejects near-grid/rounding artefacts. Ordinary
2.5kg total steps prove no finer plates. No owner inventory ships in the pack.
"""
import contextlib
from decimal import Decimal, InvalidOperation
import sqlite3

# Physical fractional denominations, not an arbitrarily tiny floating-point GCD.
FRACTIONAL_PLATES = tuple(map(Decimal, ('0.625', '0.5', '0.25', '0.125')))


def _decimal(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result > 0 else None
    except InvalidOperation:
        return None


import request_cache


@request_cache.memoized
def evidence(db, location, state=None):
    """Return a gym-scoped fact (or None); memoised per process while the db,
    the gear file, the execution receipts dir and the catalog cache keep their
    stamps (compose re-asks it per lift: 143 full set scans at live scale)."""
    import db_memo
    import training_gear as gear
    import exercise_catalog
    import execution_identity
    if not location:
        return None
    state = state if state is not None else gear.read(db)
    import equipment_registry
    # the recorded tare lives in the equipment registry: a changed bar fact must not read a stale memo
    sides = (str(gear._path(db)), exercise_catalog.cache_path(), str(executions_root()),
             str(equipment_registry._path(db, 'tare').parent))
    return db_memo.get('plate_evidence', db, [str(location), state], lambda: _evidence(db, location, state), sides=sides)


def executions_root():
    import execution_identity
    return execution_identity._root()


def _evidence(db, location, state=None):
    """Return a gym-scoped fact (or None), without editing DB or gear state.

    Standard Olympic bars use implement.BAR_KG. A recorded row's bar_kg or
    bar_weight_kg takes precedence; other free bars require that recorded tare
    or a gym training_gear fact named for the equipment, containing bar_kg.
    Unlocated legacy sessions use only the existing instance gym fallback.
    """
    import training_gear as gear
    import implement
    import execution_identity as executions
    from exercise_identity import resolve
    from session_history import actual_predicate

    if not location:
        return None
    state = state if state is not None else gear.read(db)
    facts = state['facts'].get(str(location), {})
    found = []
    try:
        with contextlib.closing(sqlite3.connect('file:%s?mode=ro' % db, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            set_cols = {r[1] for r in conn.execute('PRAGMA table_info(workout_sets)')}
            workout_cols = {r[1] for r in conn.execute('PRAGMA table_info(workouts)')}
            kind = ("s.set_kind IN ('working','warmup','ramp')" if 'set_kind' in set_cols
                    else 's.set_seq>=0')
            located = 'w.place_id' if 'place_id' in workout_cols else 'NULL'
            sql = ('SELECT s.*, ' + located + ' AS recorded_place_id FROM workout_sets s '
                   'JOIN workouts w ON w.id=s.session_id WHERE s.weight_kg>0 '
                   'AND s.reps>0 AND ' + kind + ' AND ' + actual_predicate(conn, 's'))
            if 'row_status' in set_cols:
                sql += " AND s.row_status='logged'"
            fallback = gear.place(db)
            for raw in conn.execute(sql + ' ORDER BY s.id'):
                row = dict(raw)
                place_id = row.pop('recorded_place_id')
                if place_id is not None:
                    place_row = conn.execute('SELECT name FROM place WHERE id=?', (place_id,)).fetchone()
                    recorded_place = str(place_row[0] if place_row else place_id)
                else:
                    recorded_place = fallback
                if recorded_place != str(location) or row.get('machine_ref'):
                    continue
                # Do not recover pending receipts: derivation is strictly read-only.
                bound = executions.bound(row)
                if bound is None and (executions._root() / ('set-%s.json' % row['id'])).exists():
                    continue
                identity = bound or resolve(row['exercise_name'], row=row,
                    equipment=implement.taxonomy_equipment(db, row['exercise_name']))
                equipment = identity.get('equipment')
                if (equipment not in ('barbell', 'ez_bar', 'trap_bar')
                        or identity.get('machine_ref')
                        or identity.get('load_basis') != 'total'
                        or identity.get('load_form') != 'external'
                        or identity.get('loading_method') in ('stack', 'assisted', 'fixed')
                        or identity.get('laterality') == 'unilateral'):
                    continue
                bar = row.get('bar_kg')
                if bar is None:
                    bar = row.get('bar_weight_kg')
                bar_source = 'recorded_set'
                if bar is None:
                    bar = facts.get(equipment, {}).get('bar_kg')
                    bar_source = 'training_gear'
                if bar is None and equipment == 'barbell':
                    import equipment_registry as ER
                    import machine_capture as MC
                    gym = MC.session_gym(db, row['session_id'])
                    if ER.equipment_facts(db, gym, equipment).get('bar_load_unknown'):
                        continue  # A measured total does not prove a 20kg tare.
                    bar, bar_source = implement.BAR_KG, 'standard_olympic_bar'
                bar, load = _decimal(bar), _decimal(row['weight_kg'])
                if bar is None or load is None or load <= bar:
                    continue
                added = load - bar
                if added % Decimal('2.5') == 0:
                    continue
                side = added / 2
                plate = next((p for p in FRACTIONAL_PLATES if side % p == 0), None)
                if plate is not None:
                    found.append(dict(set_id=row['id'], session_id=row['session_id'],
                        exercise_name=row['exercise_name'], set_kind=row.get('set_kind'),
                        load_kg=float(load), bar_kg=float(bar), bar_source=bar_source,
                        per_side_kg=float(side), plate_kg=float(plate)))
    except sqlite3.Error:
        return None  # Older/incomplete schemas remain UNKNOWN.
    if not found:
        return None
    smallest = min(row['plate_kg'] for row in found)
    return dict(answer=True, step_kg=2 * smallest, plate_kg=[smallest],
                source='derived_from_sets', provenance='derived_from_sets',
                evidence=[row for row in found if row['plate_kg'] == smallest])


def derive(db, location, *, dry_run=False):
    """Fill UNKNOWN only; preserve owner answers, and clear now-resolved asks."""
    import training_gear as gear
    state = gear.read(db)
    if gear.known(db, location, 'light_plates', state) is not None:
        return None
    fact = evidence(db, location, state)
    if fact is None or dry_run:
        return fact
    with gear._edit(db) as state:
        if gear.known(db, location, 'light_plates', state) is None:
            state['facts'].setdefault(str(location), {})['light_plates'] = fact
            state['queue'] = [q for q in state['queue']
                              if gear.known(db, q['place'], q['item'], state) is None]
    return fact
