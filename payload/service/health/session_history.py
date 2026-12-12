"""Version-aware actual-row predicates for mixed legacy/v2 databases.

Routing a new session back to legacy must not hide completed v2 history.
Schema detection is solely for databases predating migration 078, never an
exception fallback from a malformed v2 database to legacy facts.
"""
import contextlib
import re


_RECORDED_ONLY = []


@contextlib.contextmanager
def recorded_loading_only():
    """The swap start load reads history as shipped: a free-bar row with no
    recorded loading method stays apart, so it cannot become a swap ratio or
    move the incoming lift's start (AHLT-157). Also a decorator."""
    _RECORDED_ONLY.append(True)
    try:
        yield
    finally:
        _RECORDED_ONLY.pop()


_OTHER_LIFT = []


@contextlib.contextmanager
def other_lift_rows():
    """AHLT-166: rows read as ANOTHER lift's evidence (an estimate anchor, a ratio source)
    keep the shipped loading rule: only a plate_loaded target takes an unrecorded free-bar
    row. The both-ways widening below is for a lift reading its own rows; letting it reach
    a cross-lift anchor changed which lift anchors a no-log estimate (cable_crunch 32.5 -> 27.5)."""
    _OTHER_LIFT.append(True)
    try:
        yield
    finally:
        _OTHER_LIFT.pop()


def other_lift_active():
    return bool(_OTHER_LIFT)


def loading_recorded_only():
    return bool(_RECORDED_ONLY)


def executions_registry():
    import equipment_registry
    return equipment_registry


def unconfirmed_machine(conn, ulid):
    """AHLT-166: a machine that is only the catalog's provisional placeholder and
    that no logged set ever used is no evidence of which machine the owner is on
    (cable_overhead_triceps_extension: the target carried the placeholder while
    every log sat on the named cable the owner picked). It must not set the
    lift's own rows apart. A machine with logged rows, or a confirmed one, does."""
    if not ulid:
        return False
    try:
        row = conn.execute('SELECT provisional FROM ax_machine WHERE ulid=?', (ulid,)).fetchone()
        if not row or not row[0]:
            return False
        return conn.execute('SELECT 1 FROM workout_sets WHERE machine_ref=? LIMIT 1',
                            (ulid,)).fetchone() is None
    except Exception:  # noqa: BLE001 -- a DB without the kit machine table keeps the old rule
        return False


def exact_variant_predicate(conn, name, alias='workout_sets', *, target=None, session_id=None):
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
    target_machine = None if unconfirmed_machine(conn, target.get('machine_ref')) else target.get('machine_ref')
    # session_id: the caller reads only that session's rows, so only they
    # need judging (AHLT-175: no other session's rows read on a set tap).
    if session_id is None:
        cursor = conn.execute('SELECT * FROM workout_sets WHERE exercise_name=?', (name,))
    else:
        cursor = conn.execute('SELECT * FROM workout_sets WHERE session_id=? AND exercise_name=?',
                              (session_id, name))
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
        compared = [k for k in ATTRIBUTES if k != 'machine_ref' or explicit and target_machine]
        # A legacy bodyweight lift progresses by adding load. With no explicit
        # target execution supplied, preserve that existing progression lane.
        if (target.get('load_form') == 'bodyweight' and identity.get('load_form') == 'bodyweight_plus'
                and target.get('provenance', {}).get('load_form') not in ('slot', 'execution', 'recorded_row')):
            compared.remove('load_form')
        # A free bar's rows logged before the bar's loading was recorded carry no
        # method; plate-loaded is what a free bar is, so an unrecorded method
        # does not set them apart from a plate_loaded target (AHLT-152: the
        # card's start ignored barbell_row's own 80 and took a sibling's 65).
        # AHLT-166: the same holds the other way round. A session-open target
        # built from the bare program slot carries no method while the logged
        # rows say plate_loaded; both are the one free bar, so neither side's
        # unrecorded method drops the rows. The target must still be a free bar.
        if ('loading_method' in compared and not _RECORDED_ONLY
                and identity.get('loading_method') in (None, 'plate_loaded')
                and target.get('loading_method') in ((None, 'plate_loaded') if not _OTHER_LIFT else ('plate_loaded',))
                and (not _OTHER_LIFT or identity.get('loading_method') is None)
                and target.get('equipment') in executions_registry().FREE_BARS):
            compared = [k for k in compared if k != 'loading_method']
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


