"""Daily retro completeness gate; meal writes belong to the shared meal-log lane.

The kit database stays read-only. Per-day answers live on the health state
surface, scoped to the database, and never masquerade as zero-kcal meals.
"""
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import tempfile

import brief_lib as BL

LOW_INTAKE_RATIO = 0.50
HISTORY_DAYS = 14
MIN_HISTORY_DAYS = 3
USUAL_SLOT_RATIO = 0.50


def meals(conn, day):
    with BL.quiet():
        return [list(r) for r in BL.kit_life().meal_find(day.isoformat(), conn=conn)]


def gap(conn, day):
    """Only observed slots become usual; no breakfast/lunch/dinner defaults."""
    today = meals(conn, day)
    present = {r[2] for r in today}
    counts, logged_days = {}, 0
    for n in range(1, HISTORY_DAYS + 1):
        slots = {r[2] for r in meals(conn, day - datetime.timedelta(days=n)) if r[2]}
        if slots:
            logged_days += 1
        for slot in slots:
            counts[slot] = counts.get(slot, 0) + 1
    missing = sorted(s for s, n in counts.items() if logged_days >= MIN_HISTORY_DAYS
                     and n / logged_days >= USUAL_SLOT_RATIO and s not in present)
    target = BL.diet_target(conn, day) or {}
    got = BL.intake(conn, day)
    ratio = BL.config_num(conn, "retro_low_intake_ratio")
    if ratio is None or not 0 < ratio < 1:
        ratio = LOW_INTAKE_RATIO
    low = (got is not None and target.get("kcal") is not None
           and target["kcal"] > 0 and got["kcal"] < target["kcal"] * ratio)
    return {"probable": bool(missing or low), "slots": missing, "rows": today}


def state_path(conn, day):
    db = conn.execute("PRAGMA database_list").fetchone()[2]
    scope = hashlib.sha256(os.path.realpath(db).encode()).hexdigest()[:16]
    root = os.environ.get("LIFEKIT_HEALTH_STATE_DIR") or os.path.join(
        BL.PROJECT_ROOT, "files", "program")
    return os.path.join(root, "retro-meals", scope, day.isoformat() + ".json")


@contextlib.contextmanager
def state(conn, day):
    path = state_path(conn, day)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            data = {}
        before = json.dumps(data, sort_keys=True)
        yield data
        if json.dumps(data, sort_keys=True) != before:
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=True, indent=2)
                    fh.write("\n")
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)


def refresh(data, rows):
    """A successful shared meal write can close the check, even after restart."""
    if data.get("status") != "pending" or not any(r not in data["rows"] for r in rows):
        return
    present = {r[2] for r in rows}
    if all(s in present for s in data["slots"]):
        data.update(status="complete", resolution="logged")


def check(conn, day, speak=False):
    from session_history import active_v2_on
    if active_v2_on(conn, day):
        return None  # Meal questions belong outside the live session.
    with state(conn, day) as data:
        if data:
            refresh(data, meals(conn, day))
            if data["status"] == "complete":
                return None
            first = not data.get("asked")
        else:
            found = gap(conn, day)
            if not found["probable"]:
                return None
            # Attachment probes do not consume the one question.
            if not speak:
                return dict(found, first=True)
            data.update(status="pending", slots=found["slots"], rows=found["rows"])
            first = True
        if speak:
            data["asked"] = True
        return dict(data, first=first)


def recheck(conn, day):
    """The gap as it stands NOW (read-only), or None when none remains.

    The walk asks this just before the missing-meal question is posted, after
    the planned-meal answers: a logged row can close the check, and slots the
    day has since filled drop out of the question."""
    from session_history import active_v2_on
    if active_v2_on(conn, day):
        return None
    with state(conn, day) as data:
        if not data:
            found = gap(conn, day)
            return dict(found, first=True) if found["probable"] else None
        refresh(data, meals(conn, day))
        if data["status"] == "complete":
            return None
        present = {r[2] for r in meals(conn, day)}
        return dict(data, slots=[s for s in data["slots"] if s not in present])


def question(check):
    slots = BL.t("health.retro.items_sep").join(check["slots"])
    return BL.t("health.retro.meal_gap_slots", slots=slots) if slots else BL.t(
        "health.retro.meal_gap_any")


def completed(conn, day):
    with state(conn, day) as data:
        return data.get("status") == "complete"


def empty_completion(conn, day):
    with state(conn, day) as data:
        key = "skipped" if data.get("resolution") == "skipped" else "no_records"
        return BL.t("health.retro.meal_gap_" + key)


def answer(conn, day, action):
    """Machine-only handoff context. Never write food or synthesize macros."""
    with state(conn, day) as data:
        if not data:
            raise ValueError("no pending retro meal check for this date")
        rows = meals(conn, day)  # Read first, including duplicate callback retries.
        refresh(data, rows)
        if data["status"] == "complete":
            return {"status": "complete"}
        if action == "skipped":
            present = {r[2] for r in rows}
            data.update(status="complete", resolution="skipped",
                        skipped_meals=[{"date": day.isoformat(), "slot": s,
                                        "fact": "skipped_meal", "source": "user"}
                                       for s in data["slots"] if s not in present])
            if not data["slots"]:
                # No inferred slot: the answer confirms no additional meals.
                data["skipped_meals"] = [{"date": day.isoformat(), "slot": None,
                                          "fact": "no_additional_meals", "source": "user"}]
            return {"status": "complete"}
        if action == "recorded":
            return {"status": "pending", "line": BL.t("health.retro.meal_gap_wait")}
        return {"status": "pending", "route": "meal-log", "date": day.isoformat(),
                "slots": data["slots"], "existing_meals": rows,
                "line": BL.t("health.retro.meal_gap_log_prompt")}
