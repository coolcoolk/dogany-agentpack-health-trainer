# -*- coding: utf-8 -*-
"""machine_capture.py -- which machine a set is done on (kit 062, 2026-09-30).

WHY. The gym has two cable machines with different pin stacks (one 25 kg, the
other 1.25 + 2.5k), and one exercise bound exactly one ax_machine, so a
tricep_pushdown_rope snapped to the wrong grid (25 -> 23.75). The owner cannot
say whether the stacks feel equal ("내가 어케 알아"): measure, never ask them
to recall. Owner ruling 2026-09-30: open the STRUCTURE only -- nothing is
seeded, nothing restored from archive_health_reset_ax_machine. The agent
captures machines in conversation.

THE FLOW (per session, per machine/cable exercise):
  1. the session already chose a machine for this exercise -> use it
     (MACHINE_SESSION). A choice is held per session in a small state file and
     by the rows themselves (workout_sets.machine_ref).
  2. else the remembered choice -- the machine of the newest logged set of this
     exercise (kit machine-last) -> ONE confirm button + 다른 기계.
  3. else the candidates (kit machine-list --for-exercise) as buttons +
     다른 기계; a new name registers the machine (kit machine-register).
  Every set of the exercise then carries set-add --machine (set-add fills it
  from the session choice when the caller did not).
  The pin grid is LEARNED from the loads logged on the machine (kit
  machine-grid / machine-snap; rx-calc resolve_lattice reads it), and the
  owner's stated stack goes to kit machine-upd (lattice-set --machine).

ONE HOME FOR THE LOGIC. Every read and the register call are the kit's own
functions (training_axis.py, kit 062), imported from the kit's database dir --
the pack never re-implements machine-last / machine-list / the grid. No kit
module reachable (a pre-062 kit, a sandbox tree) -> no lines, nothing asked:
the exercise runs exactly as before.

Machine tokens only on stdout; the owner-facing ask is one short Korean line.
"""
import hashlib
import importlib
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
# Per-process connection reuse (db_pool.py): the kit schema is parsed once per
# process, not once per lookup. Import failure -> plain sqlite3.connect.
# sys.path is left exactly as found (sibling-import resolution must not move).
try:
    sys.path.insert(0, HERE)
    try:
        from db_pool import connect as _db_connect
    finally:
        sys.path.remove(HERE)
except Exception:              # noqa: BLE001 -- degrade to a new connection per call
    _db_connect = sqlite3.connect
STATE_DIR = (os.environ.get("LIFEKIT_HEALTH_STATE_DIR")
             or os.path.join(HERE, "..", "..", "files", "program"))

# load_type / equipment values that mean "a machine with its own grid".
MACHINE_LOAD_TYPES = ("machine", "cable", "stack")
MACHINE_EQUIPMENT = ("cable", "machine", "stack", "selectorized", "bodyweight_assist")

ASK_CONFIRM = "지난번 그 기계(%s)예요?"
ASK_PICK = "어느 기계예요?"
ASK_PICK_CABLE = "어느 케이블이에요?"
OTHER_LABEL = "다른 기계"
# live batch 2 item 5 (owner 2026-10-08: the cable pick question with no registered
# machine and nothing to press). Zero machines -> never a pick over an empty
# set: ONE ask for a photo of the weight stack (or its increments), then the
# machine is registered from it (machine-pick --new + lattice-set --machine).
ASK_PHOTO = ("이 %s 무게 스택 사진 한 장 보내주세요 (어려우면 한 칸에 몇 kg씩 "
             "올라가는지만). 그걸로 기계를 등록할게요.")


