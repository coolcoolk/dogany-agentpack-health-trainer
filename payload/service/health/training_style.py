"""Training order preference; the kit config is the runtime source of truth."""
import datetime as dt
import json
import os
import sqlite3
from contextlib import closing

KEY = 'health.training_style'
VALUES = ('sequence', 'weekday')
WEEKDAYS = ('MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN')


def mode(db):
    try:
        with closing(sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True)) as conn:
            return mode_on(conn)
    except sqlite3.OperationalError:
        return 'sequence'  # legacy / partial test schemas


def mode_on(conn):
    try:
        row = conn.execute('SELECT value FROM config WHERE key=?', (KEY,)).fetchone()
        return 'weekday' if row and row[0] == 'weekday' else 'sequence'
    except sqlite3.OperationalError:
        return 'sequence'


def binding(state):
    rotation = (state.get('structure') or {}).get('rotation') or state.get('rotation') or []
    days = ((state.get('daytime') or {}).get('weekdays')
            or (state.get('days') or {}).get('weekdays')
            or state.get('_training_weekdays') or [])
    days = [day for day in WEEKDAYS if day in days]
    if len(days) < 2 or len(rotation) < 2:
        return {}
    return {day: rotation[i % len(rotation)] for i, day in enumerate(days)}


def attach(program, path):
    """Share the consult's recorded weekdays with every prescription reader."""
    from session_day_trim import source_path
    path = os.path.join(os.path.dirname(os.path.abspath(source_path(path))), '.program-plan.json')
    try:
        with open(path, encoding='utf-8') as fh:
            state = json.load(fh)
        # AHLT-133: the written program's weekdays, not a draft's under review
        import program_start
        state = program_start.published_view(state, path) or state
        program['_training_weekdays'] = list(binding(state))
    except (OSError, ValueError, AttributeError):
        pass
    return program


def day_for(program, db, day):
    if mode(db) != 'weekday':
        return None
    day = dt.date.fromisoformat(str(day)[:10]) if day else dt.datetime.now(
        dt.timezone(dt.timedelta(hours=9))).date()
    return binding(program).get(WEEKDAYS[day.weekday()])


def missed_day(program, db, day, done_codes):
    """Oldest unfinished bound split, only on an unbound day of THIS week.

    Completion is supplied by the existing supplementary-session weekly
    tally (set-bearing sessions, excluding the session being served). Nothing
    is enqueued or persisted, so Sunday is the last chance for this week.
    """
    if mode(db) != 'weekday':
        return None
    fixed = binding(program)
    day = dt.date.fromisoformat(str(day)[:10]) if day else dt.datetime.now(
        dt.timezone(dt.timedelta(hours=9))).date()
    if WEEKDAYS[day.weekday()] in fixed:
        return None
    monday = day - dt.timedelta(days=day.weekday())
    import program_start
    anchor = program.get('_start_anchor')
    for i in range(day.weekday()):
        date = monday + dt.timedelta(days=i)
        if program_start.before_start(date, program.get('rotation') or [], anchor):
            continue
        code = fixed.get(WEEKDAYS[i])
        if code and code not in done_codes:
            return code
    return None


