#!/usr/bin/env python3
"""Health pack's ONE daily pin card (owner 2026-10-02 12:41-13:00).

    <title: date + weekday>

    [week]   week grid with [today], then remaining sessions and health events
    [today]  training day before its session: header + the static lineup
             ([ ] rows, exercise-enter.render_lineup_preview); after the
             session: the closeout card's rows ([v] / [\u25ba] / [ ]); rest day:
             one line
    [diet]   the kit meal card's body (rows, two formula lines, signed tail)
    Week and workout modules share the kit SDK pin layout (dev.60 fallback).

Every word is copy (ui_labels.i18n, health.pin.* / health.weekday.*); this
file stays ASCII. The diet numbers come from the kit meal card only
(kit_life meal_card_render, the card `meal-card` prints; the target it shows
is the pack's diet-target provider). While a workout
session is live its card is a SEPARATE pinned message (the "workout" session
pin, DGN-2262) and this card is held as it was (pin() returns 'session');
close-out re-renders it. The goal and weekly progress lines of the old board
are gone (the weekly retro carries the goal check).

pin() is the one writer of this section; it runs from the morning brief
(health-brief), the session close-out and the diet-status card after a meal
log (card.py).

A diet read that FAILS while the kit is installed (live 2026-10-08 14:56: a
pin with no [diet] block although two meals were logged; a re-run minutes
later was fine) keeps the [diet] lines this owner published earlier the same
day, read back from the section store, and says so once on stderr. Only a
missing kit drops the section.

Concurrency: pin() may run twice at once (the kit spawns this file after
every meal / workout write). status-footer --pin-set already serialises the
store's read-modify-write under its own flock and writes tmp + os.replace, so
two publishes never corrupt dashboard-sections.json; but it is last-writer-
wins, so pin() also holds its own lock (PIN_LOCK) across read + render +
publish -- the later run renders after the earlier one published, and a pin
rendered from an older database read never lands last.
"""
import argparse
from contextlib import closing
import datetime as dt
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX: lock-free best effort
    fcntl = None

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PIN_OWNER = "health-workbench"
FOOTER = ROOT / "routines" / "status-footer.py"
BOT_DIR = Path(os.environ.get("WARG_DASHBOARD_FILE", ROOT / ".telegram_bot" / "dashboard.md")).parent
DB = ROOT / "database" / "kit_life.db"
STATE = ROOT / "files" / "program" / ".program-plan.json"
SECTIONS = "dashboard-sections.json"   # status-footer's section store
SESSION_PINS = "session-pins.json"     # status-footer's session-pin leases
PIN_LOCK = ".health-workbench.lock"    # serialises pin() runs (bot dir)
PIN_LOCK_SECS = 30.0
sys.path.insert(0, str(HERE))
import ui_labels as UL  # noqa: E402
import program_start
from quote_blocks import quote as html_quote
from cardio_activities import activities as cardio_activities
from pin_layout import helpers as pin_helpers

# Weekday labels are copy (owner 2026-10-02): health.weekday.short.*.
WEEKDAYS = [UL.weekday_short(d) for d in UL.WEEKDAY_ORDER]
SUPPLEMENT = "\ubcf4\ucda9"       # session_type.code of a makeup (supplement) day
CARDIO_CELL = "\uc720"             # the calendar cell of a cardio-only day
CARDIO = "\uc720\uc0b0\uc18c"     # workout_types.category of a cardio log
PLANNED_SUFFIX = " (\uc608\uc815)"  # the kit's not-yet-eaten meal marker


def rows(db, sql, args=()):
    try:
        return db.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []


def number(value):
    return format(int(round(float(value or 0))), ",")


def md(day):
    if isinstance(day, str):
        day = dt.date.fromisoformat(day[:10])
    return f"{day.month}/{day.day}"


def week_workouts(db, start, end):
    return rows(db, "SELECT w.id,w.date,s.code,wc.category,wc.subtype,w.note,w.minutes "
                "FROM workouts w LEFT JOIN session_type s ON s.id=w.session_type_id "
                "LEFT JOIN (SELECT c.workout_id,group_concat(DISTINCT t.category) category, "
                "group_concat(t.subtype, ', ') subtype FROM workout_classifications c "
                "JOIN workout_types t ON t.id=c.type_id GROUP BY c.workout_id) wc "
                "ON wc.workout_id=w.id WHERE w.date BETWEEN ? AND ? ORDER BY w.id", (start, end))