def kit_axis(db_path=None):
    """The kit's training_axis module (kit 062 verbs), or None. Looked for
    beside the DB first (the installed layout: database/), then in the kit
    checkout the suites point at (DOGANY_LIFEKIT_DIR), then the installed
    layout relative to this file."""
    dirs = []
    if db_path:
        dirs.append(os.path.dirname(os.path.abspath(db_path)))
    kit = os.environ.get("DOGANY_LIFEKIT_DIR")
    if kit:
        dirs.append(os.path.join(kit, "payload", "database"))
    dirs.append(os.path.normpath(os.path.join(HERE, "..", "..", "database")))
    for d in dirs:
        if os.path.exists(os.path.join(d, "training_axis.py")):
            if d not in sys.path:
                sys.path.insert(0, d)
            try:
                mod = importlib.import_module("training_axis")
            except Exception:  # noqa: BLE001
                return None
            return mod if hasattr(mod, "machine_last") else None
    return None


def _conn(db_path):
    return _db_connect(db_path)


def has_machine_col(db_path):
    try:
        c = _conn(db_path)
        try:
            return any(r[1] == "machine_ref" for r in
                       c.execute("PRAGMA table_info(workout_sets)"))
        finally:
            c.close()
    except sqlite3.Error:
        return False


def is_machine_exercise(db_path, exercise):
    """True when the taxonomy says this lift runs on a machine grid:
    ax_exercise.load_type machine/cable/stack, or its equipment is one."""
    import implement
    from movement_semantics import equipment_load_type
    eq = implement.taxonomy_equipment(db_path, exercise)
    loading = equipment_load_type(eq)
    if loading is not None:
        return loading in ('pin', 'plate')
    if eq in ('bodyweight', 'band'):
        return False
    try:
        c = _conn(db_path)
    except sqlite3.Error:
        return False
    try:
        for sql in ("SELECT load_type FROM ax_exercise WHERE exercise_name=? "
                    "ORDER BY status='active' DESC LIMIT 1",
                    "SELECT equipment FROM exercise_movement_grip "
                    "WHERE exercise_name=?"):
            try:
                row = c.execute(sql, (exercise,)).fetchone()
            except sqlite3.Error:
                continue
            if row and row[0] and (row[0] in MACHINE_LOAD_TYPES
                                   or row[0] in MACHINE_EQUIPMENT):
                return True
        return False
    finally:
        c.close()


def _is_cable(db_path, exercise):
    try:
        c = _conn(db_path)
        try:
            row = c.execute("SELECT equipment FROM exercise_movement_grip "
                            "WHERE exercise_name=?", (exercise,)).fetchone()
        finally:
            c.close()
        return bool(row and row[0] == "cable") or "cable" in exercise
    except sqlite3.Error:
        return "cable" in exercise


# ---------------------------------------------------------------------------
# the session's choice
# ---------------------------------------------------------------------------

def pick_path(db_path, session_id):
    key = hashlib.sha256(os.path.realpath(db_path).encode()).hexdigest()[:16]
    return os.path.join(STATE_DIR, ".machine-pick",
                        "%s-%s.json" % (key, int(session_id)))


