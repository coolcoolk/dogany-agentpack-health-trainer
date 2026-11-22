"""Version-aware actual-row predicates for mixed legacy/v2 databases.

Routing a new session back to legacy must not hide completed v2 history.
Schema detection is solely for databases predating migration 078, never an
exception fallback from a malformed v2 database to legacy facts.
"""
import re


def exact_variant_predicate(conn, name, alias='workout_sets', *, target=None):
    """Exclude stored slot rows performed as an incompatible variant.

    Physical machine scoping remains the caller's existing machine predicate;
    a missing machine choice cannot make two known machines interchangeable.
    No row is renamed and no remembered current choice is applied to history.
    """
    if not re.fullmatch('[A-Za-z_][A-Za-z0-9_]*', alias):
        raise ValueError('invalid SQL alias')
    from exercise_identity import resolve, ATTRIBUTES
    import execution_identity as executions
    explicit = target is not None
    target = target or resolve(name)
    cursor = conn.execute('SELECT * FROM workout_sets WHERE exercise_name=?', (name,))
    columns = [c[0] for c in cursor.description]
    excluded = []
    for raw in cursor.fetchall():
        row = dict(zip(columns, raw))
        receipt_path = executions._root() / ('set-%s.json' % row['id'])
        bound = executions.bound(row, conn)
        # An edited receipt is unresolved until the writer rebinds it.
        if receipt_path.exists() and bound is None:
            excluded.append(int(row['id']))
            continue
        identity = bound or resolve(name, row=row)
        compared = [k for k in ATTRIBUTES if k != 'machine_ref' or explicit and target.get(k)]
        # A legacy bodyweight lift progresses by adding load. With no explicit
        # target execution supplied, preserve that existing progression lane.
        if (target.get('load_form') == 'bodyweight' and identity.get('load_form') == 'bodyweight_plus'
                and target.get('provenance', {}).get('load_form') not in ('slot', 'execution', 'recorded_row')):
            compared.remove('load_form')
        if any(identity.get(k) != target.get(k) for k in compared):
            excluded.append(int(row['id']))
    return (alias + '.id NOT IN (' + ','.join(map(str, excluded)) + ')') if excluded else '1=1'


def working_predicate(conn, alias='workout_sets'):
    """Stored kind is authoritative; pre-kind schemas use the old seq band."""
    if not re.fullmatch('[A-Za-z_][A-Za-z0-9_]*', alias):
        raise ValueError('invalid SQL alias')
    columns = {r[1] for r in conn.execute('PRAGMA main.table_info(workout_sets)')}
    return (f"{alias}.set_kind='working'" if 'set_kind' in columns
            else f'{alias}.set_seq>=1')


def completed_set_predicate(conn, alias='workout_sets'):
    """Performed lift sets for completion, including timed holds.

    Keep working_predicate for repetition volume and load progression: seconds
    must never become repetitions merely because a hold completes a slot.
    Callers also apply actual_predicate to exclude pending canonical rows.
    """
    if not re.fullmatch('[A-Za-z_][A-Za-z0-9_]*', alias):
        raise ValueError('invalid SQL alias')
    columns = {r[1] for r in conn.execute('PRAGMA main.table_info(workout_sets)')}
    return (f"{alias}.set_kind IN ('working','hold')" if 'set_kind' in columns
            else f'{alias}.set_seq>=1')


def has_v2(conn):
    return 'session_version' in {r[1] for r in conn.execute('PRAGMA main.table_info(workouts)')}


def actual_predicate(conn, alias='workout_sets'):
    if not re.fullmatch('[A-Za-z_][A-Za-z0-9_]*', alias):
        raise ValueError('invalid SQL alias')
    if not has_v2(conn):
        return '1=1'
    return (f"({alias}.session_id IN (SELECT id FROM workouts WHERE session_version=1) "
            f"OR {alias}.row_status='logged')")


def v2_lifecycle(conn, session_id):
    if not has_v2(conn):
        return None
    row = conn.execute('SELECT session_version,phase FROM workouts WHERE id=?', (session_id,)).fetchone()
    if not row or row[0] == 1:
        return None
    if row[0] != 2 or not row[1]:
        raise ValueError('invalid canonical session lifecycle')
    return {'is_open': row[1] != 'closed', 'phase': row[1]}


def active_v2_on(conn, day):
    if not has_v2(conn):
        return False
    return conn.execute("SELECT 1 FROM workouts WHERE date=? AND session_version=2 "
                        "AND phase!='closed' LIMIT 1", (str(day),)).fetchone() is not None