def own_latest(db, name, exclude_session_id=None, machine=None):
    """AHLT-166 (owner 2026-12-09): the ONE source of a lift's start load -- its own latest
    logged working sets, keyed by the target lift's name only. Never a slot, never a
    cross-lift ratio: the identity is the lift's own newest working row, so the caller's
    slot (a swap's outgoing equipment, a bare program card) cannot hide the log.

    Returns {name, identity, session_id, date, kg, sets, top_reps, sessions, source}
    (kg = the newest session's top working load as set on the stack -- an assist row's counterweight;
    effective_kg, on assist lifts only, = that set's effective load; sessions' top_kg is effective; sessions =
    [(session_id, top_reps, top_kg)] newest first) or None when the lift has no log
    of its own. `machine` scopes the rows to one machine (the caller passes it only
    when the history is machine-scoped). The strict recorded-loading mode (AHLT-157)
    is a cross-lift rule and does not apply to a lift's own rows."""
    import sqlite3
    try:
        conn = sqlite3.connect(db)
    except sqlite3.Error:
        return None
    saved = list(_RECORDED_ONLY)
    saved_other = list(_OTHER_LIFT)
    del _RECORDED_ONLY[:]
    del _OTHER_LIFT[:]
    try:
        where = ['ws.exercise_name=?', working_predicate(conn, 'ws'), actual_predicate(conn, 'ws'),
                 'ws.weight_kg IS NOT NULL', 'ws.reps>0']
        params = [name]
        if machine is not None:
            where.append('ws.machine_ref=?')
            params.append(machine)
        if exclude_session_id is not None:
            where.append('ws.session_id!=?')
            params.append(exclude_session_id)
        sql = ('SELECT ws.*, w.date AS _date FROM workout_sets ws JOIN workouts w ON w.id=ws.session_id '
               'WHERE ' + ' AND '.join(where) + ' ORDER BY w.date DESC, w.created_at DESC, w.id DESC, ws.set_seq')
        cur = conn.execute(sql, params)
        cols = [c[0] for c in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        if not rows:
            return None
        from exercise_identity import resolve
        import execution_identity as executions
        identity = executions.bound(rows[0], conn) or resolve(name, row=rows[0])
        keep = exact_variant_predicate(conn, name, 'ws', target=identity)
        ok = {r[0] for r in conn.execute('SELECT ws.id FROM workout_sets ws WHERE ws.exercise_name=? AND ' + keep, (name,))}
        rows = [r for r in rows if r['id'] in ok]
        if not rows:
            return None
        try:
            import assist_load
            eff = assist_load.effective_load_sql(db, 'ws')
            form = assist_load.load_form_sql(db, 'ws')
            loads, forms = {}, {}
            for set_id, v, f in conn.execute(
                    'SELECT ws.id, ' + eff + ', ' + form + ' FROM workout_sets ws WHERE ws.exercise_name=?', (name,)):
                loads[set_id], forms[set_id] = v, f
        except Exception:  # noqa: BLE001 -- no assist table: the stored load
            loads, forms = {}, {}
        for r in rows:
            v = loads.get(r['id'])
            r['_kg'] = float(v if v is not None else r['weight_kg'])
            r['_assist'] = forms.get(r['id']) == 'assist'
        by_session, order = {}, []
        for r in rows:
            if r['session_id'] not in by_session:
                by_session[r['session_id']] = []
                order.append(r['session_id'])
            by_session[r['session_id']].append(r)
        sessions = []
        for sid in order:
            top = max(by_session[sid], key=lambda r: (r['_kg'], r['reps'] or 0))
            sessions.append((sid, top['reps'], top['_kg']))
        newest = by_session[order[0]]
        # AHLT-94: the hardest set is picked on the effective load, but the load served back
        # is the one the stack is set to -- an assist row's counterweight, never body weight
        # minus it (64.86 'kg' on a 5-103 lb assist stack snapped to its top pin).
        top = max(newest, key=lambda r: (r['_kg'], r['reps'] or 0))
        # One axis per field: `kg` / a set's `weight_kg` is the load as set on the machine
        # (an assist row's counterweight); `effective_kg` (assist rows only) is what the body
        # moved. A non-assist row has one axis, so it carries weight_kg alone, unchanged.
        def _set(r):
            if r['_assist']:
                return dict(weight_kg=float(r['weight_kg']), effective_kg=r['_kg'],
                            reps=r['reps'], rir=r.get('rir'))
            return dict(weight_kg=r['_kg'], reps=r['reps'], rir=r.get('rir'))
        out = dict(name=name, identity=identity, session_id=order[0], date=newest[0]['_date'],
                   kg=float(top['weight_kg']) if top['_assist'] else sessions[0][2],
                   top_reps=sessions[0][1], sessions=sessions,
                   sets=[_set(r) for r in newest], source='own_log')
        if top['_assist']:
            out['effective_kg'] = sessions[0][2]
        return out
    except sqlite3.Error:
        return None
    finally:
        _RECORDED_ONLY.extend(saved)
        _OTHER_LIFT.extend(saved_other)
        conn.close()