def is_cardio(category):
    return bool(category) and CARDIO in category


def rotation_offset(db, rotation, before, anchor=None):
    """Use the same accepted-program boundary as setup and the morning brief."""
    return program_start.rotation_offset(db, rotation, before, anchor)


def _db_file(db):
    try:
        return db.execute("PRAGMA database_list").fetchone()[2] or None
    except (sqlite3.Error, TypeError, IndexError):
        return None


def _load(name, path):
    import importlib.machinery
    import importlib.util
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        loader = importlib.machinery.SourceFileLoader(name, str(path))
        spec = importlib.util.spec_from_loader(name, loader)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = prev


# ---------------------------------------------------------------------------
# [diet]
# ---------------------------------------------------------------------------
PORTION = re.compile(r"\s+\d+(?:\.\d+)?\s*(?:g|kg|ml|l)$", re.I)


def short_name(name):
    """A meal's name for one pin line: the planned marker, every
    parenthesised note and a trailing portion dropped ('A (B) 230g' -> 'A')."""
    n = str(name or "").strip()
    if n.endswith(PLANNED_SUFFIX.strip()):
        n = n[:-len(PLANNED_SUFFIX.strip())]
    got = re.sub(r"\s+", " ", re.sub(r"\s*\([^)]*\)", "", n)).strip()
    got = PORTION.sub("", got).strip()
    return got or n.strip()


DIET_ERROR = []    # the swallowed kit_diet exception(s) of this process
_DIET_LOGGED = []  # set once the failure went to stderr


def kit_present():
    """The kit SDK file brief_lib.kit_life loads is installed."""
    try:
        import brief_lib as BL
        path = (os.environ.get("KIT_LIFE_PY")
                or os.path.join(BL.PROJECT_ROOT, "database", "kit_life.py"))
        return os.path.isfile(path)
    except BaseException:  # noqa: BLE001
        return False


def kit_diet(db, day):
    """The day's meal dicts (type, name, kcal, carbs, protein, fat, caffeine),
    slot-ordered, planned rows included (the retro rows mark them), or None
    when the kit is not reachable or the read failed (the exception lands in
    DIET_ERROR). The numbers shown come from the kit card (kit_card)."""
    try:
        import brief_lib as BL
        with BL.quiet():
            life = BL.kit_life()
            db_file = _db_file(db)
            if db_file:
                life.DB_PATH = db_file
            card = life.load_card_data(day.isoformat(), conn=db)
        rank = getattr(life, "_MEAL_SLOT_RANK", {}) or {}
    except BaseException as e:  # noqa: BLE001 -- no diet data this run
        DIET_ERROR.append(e)
        return None
    meals = list((card or {}).get("meals") or ())
    order = {id(m): i for i, m in enumerate(meals)}
    meals.sort(key=lambda m: (rank.get(m.get("type") or "", 9), order[id(m)]))
    return meals


def kit_card(db, day, lang=None):
    """The kit's structured nutrition block, or None on an unreadable kit.

    Text, sections and eaten totals come from the same snapshot. Consumers
    never recover numeric facts or section boundaries from rendered text.
    """
    try:
        import brief_lib as BL
        with BL.quiet():
            life = BL.kit_life()
            db_file = _db_file(db)
            if db_file:
                life.DB_PATH = db_file
            return life.nutrition_block(db, day.isoformat(), variant='retro',
                                        lang=lang, today=day.isoformat())
    except BaseException as e:  # noqa: BLE001 -- keep the published pin on failure
        DIET_ERROR.append(e)
        return None


def is_planned(meal):
    return str(meal.get("name") or "").rstrip().endswith(PLANNED_SUFFIX.strip())


def split_meals(meals):
    """(eaten rows, planned rows): owner rule 2026-10-22 -- totals, goals and
    remaining count the eaten rows only."""
    return ([m for m in meals if not is_planned(m)],
            [m for m in meals if is_planned(m)])


def totals(meals):
    t = {k: sum(float(m.get(k) or 0) for m in meals)
         for k in ("kcal", "carbs", "protein", "fat", "sugar", "caffeine")}
    t["carb"] = t.pop("carbs")
    return t


def formula_rows(body):
    """The card's two formula lines (the \u2514 rows), verbatim."""
    return [ln for ln in body
            if ln.lstrip().startswith(("\u2514 \uae30\ucd08 ", "\u2514 NEAT "))]