def _read_picks(db_path, session_id):
    try:
        with open(pick_path(db_path, session_id), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def record_pick(db_path, session_id, exercise, ulid):
    """Hold `ulid` as this session's machine for `exercise`."""
    path = pick_path(db_path, session_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = _read_picks(db_path, session_id)
    data[exercise] = ulid
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, sort_keys=True)
    os.replace(tmp, path)
    import equipment_registry
    equipment_registry.link(db_path, ulid, exercise)


def session_gym(db_path, session_id):
    """The gym this session is at, as a STATED fact, or None: the session's
    own workouts.place_id, else the program's recorded place id. Never
    inferred from which machines exist (owner: a guess is not a link)."""
    if not db_path:
        return None
    try:
        c = _conn(db_path)
        try:
            row = c.execute("SELECT place_id FROM workouts WHERE id=?",
                            (int(session_id),)).fetchone()
        finally:
            c.close()
        if row and row[0] is not None:
            return str(row[0])
    except (sqlite3.Error, ValueError, TypeError):
        pass
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import training_gear
        place = training_gear.place_setting()
        if place.get("place_id") is not None:
            return str(place["place_id"])
    except Exception:  # noqa: BLE001 -- no program / no preferences
        pass
    return None


def _machine_gym(db_path, ulid):
    try:
        c = _conn(db_path)
        try:
            row = c.execute("SELECT gym_id FROM ax_machine WHERE ulid=?",
                            (ulid,)).fetchone()
        finally:
            c.close()
        return str(row[0]) if row and row[0] is not None else None
    except sqlite3.Error:
        return None


def gym_link(db_path, session_id, exercise):
    """(ulid, 'gym_link') from the standing per-gym link (item 4b), or None."""
    gym = session_gym(db_path, session_id)
    if gym is None:
        return None
    try:
        import equipment_registry
        rec = equipment_registry.link_get(db_path, gym, exercise)
    except Exception:  # noqa: BLE001
        return None
    return (rec["machine"], "gym_link") if rec else None


def _registered_machine(db_path, session_id, exercise):
    if not is_machine_exercise(db_path, exercise):
        return None
    # Photo registration is an explicit link even before the first set or
    # a gym is recorded. Retain it across sessions; labels are never links.
    import equipment_registry
    gym = session_gym(db_path, session_id)
    c = _conn(db_path)
    try:
        rows = c.execute("SELECT ulid,gym_id FROM ax_machine WHERE status='active'").fetchall()
    except sqlite3.Error:
        return None
    finally:
        c.close()
    linked = [u for u, g in rows
              if (g is None or (gym is not None and str(g) == gym))
              and exercise in (equipment_registry.read(db_path, u).get('linked_exercises') or [])]
    return (linked[0], 'registered') if len(linked) == 1 else None


def session_machine(db_path, session_id, exercise):
    """(ulid, basis) this session already chose for `exercise`, or None.
    basis: pick (the choice file) | logged (a set of this session names it)
    | gym_link (the standing per-gym link: the owner registered this lift's
    machine at this gym) | registered (one explicit legacy metadata link)."""
    if session_id is None:
        return None
    u = _read_picks(db_path, session_id).get(exercise)
    if u:
        return u, "pick"
    if not has_machine_col(db_path):
        return gym_link(db_path, session_id, exercise) or _registered_machine(db_path, session_id, exercise)
    try:
        c = _conn(db_path)
        try:
            columns = {r[1] for r in c.execute('PRAGMA table_info(workout_sets)')}
            identity = ("((exercise_name=? AND COALESCE(drill_code,'')='') OR "
                        "(drill_code=? AND set_kind='prep'))" if 'drill_code' in columns
                        else "exercise_name=?")
            params = (session_id, exercise, exercise) if 'drill_code' in columns else (session_id, exercise)
            row = c.execute(
                "SELECT machine_ref FROM workout_sets WHERE session_id=? AND "
                + identity + " AND machine_ref IS NOT NULL ORDER BY id DESC LIMIT 1", params).fetchone()
        finally:
            c.close()
    except sqlite3.Error:
        return None
    if row:
        return row[0], "logged"
    return gym_link(db_path, session_id, exercise) or _registered_machine(db_path, session_id, exercise)


def machine_for(db_path, session_id, exercise):
    """(ulid, basis) the prescription should use: this session's choice, else
    the remembered one (kit machine-last: logged, then bound), else None."""
    hit = session_machine(db_path, session_id, exercise)
    if hit:
        return hit
    ta = kit_axis(db_path)
    if ta is None:
        return None
    try:
        c = _conn(db_path)
        try:
            last = ta.machine_last(c, exercise)
        finally:
            c.close()
    except Exception:  # noqa: BLE001
        return None
    return (last[0], last[1]) if last else None


def confirmed_machine(db_path, session_id, exercise):
    """The machine whose OWN history this lift's load reads today, or None.

    Confirmed = chosen this session, or the machine of the newest logged set.
    A static ax_exercise binding (machine_last basis 'bound') is not: nobody
    said the sets were done there, so the history stays pooled as before.
    None too for a free-weight lift or a DB without workout_sets.machine_ref."""
    if not (db_path and exercise and has_machine_col(db_path)
            and is_machine_exercise(db_path, exercise)):
        return None
    hit = machine_for(db_path, session_id, exercise)
    if not hit or hit[1] == "bound":
        return None
    return hit[0]


def stated_lattice(db_path, ulid, rx):
    """The stack the owner stated for this machine, or None. Loads merely
    observed on it are not a stack."""
    import load_space
    lat = load_space.machine_lattice(db_path, ulid)
    if not lat or lat.get('observed'):
        # Older photo registrations kept the read pins in the pack's stack
        # facts. They remain an owner fact even without kit available_plates.
        import live_load
        points = live_load.addon_record(ulid).get('stack')
        if points:
            lat = dict(type='points', points=points, machine=ulid)
    if lat and not lat.get('observed') and load_space.usable(lat):
        return lat
    return None


def stack_entry_pending(ent, db_path, session_id, exercise, rx):
    """Hold every pin-loaded entry until its machine has a stated stack.

    A derived/card grid or loads merely observed on a machine cannot stand
    in for the photo's pins. Registration persists across session boundaries.
    Swap preparation uses this same gate before calculating its transfer.
    """
    import load_space
    from exercise_identity import resolve
    identity = resolve(exercise, slot=ent)
    loading = identity.get('load_type') or ent.get('load_type')
    if loading != 'pin' and not (loading is None and ent.get('kind') in ('stack', 'assisted')):
        return bool(ent.get('stack_pending'))
    hit = machine_for(db_path, session_id, exercise) if db_path else None
    lat = stated_lattice(db_path, hit[0], rx) if hit else None
    known = bool(lat)
    ent['stack_pending'] = not known
    if known:
        ent['lattice'] = lat
        step = load_space.base_step(lat)
        if step:
            ent['base'], ent['step'] = step
    return ent['stack_pending']


# ---------------------------------------------------------------------------
# the ask
# ---------------------------------------------------------------------------

def _label(db_path, ulid):
    try:
        c = _conn(db_path)
        try:
            c.row_factory = sqlite3.Row
            row = c.execute("SELECT * FROM ax_machine WHERE ulid=?",
                            (ulid,)).fetchone()
        finally:
            c.close()
        import machine_choices
        import equipment_registry
        if row:
            c = _conn(db_path)
            try:
                return machine_choices.label(equipment_registry.view(db_path, row, c))
            finally:
                c.close()
        return machine_choices.label({})
    except sqlite3.Error:
        import machine_choices
        return machine_choices.label({})


def _q(text):
    return '"%s"' % str(text).replace('"', "'")


def ask_spec(db_path, session_id, exercise, pick_cmd=None):
    """The machine question for this entry as data, or None (not a machine
    lift / no kit 062 / DB predates 062). A session that already chose a
    machine yields {"session": (ulid, basis)} and no question. Otherwise:
    {"kind": confirm|pick, "ask", "last", "options": [(ulid, label)],
    "base": the machine-pick argv prefix}. entry_lines prints it for the
    model; ask_arm_payload turns the same data into the owner's keyboard."""
    if not (db_path and exercise and is_machine_exercise(db_path, exercise)):
        return None
    from exercise_identity import resolve
    from equipment_registry import _machine_row
    resource = session_machine(db_path, session_id, exercise)
    row = _machine_row(db_path, resource[0]) if resource else {}
    execution = dict(loading_method=row['loading_method']) if row and row.get('loading_method') else {}
    if resolve(exercise, execution=execution).get('load_type') != 'pin':
        return None
    if not has_machine_col(db_path):
        return None
    ta = kit_axis(db_path)
    if ta is None:
        return None
    pick_cmd = pick_cmd or os.path.join(HERE, "machine-pick")
    hit = session_machine(db_path, session_id, exercise)
    if hit:
        return {"session": hit}
    c = _conn(db_path)
    try:
        last = ta.machine_last(c, exercise)
        cands = ta.machine_list(c, None, exercise)
    finally:
        c.close()
    # Kit ranks by load_type, which includes unrelated stacks. The pack owns
    # movement capability and the owner-facing labels, so filter at this seam.
    import machine_choices
    if last and all(m["ulid"] != last[0] for m, _ in cands):
        c = _conn(db_path)
        try:
            c.row_factory = sqlite3.Row
            m = c.execute("SELECT * FROM ax_machine WHERE ulid=?", (last[0],)).fetchone()
            if m:
                cands = [(m, "last")] + cands
        finally:
            c.close()
    import equipment_registry
    c = _conn(db_path)
    try:
        cands = [(equipment_registry.view(db_path, m, c), reason) for m, reason in cands]
    finally:
        c.close()
    spec = machine_choices.choice(exercise, cands, last)
    spec['equipment'] = [m for m, _ in machine_choices.candidates(exercise, cands)]
    if spec["kind"] == "single":
        try:
            record_pick(db_path, session_id, exercise, spec["options"][0][0])
        except Exception:  # noqa: BLE001 -- held next entry again; still silent
            pass
        return {"session": (spec["options"][0][0], "only_known")}
    spec["base"] = [pick_cmd, str(session_id), exercise]
    return spec


def _photo_line(exercise, base):
    """live batch 3 (2026-10-08 07:28): a photo of the stack ANSWERS the
    machine question -- one command registers the machine with the pins read
    off it (label derived from the stack) and holds it for the session."""
    return ("MACHINE_PHOTO exercise=%s cmd=%s -- a photo of the weight stack "
            "ANSWERS the machine question: run it with the lightest and "
            "heaviest plate read off the photo (add --addon <kg>|unknown when "
            "a block sits on the stack). Never ask which machine after a "
            "stack photo." % (exercise, " ".join(base + ["--stack",
                                                       "<min>-<max>"])))


def entry_lines(db_path, session_id, exercise, pick_cmd=None):
    """exercise-enter's machine lines. [] when the lift is not a machine
    lift, the kit has no 062 verbs, or the DB predates 062."""
    spec = ask_spec(db_path, session_id, exercise, pick_cmd)
    if not spec:
        return []
    if spec.get("session"):
        hit = spec["session"]
        return ["MACHINE_SESSION exercise=%s machine=%s label=%s basis=%s"
                % (exercise, hit[0], _q(_label(db_path, hit[0])), hit[1])]
    lines = []
    base, options, last = spec["base"], spec["options"], spec["last"]
    if spec["kind"] == "photo":
        lines.append("MACHINE_ASK exercise=%s kind=photo n=0 ask=%s -- no "
                     "machine is registered for this lift: ask this ONE "
                     "question (no buttons, never a pick). From the photo or "
                     "the stated increments run MACHINE_REGISTER, then "
                     "MACHINE_GRID with the stack's base/step."
                     % (exercise, _q(spec["ask"])))
        lines.append("MACHINE_REGISTER exercise=%s cmd=%s"
                     % (exercise, " ".join(base + ["--new", "<이름>"])))
        lines.append("MACHINE_GRID exercise=%s cmd=%s"
                     % (exercise, " ".join(
                         [os.path.join(HERE, "lattice-set"), exercise,
                          "--machine", "<ulid>", "--type", "stack",
                          "--base", "<kg>", "--step", "<kg>"])))
        lines.append(_photo_line(exercise, base))
        return lines
    if spec["kind"] == "confirm":
        lines.append("MACHINE_ASK exercise=%s kind=confirm last=%s basis=%s "
                     "ask=%s -- ONE confirm button for the remembered machine "
                     "plus %s; never ask them to compare stacks."
                     % (exercise, last[0], last[1], _q(spec["ask"]),
                        OTHER_LABEL))
    else:
        lines.append("MACHINE_ASK exercise=%s kind=pick n=%d ask=%s -- one "
                     "button per machine below plus %s. A new name registers "
                     "it; nothing is ever pre-filled."
                     % (exercise, len(options), _q(spec["ask"]), OTHER_LABEL))
    for u, lab in options:
        lines.append("MACHINE_OPTION exercise=%s machine=%s label=%s cmd=%s"
                     % (exercise, u, _q(lab), " ".join(base + [u])))
    if spec.get('equipment'):
        lines.append('MACHINE_EQUIPMENT_JSON ' + json.dumps(spec['equipment'], ensure_ascii=False))
    lines.append(_photo_line(exercise, base))
    lines.append("MACHINE_OTHER exercise=%s label=%s cmd=%s"
                 % (exercise, _q(OTHER_LABEL),
                    " ".join(base + ["--new", "<이름>"])))
    return lines


# ---------------------------------------------------------------------------
# the ask, as the owner's keyboard (2026-10-03)
# ---------------------------------------------------------------------------
# On the inline-button rail no model turn runs, so MACHINE_ASK on stdout reached
# nobody (files/session-render.md, step 2). The same question, the same
# wording, the same options, as an idrill arm (bridge IDRILL-ARM-CONTRACT):
# one button per machine (value = its ulid -> machine-pick), plus OTHER_LABEL
# with the bridge's reserved `other` value (free-text prompt; the typed name is
# registered by machine-pick --new). Built here, delivered by set-arm
# machine-ask (the file that owns arm delivery and its once-only ledger).
ASK_DONE_KEY = "health.machine.ask.done"
_ULID_RE = "[0-9A-Z]{26}"


def ask_arm_id(session_id, exercise):
    """Deterministic 8-hex arm id per (session, exercise): a re-entry
    re-arms the same file and the delivery ledger refuses a second push."""
    key = "%s|%s|machine-ask" % (session_id, exercise)
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]


