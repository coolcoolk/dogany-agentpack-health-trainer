# -*- coding: utf-8 -*-
"""entry_setup.py -- what the owner needs to know BEFORE the first rep, from
data: which implement (one question, the lift's real variants) and how to set
it up (attachment, grip, orientation).

WHY (owner live 2026-10-08 session 1, pack 0.35.1):
  * curl was entered as "dumbbell, cable or bar?" and the bar type was never
    asked -- owner: "ask barbell or EZ bar from the start". The variants are in the
    taxonomy (exercise_movement_grip: bicep_curl/barbell, ez_bar_curl,
    dumbbell_curl, cable_curl); the entry now lists them as ONE question
    before any weight is named, and the pick re-keys the estimate and the grid.
  * "which grip?" on close-grip pulldown, then a photo of the handle and
    "which way does it go?" answered "hard to say". The entry cue now
    states attachment + grip + orientation (entry_setup.json), concretely.

State: the session's pick (.implement-pick/<sid>.json), the last pick per lift
(.implement-last.json), and the owner's setup per lift (.exercise-setup.json),
all under STATE_DIR. Data: entry_setup.json supplies only the pack defaults.
"""
import json
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = (os.environ.get("LIFEKIT_HEALTH_STATE_DIR")
             or os.path.join(HERE, "..", "..", "files", "program"))
DATA_PATH = os.path.join(HERE, "entry_setup.json")
PICK_DIR = os.path.join(STATE_DIR, ".implement-pick")
LAST_PATH = os.path.join(STATE_DIR, ".implement-last.json")
SETUP_PATH = os.path.join(STATE_DIR, ".exercise-setup.json")
VARIANT_CMD = os.path.join(HERE, "exercise-variant")

_DATA = None


def data():
    global _DATA
    if _DATA is None:
        with open(DATA_PATH, encoding="utf-8") as fh:
            _DATA = json.load(fh)
    return _DATA


def _conn(db_path):
    try:
        sys.path.insert(0, HERE)
        try:
            from db_pool import connect
        finally:
            sys.path.remove(HERE)
        return connect(db_path)
    except Exception:  # noqa: BLE001
        return sqlite3.connect(db_path)


def _ko(name):
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import ui_labels
        return ui_labels.exercise_ko(name)
    except Exception:  # noqa: BLE001
        return name


def movement_row(db_path, exercise_name):
    """(movement, equipment, grip) or (None, None, None)."""
    try:
        c = _conn(db_path)
        try:
            row = c.execute(
                "SELECT movement, equipment, grip FROM exercise_movement_grip "
                "WHERE exercise_name = ?", (exercise_name,)).fetchone()
        finally:
            c.close()
        return tuple(row) if row else (None, None, None)
    except sqlite3.Error:
        return None, None, None


def _tokens(name):
    return set(str(name or "").split("_"))


def _has_token(name, tokens):
    toks = _tokens(name)
    joined = "_%s_" % name
    for t in tokens:
        if t in toks or ("_%s_" % t) in joined:
            return True
    return False


def variants(db_path, exercise_name):
    """[(variant_exercise, equipment, label)] when this lift's implement is
    open at entry (open movement, a name that names no implement, >= 2
    implements in the taxonomy); else []."""
    cfg = data()["variants"]
    mv, eq, grip = movement_row(db_path, exercise_name)
    import implement
    if implement.kind_of(db_path, exercise_name) == implement.BODYWEIGHT:
        return []
    if mv is None or mv not in cfg["open_movements"]:
        return []
    if _has_token(exercise_name, cfg["equipment_tokens"]):
        return []
    try:
        c = _conn(db_path)
        try:
            rows = c.execute(
                "SELECT exercise_name, equipment FROM exercise_movement_grip "
                "WHERE movement = ? AND grip IS ?", (mv, grip)).fetchall()
        finally:
            c.close()
    except sqlite3.Error:
        return []
    from exercise_identity import resolve
    target = resolve(exercise_name)
    best = {}
    for name, equip in rows:
        candidate = resolve(name)
        if any(candidate.get(k) != target.get(k) for k in
               ('movement_key', 'grip', 'grip_width', 'attachment', 'laterality', 'posture')):
            continue
        if not equip or equip in ("bodyweight", "bodyweight_assist"):
            continue
        if name != exercise_name and _has_token(name, cfg["exclude_tokens"]):
            continue
        cur = best.get(equip)
        if (cur is None or name == exercise_name
                or (cur != exercise_name and len(name) < len(cur))):
            best[equip] = name
    if len(best) < 2:
        return []
    order = cfg["equipment_order"]
    labels = cfg["equipment_labels"]
    keys = sorted(best, key=lambda e: (order.index(e) if e in order
                                       else len(order), e))
    return [(best[e], e, labels.get(e, e)) for e in keys]


