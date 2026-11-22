"""Explicit bilingual movement instructions shared by lift and drill prompts.

The string-only i18n bundle remains compatible with kit lookup. Ordered cue
arrays live here as JSON data, beside prep_cues.json, rather than being coerced
into strings by that lookup. A missing translation never falls back silently.
"""
import json
import math
import os
from functools import lru_cache

HERE = os.path.dirname(os.path.abspath(__file__))


@lru_cache(maxsize=1)
def load():
    with open(os.path.join(HERE, "movement_cues.json"), encoding="utf-8") as f:
        return json.load(f)["movements"]


SLOT_FIELDS = ("depth", "range", "hold_sec")


def slot_values(slot):
    """Only explicit program values can customize a cue; no condition flags."""
    return {key: slot[key] for key in SLOT_FIELDS if key in (slot or {})}


def _value(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return "%g" % value if math.isfinite(value) and value > 0 else None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def cue(code, lang="ko", slot=None):
    import prep_cues
    from movement_semantics import get
    entry = load().get(code) or load().get(get(code).get('cue_source')) or prep_cues.load().get(code) or {}
    data = dict(entry.get(lang) or {})
    # Full cards already use the catalog's Korean how-to fallback (cue.parts).
    # Keep that surface, carrying its warehouse warning with the same steps.
    if not entry and lang == 'ko':
        data = prep_cues.warehouse_cue(code, lang)
    for rule in entry.get("slot_overrides") or []:
        field = rule["field"]
        value = _value((slot or {}).get(field))
        if value is None or not data:
            continue
        import ui_labels
        text = ui_labels.i18n(rule["template"], code=lang, **{field: value})
        if not text:
            continue
        target = rule["target"]
        if target == "steps":
            steps = list(data.get("steps") or [])
            steps[rule["index"]] = text
            data["steps"] = steps
        else:
            data[target] = text
    return data


def lines(code, lang="ko", recorded=None, slot=None):
    data = cue(code, lang, slot=slot)
    for key in ("steps", "fault"):
        if (recorded or {}).get(key):
            data[key] = recorded[key]
    steps = data.get("steps") or []
    if isinstance(steps, str):
        steps = [steps]
    result = ["%d. %s" % (i, s) for i, s in enumerate(steps, 1)]
    if data.get("fault"):
        result.append("\u26a0\ufe0f " + data["fault"])
    return result


def attach(payload):
    """Put the cue INSIDE the keyboard prompt, including marker-only delivery.

    Machine-selection arms also carry exercise_name and step text. Only attach
    to set-add callbacks; preserve command and button data and stay idempotent.
    """
    if payload.get("movement_cue_attached") or not payload.get("step_text"):
        return payload
    cmd = payload.get("cmd") or []
    if not cmd or os.path.basename(str(cmd[0])) != "set-add":
        return payload
    import ui_labels
    lang = ui_labels.lang()
    code = payload.get("exercise_name")
    # ONE cadence owner (cue.py): the full cue once per lift per session, then
    # one rotating tip per set. Never the full block on every set (owner 07:52).
    import cue
    shown = cue.card(payload.get("session_id"), code, payload.get("set_seq"),
                     lang, slot=payload.get("cue_slot"))
    body = shown["lines"]
    if not body:
        return payload
    name = ui_labels.i18n("movement." + code)
    dose = []
    if payload.get("weight") is not None:
        dose.append(ui_labels.exercise_parts(code,row={"weight_kg":payload["weight"]})["load"])
    if payload.get("target_reps") is not None:
        dose.append(ui_labels.i18n("health.undo.reps", n=payload["target_reps"]))
    if dose:
        name += " \u00b7 " + " \u00d7 ".join(dose)
    text = payload["step_text"].get("1")
    if not text:
        return payload
    payload["step_text"] = dict(payload["step_text"])
    payload["step_text"]["1"] = "\n".join([name] + body + [text])
    payload["movement_cue_attached"] = True
    return payload
