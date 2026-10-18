#!/usr/bin/env python3
"""Engine estimate of a resistance session's active kcal (data rules, not model).

kcal = (MET - 1) * bodyweight_kg * minutes / 60, MET from workout_kcal_rules.json
(2024 Adult Compendium: 3.5 general, 6.0 vigorous when the logged working sets
sit at RIR <= 1). Inputs come from the kit: minutes (workouts row, or the
session clock), logged working/ramp sets (must exist), latest weight_kg
metric on or before the session date. No bodyweight -> None + reason, so the
caller asks once; no minutes -> None (the explicit --unmeasured path).
"""
import json
import os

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


def estimate(conn, session_id, day, minutes):
    """-> (kcal:int|None, detail:dict). detail['why'] names a refusal."""
    if not minutes or float(minutes) < RULES["min_minutes"]:
        return None, {"why": "no_minutes"}
    rows = conn.execute(
        "SELECT set_kind, rir FROM workout_sets WHERE session_id=? "
        "AND set_kind IN ('working','ramp','hold')", (session_id,)).fetchall()
    if not rows:
        return None, {"why": "no_sets"}
    kg = bodyweight(conn, day)
    if kg is None:
        return None, {"why": "no_bodyweight"}
    rirs = [r[1] for r in rows if r[0] == "working" and r[1] is not None]
    met = pick_met(rirs)
    kcal = round((met["value"] - 1) * kg * float(minutes) / 60.0)
    return kcal, {"met": met["value"], "code": met["code"], "kg": kg,
                  "minutes": float(minutes), "sets": len(rows)}