def _pick_path(session_id):
    from session_state import guard
    guard(session_id)
    return os.path.join(PICK_DIR, "%s.json" % int(session_id))


def _read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path, d):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False, sort_keys=True)
    os.replace(tmp, path)


def picked(session_id, exercise_name):
    """The variant the owner picked for this lift THIS session, or None."""
    if session_id is None:
        return None
    return _read(_pick_path(session_id)).get(exercise_name)


def remembered(exercise_name):
    return _read(LAST_PATH).get(exercise_name)


def record_pick(session_id, exercise_name, variant, *, remember=True):
    d = _read(_pick_path(session_id))
    d[exercise_name] = variant
    _write(_pick_path(session_id), d)
    if remember:
        last = _read(LAST_PATH)
        last[exercise_name] = variant
        _write(LAST_PATH, last)


def owner_setup(exercise_name):
    """Owner-recorded setup fields for one lift, or {}."""
    value = _read(SETUP_PATH).get(exercise_name)
    if not isinstance(value, dict):
        return {}
    return {key: value[key] for key in ("attachment", "grip", "orient")
            if isinstance(value.get(key), str) and value[key].strip()}


def record_setup(exercise_name, fields):
    """Merge explicitly supplied setup fields without touching other lifts."""
    saved = _read(SETUP_PATH)
    current = owner_setup(exercise_name)
    current.update({key: value.strip() for key, value in fields.items()
                    if key in ("attachment", "grip", "orient")
                    and isinstance(value, str) and value.strip()})
    saved[exercise_name] = current
    _write(SETUP_PATH, saved)
    return current


def clear_setup(exercise_name):
    """Forget one lift's owner setup, preserving every other lift."""
    saved = _read(SETUP_PATH)
    existed = exercise_name in saved
    saved.pop(exercise_name, None)
    if existed:
        _write(SETUP_PATH, saved)
    return existed


def effective(session_id, exercise_name):
    """The exercise the owner is actually doing for this slot (the picked
    variant, else the slot itself)."""
    return picked(session_id, exercise_name) or exercise_name


def _t(key, **kw):
    """Owner copy from the i18n bundle (code stays ASCII; ui_labels.i18n)."""
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import ui_labels
        return ui_labels.i18n(key, **kw)
    except Exception:  # noqa: BLE001
        return ""


def _q(text):
    return '"%s"' % str(text).replace('"', "'")


def _program_variant(opts, slot):
    """Map a prescribed implement to this movement's catalog option.

    Catalog defaults alone do not close an open slot. Consults also persist
    the composed exercise name, so read its equipment when structured facts
    are absent. Never use an entry renderer's inferred display for this.
    """
    slot = slot or {}
    identity = slot.get("execution_identity") or {}
    equipment = identity.get("equipment") or slot.get("equipment")
    normalize = lambda s: "".join(c for c in str(s).casefold() if c.isalnum())
    display = normalize(slot.get("display") or "")
    matches = set()
    for _variant, eq, label in opts:
        words = (eq, label, *(_t("health.exercise.equipment." + eq, code=code)
                              for code in ("ko", "en")))
        if any(normalize(word) and normalize(word) in display for word in words):
            matches.add(eq)
    # A barbell prescription means a straight bar, unless it explicitly
    # specifies EZ (the catalog stores that as a separate equipment kind).
    detail = normalize(identity.get("owner_variant") or slot.get("owner_variant") or "")
    ez_words = ("ezbar", normalize(data()["variants"]["equipment_labels"]["ez_bar"]),
                normalize(_t("health.exercise.equipment.ez_bar", code="ko")))
    ez = "ez_bar" in matches or detail == "ez" or any(w in detail for w in ez_words)
    if equipment == "barbell" and ez:
        equipment = "ez_bar"
    if "ez_bar" in matches:
        matches.discard("barbell")
    if not equipment and len(matches) == 1:
        equipment = next(iter(matches))
    return next((v for v, eq, _label in opts if eq == equipment), None)


