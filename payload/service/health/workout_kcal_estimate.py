#!/usr/bin/env python3
"""Engine estimate of a resistance session's active kcal (data rules, not model).

Prefer minutes * median(corrected watch kcal / minutes) from the owner's
recent measured strength sessions. With insufficient samples, use
(MET - 1) * bodyweight_kg * minutes / 60 * strength_watch.FACTOR.
Rules and sources live in workout_kcal_rules.json. Logged sets and minutes
are required; bodyweight is only required for the MET fallback.
"""
import json
import math
import os
import statistics

from strength_watch import FACTOR, RAW, SCALE, corrected

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "workout_kcal_rules.json"), encoding="utf-8") as _f:
    RULES = json.load(_f)
TAG = RULES["tag"]
ORIGIN = RULES["origin"]
STAMP = RULES["note_stamp"]


def bodyweight(conn, day):
    r = conn.execute("SELECT value FROM metric_log WHERE metric='weight_kg' "
                     "AND date<=? ORDER BY date DESC LIMIT 1", (day,)).fetchone()
    return float(r[0]) if r and r[0] else None


def pick_met(rirs):
    v = RULES["vigorous_when"]
    if len(rirs) >= v["min_rir_logged_sets"] and \
            sum(rirs) / len(rirs) <= v["mean_working_rir_at_most"]:
        return RULES["met"]["vigorous"]
    return RULES["met"]["general"]


def measured_rates(conn, session_id):
    """Latest valid corrected watch rates for this owner, excluding the target.

    Use the history available at estimation time, including when replaying an
    older session. Stamps prove strength/watch provenance on older kit schemas.
    No historical row is normalized or otherwise written here.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(workouts)")}
    filters = ["id != ?", "minutes > 0", "kcal > 0",
               "owning_agent = (SELECT owning_agent FROM workouts WHERE id=?)"]
    args = [session_id, session_id]
    if "member_id" in cols:
        filters.append("member_id IS (SELECT member_id FROM workouts WHERE id=?)")
        args.append(session_id)
    if "kcal_origin" in cols:
        filters.append("(kcal_origin = 'measured' OR kcal_origin IS NULL)")
    rates = []
    for sid, minutes, kcal, note in conn.execute(
            "SELECT id, minutes, kcal, note FROM workouts WHERE " +
            " AND ".join(filters) + " ORDER BY date DESC, id DESC", args):
        words = (note or "").split()
        if STAMP in words or SCALE not in words:
            continue
        raw = [w[len(RAW):] for w in words if w.startswith(RAW)]
        if len(raw) != 1:
            continue
        try:
            minutes, kcal = float(minutes), float(kcal)
            if not all(math.isfinite(v) for v in (minutes, kcal)) or \
                    not math.isclose(kcal, corrected(raw[0])):
                continue
        except (TypeError, ValueError):
            continue
        rates.append((sid, kcal / minutes))
        if len(rates) >= RULES["calibration"]["recent_sessions"]:
            break
    return rates


def estimate(conn, session_id, day, minutes):
    """-> (kcal:int|None, detail:dict). detail['why'] names a refusal."""
    if not minutes or float(minutes) < RULES["min_minutes"]:
        return None, {"why": "no_minutes"}
    rows = conn.execute(
        "SELECT set_kind, rir FROM workout_sets WHERE session_id=? "
        "AND set_kind IN ('working','ramp','hold')", (session_id,)).fetchall()
    if not rows:
        return None, {"why": "no_sets"}
    rates = measured_rates(conn, session_id)
    if len(rates) >= RULES["calibration"]["min_sessions"]:
        rate = statistics.median(r[1] for r in rates)
        return round(rate * float(minutes)), {
            "method": "measured_strength_median", "kcal_per_minute": rate,
            "sample_session_ids": [r[0] for r in rates],
            "minutes": float(minutes), "sets": len(rows)}
    kg = bodyweight(conn, day)
    if kg is None:
        return None, {"why": "no_bodyweight"}
    rirs = [r[1] for r in rows if r[0] == "working" and r[1] is not None]
    met = pick_met(rirs)
    kcal = round((met["value"] - 1) * kg * float(minutes) / 60.0 * FACTOR)
    return kcal, {"method": "scaled_met", "factor": FACTOR,
                  "met": met["value"], "code": met["code"], "kg": kg,
                  "minutes": float(minutes), "sets": len(rows)}