def _done_text():
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import ui_labels
        return ui_labels.i18n(ASK_DONE_KEY) or "OK"
    except Exception:  # noqa: BLE001
        return "OK"


def ask_arm_payload(spec, session_id, exercise, db_path):
    """The idrill arm for `spec` (ask_spec), or None when there is nothing to
    ask. Single step, fires on the tap: machine-pick <sid> <ex> <ulid>."""
    if not spec or spec.get("session") or not spec.get("options"):
        return None
    rows = [[[lab, u]] for u, lab in spec["options"]]
    rows.append([[OTHER_LABEL, "other"]])
    return {
        "session_id": session_id,
        "exercise_name": exercise,
        "step_buttons": {"1": rows},
        "step_text": {"1": spec["ask"]},
        "step_validate": {"1": "^%s$" % _ULID_RE},
        "step_final": "1",
        "cmd": list(spec["base"]) + ["{1}", "--db",
                                     os.path.abspath(db_path)],
        "confirm_fmt": _done_text(),
    }


# ---------------------------------------------------------------------------
# register + choose
# ---------------------------------------------------------------------------

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _new_ulid():
    """26-char Crockford ULID (48-bit ms time + 80 random bits), the same
    shape kit_life.new_ulid mints."""
    import secrets
    import time
    n = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    out = []
    for _ in range(26):
        out.append(_CROCKFORD[n & 31])
        n >>= 5
    return "".join(reversed(out))


