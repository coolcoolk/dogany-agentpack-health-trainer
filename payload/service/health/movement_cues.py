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
    # Reuse the warehouse's localized cue and warning, as full/prep cards do.
    # warehouse_cue performs locale lookup; a missing translation stays empty.
    if not entry:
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
    return _loading_side(entry, code, lang, data)


SIDES = ("contralateral", "ipsilateral", "both_hands", "working_side")


def _user_path():
    """User custom layer beside the training-gear user facts (plate additions)."""
    from pathlib import Path
    root = Path(os.environ.get("LIFEKIT_HEALTH_STATE_DIR") or Path(HERE).parents[1] / "files/program")
    return root / ".movement-custom" / "loading-side.json"


def user_loading_sides():
    try:
        with open(_user_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_loading_side(code, side, owner_words, day):
    """Store the user's own loaded-hand choice; the pack default stays intact."""
    if side not in SIDES or not isinstance(owner_words, str) or not owner_words.strip():
        raise ValueError("loading side needs a known side and the owner's words")
    from movement_semantics import get
    if not (load().get(code) or load().get(get(code).get('cue_source')) or {}).get("loading_side"):
        raise ValueError("no hand-held unilateral loading side is declared for %s" % code)
    if not day:
        import datetime
        day = datetime.date.today().isoformat()
    path = _user_path()
    data = user_loading_sides()
    data[code] = dict(side=side, owner_words=owner_words, date=str(day), source="owner")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return data[code]


def loading_side(code):
    """Effective side: the user layer wins over the pack default."""
    from movement_semantics import get
    entry = load().get(code) or load().get(get(code).get('cue_source')) or {}
    custom = (user_loading_sides().get(code) or {}).get("side")
    if custom in SIDES and entry.get("loading_side"):
        return custom, "user"
    return entry.get("loading_side"), "pack"


def loading_text(code, lang="ko"):
    """The declared hand-vs-stance relation for a hand-held unilateral lift.

    Owner 2026-11-16 07:26: a single-leg / single-arm card must say which
    hand holds the load relative to the stance foot. Pack default =
    `loading_side` (contralateral | ipsilateral | both_hands | working_side)
    in movement_cues.json with its source; the user layer may override it.
    """
    from movement_semantics import get
    side, _origin = loading_side(code)
    if not side:
        return ""
    import ui_labels
    implement = ui_labels.i18n("health.loading_implement." + str(get(code).get("equipment")), code=lang)
    if not implement:
        return ""
    return ui_labels.i18n("health.loading_side." + side, code=lang, implement=implement)


def _loading_side(entry, code, lang, data):
    # A step that already names the loaded hand keeps its wording as is,
    # unless the user chose a different side than that default.
    if not data.get("steps") or (entry.get("loading_side_in_steps")
                                 and loading_side(code)[1] == "pack"):
        return data
    text = loading_text(code, lang)
    if text:
        steps = list(data["steps"]) if isinstance(data["steps"], list) else [data["steps"]]
        steps[0] = text + " " + steps[0]
        data["steps"] = steps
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