def eaten_intake(conn, day, data=None):
    """Eaten intake from typed snapshot facts, including fractional amounts."""
    card = data if data is not None else kit_card(conn, day)
    if card is None:
        return None
    snap = card.snapshot
    return dict(meals=len(snap.eaten_rows), kcal=snap.eaten['kcal'],
                protein=snap.eaten['protein'])


def published_text(bot_dir):
    """This owner's last published pin text from the section store, or None."""
    try:
        store = json.loads((Path(bot_dir) / SECTIONS).read_text(encoding="utf-8"))
        text = (store.get("sections") or {}).get(PIN_OWNER, {}).get("text")
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    return text if isinstance(text, str) else None


def kept_diet(previous, day, lang=None):
    """The diet section of `previous` (a published pin text) when its title
    is today's title, else '': a failed read keeps the same day's section
    and never carries yesterday's meals into today."""
    if not previous:
        return ""
    title = UL.i18n("health.pin.title", lang, date=md(day),
                    weekday=UL.i18n("health.weekday.abbr."
                                    + UL.WEEKDAY_ORDER[day.weekday()], lang))
    if previous.split("\n")[0].strip() != title.strip():
        return ""
    label = re.escape(UL.i18n("health.pin.diet_label", lang))
    got = re.search(r"^%s\n```\n.*?\n```(?:\n[^\n]*)?(?=\n\n|\Z)" % label,
                    previous, re.S | re.M)
    return got.group(0) if got else ""


def _log_diet_failure():
    if _DIET_LOGGED:
        return
    _DIET_LOGGED.append(True)
    e = DIET_ERROR[-1] if DIET_ERROR else None
    sys.stderr.write("workbench: diet read failed (%s: %s); keeping today's "
                     "published diet section if any\n"
                     % (type(e).__name__ if e else "?", e if e else "no detail"))


def diet_text(card, lang=None):
    """Pin body and food log from the shared renderer in one code block."""
    body = card.sections['body']
    log = card.sections.get('log', ())
    if len(log) > 1:
        body += ('',) + log
    return (UL.i18n("health.pin.diet_label", lang) + "\n```\n" +
            "\n".join(body) + "\n```")


def diet_section(db, day, lang=None, data=None, previous=None):
    """Read the structured card; a failed read keeps today's published pin."""
    card = data if data is not None else kit_card(db, day, lang)
    if card is None and data is None and kit_present():
        _log_diet_failure()
        return kept_diet(previous, day, lang)
    return diet_text(card, lang) if card else ""


def diet_rows(db, day, lang=None, data=None):
    """Approved retro: kit header and nutrition body, without extra meal rows."""
    card = data if data is not None else kit_card(db, day, lang)
    return card.text.splitlines() if card is not None else []


# ---------------------------------------------------------------------------
# [week]
# ---------------------------------------------------------------------------
def week_cells(db, state, day, done):
    """({MON..SUN: cell code}, {MON..SUN: 'done'|'today'}) of day's week
    for the calendar. A day with a session shows the split it trained, the
    supplement code for a supplement day, the cardio mark for a cardio-only
    day (also off the plan); any other session is the rest glyph. Every
    attended day is done once closed or past (full or partial alike); a
    planned day still ahead takes the next split in the rotation; a missed
    planned day is rest (the queue shifts). Supplement / cardio come from
    the recorded session type / workout category, never from a title.
    Cardio logs do not advance the rotation."""
    rotation = (state.get("structure") or {}).get("rotation") or []
    planned = (state.get("days") or {}).get("weekdays") or []
    import training_style
    fixed = training_style.binding(state) if training_style.mode_on(db) == 'weekday' else {}
    week = day - dt.timedelta(days=day.weekday())
    anchor = state.get("start_anchor")
    cursor = rotation_offset(db, rotation, week.isoformat(), anchor)
    days, status = {}, {}
    for i, key in enumerate(UL.WEEKDAY_ORDER):
        date = week + dt.timedelta(days=i)
        if date == day:
            status[key] = "today"
        logs = done.get(date.isoformat(), [])
        sessions = [x for x in logs if not is_cardio(x[1])]
        # today's cardio alone does not close a planned training day
        first_day = (program_start.valid(anchor, rotation)
                     and anchor['date'] == date.isoformat())
        slot = ((key in planned or first_day) and rotation
                and not program_start.before_start(date, rotation, anchor))
        pending = date == day and not sessions and slot
        if logs and date <= day and not pending:
            code = next((x[0] for x in sessions if x[0] in rotation), None)
            if code:
                if program_start.valid(anchor, rotation):
                    # Preserve the recorded cell, but old-program done days
                    # cannot consume a slot in the new program's queue.
                    cursor = rotation_offset(db, rotation, (
                        date + dt.timedelta(days=1)).isoformat(), anchor)
                else:
                    cursor = (rotation.index(code) + 1) % len(rotation)
                days[key] = code
            elif any(x[0] == SUPPLEMENT for x in sessions):
                days[key] = SUPPLEMENT
            elif len(sessions) < len(logs):
                days[key] = CARDIO_CELL
            else:
                days[key] = None
            if date < day or all(x[3] is not None for x in sessions):
                status[key] = "done"
        elif date >= day and slot:
            days[key] = fixed.get(key) or rotation[cursor]
            cursor = (cursor + 1) % len(rotation)
    return days, status