def _owning_agent():
    try:
        sys.path.insert(0, HERE)
        import ax_engine
        return ax_engine.resolve_owning_agent()
    except Exception:  # noqa: BLE001
        return os.environ.get("LIFEKIT_OWNING_AGENT") or "warg"  # estate-scrub:allow(legacy DB slug value, a data contract kept for pre-049 DBs)


def pick(db_path, session_id, exercise, ulid=None, new_label=None, gym=None,
         machine_kind=None):
    """-> (kind, ulid): kind SAME|NEW|PICK. Registers `new_label` through the
    kit (find-first on the label), then holds the choice for the session."""
    ta = kit_axis(db_path)
    if ta is None:
        raise RuntimeError("kit 062 verbs are not reachable")
    kind = "PICK"
    import equipment_registry
    import machine_choices
    if machine_kind and machine_kind not in machine_choices.copy()['kinds']:
        raise ValueError('unknown equipment kind')
    if new_label:
        machine_kind = machine_kind or machine_choices.kind(dict(label=new_label))
    c = _conn(db_path)
    try:
        if new_label:
            kind, ulid = ta.machine_register(c, _owning_agent(), _new_ulid,
                                             new_label, gym)
            if machine_kind and equipment_registry.read(db_path, ulid).get('machine_kind') not in (None, machine_kind):
                raise ValueError('equipment kind conflicts with its registered kind')
            c.commit()
        elif not c.execute("SELECT 1 FROM ax_machine WHERE ulid=? AND "
                           "status='active'", (ulid,)).fetchone():
            raise ValueError("no active machine %s" % ulid)
        if machine_kind and equipment_registry.read(db_path, ulid).get('machine_kind') not in (None, machine_kind):
            raise ValueError('equipment kind conflicts with its registered kind')
    finally:
        c.close()
    record_pick(db_path, session_id, exercise, ulid)
    equipment_registry.link(db_path, ulid, exercise, machine_kind)
    # item 4/4b: the registration IS the standing link for this gym, so the
    # next session (and every surface that reads session_machine) snaps to
    # this machine's stack without asking again. Gym = the stated one, else
    # the session's, else the machine's own gym. No gym known -> no link.
    where = (str(gym) if gym is not None else None) \
        or session_gym(db_path, session_id) or _machine_gym(db_path, ulid)
    if where is not None:
        try:
            equipment_registry.link_set(db_path, where, exercise, ulid,
                                        "new" if kind == "NEW" else "pick")
        except Exception as e:  # noqa: BLE001 -- the session pick still holds
            print("WARN: gym link not stored (%s)" % e, file=sys.stderr)
    return kind, ulid


