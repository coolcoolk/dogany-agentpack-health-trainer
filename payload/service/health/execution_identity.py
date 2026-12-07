"""Pack-owned v1 execution receipts; no kit schema changes.

A binding is authoritative only while its entire database row fingerprint
matches. Editing or undoing a row invalidates its receipt. Pending intents
recover a committed write only when its expected values match and the row
differs from the pre-write row. Today's remembered choices are never history.
"""
import hashlib
import json
import os
from pathlib import Path
import uuid

from exercise_identity import resolve


_ROOTS = {}


def _root():
    key = (os.environ.get('LIFEKIT_HEALTH_STATE_DIR'), os.environ.get('WARG_DATA_DIR'))
    if key not in _ROOTS:
        _ROOTS[key] = _root_uncached()
    return _ROOTS[key]


def _root_uncached():
    return Path(os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or
                os.environ.get('WARG_DATA_DIR') or
                Path(__file__).resolve().parents[2] / 'files/program') / '.execution-identity'


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp-' + uuid.uuid4().hex)
    with tmp.open('w') as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def _read(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def fingerprint(row):
    return hashlib.sha256(json.dumps(dict(row), sort_keys=True, default=str).encode()).hexdigest()


def _row(conn, sid, name, seq):
    cur = conn.execute('SELECT * FROM workout_sets WHERE session_id=? AND exercise_name=? AND set_seq=?',
                       (sid, name, seq))
    row = cur.fetchone()
    return dict(zip((c[0] for c in cur.description), row)) if row else None


def begin(conn, sid, name, seq, expected, *, variant=None, execution=None):
    """Persist intent before the legacy transaction writes its row."""
    import entry_setup
    variant = variant or entry_setup.picked(sid, name) or name
    old = _row(conn, sid, name, seq)
    facts = dict(session_target(None, sid, name, variant=variant), **(execution or {}))
    facts.update(entry_setup.execution_facts(variant) or entry_setup.execution_facts(name))
    identity = resolve_row(old, conn) if old else resolve(variant, execution=facts)
    receipt = dict(version=1, session_id=sid, exercise_name=name, set_seq=seq,
                   expected=expected, previous=fingerprint(old) if old else None,
                   identity=identity, token=uuid.uuid4().hex)
    _write(_root() / ('pending-' + receipt['token'] + '.json'), receipt)
    return receipt


def finish(conn, receipt):
    row = _row(conn, receipt['session_id'], receipt['exercise_name'], receipt['set_seq'])
    if row is None or any(row.get(k) != v for k, v in receipt['expected'].items()):
        return False
    if fingerprint(row) == receipt['previous']:
        # Idempotent refire must retain the original binding, never today's pick.
        return False
    _write(_root() / ('set-%s.json' % row['id']),
           dict(receipt, fingerprint=fingerprint(row), set_id=row['id']))
    (_root() / ('pending-' + receipt['token'] + '.json')).unlink(missing_ok=True)
    return True


def bound(row, conn=None):
    row = dict(row)
    receipt = _read(_root() / ('set-%s.json' % row['id']))
    if receipt and receipt.get('fingerprint') == fingerprint(row):
        return receipt['identity']
    if conn is not None:
        for path in _root().glob('pending-*.json'):
            pending = _read(path)
            if pending and (pending['session_id'], pending['exercise_name'], pending['set_seq']) == (
                    row['session_id'], row['exercise_name'], row['set_seq']):
                if finish(conn, pending):
                    return pending['identity']
    return None


def resolve_row(row, conn=None):
    return bound(row, conn) or resolve(dict(row)['exercise_name'], row=dict(row))


def session_target(db, sid, name, program=None, variant=None):
    """Today's explicit prescription, never applied to an already recorded row."""
    import entry_setup
    slot = {}
    if program and sid is not None:
        from free_session import effective_path, module
        from live_load import find_slot
        rx = module('rx-calc')
        slot = find_slot(rx, effective_path(program, db, sid), db, sid, name) or {}
    elif sid is not None:
        import session_flow
        state = session_flow.load(sid) or {}
        slot = (state.get('plan') or {}).get(name) or {}
    variant = variant or (entry_setup.picked(sid, name) if sid is not None else None)
    facts = entry_setup.execution_facts(variant or name)
    return resolve(variant or name, slot=slot, execution=facts)


def groups(conn, sid, *, working=True, include_holds=False):
    """Actual full rows grouped by performed execution within a legacy slot."""
    from session_history import actual_predicate, working_predicate, completed_set_predicate
    where = actual_predicate(conn)
    if working:
        predicate = completed_set_predicate if include_holds else working_predicate
        where += ' AND ' + predicate(conn)
    cur = conn.execute('SELECT * FROM workout_sets WHERE session_id=? AND ' + where +
                       ' ORDER BY id', (sid,))
    columns = [c[0] for c in cur.description]
    out = {}
    for raw in cur.fetchall():
        row = dict(zip(columns, raw))
        identity = resolve_row(row, conn)
        key = (row['exercise_name'], identity['variant_id'])
        group = out.setdefault(key, dict(name=row['exercise_name'], identity=identity, rows=[]))
        group['rows'].append(row)
    return list(out.values())


def history_executions(db, exclude=None):
    """Newest measured executions, with their recorded conversion facts."""
    import db_memo
    import exercise_catalog
    return db_memo.get('history_executions', db, [exclude], lambda: _history_executions(db, exclude),
                       sides=(str(_root()), exercise_catalog.cache_path()))


def _history_executions(db, exclude=None):
    import sqlite3
    from session_history import actual_predicate, working_predicate
    with sqlite3.connect(db) as conn:
        cur = conn.execute('SELECT workout_sets.* FROM workout_sets '
            'JOIN workouts w ON w.id=workout_sets.session_id WHERE ' +
            working_predicate(conn) + ' AND ' + actual_predicate(conn) +
            ' AND workout_sets.weight_kg IS NOT NULL AND workout_sets.reps>0 '
            'ORDER BY w.date DESC,w.id DESC,workout_sets.id DESC')
        columns = [c[0] for c in cur.description]
        out, seen = [], set()
        for raw in cur.fetchall():
            row = dict(zip(columns, raw))
            if row['exercise_name'] == exclude:
                continue
            identity = bound(row, conn)
            if identity is None and (_root() / ('set-%s.json' % row['id'])).exists():
                continue  # invalidated receipt cannot establish transfer facts
            identity = identity or resolve_row(row, conn)
            key = (row['exercise_name'], identity['variant_id'])
            if key not in seen:
                seen.add(key)
                out.append(dict(name=row['exercise_name'], identity=identity))
        return out


def from_v2(catalog, snapshot):
    """Read the frozen CatalogEntry/EquipmentSnapshot wire without schema edits.

    The writer must register the pack variant and composed catalog display_name
    through the authenticated kit path. This adapter cannot approve or rewrite
    an unrelated kit catalog label.
    """
    for field in ('variant_id', 'catalog_version', 'load_basis', 'implement_count'):
        if catalog[field] != snapshot[field]:
            raise ValueError('catalog/snapshot mismatch: ' + field)
    equipment = catalog['implement_kind']
    form = ('assist' if catalog['load_basis'] == 'assistance' else
            'bodyweight' if equipment == 'bodyweight' else 'external')
    result = resolve(catalog.get('exercise_name') or catalog['exercise_id'],
                     execution=dict(equipment=equipment, grip=catalog['grip'],
                         laterality=catalog['laterality'], load_form=form,
                         load_basis=catalog['load_basis'],
                         implement_count=catalog['implement_count'],
                         machine_ref=snapshot.get('machine_ref')))
    result.update(variant_id=catalog['variant_id'],
                  catalog_version=catalog['catalog_version'],
                  movement_key=catalog['movement'],
                  names={'ko': catalog['display_name']}, composed_name=catalog['display_name'])
    result['provenance']['catalog'] = 'pinned_v2_snapshot'
    return result
