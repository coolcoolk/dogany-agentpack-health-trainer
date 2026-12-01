"""Legacy workout measurement and lifecycle writes, without a schema migration.

Older kits only have the marker close protocol. When lifecycle columns exist,
keep the database close protocol in sync as well; never infer watch values.
"""
import datetime


def finalize(conn, session_id, kcal=None, measured=False, reason="completed"):
    # An attached watch receipt can lack active energy. It cannot make an
    # explicitly unmeasured session measured or give NULL energy an origin.
    measured = measured and kcal is not None and float(kcal) > 0
    columns = {r[1]: r[2] for r in conn.execute("PRAGMA table_info(workouts)")}
    sets, values = [], []
    if "closed_at" in columns:
        now = datetime.datetime.now(datetime.timezone.utc)
        stamp = (int(now.timestamp() * 1000) if "INT" in columns["closed_at"].upper()
                 else now.isoformat(timespec="seconds"))
        sets.append("closed_at=COALESCE(closed_at,?)")
        values.append(stamp)
    if "close_reason" in columns:
        sets.append("close_reason=COALESCE(close_reason,?)")
        values.append(reason)
    if "kcal_status" in columns:
        sets.append("kcal_status=?")
        # The kit lifecycle enum describes measuredness only. Estimated
        # provenance belongs to kcal_origin; 'estimated' is not a legal status.
        values.append('measured' if measured else 'unmeasured')
    if measured and "kcal_origin" in columns:
        sets.append("kcal_origin=?")
        values.append("measured")
    if sets:
        conn.execute("UPDATE workouts SET %s WHERE id=?" % ",".join(sets),
                     values + [session_id])
    # In the successful close transaction; the kit heartbeat owns delivery.
    # An older kit has no regimen SDK and keeps its prior close behaviour.
    try:
        import regimen_bridge
        regimen_bridge.session_end(conn, session_id)
    except (ImportError, AttributeError):
        pass
    conn.commit()
