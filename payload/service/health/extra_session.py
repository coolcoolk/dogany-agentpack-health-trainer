"""The extra-session flow (owner 2026-12-04 12:23 / 12:26, ticket AHLT-139).

A session opened AFTER the week's regular quota is met (rx-calc verdict
`makeup`) is not decided by the engine or the agent: it asks ONE question
before any lineup is built or pinned, and the two answers lead to:

  next     -> a regular session of the next split (session-open --split);
              counts toward the week, feeds that split's progression, the
              start table is pinned at start.
  recover  -> this week's PLANNED lifts that were not performed, large muscle
              groups first, small last. Built here, at session start, so no
              mid-session rebuild is ever needed.

Recover procedure:
  1. list the lifts this week's program planned that were not performed
     (a lift done in fewer sets than planned counts as short; the shortfall
     is what gets planned);
  2. order them large muscle groups first, small last.
Each lift's part label is its PRIMARY mover (split_choice.REGION_OF).

Guards that still apply (makeup-session.md): day-5+ fatigue cap (no heavy
barbell compound) and the injury guard (caution-loaded lifts). A lift a guard
drops is reported on a RECOVER_GUARD line, never silently.

Copy lives in i18n/<lang>.json (health.extra_session.*); this file is ASCII.
Nothing here is a per-user literal: the quota is the program's rotation
length, the lifts and sets are the program's slots, the split is the queue.
"""
import datetime
import os
import sqlite3

import split_choice as SC

# Part order, large muscle groups first (legs/back/chest, then shoulders, then
# arms/calves/abs): split_choice.REGION_ORDER is that order.
REGION_RANK = {r: i for i, r in enumerate(SC.REGION_ORDER)}
# makeup-session.md "fatigue cap: day 5-6": from the 5th training day of the
# week on, no heavy barbell compound lift.
FATIGUE_CAP_DAY = 5
CHOICE_RECOVER = "recover"
CHOICE_NEXT = "next"
CHOICES = (CHOICE_RECOVER, CHOICE_NEXT)


def _copy(key, **kw):
    return SC._labels().i18n("health.extra_session." + key, "ko", **kw)


def week_bounds(today):
    d = datetime.date.fromisoformat(today)
    monday = d - datetime.timedelta(days=d.weekday())
    return monday.isoformat()


def _done_sets(db_path, today):
    """{exercise_name: working sets logged Monday..today}, and the distinct
    training dates of the week so far."""
    monday = week_bounds(today)
    sets, dates = {}, set()
    try:
        cx = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(db_path),
                             uri=True)
    except sqlite3.Error:
        return sets, dates
    try:
        rows = cx.execute(
            "SELECT w.date, ws.exercise_name, COALESCE(ws.set_kind,'working') "
            "FROM workouts w JOIN workout_sets ws ON ws.session_id = w.id "
            "WHERE w.date >= ? AND w.date <= ?", (monday, today)).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        cx.close()
    for date, name, kind in rows:
        dates.add(date)
        if kind in ("working", "hold"):
            sets[name] = sets.get(name, 0) + 1
    return sets, dates


def primary_region(name, muscle_map):
    """The lift's part: the region of its PRIMARY mover (bench press -> chest,
    never shoulders). None when the map has no primary muscle for it."""
    for muscle, role in muscle_map.get(name, ()):
        if role == "primary":
            return SC.REGION_OF.get(muscle, muscle)
    return None


def short_lifts(rx, program, db_path, today):
    """Step 1 + 2 of the owner's procedure: [{name, display, planned, done,
    sets (the shortfall), region, slot}] ordered large -> small muscle group
    (program order within a group)."""
    done, _dates = _done_sets(db_path, today)
    mm = rx.get_muscle_map(db_path)
    planned, order = {}, []
    for code in program.get("rotation") or []:
        day = (program.get("days") or {}).get(code) or {}
        for ex in day.get("exercises") or []:
            if not isinstance(ex, dict) or not ex.get("name"):
                continue
            name = ex["name"]
            try:
                n = int(ex.get("sets") or 0)
            except (TypeError, ValueError):
                n = 0
            if name not in planned:
                planned[name] = {"slot": dict(ex), "planned": 0}
                order.append(name)
            planned[name]["planned"] += n
    out = []
    for pos, name in enumerate(order):
        rec = planned[name]
        short = rec["planned"] - done.get(name, 0)
        if short <= 0:
            continue
        region = primary_region(name, mm)
        out.append({"name": name, "display": rec["slot"].get("display") or name,
                    "planned": rec["planned"], "done": done.get(name, 0),
                    "sets": short, "region": region, "slot": rec["slot"],
                    "_pos": pos})
    out.sort(key=lambda e: (REGION_RANK.get(e["region"], len(REGION_RANK)),
                            e["_pos"]))
    for e in out:
        e.pop("_pos")
    return out


