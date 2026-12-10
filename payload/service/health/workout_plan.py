"""Same-day workout intent, carried by the kit task rather than a second plan store."""
import datetime as dt
import re
import sqlite3
from zoneinfo import ZoneInfo

KST = dt.timezone(dt.timedelta(hours=9))
GYM = '\ud5ec\uc2a4'
PREFIX = GYM + ' - '
CLOCK = re.compile(r'(?:(\uc624\uc804|\uc624\ud6c4|\uc800\ub141|\ubc24|\uc0c8\ubcbd)\s*)?(?<!\d)([01]?\d|2[0-3])\s*\uc2dc(?:\s*([0-5]?\d)\s*\ubd84|\s*(\ubc18))?')


def stated_time(text, now=None):
    """Resolve an unqualified clock to the next daytime occurrence TODAY.

    1 at noon means 13, 9 at 07 means 09 and 9 at 19 means 21. Explicit
    AM/PM or 24-hour clocks retain their meaning. No midnight/day rollover
    is invented when today's daytime candidates have already passed.
    """
    now = now or dt.datetime.now(KST)
    m = CLOCK.search(text)
    if not m:
        if re.search(r'\d+\s*\uc2dc', text):
            raise ValueError('invalid stated clock')
        return None
    if re.match(r'\s*\d+\s*\ubd84', text[m.end():]):
        raise ValueError('invalid stated minutes')
    period, hour, minute, half = m.groups()
    hour, minute = int(hour), 30 if half else int(minute or 0)
    if period:
        if hour > 12:
            raise ValueError('period requires a 1-12 hour')
        hour %= 12
        if period in ('\uc624\ud6c4', '\uc800\ub141', '\ubc24'):
            hour += 12
        return '%02d:%02d' % (hour, minute)
    if hour == 0 or hour > 12:
        return '%02d:%02d' % (hour, minute)
    candidates = [h for h in (hour, hour + 12) if 6 <= h <= 23]
    future = [h for h in candidates if (h, minute) >= (now.hour, now.minute)]
    if not future:
        raise ValueError('no future daytime clock today; state an explicit time')
    return '%02d:%02d' % (min(future), minute)


def intent(text):
    """Retired prompt classifier. Use workout-plan plan|cancel explicitly."""
    return None


def planned(conn, day):
    """One open commitment: (id, calendar title, session label).

    Keep the intended split as task metadata, independent of the calendar
    title. Legacy pre-labelled tasks remain readable until they are closed.
    """
    try:
        rows = conn.execute("SELECT id,title,start_at,display_tz,owning_agent,"
            "(SELECT value FROM block_attr a WHERE a.block_id=timeblock.id "
            "AND a.attr_token='workout_plan_split') AS split "
            "FROM timeblock WHERE kind='task' AND settled_at IS NULL "
            "AND block_class IS NULL AND (note='workout-plan' OR split IS NOT NULL)").fetchall()
        matches = []
        for bid, title, start, zone, owner, split in rows:
            date = None
            if start:
                stamp = dt.datetime.fromisoformat(start.replace('Z', '+00:00'))
                date = stamp.astimezone(ZoneInfo(zone or 'Asia/Seoul')).date().isoformat()
            else:
                row = conn.execute('SELECT date FROM block WHERE id=?', (bid,)).fetchone()
                date = row[0] if row else None
            if date == str(day):
                import brief_lib as BL
                if owner == BL.kit_life()._facade_agent():
                    matches.append((bid, title, split or (
                        title[len(PREFIX):] if title.startswith(PREFIX) else None)))
        return matches[0] if len(matches) == 1 else None
    except sqlite3.OperationalError:
        return None                       # older schemas / partial test DBs


def remember(db, bid, split):
    """Record a plan without changing the routine's title, note or window."""
    if not split:
        return
    import brief_lib as BL
    life = BL.kit_life()
    with sqlite3.connect(db) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute("SELECT owning_agent FROM timeblock WHERE id=? "
                           "AND kind='task' AND settled_at IS NULL AND block_class IS NULL",
                           (bid,)).fetchone()
        if not row or row[0] != life._facade_agent():
            raise ValueError('no owned open workout task to plan')
        import training_style
        fields = dict(workout_plan_split=split)
        if training_style.mode_on(conn) == 'weekday':
            fields['title'] = PREFIX + split
        life._tb_update(conn, bid, fields, bump_version=True)


