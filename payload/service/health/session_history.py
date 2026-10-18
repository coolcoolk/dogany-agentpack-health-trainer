"""Version-aware actual-row predicates for mixed legacy/v2 databases.

Routing a new session back to legacy must not hide completed v2 history.
Schema detection is solely for databases predating migration 078, never an
exception fallback from a malformed v2 database to legacy facts.
"""
import re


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