# ---------------------------------------------------------------------------
# the stack, read off a photo (owner live 2026-10-08 07:28)
# ---------------------------------------------------------------------------
# The owner sent a photo of the weight stack (2.5 .. 47.5kg). The agent read
# it ("plates from 2.5kg to 47.5kg") and still asked "which machine" and registered
# nothing, so nothing snapped and no next weight could name a pin. A stack
# photo IS the answer to the machine question: machine-pick --stack registers
# the machine (label derived from the stack when none is given -- the same
# stack at the same gym is the same machine) with the read pins as its STATED
# grid, and holds it for the session.

def stack_points(spec, step=None):
    """'2.5-47.5' (or '2.5-47.5:2.5', '5,10,15') -> sorted pin kg list.
    Step defaults to the lightest plate (a stack is labelled from its first
    plate: 2.5, 5.0, 7.5 ...)."""
    spec = str(spec or "").strip()
    if not spec:
        raise ValueError("empty stack")
    if "," in spec or " " in spec:
        return sorted(set(float(x) for x in spec.replace(",", " ").split()))
    if ":" in spec:
        spec, st = spec.split(":", 1)
        step = float(st)
    lo, hi = (float(x) for x in spec.split("-", 1))
    if hi < lo:
        lo, hi = hi, lo
    step = float(step) if step else lo
    if step <= 0:
        raise ValueError("stack step must be > 0")
    import load_space
    return load_space.range_points(lo, hi, step)