def week_section(days, status, day, lang=None, grid=None):
    """(header, the kit's calendar rows): the header sits outside the quote,
    the rows are its one quote block (the life agent's quote style)."""
    year, week, _ = day.isocalendar()
    start = day - dt.timedelta(days=day.weekday())
    if grid is None:
        grid = pin_helpers()[2]
    calendar = grid(day, lambda date: UL.kit_cell(
        days.get(UL.WEEKDAY_ORDER[date.weekday()])), lang)
    head = UL.i18n("health.pin.week", lang, year=year, week=week, start=md(start),
                   end=md(start + dt.timedelta(days=6)))
    return head, calendar


def program_state(state, program):
    """Use the confirmed YAML rotation for both grid and list; keep plan days."""
    if program and Path(program).is_file():
        import brief_lib as BL
        try:
            with BL.quiet():
                rotation = BL.rx_calc().load_yaml(str(program)).get("rotation")
            if rotation:
                return dict(state, structure=dict(state.get("structure") or {},
                                                   rotation=rotation))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return state


def week_health_events(db, day):
    """Pending health calendar occurrences, in Seoul time; no routine writes.

    Regular gym occurrences already have their rotation entry. Keep extra
    appointments and measurements, excluding cancelled/settled/travel rows.
    """
    import brief_lib as BL
    tz = ZoneInfo("Asia/Seoul")
    monday = day - dt.timedelta(days=day.weekday())
    end = monday + dt.timedelta(days=7)
    def utc(date):
        return dt.datetime.combine(date, dt.time(), tz).astimezone(
            dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    regular = {r[0] for r in rows(db,
        "SELECT recurrence_id,title FROM routine_def WHERE status='active'")
        if BL.EXERCISE_WORDS.search(r[1] or "")
        and not BL.MEASURE_WORDS.search(r[1] or "")}
    found = rows(db,
        "SELECT title,start_at,schedule_kind,owning_agent,recurrence_id "
        "FROM timeblock WHERE start_at>=? AND start_at<? "
        "AND status IN ('open','scheduled') AND settled_at IS NULL "
        "AND COALESCE(block_class,'')<>'travel' ORDER BY start_at,id",
        (utc(day), utc(end)))
    result = {}
    for title, stamp, kind, owner, recurrence in found:
        if recurrence and recurrence in regular:
            continue
        if owner != "health" and not (BL.EXERCISE_WORDS.search(title or "")
                                      or BL.MEASURE_WORDS.search(title or "")):
            continue
        try:
            date = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            date = date.replace(tzinfo=dt.timezone.utc) if date.tzinfo is None else date
            date = date.astimezone(tz)
        except (ValueError, TypeError):
            continue
        label = ((date.strftime("%H:%M") + " ") if kind == "timed" else "") + (title or "")
        result.setdefault(date.date(), []).append(label)
    return result


def week_items(db, state, day, days, status, lang=None):
    """One row per remaining day, using exactly the grid's shifted rotation."""
    events = week_health_events(db, day)
    monday = day - dt.timedelta(days=day.weekday())
    planned = (state.get("days") or {}).get("weekdays") or []
    out = []
    for i, key in enumerate(UL.WEEKDAY_ORDER):
        date = monday + dt.timedelta(days=i)
        if date < day:
            continue
        items = []
        if key in planned and days.get(key) and status.get(key) != "done":
            items.append(days[key])
        items.extend(events.get(date, []))
        if items:
            out.append("%s %s  %s" % (UL.i18n("health.weekday.abbr." + key, lang),
                                       md(date), " \u00b7 ".join(items)))
    return out


# ---------------------------------------------------------------------------
# [today]
# ---------------------------------------------------------------------------
def plan_minutes(state, split):
    """The day length the program consult said for `split`, or None
    (brief_lib.plan_minutes -- the one reader)."""
    import brief_lib as BL
    return BL.plan_minutes(state, split)


def today_lineup(db, program, day, lang=None, state=None, split=None):
    """Training day before its session: (header, lineup rows) from rx-calc
    (the prescription the session opens with), or None when there is no
    program / no prescription / no lineup. The header's minutes are the
    plan's whole-day figure (plan_minutes: the number the consult said),
    else rx-calc's lifting estimate."""
    if not program or not Path(program).is_file():
        return None
    try:
        import brief_lib as BL
        db_file = _db_file(db)
        with BL.quiet():
            kwargs = {"rotation_day_override": split} if split else {}
            rx = BL.rx_calc().calc_rx(str(program), day.isoformat(), db_file, **kwargs)
        ex = [e for e in (rx or {}).get("exercises") or () if e.get("sets")]
        split = split or (rx or {}).get("rotation_day")
        if not ex or not split:
            return None
        ee = _load("workbench_exercise_enter", HERE / "exercise-enter")
        with BL.quiet():
            lineup = ee.render_lineup_preview(ex, db_file)
        if not lineup:
            return None
        head = UL.i18n("health.pin.today", lang, split=split, lifts=len(ex),
                       minutes=BL.session_estimate_minutes(
                           split, ex, str(program), state=state))
        return head, lineup
    except BaseException as e:  # noqa: BLE001 -- the split line is the fallback
        sys.stderr.write("workbench: today's lineup unavailable (%s: %s); "
                         "showing the split line only\n"
                         % (type(e).__name__, e))
        return None


def short_lift_name(slot, lang=None):
    """The closed pin's short lift name: the i18n override
    health.pin.short.<exercise> (grip / equipment prefix dropped), else the
    program's display minus its trailing parenthetical."""
    name = slot.get("name") or ""
    got = UL.i18n("health.pin.short." + name, lang) if name else ""
    if not got:
        ee = _load("workbench_exercise_enter", HERE / "exercise-enter")
        got = ee.card_base_name(slot.get("display") or name)
    from exercise_identity import resolve
    return UL.exercise_laterality_name(got, resolve(name, slot=slot).get('laterality'),
                                       code=lang)


def closed_lines(sc, ee, slots, cs, code, minutes, lang=None):
    """A CLOSED session's [today] section (owner 2026-10-15): (header, rows)
    -- one line per slot in plan order (name . top working weight . N sets,
    or 'not done'). A lift with any working set counts done."""
    prog = (cs or {}).get("progress") or {}
    rows = []
    for idx, slot in enumerate(slots):
        p = prog.get(idx) or {}
        name = short_lift_name(slot, lang)
        done = int(p.get("done") or 0)
        if not done:
            rows.append(UL.i18n("health.pin.closed_skipped", lang, names=name))
            continue
        weight = p.get("weight")
        if weight is not None and p.get("unit") == "lb":
            import stack_unit
            rows.append(UL.i18n("health.pin.closed_row_lb", lang, name=name, sets=done,
                                weight=stack_unit.lb_num(weight)))
            continue
        rows.append(UL.i18n(
            "health.pin.closed_row" if weight is None
            else "health.pin.closed_row_kg", lang, name=name,
            sets=done, weight=sc._fmt_num(weight) if weight is not None else ""))
    head = UL.i18n("health.pin.closed", lang, split=code, minutes=number(minutes))
    return head, rows


def logged_slots(db, wid, slots, cs, sc):
    """Resolve executed lifts in plan order: lift/slot identity before name.

    Legacy sessions have slot_num only; v2 sets belong to workout_lifts.
    Names are a fallback only for rows lacking either identity. Only logged
    working/hold rows count, so planned sets and warmups cannot mark a slot done.
    """
    cur = db.execute('PRAGMA table_info(workout_sets)')
    cols = {r[1] for r in cur}
    if not {'exercise_name', 'set_seq', 'weight_kg'} <= cols:
        return slots, cs
    cur = db.execute('SELECT * FROM workout_sets WHERE session_id=? ORDER BY id', (wid,))
    names = [c[0] for c in cur.description]
    working = [dict(zip(names, row)) for row in cur.fetchall()]
    working = [r for r in working if (r.get('set_seq') or 0) >= 1
               and r.get('set_kind') in (None, 'working', 'hold')
               and r.get('row_status') in (None, 'logged')]
    lifts = {}
    try:
        cur = db.execute('SELECT * FROM workout_lifts WHERE session_id=?', (wid,))
        names = [c[0] for c in cur.description]
        lifts = {r['id']: r for r in (dict(zip(names, row)) for row in cur.fetchall())}
    except sqlite3.Error:
        pass  # legacy schemas have no lift table
    result, progress = [], {}
    for idx, original in enumerate(slots):
        slot = dict(original)
        position = slot.get('slot_num') or idx + 1

        def matches(row):
            lift = lifts.get(row.get('lift_id'))
            if slot.get('lift_id') is not None:
                return row.get('lift_id') == slot['lift_id']
            if lift and lift.get('slot_num') is not None:
                return lift['slot_num'] == position
            if row.get('slot_num') is not None:
                return row['slot_num'] == position
            return row.get('exercise_name') == slot.get('name')

        logged = [r for r in working if matches(r)]
        if logged:
            latest = logged[-1]
            lift = lifts.get(latest.get('lift_id')) or {}
            name = lift.get('exercise_name') or latest['exercise_name']
            if name != slot.get('name'):
                slot.update(name=name, display=name if re.search(r'[\uac00-\ud7a3]', name)
                            else sc.exercise_ko(name))
            import stack_unit                    # AHLT-128: display loads only
            weights = [stack_unit.shown_kg(wid, name, r['weight_kg'])
                       for r in logged if r['weight_kg'] is not None]
            progress[idx] = dict(done=len(logged), weight=max(weights) if weights else None,
                                 total=slot.get('sets'))
            # AHLT-119: a pound stack's pin reads lb
            if stack_unit.lb_value(progress[idx]['weight']):
                progress[idx]['unit'] = 'lb'
        else:
            progress[idx] = dict(done=0)
        result.append(slot)
    return result, dict(cs or {}, progress=progress)


def session_lines(db, program, wid, code, minutes, lang=None):
    """A session today: (header, rows) -- the closeout card's rows
    (session-closeout.close_rows over exercise-enter.gather_card_state:
    [v] done, [\u25ba] ended short, [ ] not started), or None."""
    if not program or not Path(program).is_file() or not code:
        return None
    try:
        import brief_lib as BL
        db_file = _db_file(db)
        with BL.quiet():
            sc = _load("workbench_closeout", HERE / "session-closeout")
            slots = sc._close_slots(sc.include_unstarted([], str(program), code),
                                    str(program), code)
            if not slots:
                return None
            for slot, planned in zip(slots, sc.planned_exercises(str(program), code)):
                for identity in ('slot_num', 'lift_id'):
                    if planned.get(identity) is not None:
                        slot[identity] = planned[identity]
            ee = sc._sibling("closeout_exercise_enter", "exercise-enter")
            cs = ee.gather_card_state(db_file, str(program), wid, slots,
                                      rotation_day=code)
            if minutes:
                slots, cs = logged_slots(db, wid, slots, cs, sc)
                return closed_lines(sc, ee, slots, cs, code, minutes, lang)
            got = sc.close_rows(slots, cs)
        out = []
        for mark, name, value in got:
            out.append("%s %s" % (mark, name))
            if value:
                out.append("    " + value)
        if minutes:
            head = UL.i18n("health.pin.today_done", lang, split=code,
                           lifts=len(slots), minutes=number(minutes))
        else:
            head = UL.i18n("health.pin.today_split", lang, split=code)
        return head, out
    except BaseException:  # noqa: BLE001 -- the split line is the fallback
        return None


# ---------------------------------------------------------------------------
# the pin
# ---------------------------------------------------------------------------
def quote(rows):
    """Sanitizer input, following kit_life._day_pin_quote.

    Defuse data tag openers; the consumer sanitizer escapes entities itself.
    Pre-escaping here would display literal entities on Telegram.
    """
    return [html_quote([r.rstrip() for r in rows])]


def render(db, state, today=None, program=None, lang=None, previous=None):
    """The pin text."""
    return render_pin(db, state, today, program, lang, previous=previous)[1]


def render_pin(db, state, today=None, program=None, lang=None, diet=None,
               previous=None, session=None):
    """(kind, text): kind 'lineup' (a training day before its session: the
    pin carries today's lineup) or 'pin'. `diet` = (card body, tail pattern)
    injects the card (tests); default: the kit's meal card. `previous` = the pin text
    published before (the store's), the source of a failed read's diet."""
    now = (today if isinstance(today, dt.datetime) else
           dt.datetime.combine(today, dt.time(12, 30)) if today else
           dt.datetime.now(ZoneInfo("Asia/Seoul")))
    day = now.date()
    state = program_state(program_start.published_view(state) or state, program)
    key = UL.WEEKDAY_ORDER[day.weekday()]
    week = day - dt.timedelta(days=day.weekday())
    done = {}
    for wid, date, code, category, sub, _note, minutes in week_workouts(
            db, week.isoformat(), (week + dt.timedelta(days=6)).isoformat()):
        done.setdefault(date, []).append((code, category, wid, minutes, sub))
    days, status = week_cells(db, state, day, done)
    rotation = (state.get("structure") or {}).get("rotation") or []
    planned = (state.get("days") or {}).get("weekdays") or []

    registry, block, grid, _ = pin_helpers()
    sections = registry()
    title = UL.i18n("health.pin.title", lang, date=md(day),
                    weekday=UL.i18n("health.weekday.abbr." + key, lang))
    food = diet_section(db, day, lang, diet, previous)
    week_head, calendar = week_section(days, status, day, lang, grid)
    sections.register("workbench", "week_grid", 10,
                      lambda data: block(calendar, title=week_head, style="plain"))
    remaining = week_items(db, state, day, days, status, lang)
    sections.register("workouts", "week_items", 10, lambda data: block(remaining))
    head, rows = None, []

    from workout_plan import planned as workout_planned
    explicit = workout_planned(db, day)
    explicit_split = explicit[2] if explicit else None
    kind = "pin"
    trained = [x for x in done.get(day.isoformat(), []) if not is_cardio(x[1])]
    if session is not None:
        # Canonical v2 owns today's progress; the existing composer still owns
        # week calendar, remaining agenda, cardio overlap and diet placement.
        head, rows = session
    elif trained:
        code, cat, wid, minutes, sub = next(
            (x for x in reversed(trained) if x[0]), trained[-1])
        got = session_lines(db, program, wid, code, minutes, lang)
        if got:
            head, rows = got
        else:
            head = UL.i18n("health.pin.today_split", lang,
                           split=code or sub or cat or days.get(key) or "")
    elif explicit_split:
        got = today_lineup(db, program, day, lang, state, split=explicit_split)
        kind = "lineup"
        head, rows = got or (UL.i18n("health.pin.today_split", lang, split=explicit_split), [])
    elif ((key in planned or (
              program_start.valid(state.get('start_anchor'), rotation)
              and state['start_anchor']['date'] == day.isoformat())) and rotation
          and not program_start.before_start(day, rotation, state.get('start_anchor'))):
        got = today_lineup(db, program, day, lang, state,
                           split=state['start_anchor']['session'] if (
                               program_start.valid(state.get('start_anchor'), rotation)
                               and state['start_anchor']['date'] == day.isoformat()) else None)
        if got:
            kind = "lineup"
            head, rows = got
        else:
            head = UL.i18n("health.pin.today_split", lang,
                           split=days.get(key) or rotation[0])
    else:
        head = UL.i18n("health.pin.rest", lang)
    rows = list(rows)
    for activity in cardio_activities(db, day.isoformat()):
        rows.append(UL.i18n('health.pin.cardio', lang, name=activity['label'],
                           minutes=number(activity['minutes']),
                           kcal=number(activity['kcal']) if activity.get('kcal') is not None else '?'))
    # Preserve the live session's [\u25ba] marker too (older kit item helpers only
    # know the three closed-session checkboxes). Continuation rows stay put.
    workout_rows = [r if re.match(r"^(?:\[[ v\u25ba\-]\] |[0-9]+[.)] |\u2022 |\s)", r)
                    else "\u2022 " + r for r in rows]
    sections.register("workouts", "today", 10, lambda data:
                      block(workout_rows, title=head, style="plain") if workout_rows
                      else re.sub(r"<(?=[/A-Za-z])", "<\u2060", head))
    sections.register("diet", "today", 20, lambda data: food)
    return kind, sections.render({}, header=title)


def program_of(state_path):
    """program.yaml beside the plan state (files/program/)."""
    return Path(state_path).parent / "program.yaml"


def refresh(db_path=DB, state_path=STATE, today=None, bot_dir=BOT_DIR):
    return pin(db_path, state_path, today, bot_dir) is not None


def _pin_lock(bot_dir):
    """An open, flock'd PIN_LOCK file (close it to release), or None: no
    fcntl, or still held after PIN_LOCK_SECS (then run unlocked -- the
    footer's own flock still keeps the store whole)."""
    if fcntl is None:
        return None
    try:
        fh = open(Path(bot_dir) / PIN_LOCK, "a+")
    except OSError:
        return None
    deadline = time.monotonic() + PIN_LOCK_SECS
    while True:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except OSError:
            if time.monotonic() >= deadline:
                fh.close()
                return None
            time.sleep(0.05)


def session_live(bot_dir, now=None):
    """True while the workout session pin (DGN-2262, the session's own second
    pinned message) holds a live lease in session-pins.json. The day card is
    held still for that time, so the owner's day-card pin stays exactly as it
    was until close-out re-renders it. Unreadable store -> False (the day card
    is the safe default)."""
    try:
        sessions = json.loads((Path(bot_dir) / SESSION_PINS).read_text()).get("sessions") or {}
        expiry = (sessions.get("workout") or {}).get("expires_at")
        return isinstance(expiry, (int, float)) and expiry > (time.time() if now is None else now)
    except (OSError, ValueError, AttributeError):
        return False


def pin(db_path=DB, state_path=STATE, today=None, bot_dir=BOT_DIR):
    """Publish the pin section (the ONE writer of this section). Returns
    the kind published -- 'lineup' | 'pin' | 'cleared' | 'session' (a live
    workout session: the day card is held unchanged) -- or None when nothing
    was applied."""
    if not Path(bot_dir).is_dir() or not FOOTER.is_file():
        return None
    lock = _pin_lock(bot_dir)
    try:
        return _pin(db_path, state_path, today, bot_dir)
    finally:
        if lock is not None:
            lock.close()


def _read_conn(db_path):
    """A connection that can read and never write. mode=ro cannot create a
    WAL db's -shm, so the first reader on a cold db (the morning brief runs
    before any other connection) failed every read -- no [diet], no week
    marks -- while the lineup (its own connection) still showed. query_only
    refuses writes and lets sqlite make the -shm."""
    conn = sqlite3.connect("file:%s" % db_path, uri=True)
    conn.execute("PRAGMA query_only=ON")
    return conn


def _pin(db_path, state_path, today, bot_dir):
    try:
        kind = "cleared"
        with closing(_read_conn(db_path)) as db:
            state = json.loads(Path(state_path).read_text()) if Path(state_path).exists() else {}
            body = ""
            in_force = program_start.published_view(state, state_path)
            if in_force is not None:
                kind, body = render_pin(db, in_force, today, program_of(state_path),
                                        previous=published_text(bot_dir))
        env = dict(os.environ, DOGANY_BOT_DATA_DIR=str(bot_dir))
        if not body:
            # owner 2026-09-27 16:44: no pin until onboarding has written a
            # program -- mid-consult the workbench would show placeholders.
            ok = subprocess.run([sys.executable, str(FOOTER), "--pin-clear", PIN_OWNER],
                                text=True, capture_output=True, env=env,
                                timeout=15).returncode == 0
            return kind if ok else None
        store = Path(bot_dir) / SECTIONS
        try:
            sections = json.loads(store.read_text()).get("sections", {})
        except (OSError, ValueError):
            sections = {}
        if "workout" in sections or session_live(bot_dir):
            return "session"
        ok = subprocess.run([sys.executable, str(FOOTER), "--pin-set", PIN_OWNER],
                            input=body, text=True, capture_output=True, env=env,
                            timeout=15).returncode == 0
        return kind if ok else None
    except (OSError, sqlite3.Error, ValueError, subprocess.TimeoutExpired):
        return None


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB))
    ap.add_argument("--state", default=str(STATE))
    ap.add_argument("--today")
    ap.add_argument("--render", action="store_true")
    args = ap.parse_args()
    day = dt.date.fromisoformat(args.today) if args.today else None
    if args.render:
        with closing(sqlite3.connect("file:%s?mode=ro" % args.db, uri=True)) as conn:
            state = json.loads(Path(args.state).read_text()) if Path(args.state).exists() else {}
            print(render(conn, state, day, program_of(args.state),
                         previous=published_text(BOT_DIR)))
    else:
        sys.exit(0 if refresh(args.db, args.state, day) else 1)