def variant_lines(db_path, session_id, exercise_name, display=None, *, slot=None):
    """VARIANT_* lines for the entry. ask_pending=True when the owner still
    has to answer (the caller then names no weight yet)."""
    opts = variants(db_path, exercise_name)
    if not opts:
        return [], False
    disp = display or _ko(exercise_name)
    pick = picked(session_id, exercise_name)
    if not pick:
        pick = _program_variant(opts, slot)
        if pick and session_id is not None:
            record_pick(session_id, exercise_name, pick, remember=False)
    if pick:
        lab = next((o[2] for o in opts if o[0] == pick), pick)
        return (["VARIANT_SESSION exercise=%s variant=%s label=%s"
                 % (exercise_name, pick, _q(lab))], False)
    last = remembered(exercise_name)
    if last and any(o[0] == last for o in opts):
        opts = ([o for o in opts if o[0] == last]
                + [o for o in opts if o[0] != last])
    labels = " / ".join(o[2] for o in opts)
    if last and opts[0][0] == last:
        import ui_labels
        ask = _t("health.setup.variant.confirm", last=opts[0][2],
                 last_past=ui_labels.josa(opts[0][2], "이었어요", "였어요"),
                 labels=labels)
        kind = "confirm"
    else:
        ask = _t("health.setup.variant.pick", name=disp, labels=labels)
        kind = "pick"
    lines = ["VARIANT_ASK exercise=%s kind=%s n=%d -- ONE question, before "
             "any weight; relay VARIANT_SAY with one button per option"
             % (exercise_name, kind, len(opts))]
    for v, e, lab in opts:
        lines.append("VARIANT_OPTION exercise=%s variant=%s equipment=%s "
                     "label=%s cmd=%s %s %s %s"
                     % (exercise_name, v, e, _q(lab), VARIANT_CMD,
                        session_id, exercise_name, v))
    lines.append("VARIANT_SAY: %s" % ask)
    lines.append("[[OPTIONS: %s]]" % " | ".join(o[2] for o in opts))
    return lines, True


def setup_spec(db_path, exercise_name):
    """Effective setup for a lift; owner fields override pack fields."""
    spec = dict((data().get("setup") or {}).get(exercise_name) or {})
    if not spec.get("grip"):
        _mv, _eq, grip = movement_row(db_path, exercise_name)
        fb = (data().get("grip_fallback") or {}).get(grip or "")
        if fb:
            spec["grip"] = fb
    personal = owner_setup(exercise_name)
    # Grip and orientation describe one physical hand position.  Keeping the
    # pack orientation beside an owner-recorded grip can therefore produce a
    # contradictory cue.  An attachment is independent and may still fall
    # back to the pack default.
    if personal.get("grip") and not personal.get("orient"):
        spec.pop("orient", None)
    spec.update(personal)
    if spec:
        spec["source"] = "owner" if personal else "pack"
    return spec


def setup_lines(db_path, exercise_name, display=None):
    spec = setup_spec(db_path, exercise_name)
    if not spec:
        return []
    disp = display or _ko(exercise_name)
    parts = []
    if spec.get("attachment"):
        parts.append(_t("health.setup.attach",
                        attachment=spec["attachment"]))
    if spec.get("grip"):
        parts.append(spec["grip"])
    say = (_t("health.setup.say", name=disp, body=", ".join(parts))
           if parts else "")
    if spec.get("orient"):
        say = (_t("health.setup.and_orient", say=say, orient=spec["orient"])
               if say else _t("health.setup.say_orient", name=disp,
                              orient=spec["orient"]))
    return ["SETUP_CUE exercise=%s attachment=%s grip=%s orient=%s source=%s"
            % (exercise_name, _q(spec.get("attachment") or "-"),
               _q(spec.get("grip") or "-"),
               "yes" if spec.get("orient") else "no",
               spec.get("source", "pack")),
            "SETUP_SAY: %s" % say]


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def question(db, sid, name, display=None, *, slot=None):
    lines, pending = variant_lines(db, sid, name, display, slot=slot)
    if not pending:
        return None
    return dict(card=[ln.split("VARIANT_SAY: ", 1)[1] for ln in lines
                      if ln.startswith("VARIANT_SAY: ")],
                options=[(v, label) for v, _eq, label in variants(db, name)])


def execution_facts(exercise_name):
    """Normalize explicit setup choices, retaining unrecognized evidence.

    These are snapshot facts at record time. They never re-label older rows
    from the remembered setup file during a historical read.
    """
    personal = owner_setup(exercise_name)
    if not personal:
        return {}
    import hashlib
    result = {'setup_evidence': personal}
    maps = {
        'grip': {'underhand': 'underhand', 'supinated': 'underhand',
                 '언더핸드': 'underhand', '오버핸드': 'overhand',
                 'overhand': 'overhand', 'pronated': 'overhand',
                 'neutral': 'neutral', '뉴트럴': 'neutral'},
        'attachment': {'v_bar': 'v_bar', 'V바': 'v_bar', 'v바': 'v_bar',
                       'rope': 'rope', '로프': 'rope', '일자바': 'straight_bar',
                       'straight_bar': 'straight_bar'},
    }
    unresolved = {}
    for field, value in personal.items():
        normalized = maps.get(field, {}).get(value)
        if normalized:
            result[field] = normalized
            if field == 'grip':
                result['display_grip'] = normalized if normalized in ('underhand', 'neutral') else None
        elif field == 'grip' and value in ('wide', '와이드', 'close', '클로즈'):
            result['grip_width'] = {'와이드': 'wide', '클로즈': 'close'}.get(value, value)
        else:
            unresolved[field] = value
    if unresolved:
        result['setup_key'] = hashlib.sha256(json.dumps(unresolved,sort_keys=True).encode()).hexdigest()[:24]
    return result