def change_calendar(cx, core, pick):
    """Change workout rules from tomorrow, retaining today's rows and times.

    Split a shared weekday rule through the kit facade, then move retained
    owner exceptions to their corresponding rule before materialization.
    No routine is retired: retirement also cancels today's open occurrence.
    """
    import inspect
    from zoneinfo import ZoneInfo

    fixed = binding(cx.st) if pick == 'weekday' else {}
    tomorrow = (cx.today + dt.timedelta(days=1)).isoformat()
    today = cx.today.isoformat()
    owner = core._facade_agent()

    def title(day):
        return '\ud5ec\uc2a4 - ' + fixed[day] if day in fixed else '\ud5ec\uc2a4'

    def local_day(row):
        _bid, _title, start, zone, rec_date, _recurrence = row
        if start:
            return dt.datetime.fromisoformat(start.replace('Z', '+00:00')).astimezone(
                ZoneInfo(zone or 'Asia/Seoul')).date().isoformat()
        if rec_date:
            return rec_date
        row = conn.execute('SELECT date FROM block WHERE id=?', (_bid,)).fetchone()
        return row[0] if row else None

    with closing(sqlite3.connect('file:%s?mode=rw' % os.path.abspath(cx.db), uri=True)) as conn:
        core._apply_pragmas(conn)
        rules = [core.routine_def_get(conn, rid) for (rid,) in conn.execute(
            "SELECT id FROM routine_def WHERE status='active' AND owning_agent=? "
            "AND (title='\ud5ec\uc2a4' OR title LIKE '\ud5ec\uc2a4 - %')", (owner,)).fetchall()]
        for rule in rules:
            if not rule['cadence'].startswith('W:'):
                raise ValueError('training_style: workout rule must use weekly weekdays')
        for rule in rules:
            base, bang, suffix = rule['cadence'].partition('!')
            days = base[2:].split(',')
            groups = [[d] for d in days] if fixed else [days]
            replacements = {}
            # Create without rows first: retained exceptions must occupy their
            # new rule before its roller runs, preserving the owner's window.
            for group in groups[1:]:
                day = group[0]
                key = 'health.training_style.clone.%s.%s' % (rule['id'], day)
                saved = conn.execute('SELECT value FROM config WHERE key=?', (key,)).fetchone()
                clone = core.routine_def_get(conn, saved[0]) if saved else None
                if not clone:
                    kwargs = {k: v for k, v in rule.items()
                              if k in inspect.signature(core.routine_add).parameters}
                    kwargs.update(title=title(day), cadence='W:' + day + (bang + suffix if bang else ''),
                                  start_date=max(rule['start_date'], tomorrow), today=today,
                                  materialize=False)
                    clone_id = core.routine_add(conn, **kwargs)['def_id']
                    clone = core.routine_def_get(conn, clone_id)
                    with conn:
                        core._config_put(conn, key, str(clone_id))
                replacements[day] = clone
            first = groups[0]
            changes = dict(title=title(first[0]),
                           cadence='W:' + ','.join(first) + (bang + suffix if bang else ''))
            if any(rule[k] != v for k, v in changes.items()):
                result = core.routine_update(conn, rule['id'], changes,
                                            effective_from=tomorrow, today=today)
                if result['result'] != 'applied':
                    raise ValueError('training_style: calendar rule update failed')
            if replacements:
                rows = conn.execute('SELECT id,title,start_at,display_tz,rec_date,recurrence_id '
                    'FROM timeblock WHERE recurrence_id=? AND settled_at IS NULL',
                    (rule['recurrence_id'],)).fetchall()
                with conn:
                    for row in rows:
                        day = local_day(row)
                        if day and day >= tomorrow:
                            weekday = WEEKDAYS[dt.date.fromisoformat(day).weekday()]
                            # The recurrence seat stays on its original date even
                            # when the owner moved the workout to another day.
                            seat = WEEKDAYS[dt.date.fromisoformat(row[4] or day).weekday()]
                            if seat in replacements:
                                core._tb_update(conn, row[0], dict(
                                    recurrence_id=replacements[seat]['recurrence_id'],
                                    title=title(weekday)), bump_version=True)
                for clone in replacements.values():
                    core._roller_mod().materialize_def(conn, None, clone, today=today)
        # Include existing manually planned tasks and retained owner edits.
        rows = conn.execute('SELECT id,title,start_at,display_tz,rec_date,recurrence_id '
            "FROM timeblock WHERE kind='task' AND settled_at IS NULL AND block_class IS NULL "
            "AND owning_agent=? AND (title='\ud5ec\uc2a4' OR title LIKE '\ud5ec\uc2a4 - %')", (owner,)).fetchall()
        with conn:
            for row in rows:
                day = local_day(row)
                if day and day >= tomorrow:
                    wanted = title(WEEKDAYS[dt.date.fromisoformat(day).weekday()])
                    fields = dict(title=wanted) if row[1] != wanted else {}
                    planned = conn.execute(
                        "SELECT value FROM block_attr WHERE block_id=? AND attr_token='workout_plan_split'",
                        (row[0],)).fetchone()
                    if planned:
                        fields['workout_plan_split'] = fixed.get(
                            WEEKDAYS[dt.date.fromisoformat(day).weekday()])
                    if fields:
                        core._tb_update(conn, row[0], fields, bump_version=True)