def apply_guards(db_path, lifts, today):
    """Day-5+ fatigue cap and injury guard. Returns (kept, dropped) where
    dropped is [(name, reason)]. A guard that cannot be evaluated keeps the
    lift and says so (reason 'guard_unavailable' is reported by the caller)."""
    _done, dates = _done_sets(db_path, today)
    day_no = len(dates | {today})
    capped = day_no >= FATIGUE_CAP_DAY
    kept, dropped = [], []
    plan = cx = pool = compose_rank = None
    try:
        import free_session
        import compose_rank
        plan, cx = free_session.context(db_path)
        pool = {c["name"]: c for c in plan.candidates(cx)}
    except Exception:  # noqa: BLE001 -- reported by the caller, never silent
        plan = cx = pool = None
    for e in lifts:
        name = e["name"]
        if plan is not None:
            try:
                if plan.loads_caution_area(cx, name):
                    dropped.append((name, "injury_guard"))
                    continue
            except Exception:  # noqa: BLE001
                pass
            cand = pool.get(name)
            if capped and cand is not None:
                tags = compose_rank.enrich(cand).get("tags") or ()
                if "barbell_main" in tags:
                    dropped.append((name, "fatigue_cap_day_%d" % day_no))
                    continue
        kept.append(e)
    return kept, dropped, plan is not None


def recover_slots(lifts):
    """Program slot dicts (the program's own sets/reps/load facts) with the
    sets cut to what is short, renumbered 1..n in the recover order."""
    out = []
    for i, e in enumerate(lifts):
        slot = dict(e["slot"])
        slot["slot"] = i + 1
        # `priority` is the loader's single order authority (rx-calc
        # apply_slot_priority_order): the program days' own priorities would
        # re-sort this lineup, so the recover order is written there too.
        slot["priority"] = i + 1
        slot["sets"] = e["sets"]
        out.append(slot)
    return out


def parts_short(lifts):
    """Region labels of the short lifts, large -> small, no repeats."""
    seen, out = [], []
    for e in lifts:
        r = e["region"]
        if r and r not in seen:
            seen.append(r)
            out.append(SC.region_ko(r))
    return out


def question_lines(quota, lifts, next_split):
    """The confirmed card, line by line (owner 2026-12-04 12:23)."""
    parts = parts_short(lifts)
    if parts:
        opt1 = _copy("opt_recover", parts=" \u00b7 ".join(parts))
    else:
        opt1 = _copy("opt_recover_none")
    return [_copy("head", quota=quota), _copy("ask"), "", opt1,
            _copy("opt_next", split=next_split or "")]


def buttons():
    return [_copy("btn_recover"), _copy("btn_next")]


def emit_question(quota, lifts, next_split):
    """session-open stdout when the extra-session question is due. Nothing was
    opened; the agent says the card verbatim with its buttons, and the tap
    comes back as `session-open --extra recover|next`."""
    lines = ["EXTRA_QUESTION quota=%s next=%s short=%d -- nothing was opened "
             "and nothing is pinned. Say EXACTLY the card below (copy "
             "verbatim, no lineup, no advice), then the buttons as the last "
             "line. On the tap run `session-open --extra recover` (1) or "
             "`session-open --extra next` (2); never build a lineup yourself."
             % (quota, next_split or "NONE", len(lifts)),
             "EXTRA_CARD_BEGIN"]
    lines += question_lines(quota, lifts, next_split)
    lines.append("EXTRA_CARD_END")
    lines.append("[[OPTIONS: %s]]" % " | ".join(buttons()))
    return lines