def _fmt(v):
    f = float(v)
    return str(int(f)) if f.is_integer() else ("%.2f" % f).rstrip("0").rstrip(".")


def stack_label(db_path, exercise, points):
    import live_load
    return live_load.stack_label(_is_cable(db_path, exercise), points[0],
                                 points[-1])


def set_plates(db_path, ulid, points):
    """The machine's STATED grid = `points` (kit machine-upd --plates)."""
    return machine_upd(db_path, ulid,
                       ["--plates", " ".join(_fmt(p) for p in points)])


def machine_upd(db_path, ulid, flags):
    """kit machine-upd <ulid> <flags...> through the kit's own CLI function
    (C/U/D on a machine and its stack: --plates, --lattice; --label and
    --status are the open kit contract for rename/archive)."""
    ta = kit_axis(db_path)
    if ta is None:
        raise RuntimeError("kit 062 verbs are not reachable")

    class _Refused(Exception):
        pass

    def _err(msg):
        raise _Refused(msg)

    ctx = ta.Ctx(lambda: sqlite3.connect(db_path), _err, _new_ulid,
                 _owning_agent)
    import io
    import contextlib
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            ta.cli_machine_upd(ctx, [ulid] + list(flags))
    except _Refused as e:
        raise RuntimeError(str(e))