def link(db, bid, sid):
    """Attach the reused task via the kit writer, preserving every time field."""
    import brief_lib as BL
    life = BL.kit_life()
    with sqlite3.connect(db) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute("SELECT note,owning_agent FROM timeblock WHERE id=? AND kind='task' "
                           "AND settled_at IS NULL", (bid,)).fetchone()
        if not row:
            raise ValueError('no open workout task to link')
        session = conn.execute('SELECT owning_agent,date FROM workouts WHERE id=?', (sid,)).fetchone()
        if not session or session[0] != row[1]:
            raise ValueError('session and task owners differ')
        task = conn.execute('SELECT title,start_at,display_tz FROM timeblock WHERE id=?',
                            (bid,)).fetchone()
        if task[1]:
            stamp = dt.datetime.fromisoformat(task[1].replace('Z', '+00:00'))
            date = stamp.astimezone(ZoneInfo(task[2] or 'Asia/Seoul')).date().isoformat()
        else:
            date_row = conn.execute('SELECT date FROM block WHERE id=?', (bid,)).fetchone()
            date = date_row[0] if date_row else None
        if date != session[1]:
            raise ValueError('task and session belong to different days')
        note = 'session-ensure sid=%d' % sid
        routine = row[0] in (None, '') and (task[0] == GYM or task[0].startswith(PREFIX))
        if not routine and row[0] not in ('workout-plan', 'session-ensure', note):
            old = re.fullmatch(r'session-ensure sid=(\d+)', row[0] or '')
            if not old or conn.execute('SELECT 1 FROM workouts WHERE id=?',
                                       (int(old[1]),)).fetchone():
                raise ValueError('task already has an unrelated or different session link')
            # Abort deletes the workout row, not the owner's timed task.
            # Reclaim only an orphan link on this session's local day.
            task_day = conn.execute('SELECT start_at,display_tz FROM timeblock WHERE id=?',
                                    (bid,)).fetchone()
            day = conn.execute('SELECT date FROM workouts WHERE id=?', (sid,)).fetchone()[0]
            date = None
            if task_day[0]:
                stamp = dt.datetime.fromisoformat(task_day[0].replace('Z', '+00:00'))
                date = stamp.astimezone(ZoneInfo(task_day[1] or 'Asia/Seoul')).date().isoformat()
            else:
                row_date = conn.execute('SELECT date FROM block WHERE id=?', (bid,)).fetchone()
                date = row_date[0] if row_date else None
            if date != day:
                raise ValueError('orphan task belongs to another day')
        life._tb_update(conn, bid, dict(note=note), bump_version=True)


def end_clock(day, clock, minutes):
    start = dt.datetime.fromisoformat('%sT%s' % (day, clock))
    end = start + dt.timedelta(minutes=minutes)
    if end.date() != start.date():
        raise ValueError('planned workout crosses the day boundary')
    return end.strftime('%H:%M')


def settle(db, day, sid):
    """Use the kit's linked-task transaction with local occurrence instants.

    The kit's experience writer requires occurred_on to agree with the date
    in occurred_at. A morning KST workout starts on the previous UTC date.
    Keep the same instant, expressed in the linked task's declared timezone.
    This adapter changes no global facade functions and writes no task SQL.
    """
    import brief_lib as BL
    life = BL.kit_life()

    class LocalOccurrence:
        def __getattr__(self, name):
            return getattr(life, name)

        def experience_ensure(self, conn, title, **kw):
            stamp, date = kw.get('occurred_at'), kw.get('occurred_on')
            if stamp and date:
                instant = dt.datetime.fromisoformat(stamp.replace('Z', '+00:00'))
                row = conn.execute('SELECT display_tz FROM timeblock WHERE id=?',
                                   (kw.get('block_id'),)).fetchone()
                if row and row[0]:
                    local = instant.astimezone(ZoneInfo(row[0]))
                    if local.date().isoformat() == date:
                        kw['occurred_at'] = local.isoformat()
            return life.experience_ensure(conn, title, **kw)

    with sqlite3.connect(db) as conn:
        conn.execute('BEGIN IMMEDIATE')
        tasks = life._workout_history.reconcile_completed(
            LocalOccurrence(), conn, day, session_id=sid)
        # Extend the existing linked-task close transaction. The kit has now
        # validated the actual times and the unique owned session/task link;
        # never rename a plan, an ambiguous task, or an unfinished workout.
        row = conn.execute('SELECT s.code FROM workouts w JOIN session_type s '
                           'ON s.id=w.session_type_id WHERE w.id=?', (sid,)).fetchone()
        if row and row[0]:
            title = PREFIX + row[0]
            for bid in tasks:
                old = conn.execute('SELECT title FROM timeblock WHERE id=?', (bid,)).fetchone()[0]
                if old != title:
                    life._tb_update(conn, bid, dict(title=title), bump_version=True)
        return tasks


def calendar_title(db, day, split=None):
    import training_style
    if training_style.mode(db) == 'weekday' and split:
        return PREFIX + split
    return GYM
