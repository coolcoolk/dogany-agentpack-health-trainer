"""flow_adapter.py -- connects the live verbs to the flow ledger (P1b).

session_flow.py applies events to frames; this adapter refreshes its targets
from the shared resolver before each live event. emit.py is the only poster.
This module is the glue the live verbs call, so a real session is ledgered:

  start_ledger   session-open  -> `start` (compute only: session-open already
                                  posted the start card; the plan frame would be
                                  a second card)
  on_enter       exercise-enter -> `enter`  (table + entry card + first keyboard)
  on_set_added   set-add        -> `set_logged` (table -> card+keyboard; arms the
                                  rest worker through emit)
  tap            `flow tap <callback_data>` -> the owner's button, routed with no
                                  model turn; a rir / warm-up tap writes the DB
                                  through the real set-add, whose hook then logs
                                  the ledger and posts the frame

Every function is best-effort from the verb's side: a ledger failure must never
cost the logged set or the entry (callers wrap in try/except and fall back to the
old posters, which stand down only while a ledger exists).

The table the owner sees is set-table's render (ONE renderer). When it cannot render, the frame carries no table.
"""
import copy
import importlib.machinery
import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import session_flow as F          # noqa: E402
import session_history           # noqa: E402
import rx_snapshot                # noqa: E402

_MODS = {}
PREP_SEQ_BASE = -100            # set-table.PREP_SEQ_BASE: set_seq <= this is a prep drill


def _script(name):
    """Import an extensionless engine script (rx-calc, set-table) as a module."""
    if name not in _MODS:
        path = os.path.join(HERE, name)
        mod_name = "flow_" + name.replace("-", "_")
        spec = importlib.util.spec_from_loader(
            mod_name, importlib.machinery.SourceFileLoader(mod_name, path))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        _MODS[name] = mod
    return _MODS[name]


def _session_date(db_path, sid):
    try:
        conn = sqlite3.connect(db_path)
        try:
            row = conn.execute("SELECT date FROM workouts WHERE id = ?", (int(sid),)).fetchone()
        finally:
            conn.close()
        return row[0] if row else None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# the plan
# ---------------------------------------------------------------------------
def _ramp_warmups(db_path, ex, kg, sid=None):
    """Read the table's session-aware ladder and taper, including DB row ids."""
    st = _script("set-table")
    decision = st.session_ramp_decision(db_path, ex["name"], kg, ex, sid,
                                    st.read_override(sid, ex["name"]) if sid else None)
    rows = decision['rows']
    ex['warmup_unavailable'] = not rows and bool(kg)
    taper = st.ramp_taper_reps(rows, kg, ex.get("target_reps") or
                               (ex.get("rep_range") or [8])[-1])
    out = []
    for i, row in enumerate(rows):
        label = str(row.get("label") or "")
        match = re.fullmatch(r"r(\d+)", label)
        if label != "bw" and not match:
            raise ValueError("unrecognized ramp label: " + label)
        out.append({"kg": float(row["weight_kg"]), "reps": int(row.get("reps") or taper[i]),
                    "seq": 0 if label == "bw" else -int(match.group(1))})
    return out


def _bodyweight_warmups(db_path, ex, sid=None):
    """Item 3: the bodyweight fill-in rows from the shared planner."""
    try:
        rows = _script("set-table").session_ramp_decision(
            db_path, ex["name"], None, ex, sid, None)["rows"]
    except Exception:  # noqa: BLE001 -- no row: the lift opens on set one
        return []
    out = []
    for i, row in enumerate(rows, 1):
        w = {"kg": float(row.get("weight_kg") or 0.0), "reps": int(row.get("reps") or 5),
             "seq": -i}
        if row.get("variant"):
            w["variant"] = row["variant"]
        out.append(w)
    return out


def unknown_lift_skeleton(db_path, program, name, rx=None, sid=None, base=None):
    """Item 25 (owner 2026-11-01 "기본 골격은 줘야할거아니야"): a lift no
    program slot names still opens with sets, reps/RIR, rest, an estimated
    first weight when any basis exists, and warm-ups before set one."""
    import implement
    import rep_roles
    rx = rx or _script("rx-calc")
    slot = rep_roles.skeleton_slot(name, rx.movement_class, db_path)
    equipment = slot.pop("equipment", None)
    if base:
        slot["display"] = base.get("display") or name
    import load_space
    lat = load_space.CLASS_LATTICE_BY_EQUIPMENT.get(equipment)
    if lat and not slot.get("lattice"):
        slot["lattice"] = dict(lat)
    ent = lift_entry(db_path, program, slot, rx, sid)
    kind = ent.get("kind") or implement.kind_of(db_path, name, slot, equipment=equipment)
    if not kind and equipment == implement.BODYWEIGHT_EQUIPMENT:
        kind = implement.BODYWEIGHT
    ent["skeleton"] = True
    if kind and not ent.get("kind"):
        ent["kind"] = ent["skeleton_kind"] = kind
        if kind in _LOADABLE_KINDS:
            ent["warmup_on_stated_weight"] = True   # a stated first weight plans its warm-ups
        if not ent.get("kg") and kind in _LOADABLE_KINDS:
            first = _prescribe(db_path, sid, rx, slot, kind, evidence=ent)
            if first:
                ent["kg"], ent["est"] = first, True
        if ent.get("kg") and not ent.get("warmups"):
            ent["ramp_managed"] = True
            ent["warmups"] = _inferred_warmups(db_path, dict(slot, name=name),
                                               float(ent["kg"]), kind=kind)
        elif kind == implement.BODYWEIGHT and not ent.get("warmups"):
            ent["warmups"] = _inferred_warmups(db_path, dict(slot, name=name), None,
                                               kind=kind)
    return ent


def _inferred_warmups(db_path, ex, kg, kind=None):
    """Item 3/25: warm-up rows for a lift the kit has not classified yet, from
    its inferred implement (rep_roles.equipment_of) and its own grid."""
    import implement
    try:
        import rep_roles
        name = ex.get("name")
        if kind is None:
            eq = rep_roles.equipment_of(name, db_path)
            kind = (implement.BODYWEIGHT if eq == implement.BODYWEIGHT_EQUIPMENT
                    else implement.kind_of(db_path, name, ex, equipment=eq))
        table = _script("set-table")
        points = None
        if ex.get("lattice"):
            import load_space
            points = load_space.rung_points(ex['lattice'], max(float(kg or 0) * 2, 100))
        rr = ex.get("rep_range") or []
        top = ex.get("target_reps") or (rr[-1] if rr else None)
        if kind == implement.BARBELL:
            grid = ex.get('lattice')
            unloaded = not grid or grid.get('type') == 'standard'
            planned = table._light_ramp_decision(db_path, name, kg, ex, grid, unloaded)['rows']
        else:
            import load_space
            plate = load_space.coarse_plate_machine(db_path, name, ex)
            planned = table.every_lift_warmup_rows(
                kind, kg, points, name, top_reps=top, plate_machine=plate,
                **(load_space.plate_ramp_inputs(db_path, ex.get('sid'), name, ex) if plate else {}))
        if kind == implement.BODYWEIGHT:
            return [dict({"kg": 0.0, "reps": int(r["reps"]), "seq": -(i + 1)},
                         **({"variant": r["variant"]} if r.get("variant") else {}))
                    for i, r in enumerate(planned)]
        taper = table.ramp_taper_reps(planned, float(kg), top)
        return [{"kg": float(r["weight_kg"]), "reps": int(taper[i]), "seq": -(i + 1)}
                for i, r in enumerate(planned)]
    except Exception:  # noqa: BLE001 -- no rows: the lift opens on set one
        return []


def plan_stated_warmups(st, name, kg):
    """Item 25: warm-ups for a skeleton lift once its first weight is stated.
    Returns True when rows were planned. The owner's warm-up skip wins."""
    ent = st["plan"][name]
    db = (st.get("env") or {}).get("db")
    slot = dict(name=name, lattice=ent.get("lattice"), sets=ent.get("sets"),
                target_reps=ent.get("reps"),
                rep_range=ent.get("rep_range") or [ent.get("reps")] * 2)
    try:
        if db:
            import preparation_skip
            if preparation_skip.warmup_skipped(db, st.get("sid"), name):
                return False
            rows = _ramp_warmups(db, slot, float(kg), st.get("sid"))
        else:
            rows = []
        if not rows:
            rows = _inferred_warmups(db, slot, float(kg), kind=ent.get("kind"))
    except Exception:  # noqa: BLE001 -- no rows: the stated weight opens set one
        return False
    ent['warmup_unavailable'] = bool(kg) and not rows
    if not rows:
        return False
    ent["warmups"] = rows
    ent["ramp_managed"] = True
    return True


def provisional_stack_start(st, name):
    """Reuse exercise-enter's armed estimate and exact say line during a swap.

    The unknown stack still needs its photo; this load is provisional, not a
    registered grid. Photo registration reruns swap_recommendation.apply.
    """
    ent = st['plan'][name]
    if not ent.get('stack_pending'):
        return None
    if ent.get('provisional_start_say'):
        return ent['provisional_start_say']
    from contextlib import redirect_stdout
    from io import StringIO
    import live_load as LL
    env = st.get('env') or {}
    if not env.get('db'):
        return None
    slot = dict(ent, name=name, weight_kg=None)
    # The entry routine owns source priority, engine realization, arming and
    # wording. Its stdout is an agent protocol; only the armed say is UI.
    with redirect_stdout(StringIO()):
        _script('exercise-enter').entry_setup_block(
            env['db'], env.get('program'), st['sid'], name, slot,
            _script('rx-calc'), st=_script('set-table'),
            day_slots=[dict(e, name=n) for n, e in st['plan'].items()],
            day_code=st.get('split'))
    ov = LL.read_override(st['sid'], name)
    if (ov.get('decision') == LL.DECISION_ESTIMATE
            and ov.get('weight_kg') and ov.get('say')):
        ent.update(kg=ov['weight_kg'], est=True,
                   estimate_source=ov.get('source') or ov.get('reason'),
                   provisional_start_say=ov['say'])
        return ov['say']
    return None


def estimate_now(st, name):
    """Always estimate (owner 2026-11-01 12:42, always estimate): a loadable
    lift that reaches the floor with no weight gets the start_estimate ladder's
    weight -- never the retired health.swap.weight_ask. Rungs 2-5 plan the
    the estimate is working set 1 behind the ordinary warm-up ladder (owner
    2026-11-23: no check row). Returns True when an estimate was written. An unknown stack keeps its photo ask."""
    import implement
    ent = (st.get("plan") or {}).get(name)
    if ent and _script('rx-calc')._is_isometric_hold(ent, (st.get('env') or {}).get('db')):
        return False
    if (not ent or ent.get("kg") or name in st.get("closed", [])
            or ent.get("kind") == implement.BODYWEIGHT
            or st["facts"]["weights"].get(name) is not None or st["logs"].get(name)):
        return False
    db = (st.get("env") or {}).get("db")
    if not db:
        return False
    # Owner 2026-12-11 08:01/08:02 (AHLT-177): an unknown bar or a changed
    # execution opens on a start weight too; the first logged total recalibrates.
    import start_estimate as SE
    try:
        rx = _script("rx-calc")
        slot = dict(ent, name=name, lattice=ent.get("lattice"), rep_range=ent.get("rep_range"),
                    reps=ent.get("reps"), target_rir=ent.get("target_rir"),
                    sets=ent.get("sets"))
        from exercise_catalog import registered_plate_machine
        # An unmeasured planned lever opens on a marked estimate too (AHLT-78).
        found = SE.live_start(db, st.get("sid"), rx, name, slot, ent.get("kind"),
                              display=ent.get("display"),
                              transfer=registered_plate_machine(name))
    except Exception:  # noqa: BLE001 -- the frame still renders
        return False
    if not found:
        return False
    SE.evidence(ent, found, ent.get("display"))
    if ent.get('swap_check'):
        plan_swap_warmups(db, st.get('sid'), name, ent)
        return True
    skipped = False
    try:
        import preparation_skip
        skipped = preparation_skip.warmup_skipped(db, st.get("sid"), name)
    except Exception:  # noqa: BLE001
        skipped = False
    if ent.get("kind") == implement.ASSISTED:
        # AHLT-94: an assisted start warms up from the most assist down.
        slot = dict(slot, target_reps=ent.get("reps"))
        ramp = [] if skipped else _ramp_warmups(db, slot, float(found["kg"]), st.get("sid"))
        ent["warmup_unavailable"] = slot.get("warmup_unavailable", False)
    else:
        ramp = [] if skipped or found["rung"] in ("grid_minimum", "implement_default") else _inferred_warmups(
            db, dict(slot, target_reps=ent.get("reps")), float(found["kg"]), kind=ent.get("kind"))
    if ramp and not ent.get("swap_check") and not ent.get("warmups"):
        ent["warmups"] = ramp
        ent["ramp_managed"] = True
    return True


def machine_record_start(st, name, machine):
    """The picked machine's OWN record, as the lift's start load. A lift that
    opened on a cross-machine estimate (two-leg for single-leg, another
    machine's pins) moves onto what this machine last did; with no record on
    it the estimate stands. True when the entry was re-prescribed."""
    ent = (st.get("plan") or {}).get(name)
    db = (st.get("env") or {}).get("db")
    if not ent or not db or not machine or not ent.get("est"):
        return False
    if st["logs"].get(name) or st["facts"]["weights"].get(name) is not None:
        return False
    import start_estimate as SE
    try:
        rx = _script("rx-calc")
        slot = dict(ent, name=name, lattice=ent.get("lattice"),
                    rep_range=ent.get("rep_range"), reps=ent.get("reps"),
                    target_rir=ent.get("target_rir"), sets=ent.get("sets"),
                    stack_pending=False)
        found = SE.machine_history(db, st.get("sid"), name, slot, machine)
    except Exception:  # noqa: BLE001 -- the estimate stands
        return False
    if not found:
        return False
    try:
        kg = found.get("last_kg") or SE.snap_down(rx, slot, db, st.get("sid"), name, ent.get("kind"), found["raw"])
    except Exception:  # noqa: BLE001
        kg = None
    if not kg:
        return False
    found = dict(found, kg=kg, rung="own_history")
    SE.evidence(ent, found, ent.get("display"))
    ent.pop("provisional_start_say", None)
    if ent.get("warmups") and ent.get("ramp_managed"):
        ent["warmups"] = []
    return True


def canonical_warmup_seq(sid, db, name, seq, kg):
    """A text report of the pending rung uses that rung's durable DB identity."""
    state = F.load(sid)
    if not state or kg is None or not -99 <= seq <= 0:
        return seq
    env = state.get("env") or {}
    if os.path.realpath(env.get("db") or "") != os.path.realpath(db):
        return seq
    entry = (state.get("plan") or {}).get(name) or {}
    logged = state.get("logs", {}).get(name, [])
    if any(row["kind"] == "working" for row in logged):
        return seq
    index = sum(row["kind"] == "warmup" for row in logged)
    rows = entry.get("warmups") or []
    # Only repair the pending rung. A lighter actual load on a later rung,
    # or an extra warmup after the ladder, must retain its own row identity.
    if index < len(rows) and abs(float(kg) - rows[index]["kg"]) < 1e-6:
        return rows[index]["seq"]
    return seq


_LOADABLE_KINDS = ("barbell", "dumbbell", "stack")


def _prescribe(db_path, sid, rx, ex, kind, evidence=None):
    """A start from the same gated formula used by swaps and floor entry."""
    import start_estimate as SE
    from exercise_catalog import registered_plate_machine
    # An unmeasured planned lever opens on a marked estimate too (AHLT-78).
    found = SE.live_start(db_path, sid, rx, ex['name'], ex, kind,
                          transfer=registered_plate_machine(ex['name']))
    if found and evidence is not None:
        SE.evidence(evidence, found, ex.get('display'))
    return float(found['kg']) if found else None


def body_region(db_path, name):
    """The lift's coarse body region from its primary muscles (exercise_muscle_map
    through split_choice.REGION_OF), majority vote; None when unmapped."""
    try:
        import split_choice
        with sqlite3.connect(db_path) as conn:
            rows = conn.execute("SELECT muscle FROM exercise_muscle_map WHERE "
                                "exercise_name=? AND role='primary'", (name,)).fetchall()
    except (sqlite3.Error, OSError, TypeError, ImportError):
        return None
    votes = {}
    for (muscle,) in rows:
        region = split_choice.REGION_OF.get(muscle, muscle)
        votes[region] = votes.get(region, 0) + 1
    return max(sorted(votes), key=votes.get) if votes else None


def lift_entry(db_path, program, ex, rx=None, sid=None, program_dict=None):
    """One ledger plan entry from an rx-calc exercise dict."""
    import load_space
    import implement
    rx = rx or _script("rx-calc")
    import live_load
    ex = live_load.calf_history_view(ex, db_path, sid)
    name = ex["name"]
    import equipment_registry as ER
    import machine_capture as MC
    from exercise_identity import resolve
    ex = dict(ex)
    method = ER.bar_loading(db_path, MC.session_gym(db_path, sid),
                            resolve(name, slot=ex).get('equipment'), slot=ex)
    if method:
        ex['loading_method'] = method
    # Related calf history can select a concrete smith_machine execution while the
    # program slot keeps its generic exercise key.  Classify the execution we
    # actually prescribe so its load is rendered as a selectable weight, not
    # as the generic slot's bodyweight form.
    execution_name = (ex.get('history_variant') or {}).get('exercise') or name
    kind = implement.kind_of(db_path, execution_name, ex)
    if rx._is_isometric_hold(ex, db_path) and ex.get('load_form') in ('bodyweight', 'bodyweight_plus'):
        kind = implement.BODYWEIGHT
    rr = ex.get("rep_range") or []
    try:
        reps = int(ex.get("target_reps") or (rr[-1] if rr else 8))
    except (TypeError, ValueError):
        reps = 8
    import rep_targets
    reps = rep_targets.clamp(ex, reps)
    from load_space import stored_weight
    kg = stored_weight(db_path, sid, ex)
    rest = None
    try:
        prog = program_dict if program_dict is not None else rx.load_yaml(program)
        rest = int(rx.resolve_rest_sec(ex, prog, rx.get_fatigue_cost_map(db_path),
                                       rx.get_pattern_map(db_path))[0])
    except Exception:  # noqa: BLE001
        rest = None
    step = lattice = None
    try:
        lattice, _source = load_space.resolve_lattice(ex, db_path, sid)
        step = load_space.base_step(lattice)
    except Exception:  # noqa: BLE001
        step = None
    if method == 'fixed':
        kg = load_space.snap_to_lattice(kg, lattice) if kg and lattice and lattice.get('points') else None
        ex['weight_kg'] = kg
    ent = {"name": name, "display": ex.get("display") or name, "kind": kind,
           "slot": ex.get("slot"), "sets": int(ex.get("sets") or 3), "reps": reps,
           "kg": float(kg) if kg else 0.0, "rest_sec": rest or F.DEFAULT_REST_SEC}
    from exercise_catalog import registered_plate_machine
    from load_space import sled_unmeasured
    if registered_plate_machine(name):
        ent['unmeasured_plate_grid'] = sled_unmeasured(db_path, name)
    import training_gear as gear
    support = gear.support_for(db_path,
        gear.place(db_path, sid, program_path=program), ex)
    if support:
        ent['training_gear'] = support
    for key in ('tempo', 'rep_unit', 'hold_unit', 'isometric', 'progression', 'hold_sec',
                'laterality', 'equipment', 'load_form', 'load_basis', 'implement_count',
                'execution_identity', 'execution_changed', 'loading_method', 'weight_provenance',
                'load_type', 'posture', 'support_station', 'last_set_max', 'load_envelope'):
        if key in ex:
            ent[key] = ex[key]
    if ex.get('unilateral'):
        ent['unilateral'] = ex['unilateral']
    if ex.get('history_variant'):
        ent['history_variant'] = ex['history_variant']
    if (ex.get('history_variant') or {}).get('exercise', '').startswith('smith_'):
        ent['cue_name'] = 'smith_seated_calf_raise'
    region = body_region(db_path, name)
    if region:
        ent['body_region'] = region
    if ex.get('increase_guard'):
        ent['increase_guard'] = ex['increase_guard']
    if len(rr) >= 1:
        ent["rep_range"] = [int(rr[0]), int(rr[-1])]
    try:
        tr = rx.resolve_target_rir(ex)
        if tr:
            ent["target_rir"] = [int(tr[0]), int(tr[-1])]
    except Exception:  # noqa: BLE001 -- no band: the effort line is simply absent
        pass
    try:
        # Item 5 (owner 2026-11-01): compound free-weight RIR 2-3 default and
        # the persisted per-lift owner override, on every entry path.
        tr = rx.resolve_prescribed_rir(ex, db_path)
        if tr:
            ent["target_rir"] = [int(tr[0]), int(tr[-1])]
    except Exception:  # noqa: BLE001 -- the band above stands
        pass
    try:
        import movement_cues
        prog = program_dict if program_dict is not None else rx.load_yaml(program)
        slot = _script("set-table").find_day_and_slot(
            prog, db_path, sid, name, rx=rx)[2]
        values = movement_cues.slot_values(slot)
        if values:
            ent["cue_slot"] = values
    except Exception:  # noqa: BLE001 -- absent program values keep default cues
        pass
    if step:
        ent["base"], ent["step"] = map(float, step)
    if lattice and lattice.get('anchor_only'):
        ent['bar_mass_unknown'] = True
        ent['bar_calibration'] = not bool(lattice.get('base'))
    if lattice and _source == 'equipment' and not lattice.get('anchor_only') and lattice.get('base') is not None:
        ent['bar_kg'] = lattice['base']
    if lattice:
        ent["lattice"] = lattice
    if ex.get('start_estimate'):
        import start_estimate as SE
        SE.evidence(ent, ex['start_estimate'], ent.get('display'))
        kg = ent['kg']
    if not kg and ex.get('history_variant'):
        # Calf execution inherited from a related smith_machine record must use the
        # same related-record estimate as consult/entry copy, not a separate
        # generic first-record fallback.
        estimate = live_load.estimate(rx, ex, db_path, sid, name)
        if estimate and estimate.get('kg'):
            ent['kg'] = kg = float(estimate['kg'])
            ent['est'] = True
    if rx._is_isometric_hold(ex, db_path):
        ent.pop('target_rir', None)
        ent['warmups'] = []
        return ent
    # A consult-derived number is still an unmeasured first-record estimate.
    # Rehydrate its formula/check lane instead of treating serialized kg as
    # performed history. Explicit owner overrides and actual history win.
    derived_seed = str(ex.get('weight_provenance') or '').startswith('derived-from-')
    if derived_seed and kg and kind in _LOADABLE_KINDS:
        from session_history import own_latest
        derived_seed = (not live_load.read_override(sid, name).get('weight_kg')
                        and not live_load.session_working(db_path, sid, name)
                        and not own_latest(db_path, name, sid))
    if (not kg or derived_seed) and kind in _LOADABLE_KINDS:
        first = _prescribe(db_path, sid, rx, ex, kind, evidence=ent)
        if first:
            ent["kg"], ent["est"] = first, True
            kg = first
    work_kg = float(kg) if kg else (ent["kg"] if ent.get("est") else 0.0)
    if work_kg and kind in (implement.BARBELL, implement.DUMBBELL, implement.STACK, implement.ASSISTED):
        # an estimated first weight has its ramp too (owner 2026-10-19 R4): the
        # table shows set-up / ramp rows for it, so the card must walk them
        ent["ramp_managed"] = True
        ent["warmups"] = _ramp_warmups(db_path, ex, work_kg, sid)
        ent['warmup_unavailable'] = ex.get('warmup_unavailable', False)
    if (not ent.get("warmups") and kind == implement.BODYWEIGHT
            and ex.get('warmup_state') != 'skipped_by_user'):
        # Item 3 (owner 2026-11-01): every working lift gets warm-up rows; a
        # bodyweight lift's is an easier set (variant when one is declared).
        ent["warmups"] = _bodyweight_warmups(db_path, ex, sid)
    if (not ent.get("warmups") and kind is None and work_kg
            and ex.get('warmup_state') != 'skipped_by_user'):
        # Item 3: a loaded lift whose implement is not registered yet still
        # warms up -- fractions of the working load on its own grid.
        ent["ramp_managed"] = True
        ent["warmups"] = _inferred_warmups(db_path, ex, work_kg)
        ent['warmup_unavailable'] = not ent['warmups']
    if ex.get('warmup_state') == 'skipped_by_user':
        ent['warmups'] = []
        ent['warmup_unavailable'] = False
    if ex.get('preparation_adaptation'):
        ent['preparation_adaptation'] = ex['preparation_adaptation']
    return ent


def resolve_plate_answer(st, question):
    """Rebuild the entry on the answered grid before naming its first load."""
    import load_space
    name = question['context']['name']
    ent = st['plan'][name]
    rx = _script('rx-calc')
    db, sid = st['env']['db'], st['sid']
    planned = _planned_entry(db, st['env']['program'], rx, sid, name, dose=ent)
    if planned:     # AHLT-166: a lift with a log of its own re-plans from that log on the answered grid
        planned.pop('slot', None)
        ent.update(planned)
        refresh_prescriptions(st)
        return
    slot = dict(ent, weight_kg=question['context']['base_load'])
    slot['lattice'], _ = load_space.resolve_lattice(slot, db, sid)
    ex = rx.apply_progression(slot, question['context']['top_reps'],
                             rx.progression_step_context(db, name, sid))
    ex = rx.apply_rx_basis(load_space.snap_slot(ex), db, sid)
    ent.update(lift_entry(db, st['env']['program'], ex, rx, sid))
    refresh_prescriptions(st)


def build_plan(sid, db_path, program, split=None, free=False):
    """{split, free, lifts:[entry]} from rx-calc + the program. A free session
    starts with no lifts: each is added when it is entered."""
    plan = {"split": split, "free": bool(free), "lifts": []}
    if free:
        return plan
    rx = _script("rx-calc")
    date = _session_date(db_path, sid)
    from free_session import effective_path
    eff = effective_path(program, db_path, int(sid))     # the frozen day snapshot
    try:
        result = rx_snapshot.served(rx, eff, date, db_path, int(sid), hydrate=False, split=split)
    except SystemExit:                  # SplitRefused et al.: plan by the queue answer
        result = rx_snapshot.served(rx, eff, date, db_path, int(sid), hydrate=False)
    program = eff
    prog = rx.load_yaml(program)
    plan["split"] = result.get("rotation_day") or split
    for ex in result.get("exercises") or []:
        plan["lifts"].append(lift_entry(db_path, program, ex, rx, sid, prog))
    return plan


def start_ledger(sid, db_path, program, split=None, free=False, version_floor=0):
    """Start the session ledger and deliver its fatigue/preparation action once.

    A session that already has a ledger keeps its live cursor.
    """
    existing = F.load(sid)
    if existing is not None:
        import emit
        if (existing['state'] == F.S1 and not existing.get('prep')
                and emit.last_emitted(sid) < existing['version']):
            plan = dict(split=existing.get('split'))
            if not existing.get('implement_question'):
                plan['start_move'] = _start_move(sid, db_path, program, existing.get('split'))
            post(sid, F.locked_step(sid, 'refresh', plan), db_path, program)
        return True
    import emit
    import inplace_delivery as D
    with D.action_lock(emit._state_dir(), sid):
        previous = {D.action_session(key) for key, _rec in D.session_actions(emit._state_dir())}
        for previous_sid in previous - {str(sid)}:
            ok, detail = D.retire_session_actions(previous_sid, emit._push_bin(), emit._state_dir())
            if not ok:
                D.record_defect(emit._state_dir(), "session:" + str(previous_sid), detail)
    if pending_program_changes(program):
        apply_pending_program_changes(program)       # item 9: never a dropped decision
    plan = build_plan(sid, db_path, program, split=split, free=free)
    plan['version_floor'] = max(version_floor, emit.last_emitted(sid), emit.high_water(sid))
    plan["env"] = {"db": os.path.abspath(db_path), "program": os.path.abspath(program)}
    # One-flow start (owner 2026-11-01 "여기서이거왜물어봐.."): the opening never
    # asks the halo implement. The recorded implement is used; only when none is
    # recorded does the halo's OWN prep card ask (post_prep_card).
    plan['implement_question'] = None
    if plan.get('lifts'):
        plan['start_move'] = _start_move(sid, db_path, program, plan['split'],
                                         generation=plan['version_floor'])
    frame = F.locked_step(sid, "start", plan)
    post(sid, frame, db_path, program)
    rx_snapshot.spawn_prefill(sid)      # AHLT-175: the set taps' entry, off the tap path
    return True


def _start_move(sid, db_path, program, split, generation=0):
    """Build, persist and send the fatigue picture before its text frame."""
    import datetime
    fb = _script('fatigue-brief')
    state_dir = os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or fb.STATE_DIR
    out = os.path.join(state_dir, '.fatigue-brief', 'fatigue-%s.jpg' % sid)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    try:
        move = fb.build_open(db_path, fb.Program(program), split,
                             datetime.datetime.now().replace(second=0, microsecond=0), out,
                             session=sid, program_path=program, state_dir=state_dir)
    except Exception as exc:  # noqa: BLE001 -- the start message never depends on the fatigue text
        # No kit read model, or a sentence the copy gate refused: the plan line
        # and the condition question still go out, without the fatigue block.
        print("[session-open] fatigue text unavailable: %s" % exc, file=sys.stderr)
        return {}
    state = fb.read_state(state_dir, sid)
    fb.store_open(state, move)
    fb.write_json(fb.state_path(state_dir, sid), state)
    if move.get('photo'):
        import emit
        import photo_delivery
        event = 'session-start-fatigue-%s' % sid
        if generation:
            event += '-reselect-%s' % generation
        photo_delivery.deliver(emit._push_bin(), move['photo'], event, emit._state_dir())
    return move


def adopt_session(sid, db_path, program):
    """A lift is entered on a session the flow does not own (its ledger was
    aborted, expired after 12 h, or never armed): open a quiet free ledger so
    the entry posts the current keyboard (weight row + reps, RIR in place),
    never the legacy reps -> RIR two-message form. Posts nothing itself: the
    entry that follows is the only message. False when the flow is off, the
    session already has a ledger, or it cannot be adopted (no DB/program, a
    closed session)."""
    import emit
    if not emit.flow_enabled() or sid in (None, ""):
        return False
    try:
        if F.load(sid) is not None:
            return False
        if not (db_path and program and os.path.isfile(db_path)
                and os.path.isfile(program)):
            return False
        tomb = os.path.join(_state_dir(), '.session-closed')
        try:
            with open(tomb) as fh:
                if fh.read().strip() == str(sid):
                    return False
        except OSError:
            pass
        F.locked_step(sid, 'start', {
            'free': True, 'adopted': True, 'lifts': [], 'split': None,
            'env': {'db': os.path.abspath(db_path),
                    'program': os.path.abspath(program)},
            'version_floor': max(emit.last_emitted(sid), emit.high_water(sid))})
        return True
    except Exception as exc:  # noqa: BLE001 -- the old path stays, said once
        print("WARN flow ledger not adopted: %s" % exc, file=sys.stderr)
        return False


def _planned_entry(db_path, program, rx, sid, name, dose=None):
    """AHLT-166: the ledger entry of this lift opened as its planned slot would open it --
    rx-calc plan_slot fed by the lift's own latest log, the dose from the program slot or
    `dose`. None when the lift has no log of its own or plan_slot cannot name a load."""
    try:
        import start_estimate as SE
        planned = SE.planned_open(rx, program, db_path, sid, name,
                                  _session_date(db_path, sid), dose=dose)
        return lift_entry(db_path, program, dict(planned, slot=None), rx, sid) if planned else None
    except Exception:  # noqa: BLE001 -- the caller's estimate path still opens the lift
        return None


def ensure_lift(sid, name, db_path, program):
    """Make sure the ledger plan holds `name` (free session, late addition)."""
    st = F.load(sid)
    if st is None or name in st['order']:
        return
    ent = None
    slot = None
    try:
        rx = _script("rx-calc")
        from free_session import effective_path
        eff = effective_path(program, db_path, int(sid))
        slot = _script('set-table').find_day_and_slot(
            rx.load_yaml(eff), db_path, sid, name, rx=rx)[2]
        if slot and not st.get('free'):
            # The session has already chosen its day and prescription. A late
            # replacement reads that row, not the rotation queue a second time.
            ent = lift_entry(db_path, eff, slot, rx, sid)
        else:
            result = rx_snapshot.served(rx, eff, _session_date(db_path, sid), db_path, int(sid), hydrate=False)
            for ex in result.get("exercises") or []:
                if ex["name"] == name:
                    ent = lift_entry(db_path, eff, ex, rx, sid)
    except Exception:  # noqa: BLE001
        ent = None
    if slot:
        if ent is None:
            ent = lift_entry(db_path, eff, slot, rx, sid)
        # rx output may omit the original slot number. Resolve it from the
        # same session row/prepared plan used by the table and prep reader.
        ent['slot'] = slot.get('slot')
    if ent is None:
        import implement
        ent = {"name": name, "display": name, "kind": implement.kind_of(db_path, name),
               "sets": 3, "reps": 8, "kg": 0.0, "rest_sec": F.DEFAULT_REST_SEC}
    if not slot and "rep_range" not in ent and "target_rir" not in ent:
        try:
            ent = unknown_lift_skeleton(db_path, program, name, sid=sid, base=ent)
        except Exception:  # noqa: BLE001 -- the bare entry above still opens the lift
            pass
    planned = _planned_entry(db_path, program, rx, sid, name, dose=slot or ent)
    if planned:     # AHLT-166: a lift with a log of its own opens as its planned slot would
        planned['slot'] = ent.get('slot')
        ent = planned
    # A session-local prescription can replace a lift before its first set.
    # Keep that slot in the ledger too, including a revert to its original.
    old = next((n for n in st['order']
                if ent.get('slot') is not None
                and st['plan'][n].get('slot') == ent['slot']), None)
    if old and not st.get('free'):
        F.locked_step(sid, 'swap_lift', {'old': old, 'new': name,
                      'display': ent['display'], 'plan': ent,
                      'reason': 'occupied', 'defer_entry': True})
    else:
        F.add_lifts(sid, [ent])


# ---------------------------------------------------------------------------
# posting
# ---------------------------------------------------------------------------
def _unrenderable(sid, name, why):
    """set-table could not render this lift's table. That is a defect, never a quiet
    no-table: the agent reads TABLE_UNRENDERABLE on stderr (a suite fails on it)."""
    print("TABLE_UNRENDERABLE sid=%s lift=%s why=%s" % (sid, name, why), file=sys.stderr)
    return None


def _table_from_set_table(sid, name, db_path, program, est_kg=None, projection=None):
    """The ONE renderer: set-table's owner-surface table for this lift."""
    try:
        if projection is not None:
            from free_session import effective_path
            effective = effective_path(program, db_path, int(sid))
            rx, table = _script('rx-calc'), _script('set-table')
            rendered, error = table.render(rx.load_yaml(effective), db_path, sid, name,
                rx, program_path=effective, flow_snapshot=projection)
            if error:
                return _unrenderable(sid, name, error)
            table._mark_published(sid, name)
            # The flow card owns the load explanation and choice. The table
            # must not append a second legacy e1RM/load paragraph.
            return rendered
        argv = [os.path.join(HERE, "set-table"), str(sid), name, "--db", db_path,
                "--program", program, "--surface", "owner"]
        if est_kg:
            argv += ["--est-weight", repr(float(est_kg))]
        p = subprocess.run([sys.executable] + argv, capture_output=True, text=True, timeout=60)
        out = (p.stdout or "").strip()
        if p.returncode == 0 and out:
            return out
        return _unrenderable(sid, name, (p.stderr or "").strip() or "rc=%s" % p.returncode)
    except Exception as exc:  # noqa: BLE001
        return _unrenderable(sid, name, repr(exc))


# Item 25 (owner 2026-11-01 "내가 처방이란 말 쓰지말라했지"): owner-banned
# vocabulary is enforced in code on every frame this adapter posts (card,
# decision, table, buttons), longest form first. Movement cues and engine copy
# that still carry the word are rewritten here rather than reaching the owner.
BANNED_OWNER_WORDS = (("처방된", "정한"), ("처방한", "정한"), ("처방을", "계획을"),
                      ("처방에", "계획에"), ("처방이", "계획이"), ("처방은", "계획은"),
                      ("처방", "계획"))


def owner_vocab(text):
    if not isinstance(text, str) or "처방" not in text:
        return text
    for word, plain in BANNED_OWNER_WORDS:
        text = text.replace(word, plain)
    return text


def owner_vocab_frame(frame):
    """A copy of `frame` with every owner-visible string passed through owner_vocab."""
    if not isinstance(frame, dict):
        return frame
    out = dict(frame)
    for key in ("card", "decision", "entry_lead", "done", "notice"):
        if isinstance(out.get(key), list):
            out[key] = [owner_vocab(line) for line in out[key]]
    if isinstance(out.get("table"), str):
        out["table"] = owner_vocab(out["table"])
    if isinstance(out.get("keyboard"), list):
        out["keyboard"] = [[dict(b, text=owner_vocab(b.get("text"))) if isinstance(b, dict) else b
                            for b in row] if isinstance(row, list) else row
                           for row in out["keyboard"]]
    return out


def post(sid, frame, db_path=None, program=None, quiet=True):
    """Swap in set-table's table (when it renders), then emit.post. Returns the
    receipt. Receipt lines go to stderr when `quiet` (the verbs' stdout contracts
    are not ours to extend)."""
    import emit
    env = (F.load(sid) or {}).get("env") or {}
    db_path = db_path or env.get("db")
    program = program or env.get("program")
    # Every entry path must finish its preparation before lift controls appear.
    bar_question = bool((F.BAR_QUESTIONS | {'bar_calibration'}).intersection(frame.get('facts') or []))
    entry_question = (frame.get('state') == F.S2 and (F.load(sid) or {}).get('variant'))
    if (not bar_question and (frame.get('state') == F.S3 or entry_question) and frame.get('lift')
            and db_path and program and os.path.isfile(db_path) and os.path.isfile(program)
            and not any(r['new'] == frame['lift'] for r in (F.load(sid) or {}).get('swaps', []))
            and not (((F.load(sid) or {}).get('plan') or {}).get(frame['lift']) or {}).get('performed')):
        # Preserve the just-finished lift's acknowledgement when its automatic
        # handoff opens station prep instead of the next lift's set card.
        lead = frame.get('entry_lead') or []
        if frame.get('done'):
            lead = [line for line in lead if line not in frame['done']]
            with F._Lock(sid):
                saved = F.load(sid)
                completed = frame.get('completed_table') or frame
                saved['set_end_handoff'] = dict(done=frame['done'], **{
                    k: completed[k] for k in ('table', 'table_lift', 'projection')
                    if k in completed})
                F.save(sid, saved)
        card = frame.get('card') or []
        if not lead and card and card[0].startswith('> \u2705 '):
            lead = card[:2]
        if lead:
            with F._Lock(sid):
                saved = F.load(sid)
                saved['prep_lead'] = lead
                F.save(sid, saved)
        outcome = prep_owed_card(sid, frame['lift'], db_path, program)
        if outcome is PrepDelivery.NONE:
            with F._Lock(sid):
                saved = F.load(sid)
                saved.pop('prep_lead', None)
                saved.pop('set_end_handoff', None)
                F.save(sid, saved)
        if outcome is not PrepDelivery.NONE:
            return dict(posted=outcome is PrepDelivery.DELIVERED,
                        version=(F.load(sid) or {}).get('version', frame['version']),
                        table='ok', card='ok' if outcome is PrepDelivery.DELIVERED else 'failed',
                        held='preparation', delivery=outcome.value)
    # The update offer belongs to session start and is consumed after delivery.
    # Failed starts retry it; resumes after preparation leave it for next time.
    import program_update
    update_notice = (program_update.pending_notice(program, _state_dir())
                     if program and frame.get('state') == F.S1 else None)
    if update_notice:
        frame = dict(frame, card=[update_notice] + list(frame.get('card') or []))
    table_lift = frame.get("table_lift") or frame.get("lift")
    if frame.get("table") and table_lift and db_path and program:
        ent = ((F.load(sid) or {}).get("plan") or {}).get(table_lift) or {}
        est_kg = ent.get("kg") if ent.get("est") else None
        t = _table_from_set_table(sid, table_lift, db_path, program, est_kg,
                                  projection=frame.get('projection'))
        frame = dict(frame, table=t or None)
    if frame.get('table') == F.TABLE_SLOT:
        frame = dict(frame, table=None)         # no renderer reachable: no table
    completed = frame.get('completed_table')
    if completed:
        outgoing = (_table_from_set_table(sid, completed['table_lift'], db_path, program,
                                          projection=completed.get('projection'))
                    if db_path and program else None)
        # Keep the completed rows before the incoming prescription, in the
        # same approved table message. The entry still owns its projection.
        frame = dict(frame, table='\n\n'.join(t for t in (outgoing, frame.get('table')) if t) or None)
    if not bar_question and frame.get("refresh_pin") and db_path and program:
        from free_session import effective_path
        import tap_followup
        if not tap_followup.defer_pin(frame.get('lift')):
            _script("exercise-enter").do_refresh_card(
                db_path, effective_path(program, db_path, int(sid)), int(sid), frame.get("lift"))
    frame = owner_vocab_frame(frame)    # item 25: banned owner words never ship
    receipt = None
    st = F.load(sid) or {}
    if not bar_question and 'stack_gate' not in (frame.get('facts') or []) and st.get("free") and not st.get("adopted") and st.get("state") in (F.S3, F.S4, F.S5):
        # Free-session prescriptions and calibration asks belong to set-arm /
        # set-add. The ledger's entry estimate is not their next-set target.
        # Keep that row as the action after the refreshed table, using its own
        # receipt so later answers/undo still retire the right message.
        import row_keyboard
        receipt = row_keyboard.post_frame(frame, sid, emit._push_bin(), emit._state_dir())
    if receipt is None:
        receipt = emit.post(frame, sid)
    if update_notice and receipt.get('posted'):
        program_update.acknowledge_notice(program, _state_dir())
    if receipt.get('posted') and frame.get('lift'):
        _stamp_lift_delivery(sid, frame['lift'])
    lines = emit.stdout_lines(receipt, frame)
    print("\n".join(lines), file=sys.stderr if quiet else sys.stdout)
    return receipt


def _stamp_lift_delivery(sid, lift):
    """The first delivered frame of a newly entered lift fixes the time its
    card reached the owner; a typed lift command sent before it belongs to
    the previous lift (owner 2026-11-09 08:21)."""
    import fcntl
    delivered = time.time()
    try:
        fh = open(F._path(sid) + '.lock', 'a')
    except OSError:
        return
    try:
        # Never wait: a caller of post() may already hold the session lock;
        # the step-time stamp then stays (it is earlier, never later).
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return
    try:
        saved = F.load(sid)
        if (not saved or saved.get('lift') != lift
                or saved.get('lift_delivered') == lift):
            return
        saved.setdefault('lift_since', {})[lift] = delivered
        import emit, inplace_delivery as D
        rec = D.read_record(emit._state_dir(), D.surface_key('card', sid)) or {}
        if rec.get('message_id') is not None and rec.get('chat_id') is not None:
            saved.setdefault('lift_screens', []).append(dict(lift=lift, at=delivered,
                message_id=rec['message_id'], chat_id=rec['chat_id']))
        saved['lift_delivered'] = lift
        F.save(sid, saved)
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def sync_free_lifts(st):
    """A free session opens its ledger before any lift is in it; the lifts the
    open stored in the session prescription (owner 2026-09-28 / 10-10) join the
    ledger here, under the session lock, so the start card counts them and the
    condition tap has a first lift to enter."""
    env = st.get("env") or {}
    db, program = env.get("db"), env.get("program")
    if not st.get("free") or st["order"] or not db or not program:
        return
    try:
        rx = _script("rx-calc")
        from free_session import effective_path
        eff = effective_path(program, db, int(st["sid"]))
        result = rx_snapshot.served(rx, eff, _session_date(db, st["sid"]), db, int(st["sid"]), hydrate=False)
        for ex in result.get("exercises") or []:
            if ex["name"] in st["plan"]:
                continue
            ent = lift_entry(db, eff, ex, rx, st["sid"])
            st["plan"][ent["name"]] = ent
            st["order"].append(ent["name"])
    except Exception:  # noqa: BLE001 -- no stored lift: the lift joins when it is entered
        return


def refresh_prescriptions(st, restore_warmups=True):
    """Refresh the flow projection from the table's prescription source.

    Called under the session lock before entry, taps and rest completion, so
    an already-open session also picks up confirmed loads and target changes.
    """
    import load_space
    env = st.get("env") or {}
    db, program = env.get("db"), env.get("program")
    if not db or not program:
        return
    sync_free_lifts(st)
    if restore_warmups:
        _restore_warmups(st, db)
        _restore_observed_rir(st, db)
    rx, table = _script("rx-calc"), _script("set-table")
    rows = table.fetch_prescription(rx, program, _session_date(db, st["sid"]),
                                    db, st["sid"], rotation_day=st.get("split"))
    for name, ent in st["plan"].items():
        if ent.get("bar_calibration") and not st["logs"].get(name):
            continue
        if ent.get("stack_pending") and not st["logs"].get(name):
            continue
        ex = rows.get(name) or {}
        if rx._is_isometric_hold(ex, db):
            for key in ('rep_unit', 'hold_unit', 'isometric', 'progression', 'hold_sec'):
                if key in ex:
                    ent[key] = ex[key]
            ent.pop('target_rir', None)
            ent['warmups'] = []
        if ex.get('history_variant'):
            ent['history_variant'] = ex['history_variant']
            ent['display'] = ex.get('display') or ent['display']
            if ex.get('unilateral'):
                ent['unilateral'] = ex['unilateral']
                ent['rep_unit'] = ex.get('rep_unit', 'per_side')
        import entry_setup as ES
        import live_load as LL
        import implement
        import rep_targets
        repair_identity = not ent.get('kind')
        ent['kind'] = implement.kind_of(db, name, ex)
        if rx._is_isometric_hold(ex, db) and ex.get('load_form') in ('bodyweight', 'bodyweight_plus'):
            ent['kind'] = implement.BODYWEIGHT
        if not ent['kind'] and ent.get('skeleton_kind'):
            ent['kind'] = ent['skeleton_kind']   # item 25: the skeleton's inferred kind
        ent['reps'] = rep_targets.clamp(ent, ent.get('reps'))
        variant = ES.picked(st["sid"], name)
        if variant:
            ex = LL.view(rx, dict(ex, name=name), db, st["sid"], name)
            ent["kind"] = implement.kind_of(db, variant)
            if ent.get("cue_name") != variant and not st["logs"].get(name):
                # The unchosen slot's provisional estimate cannot carry across
                # implements. Prefer the picked lift's own history, then the
                # existing related-lift / natural-zero prescription.
                ov = table.read_override(st["sid"], name)
                ent["kg"] = (ov.get("weight_kg") or _history_weight(db, st["sid"], variant)
                             or _prescribe(db, st["sid"], rx, ex, ent["kind"]))
                st["facts"]["weights"].pop(name, None)
            ent["display"] = ES._ko(variant)
            ent["cue_name"] = variant
        # A swapped-in lift keeps the load the swap showed until its first
        # working set: the slot's own prescription never replaces it (AHLT-130).
        swapped = (ent.get('swap_check') and ent.get('swap_origin') and not any(
            row['kind'] == 'working' for row in st['logs'].get(name) or []))
        # Pins "observed" from logged weights are not the machine's stack: with
        # the warm-up as the only point they would pull the swap's load down to
        # it. Until a stack is read, they never move that load (AHLT-130).
        unread = bool(swapped and ent.get('stack_pending') and (load_space.resolve_lattice(
            dict(ex, name=name, lattice=ex.get('lattice') or ent.get('lattice')),
            db, st['sid'])[0] or {}).get('observed'))
        if unread:
            ent.pop('lattice', None)
            ex = dict(ex, weight_kg=ent.get('kg'), target_reps=(
                ex.get('weight_kg') is not None and ex.get('target_reps')) or ent['reps'])
            ex.pop('lattice', None)
        elif (swapped or ex.get("weight_kg") is None) and ent.get("kg"):
            lat, _src = load_space.resolve_lattice(dict(ex, name=name, lattice=ex.get("lattice") or ent.get("lattice")), db, st["sid"])
            ent["kg"] = load_space.snap_to_lattice(ent["kg"], lat)
            # only the load is held: a slot that states its reps keeps them
            reps = ex.get('weight_kg') is not None and ex.get('target_reps')
            ex = dict(ex, weight_kg=ent['kg'], target_reps=reps or ent['reps'])
        ov = table.read_override(st["sid"], name)
        if not ov and repair_identity and ent.get('kind') and ent.get('projection_override'):
            ov = dict(ent['projection_override'])
            _script('set-arm').write_override(st['sid'], name, ov)
        if ov.get('increase_guard') or ex.get('increase_guard'):
            ent['increase_guard'] = ov.get('increase_guard') or ex['increase_guard']
        if not ex and not ov:
            continue
        lattice, _source = (None, None) if unread else load_space.resolve_lattice(
            dict(ex, name=name, lattice=ex.get("lattice") or ent.get("lattice")), db, st["sid"])
        if lattice:
            ent["lattice"] = lattice
            if (lattice.get("machine") and not lattice.get("observed")
                    and ent.get("weight_unit") != "lb"):
                import stack_unit
                if stack_unit.adopt_label(db, lattice["machine"], lattice.get("points")):
                    ent["weight_unit"] = "lb"
            grid = load_space.base_step(lattice)
            if grid:
                ent["base"], ent["step"] = grid
        if (lattice and ov.get("weight_kg") is not None and
                (ent.get("kind") == "dumbbell" or
                 (ent.get("kind") == "barbell" and ov.get("by") != "owner"))):
            served = load_space.snap_to_lattice(ov["weight_kg"], lattice)
            if served != ov["weight_kg"]:
                # Repair a pre-upgrade code estimate once, in the shared
                # override, before any surface renders it. Old prose and
                # projection receipts belong to the old load.
                ov = dict(ov, weight_kg=served)
                for key in ("say", "engine_slot", "engine_raw", "engine_session", "engine_seq"):
                    ov.pop(key, None)
                _script("set-arm").write_override(st["sid"], name, ov)
        projected = LL.capacity_override(rx, dict(ex, kind=ent.get("kind"), lattice=lattice), ov,
                                         points=F._grid(st, name, ov.get("weight_kg")))
        if projected != ov:
            ov = projected
            _script("set-arm").write_override(st["sid"], name, ov)
        ent["targets"] = {str(n): table.resolve_working_target(
                              dict(ex, kind=ent.get("kind"), lattice=lattice), ov, n)
                          for n in range(1, int(ent.get("sets") or 3) + 2)}
        if ex.get('preparation_adaptation'):
            ent['preparation_adaptation'] = ex['preparation_adaptation']
        else:
            # The sidecar is mutable: deleting a mistaken skip must restore
            # the base targets on the very next refresh.
            ent.pop('preparation_adaptation', None)
        if ov.get('owner_rep_range'):
            ent['owner_rep_range'] = ov['owner_rep_range']
        else:
            ent.pop('owner_rep_range', None)
        ent['projection_override'] = dict(ov)
        # A new external decision supersedes cached flow facts. Keep local
        # facts until an external override actually changes.
        if ent.get("external_weight") != ov.get("weight_kg"):
            st["facts"]["weights"].pop(name, None)
        ent["external_weight"] = ov.get("weight_kg")
        ent["load_from_seq"] = (ov.get("from_seq") or ov.get("step_down_seq")
                                or ov.get("probe_seq"))
        _refresh_ramp(st, name, ent, ex, db, rx, override=ov)


def _restore_observed_rir(st, db):
    """Upgrade old ledgers from stored measurements, preserving exact vs 4+."""
    try:
        with sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True) as conn:
            have = {r[1] for r in conn.execute('PRAGMA table_info(workout_sets)')}
            if 'rir_is_lower_bound' not in have:
                return
            rows = conn.execute('SELECT id,exercise_name,set_seq,rir,rir_is_lower_bound '
                                'FROM workout_sets WHERE session_id=?', (st['sid'],)).fetchall()
    except sqlite3.Error:
        return
    for rid, name, seq, rir, bound in rows:
        for row in (st.get('logs') or {}).get(name, []):
            if row.get('row_id') == rid or row.get('seq') == seq:
                row.update(rir=rir, rir_is_lower_bound=int(bound or 0))


def _restore_warmups(st, db):
    """A reclassed DB ramp is a completed flow warm-up, even on old ledgers.

    Working set numbers can be reused after reclassification. Match within
    the warm-up lane, never attach the ramp's id to working set 1.
    """
    try:
        with sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True) as conn:
            rows = conn.execute('SELECT id,exercise_name,set_seq,weight_kg,reps,rir '
                'FROM workout_sets WHERE session_id=? AND set_seq>? AND set_seq<=0 '
                'ORDER BY exercise_name,set_seq ASC',
                (st['sid'], PREP_SEQ_BASE)).fetchall()
    except sqlite3.Error:
        return set()
    recovered = set()
    for rid, name, seq, kg, reps, rir in rows:
        if name not in st['plan']:
            continue
        logged = st['logs'].setdefault(name, [])
        row = next((r for r in logged if r.get('row_id') == rid or
                    (r.get('kind') in ('warmup', 'ramp') and r.get('seq') == seq)), None)
        if row is None:
            row = {}; logged.insert(0, row)
            recovered.add(name)
        row.update(row_id=rid, kind='warmup', seq=seq, kg=kg, reps=reps, rir=rir)
    return recovered


def _refresh_ramp(st, name, ent, ex, db, rx, override=None):
    """R4: the ledger's warm-up rows are the table's set-up / ramp rows for the
    CURRENT working weight, so the card follows the table's first unlogged row.
    Preserve completed rows and refresh only the remaining rungs before the
    first working set, for lifts with an estimated or planned ramp."""
    import implement
    if rx._is_isometric_hold(ent, db):
        return
    if ent.get('warmups_closed'):
        return  # an owner skip must survive refresh, including before set one
    if ent.get('swap_check') and (override or {}).get('by') != 'owner':
        return  # the first trial is the swap recommendation, with no stale ramp
    if ((st.get('selected_load') or {}).get('lift') == name
            or (st.get('pending') and st.get('lift') == name)):
        # Weight -> reps -> RIR describes one selected row. A fresh estimate
        # may update later targets, never insert rungs into that input turn.
        return
    if (ent.get("kind") not in (implement.BARBELL, implement.DUMBBELL, implement.STACK,
                                implement.ASSISTED)
            and not __import__('load_space').coarse_plate_machine(db, name, dict(ent, name=name))):
        return
    if (ex or {}).get("warmup_state") == "skipped_by_user":
        return
    logged = st["logs"].get(name) or []
    if (any(row['kind'] == 'working' for row in logged)
            or not (ent.get("est") or ent.get("warmups") or ent.get("ramp_managed"))):
        return
    # Hand-built working-only plans retain their explicit no-ramp contract.
    # Use the table's ramp basis. A per-set prep adjustment changes its working
    # row, not the program-wide ladder's basis. Known/history-backed lifts can
    # acquire a ladder after entry too, even when their initial estimate had none.
    kg = _script("set-table").apply_override_weight(
        (ex or {}).get("weight_kg") or ent.get("kg"), override)
    if not kg:
        return
    slot = dict(ent, **(ex or {}))
    slot.update(name=name, lattice=ent.get("lattice"), sets=ent.get("sets"),
                rep_range=ent.get("rep_range") or [ent.get("reps")] * 2)
    planned = _ramp_warmups(db, slot, float(kg), st.get("sid"))
    ent['warmup_unavailable'] = slot.get('warmup_unavailable', False)
    completed = [dict(kg=row['kg'], reps=row['reps'], seq=row.get('seq'))
                 for row in logged if row['kind'] == 'warmup']
    if completed:
        if ent.get("kind") == implement.ASSISTED:
            # Counterweight axis (AHLT-94): the remaining rungs sit between the
            # working assist and the least assist already warmed up on.
            last_kg = min(row['kg'] for row in completed)
            planned = [row for row in planned
                       if float(kg) < row['kg'] < last_kg]
        else:
            last_kg = max(row['kg'] for row in completed)
            planned = [row for row in planned
                       if last_kg < row['kg'] < float(kg)]
        # A legacy check ladder numbered the empty bar -1; the standard ramp
        # numbers it 0. Preserve the logged identities without dropping the
        # new first rung just because it borrowed that old sequence number.
        used = {row['seq'] for row in completed}
        for row in planned:
            seq = row['seq']
            while seq in used:
                seq = min(used | {0}) - 1
            row['seq'] = seq
            used.add(seq)
    skipped = {row['seq'] for row in ent.get('skipped_warmups') or []}
    planned = [row for row in planned if row['seq'] not in skipped]
    ent["warmups"] = completed + planned


def persist_weight(st, name, kg, reset_capacity=False):
    """A flow weight tap is the same override the table and set-arm read."""
    if not (st.get("env") or {}).get("db"):
        return
    ent = st["plan"][name]
    ent.pop('owner_rep_range', None)
    table = _script("set-table")
    ov = table.read_override(st["sid"], name)
    ov.pop('owner_rep_range', None)
    if reset_capacity or ov.get("weight_kg") != float(kg):
        ent.pop("targets", None)
        if ov.get("observed_capacity") or ov.get("capacity_from_seq"):
            for key in ("reps", "capacity_from_seq", "observed_capacity"):
                ov.pop(key, None)
    if ov.get("weight_kg") != float(kg):
        ov.pop("alt_weight_kg", None)
    for key in ("from_seq", "step_down_seq", "probe_seq", "say"):
        ov.pop(key, None)
    for key in ("observed_capacity", "capacity_from_seq", "no_heavier"):
        ov.pop(key, None)
    import rep_targets
    ent.pop('targets', None)
    observed = None if reset_capacity else next((row for row in reversed(
        st.get('logs', {}).get(name, []))
        if row.get('kind') == 'working' and row.get('kg')), None)
    reps = ent.get('reps')
    if observed and kg > 0:
        reps = rep_targets.at_load(float(observed['kg']), observed['reps'],
            observed.get('rir'), float(kg), int((ent.get('target_rir') or [0])[-1]))
    ov['reps'] = rep_targets.clamp(ent, reps)
    ent['reps'] = ov['reps']
    ov.update(weight_kg=float(kg), by="owner", source="flow",
              decision="owner", reason="owner_named_weight", reason_source="owner")
    _script("set-arm").write_override(st["sid"], name, ov)
    # The next external decision may return to an earlier weight. Compare it
    # against this newly persisted owner choice, not the pre-tap projection.
    ent = st["plan"][name]
    ent['projection_override'] = dict(ov)
    ent['kg'] = float(kg)
    ent["external_weight"] = float(kg)
    ent["load_from_seq"] = None


def weight_change(sid, name, kg, post_it=True):
    """THE weight writer for a flow-owned lift (flow taps, typed weights and
    legacy `set-arm --ov-weight` all land here).  The current lift takes the
    flow `weight` event, which supersedes an open set choice and rerenders the
    card and grid keyboard in one frame; another open lift only stores
    the same override.  Returns the delivery receipt / a stored marker, or None
    when the ledger does not hold this lift."""
    st = F.load(sid)
    if st is None or name not in (st.get('plan') or {}):
        return None
    if name in st['closed']:
        raise F.FlowError('lift_closed', str(name))
    if st.get('lift') == name and st['state'] in (F.S3, F.S4, F.S5):
        return _step_and_post(sid, 'weight', {'lift': name, 'kg': float(kg), 'scope': 'working'},
                              post_it=post_it, return_receipt=True) or {}
    with F._Lock(sid):
        st = F.load(sid)
        st['facts']['weights'][name] = float(kg)
        persist_weight(st, name, float(kg))
        F.save(sid, st)
    return {'posted': False, 'stored': True}


def choose_increase(st, name, choice):
    """Store a button answer in the same prescription used by table and arm."""
    import progression_guard
    ent = st['plan'][name]
    decision = progression_guard.choose(ent['increase_guard'], choice)
    persist_weight(st, name, decision['weight_kg'])
    table = _script('set-table')
    ov = table.read_override(st['sid'], name)
    ov.update(reps=decision['target_reps'], increase_guard=decision)
    _script('set-arm').write_override(st['sid'], name, ov)
    ent.update(increase_guard=decision, increase_answer=choice)
    refresh_prescriptions(st)


def persist_reserve(st, name, observed, current_target):
    """Share observed capacity while holding the load for an owner choice."""
    import rep_targets
    import implement
    if not st.get("env", {}).get("db"):
        return
    ent = st["plan"][name]
    if ent.get('swap_check') and not ent.get('check_anchor'):
        ent['check_anchor'] = dict(observed)
    if observed.get("rir") is None:
        return
    kg = float(observed["kg"])
    reps = rep_targets.within_session(observed["reps"], observed["rir"], ent.get("target_rir"))
    seq = int(observed.get("seq") or len(F._working(st,name)))
    # An open lower/keep question holds the performed load, as for any set.
    if (F._prep_cut_load(st, name, seq, kg)
            and not F._build_set_choice(copy.deepcopy(st), name, observed, seq)):
        return  # later sets keep their normal prescription
    ov = _script("set-table").read_override(st["sid"], name)
    # Sequence metadata alone is not a load decision; an explicit different
    # weight (including zero) already decided from this set takes precedence.
    if (ov.get('by') == 'owner'
            and (ov.get('from_seq') == seq + 1 or ov.get('step_down_seq') == seq)
            and ov.get('weight_kg') is not None
            and ov.get('weight_kg') != kg):
        return
    for key in ("owner_rep_range", "observed_capacity", "no_heavier", "from_seq", "step_down_seq",
                "probe_seq", "alt_weight_kg", "say"):
        ov.pop(key, None)
    ov.update(weight_kg=kg, reps=reps, capacity_from_seq=seq+1)
    # The load remains the performed load until a choice callback accepts
    # one neighbour. Capacity may update repetitions, never the selected pin.
    ov['load_choice_required'] = True
    if ((ent.get('lattice') or {}).get('type') == 'points'
            or ent.get('kind') not in (implement.ASSISTED, implement.BODYWEIGHT)):
        effective = kg
        if ent.get('kind') in (implement.ASSISTED, implement.BODYWEIGHT):
            bw = implement.body_weight_kg(st['env']['db'])
            effective = None if bw is None else (
                bw - kg if ent['kind'] == implement.ASSISTED else bw + kg)
        if effective is not None and effective > 0:
            ov['observed_capacity'] = dict(kg=effective, reps=observed['reps'], rir=observed['rir'])
    import live_load
    band = live_load.band(ent)
    if (band and reps > band[1]
            and ent.get('kind') not in (implement.ASSISTED, implement.BODYWEIGHT)):
        ov['no_heavier'] = not any(p > kg for p in F._grid(st, name, kg))
    reps = rep_targets.clamp(ent, reps)
    ov['reps'] = reps
    _script("set-arm").write_override(st["sid"], name, ov)
    ent['projection_override'] = dict(ov)
    st["facts"]["weights"][name] = kg
    ent["external_weight"] = kg
    table = _script('set-table')
    ent.setdefault("targets", {}).update({str(n): (kg,reps)
        if not rep_targets.adaptation(ent, n) else table.resolve_working_target(
            dict(ent, weight_kg=ent.get('kg'), target_reps=ent.get('reps')), ov, n)
        for n in range(seq+1, int(ent.get("sets") or 3)+2)})


# ---------------------------------------------------------------------------
# owner-named swaps (R6 / R9 / R11 / R13)
# ---------------------------------------------------------------------------
def _state_dir():
    return os.path.dirname(F.flow_dir())


def _swap_history_path():
    return os.path.join(_state_dir(), ".swap-history.json")


def note_swap(st, old, new):
    """How many times this exact swap (day, old -> new) was made BEFORE this
    one; records it. The second identical swap recommends the program change."""
    path = _swap_history_path()
    try:
        with open(path, encoding="utf-8") as fh:
            hist = json.load(fh)
    except (OSError, ValueError):
        hist = {}
    key = "%s|%s|%s" % (st.get("split") or "", old, new)
    seen = int(hist.get(key, 0))
    hist[key] = seen + 1
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(hist, fh, ensure_ascii=False)
    except OSError:
        pass
    return seen


def apply_program_swap(st, rec):
    """[change the program too]: the day's slot now names the new exercise in program.yaml
    (name + display; the old working weight and grid belong to the old lift, so
    the weight is cleared and re-derived). Text edit of that one slot only.
    True when the slot was found and rewritten.

    Item 9: the owner's program decision is JOURNALLED before the file edit
    (.program-pending-changes.json), so a slot this file cannot rewrite now --
    a lift with no static slot, a free session -- stays a pending change that
    the next session start re-applies, instead of being dropped. Item 20: an
    added lift (rec kind 'add') is a slot CREATE before `before`, never a swap."""
    program = (st.get("env") or {}).get("program")
    if rec.get('kind') != 'add' and rec.get('origin'):
        rec = dict(rec, old=rec['origin'])     # a swap of a swap rewrites the slot
    key = journal_program_change(program, rec)
    if rec.get("kind") == "add":
        ok = apply_program_add(program, rec)
        if ok:
            mark_program_change(program, key, "applied")
        return ok
    day = rec.get("day")
    if not program or not day or not os.path.isfile(program):
        return False
    with open(program, encoding="utf-8") as fh:
        lines = fh.read().split("\n")
    in_day, hit = False, None
    for i, ln in enumerate(lines):
        m = re.match(r"^(\s*)([^\s:#-][^:]*):\s*$", ln)
        if m and len(m.group(1)) == 2 and m.group(2).strip().strip("\"'") != "exercises":
            in_day = m.group(2).strip().strip("\"'") == day
        if in_day and re.match(r"^\s*(-\s+)?name:\s*[\"']?%s[\"']?\s*$" % re.escape(rec["old"]), ln):
            hit = i
            break
    if hit is None:
        return False
    start = hit
    while start > 0 and not re.match(r"^\s*-\s", lines[start]):
        start -= 1
    item_indent = len(lines[start]) - len(lines[start].lstrip())
    end = hit + 1
    # Nested lists (e.g. block-style rep_range) still belong to this slot.
    # Only a sibling item or a dedented mapping ends the exercise.
    while end < len(lines):
        ln = lines[end]
        if ln.strip() and not ln.lstrip().startswith("#") and len(ln) - len(ln.lstrip()) <= item_indent:
            break
        end += 1
    # DERIVED comments immediately before the item describe the old lift.
    # Trailing comments belong to the next item and must stay untouched.
    while end > hit + 1 and (not lines[end-1].strip() or lines[end-1].lstrip().startswith('#')):
        end -= 1
    while start > 0 and 'DERIVED:' in lines[start-1] and lines[start-1].lstrip().startswith('#'):
        start -= 1
    block = lines[start:end]
    out = []
    skip_indent = None
    for ln in block:
        indent = len(ln) - len(ln.lstrip())
        if skip_indent is not None:
            if not ln.strip() or indent > skip_indent:
                continue
            skip_indent = None
        if 'DERIVED:' in ln and ln.lstrip().startswith('#'):
            continue
        if re.match(r"^\s*(lattice|target_reps|equipment|kind):", ln):
            skip_indent = indent
            continue
        if re.match(r"^\s*(-\s+)?name:", ln):
            ln = re.sub(r"name:.*$", "name: " + rec["new"], ln)
        elif re.match(r"^\s*display:", ln):
            ln = re.sub(r"display:.*$", 'display: "%s"' % rec["new_display"], ln)
        elif re.match(r"^\s*weight_kg:", ln):
            ln = re.sub(r"weight_kg:.*$", "weight_kg: null", ln)
        out.append(ln)
    lines[start:end] = out
    tmp = program + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    os.replace(tmp, program)
    mark_program_change(program, key, "applied")
    return True


# ---------------------------------------------------------------------------
# Pending program changes (item 9) and add-lift = slot create (item 20)
# ---------------------------------------------------------------------------
def _pending_changes_path():
    return os.path.join(_state_dir(), ".program-pending-changes.json")


def _read_pending():
    try:
        with open(_pending_changes_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write_pending(rows):
    path = _pending_changes_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def journal_program_change(program, rec):
    """Record the owner's program decision before any file edit. Returns its key."""
    key = "%s|%s|%s|%s|%s" % (rec.get("kind") or "swap", rec.get("day") or "",
                              rec.get("old") or rec.get("before") or "", rec["new"],
                              rec.get("at") or "")
    rows = [r for r in _read_pending() if r.get("key") != key]
    rows.append(dict(key=key, program=os.path.abspath(program) if program else None,
                     kind=rec.get("kind") or "swap", day=rec.get("day"),
                     old=rec.get("old"), before=rec.get("before"), new=rec["new"],
                     new_display=rec.get("new_display"), sets=rec.get("sets"),
                     at=rec.get("at"), status="pending"))
    try:
        _write_pending(rows)
    except OSError:
        pass
    return key


def mark_program_change(program, key, status):
    rows = _read_pending()
    for r in rows:
        if r.get("key") == key:
            r["status"] = status
    try:
        _write_pending(rows)
    except OSError:
        pass


def pending_program_changes(program=None):
    """The journalled program decisions still waiting for a file edit."""
    want = os.path.abspath(program) if program else None
    return [r for r in _read_pending() if r.get("status") == "pending"
            and (want is None or r.get("program") in (None, want))]


def apply_pending_program_changes(program):
    """Re-apply every pending change to `program` (session start). Returns the
    keys applied. A change that still cannot land stays pending."""
    done = []
    for row in pending_program_changes(program):
        rec = dict(row, display=row.get("new_display"))
        st = {"env": {"program": program}}
        if row.get("kind") == "add":
            ok = apply_program_add(program, rec)
        else:
            ok = apply_program_swap(st, rec)
        if ok:
            mark_program_change(program, row["key"], "applied")
            done.append(row["key"])
    return done


def apply_program_add(program, rec):
    """Insert a NEW slot for rec['new'] into day rec['day'] right before the
    slot named rec['before'] (or at the day's end): name, display, sets, a
    fresh slot number and a priority just ahead of `before`. Every existing
    slot is left as it is. True when written."""
    day = rec.get("day")
    if not program or not day or not os.path.isfile(program):
        return False
    with open(program, encoding="utf-8") as fh:
        raw = fh.read()
    lines = raw.split("\n")
    if any(re.match(r"^\s*(-\s+)?name:\s*[\"']?%s[\"']?\s*$" % re.escape(rec["new"]), ln)
           for ln in _day_lines(lines, day)):
        return True            # already a slot of that day: nothing to create
    in_day, items, slots, prios = False, [], [], {}
    for i, ln in enumerate(lines):
        m = re.match(r"^(\s*)([^\s:#-][^:]*):\s*$", ln)
        if m and len(m.group(1)) == 2 and m.group(2).strip().strip("\"'") != "exercises":
            in_day = m.group(2).strip().strip("\"'") == day
            continue
        if not in_day:
            continue
        nm = re.match(r"^(\s*)-\s+name:\s*[\"']?([^\"'#]+?)[\"']?\s*$", ln)
        if nm:
            items.append((i, len(nm.group(1)), nm.group(2)))
        sm = re.match(r"^\s*slot:\s*(\d+)", ln)
        if sm:
            slots.append(int(sm.group(1)))
        pm = re.match(r"^\s*priority:\s*(\d+)", ln)
        if pm and items:
            prios[items[-1][2]] = int(pm.group(1))
    if not items:
        return False
    target = next((it for it in items if it[2] == rec.get("before")), None)
    indent = items[0][1]
    pad = " " * indent
    block = [pad + "- name: " + rec["new"]]
    if rec.get("new_display") or rec.get("display"):
        block.append(pad + '  display: "%s"' % (rec.get("new_display") or rec.get("display")))
    block.append(pad + "  slot: %d" % ((max(slots) if slots else len(items)) + 1))
    block.append(pad + "  sets: %d" % int(rec.get("sets") or 3))
    if target is not None:
        before_p = prios.get(target[2])
        names = [it[2] for it in items]
        idx = names.index(target[2])
        prev_p = prios.get(names[idx - 1]) if idx else None
        if before_p is not None:
            p = before_p - 1 if prev_p is None or prev_p < before_p - 1 else before_p
            block.append(pad + "  priority: %d" % p)
        at = target[0]
        while at > 0 and lines[at - 1].lstrip().startswith("#") and "DERIVED:" in lines[at - 1]:
            at -= 1
    else:
        last = max(prios.values()) if prios else None
        if last is not None:
            block.append(pad + "  priority: %d" % (last + 1))
        at = items[-1][0] + 1
        while at < len(lines) and lines[at].strip() and (
                len(lines[at]) - len(lines[at].lstrip()) > indent):
            at += 1
    out = lines[:at] + block + lines[at:]
    tmp = program + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out))
    try:
        _script("rx-calc").load_yaml(tmp)
    except Exception:  # noqa: BLE001 -- an unloadable result is never published
        os.remove(tmp)
        return False
    os.replace(tmp, program)
    return True


def _day_lines(lines, day):
    in_day = False
    for ln in lines:
        m = re.match(r"^(\s*)([^\s:#-][^:]*):\s*$", ln)
        if m and len(m.group(1)) == 2 and m.group(2).strip().strip("\"'") != "exercises":
            in_day = m.group(2).strip().strip("\"'") == day
            continue
        if in_day:
            yield ln


def _added_entry(sid, st, new, display, sets, db_path, program):
    """An ADDED lift's own entry: its own history, else the owner's history in
    its (declared or estimated) family, else an open weight. Three working sets
    unless the owner said a count (role default, not a one-set probe)."""
    import load_space
    rx = _script("rx-calc")
    slot = {"name": new, "display": display, "slot": None, "sets": int(sets or 3)}
    from movement_semantics import get
    import implement
    facts = get(new)
    # No program slot names it, so the default dose comes with it: rep range
    # and the RIR band its typed sets are judged against.
    import rep_roles
    skeleton = rep_roles.skeleton_slot(new, rx.movement_class, db_path)
    slot.update({k: v for k, v in skeleton.items() if k in ('reps', 'rep_range', 'target_rir')})
    if facts.get("equipment"):
        slot["lattice"] = dict(load_space.CLASS_LATTICE_BY_EQUIPMENT.get(facts["equipment"]) or {})
    ent = (_planned_entry(db_path, program, rx, sid, new, dose=slot)
           or lift_entry(db_path, program, slot, rx, sid))
    ent["sets"] = int(sets or slot["sets"])
    ent["kind"] = ent.get("kind") or implement.kind_of(db_path, new, equipment=facts.get("equipment"))
    ent.setdefault("rest_sec", F.DEFAULT_REST_SEC)
    if not ent.get("kg"):
        import start_estimate as SE
        found = SE.live_start(db_path, sid, rx, new, dict(ent, name=new), ent.get('kind'))
        if found:
            SE.evidence(ent, found, display)
        else:
            ent.update(kg=None, est=False, estimate_source="no_basis")
    ent["display"] = display
    ent["added"] = True
    return ent


def add_lift(sid, new, before=None, display=None, sets=None, shaped=None,
             db_path=None, program=None, post_it=True, now=None):
    """Item 20 (owner 2026-11-01: the lift was added BEFORE the crunch, not swapped):
    adding a lift is a program-slot CREATE, never a swap. The new lift is
    inserted right before `before` (default: after the lift in hand); no other
    lift is closed, renamed or replaced. When `before` is the lift in hand and
    none of its sets is logged, the added lift is entered now.

    Today vs program is asked ONCE (owner-approved copy 2026-11-01 12:19):
    "{new} 추가했어요. 프로그램에도 추가할까요?" + [프로그램에도 넣기] [오늘만 하기]."""
    import datetime
    st = F.load(sid)
    if st is None:
        return None
    env = st.get("env") or {}
    db_path = db_path or env.get("db")
    program = program or env.get("program")
    new, display = resolve_catalog(new, db_path, shaped, display, sid=sid)
    if new in st["plan"] and new not in st["closed"]:
        event = 'reopen_lift' if F._not_in_hand(st, new) and not _held_set(st, new) else 'refresh'
        frame = _step_and_post(sid, event, {'lift': new}, db_path, program, post_it)
        return frame
    held = _held_set(st, new)
    if held:
        stored = _store_off_plan(sid, new, display, held['rest'], sets=sets, before=before,
                                 shaped=shaped, post_it=post_it)
        if stored is not None:
            return stored
    before, rec = _insert_lift(sid, st, new, before, display, sets, db_path, program, now)
    enter_now = (before is not None and before == st.get("lift")
                 and not (st.get("logs") or {}).get(before))
    frame = F.locked_step(sid, "enter" if enter_now else "refresh",
                          {"lift": new} if enter_now else {})
    # An unregistered stack no longer pauses the entry (owner 2026-11-16
    # 07:48), so the add question is asked now, not after a photo.
    frame = add_scope_frame(sid, st, frame, rec)
    if post_it:
        frame["delivery"] = post(sid, frame, db_path, program)
    return frame


def _insert_lift(sid, st, new, before, display, sets, db_path, program, now=None,
                 performed=False):
    """The add's one ledger write: (the lift it now sits before, the add record).
    performed: the owner already did a set of it, so no preparation is owed."""
    import datetime
    restoring = new in st['plan']
    # A skipped slot already owns a prescription. Recovery reopens that slot;
    # the defaults for a newly added exercise must never overwrite it.
    ent = dict(st['plan'][new]) if restoring else _added_entry(
        sid, st, new, display, sets, db_path, program)
    if restoring and sets is not None:
        ent['sets'] = int(sets)
    if performed:
        ent['performed'] = True
    stamp = now or datetime.datetime.now().isoformat(timespec="seconds")
    with F._Lock(sid):
        st = F.load(sid)
        order = [n for n in st["order"] if n != new]
        cur = _lift_in_hand(st)
        if before in order:
            idx = order.index(before)
        elif cur in order:
            idx = order.index(cur) + (0 if performed else 1)
        else:
            idx = len(order)
        before = order[idx] if idx < len(order) else None
        order.insert(idx, new)
        st["plan"][new] = ent
        st["order"] = order
        if new in st["closed"]:
            st["closed"].remove(new)
        env = st.get('env') or {}
        if st.get('free') and env.get('db'):
            import free_session
            free_session.swap_slot(env.get('program'), env['db'], int(sid), None, new, ent,
                                   keep_old=True)
        rec = {"kind": "add", "new": new, "new_display": display, "before": before,
               "day": st.get("split"), "at": stamp, "sets": ent["sets"],
               "decision": None}
        st.setdefault("adds", []).append(rec)
        F.save(sid, st)
    return before, rec


def _held_set(st, new):
    """A set typed with a lift today's session does not hold, waiting for the
    add of that lift."""
    held = (st or {}).get('held_set')
    return held if held and (held.get('code') == new
                             or held.get('message') == _input_message()) else None


def _off_plan_set(st, raw):
    """(name words, catalog code or None, rest) when typed words name a lift
    today's session does not hold, followed by a set of it."""
    m = re.fullmatch(r'\s*([^\d]*[^\d\s])\s*(\d.*?)\s*', str(raw), re.S)
    if not m or not st or st.get('state') not in F.ACTIVE or any(st.get(k) for k in F.BAR_QUESTIONS):
        return None
    words, rest = m[1], m[2]
    values = F.set_values(rest)
    if (not values or values['form'] == 'outcome' or not _other_lift_name(words + ' 1')
            or F.parse_text(st, raw)):
        return None
    hits, code = F.lift_hits(st, words)
    # Words that are part of a planned lift's name are never taken as a new lift.
    part = ''.join(words.split()).lower()
    if hits or code in st['plan'] or any(
            part in ''.join(F._disp(st, n).split()).lower() for n in st['plan']):
        return None
    return words, code, rest


def _store_off_plan(sid, new, display, rest, sets=None, before=None, shaped=None, post_it=True):
    """The reported set of a lift outside today's session: the lift joins, is
    the lift in hand, and the set is stored (or, without its RIR, selected so
    the card asks it). None when the words are not a set that can be kept."""
    import ui_labels
    values = F.set_values(rest)
    st = F.load(sid)
    if not values or values['form'] == 'outcome':
        return None
    env = st.get('env') or {}
    entry = _added_entry(sid, st, new, display, sets, env.get('db'), env.get('program'))
    if ui_labels.prescription_is_hold(entry):
        return None
    kg, reps = values['kg'], values['reps']
    if kg is None and entry.get('kind') != 'bodyweight':
        return _keep_said_reps(sid, new, display, reps, sets, before, post_it)
    if values['rir'] is not None:
        frame = repair(sid, new, [dict(seq=1, kg=kg or 0.0, reps=reps, rir=values['rir'])], post_it=post_it,
                       keep_owed=True, display=display, sets=sets, before=before, shaped=shaped)
        return dict(frame, held_stored=True)
    _before, rec = _insert_lift(sid, st, new, before, display, sets, env.get('db'),
                                env.get('program'), performed=True)
    _drop_held(sid)
    if not _take_in_hand(sid, new, kg):
        return None
    frame = F.locked_step(sid, 'select', dict(kg=kg, reps=reps, typed=True))
    if post_it:
        frame['delivery'] = post(sid, frame, env.get('db'), env.get('program'))
    return dict(frame, held_asked=True)


def _keep_said_reps(sid, new, display, reps, sets=None, before=None, post_it=True):
    """Reps alone for a loaded lift: the lift is taken in hand and the reps are
    kept, so only the weight and RIR are still asked. No weight is invented."""
    st = F.load(sid)
    env = st.get('env') or {}
    _before, rec = _insert_lift(sid, st, new, before, display, sets, env.get('db'),
                                env.get('program'), performed=True)
    _drop_held(sid)
    if not _take_in_hand(sid, new, None):
        frame = F.load(sid).get('current_frame') or {}
    else:
        frame = F.locked_step(sid, 'refresh', {})
        frame = add_scope_frame(sid, F.load(sid), frame, rec)
        if post_it:
            frame['delivery'] = post(sid, frame, env.get('db'), env.get('program'))
    with F._Lock(sid):
        saved = F.load(sid)
        saved['said_reps'] = dict(lift=new, reps=reps, done=len(F._working(saved, new)))
        F.save(sid, saved)
    return dict(frame, said_reps=reps)


def _drop_held(sid, saved_raw=False):
    """Forget the held words; saved_raw also settles their input receipt."""
    with F._Lock(sid):
        st = F.load(sid)
        held = st.pop('held_set', None)
        if not held:
            return
        if saved_raw:
            for item in st.get('owner_inputs', []):
                if item.get('raw') == held.get('raw') and item.get('status') != 'saved':
                    item.update(status='saved', settled_by='retry')
        F.save(sid, st)


def add_scope_frame(sid, st, frame, rec=None):
    """Resume the existing add-scope question after a stack photo, if owed."""
    rec = rec or next((r for r in reversed(st.get('adds') or [])
                      if r.get('stack_deferred') and not r.get('decision')
                      and r['new'] == st.get('lift')), None)
    if not rec:
        return frame
    if 'stack_gate' in (frame.get('facts') or []):
        # The machine ask owns the buttons; the add question follows its answer.
        with F._Lock(sid):
            saved = F.load(sid)
            for held in saved.get('adds') or []:
                if held['at'] == rec['at']:
                    held['stack_deferred'] = rec['stack_deferred'] = True
            F.save(sid, saved)
        return frame
    display, before = rec['new_display'], rec.get('before')
    frame["decision"] = [F._t("health.flow.add_ask", new=display,
                              before=F._disp(F.load(sid), before) if before else "")]
    frame["keyboard"] = [[F._btn(F._t("health.flow.btn.add_program"),
                                 F._cb(sid, st, "add_scope", "program",
                                       frame_version=frame["version"]))],
                          [F._btn(F._t("health.flow.btn.add_today"),
                                  F._cb(sid, st, "add_scope", "today",
                                        frame_version=frame["version"]))]]
    import ui_labels
    frame["keyboard"] = ui_labels.keyboard_rows(frame["keyboard"])
    frame["refresh_pin"] = True
    return frame


def answer_add_scope(sid, choice):
    """The one answer to the add question: 'program' creates the slot in
    program.yaml (journalled first), 'today' keeps it in this session only."""
    with F._Lock(sid):
        st = F.load(sid)
        rec = next((r for r in reversed(st.get("adds") or []) if not r.get("decision")), None)
        if rec is None:
            return None
        rec["decision"] = choice
        F.save(sid, st)
    if choice == "program":
        ok = apply_program_swap(st, rec)
        if not ok:
            with F._Lock(sid):
                st = F.load(sid)
                next(r for r in reversed(st["adds"]) if r["at"] == rec["at"])["decision"] = "pending"
                F.save(sid, st)
    return F.locked_step(sid, "refresh", {})


def _history_weight(db_path, sid, name, machine_ref=None):
    """The heaviest working weight of the newest earlier session that logged
    this exact exercise, or None."""
    from session_history import own_latest
    own = own_latest(db_path, name, sid, machine_ref)
    return own['kg'] if own else None


def swap_blocked(db_path, name, current_sites=()):
    """The one gate on an owner-named swap: a standing safety site (kit
    ledger_constraint class=safety) the new lift loads. The site's name, or None.
    Anything else the owner names is allowed (R6)."""
    import caution_sites
    current_sites = {caution_sites.canonical(site) for site in current_sites}
    try:
        import compose_rank
        import split_model
        conn = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(db_path), uri=True)
        try:
            keys = list(conn.execute(
                "SELECT key, value FROM ledger_constraint WHERE class='safety' AND status='active'"))
            pattern = conn.execute("SELECT pattern FROM exercise_pattern WHERE exercise_name=?",
                                   (name,)).fetchone()
            grip = conn.execute("SELECT movement, equipment FROM exercise_movement_grip "
                                "WHERE exercise_name=?", (name,)).fetchone()
            muscles = conn.execute("SELECT muscle, role FROM exercise_muscle_map "
                                   "WHERE exercise_name=?", (name,)).fetchall()
        finally:
            conn.close()
        keys += [("injury_" + site, "") for site in current_sites]
        import ui_labels as UL
        cand = compose_rank.enrich({
            "name": name, "pattern": pattern[0] if pattern else None,
            "equipment": grip[1] if grip else None,
            "primary": sorted(m for m, r in muscles if r == "primary"),
            "secondary": sorted(m for m, r in muscles if r == "secondary")})
        if grip:
            cand["movement"] = grip[0]
        cand["stabilizers"] = list(compose_rank.CATALOG_FACTS.get(name, {}).get("stabilizers", ()))
        rules = compose_rank.shared_rules()
        import caution_care
        for key, words in keys:
            site, _side = UL.parse_site_key(key)
            if site and split_model.uses_site(cand, site, rules):
                profile = caution_care.recorded(db_path, key)
                if (profile.get("severity") == "mild" and not profile.get("red_flag")
                        and site not in current_sites):
                    continue
                return site
    except Exception:  # noqa: BLE001 -- no gate data: the owner's word stands
        return None
    return None


def _same_movement(db_path, a, b):
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(db_path), uri=True)
        try:
            rows = dict(conn.execute("SELECT exercise_name, movement FROM exercise_movement_grip "
                                     "WHERE exercise_name IN (?, ?)", (a, b)).fetchall())
        finally:
            conn.close()
        return bool(rows.get(a)) and rows.get(a) == rows.get(b)
    except Exception:  # noqa: BLE001
        return False


# Offered start length for a hold swapped in that has no log of its own; the
# owner's typed seconds and the lift's own latest hold replace it (CLAUDE.md:
# one place, never inlined at a caller).
DEFAULT_HOLD_SEC = 20


def _own_hold_sec(db_path, name, sid):
    """The seconds of the lift's own latest logged hold, else None."""
    try:
        with sqlite3.connect(db_path) as conn:
            row = conn.execute(
                "SELECT hold_sec FROM workout_sets WHERE exercise_name=? AND hold_sec>0 "
                "AND set_seq>=1 AND session_id!=? ORDER BY id DESC LIMIT 1",
                (name, sid)).fetchone()
    except sqlite3.Error:
        return None
    return int(row[0]) if row else None


@session_history.recorded_loading_only()
def _swap_entry(sid, st, old, new, display, db_path, program, loading_method=None):
    """Use the substitute's own history or a same-family outgoing load.
    Without evidence the weight stays open for owner entry."""
    import load_space
    rx = _script("rx-calc")
    old_ent = (st.get("plan") or {}).get(old) or {}
    saved = (st.get('plan') or {}).get(new)
    if (saved and (loading_method is None or saved.get('loading_method') == loading_method)
            and new not in st.get('order', [])
            and any(r.get('old') == new for r in st.get('swaps') or [])):
        # Returning to a lift restores its own execution and load, including
        # already logged sets. A substitute's trial never erases it.
        import copy
        return dict(copy.deepcopy(saved), display=display, slot=old_ent.get('slot'))
    slot = {"name": new, "display": display, "slot": old_ent.get("slot"),
            "sets": old_ent.get("sets"), "rep_range": old_ent.get("rep_range"),
            "target_reps": (old_ent.get("rep_range") or [old_ent.get("reps")])[-1]}
    from movement_semantics import get
    import implement
    import rep_roles
    facts = get(new)
    # Sets and reps are the new lift's own, never the outgoing slot's (a hold
    # is dosed in seconds, which no rep record or rep band describes).
    basis = None
    if rx._is_isometric_hold({'name': new}, db_path):
        # A hold that arrives by swap is a hold slot as a programmed one is
        # (program-init stamps the same marks): seconds, no load, no RIR.
        secs = _own_hold_sec(db_path, new, sid) or DEFAULT_HOLD_SEC
        slot.update(rep_unit='sec', progression='hold', weight_kg=None,
                    rep_range=[secs, secs], target_reps=secs)
    else:
        sets, band, basis = rep_roles.swap_dose(new, db_path, sid,
            (rx.load_yaml(program) or {}).get('days') if program else None,
            rx.movement_class)
        slot.update(sets=sets, rep_range=band, target_reps=band[-1])
    if facts.get('equipment'):
        slot['lattice'] = dict(load_space.CLASS_LATTICE_BY_EQUIPMENT.get(facts['equipment']) or {})
    from exercise_identity import resolve
    import machine_capture
    import equipment_registry
    identity = resolve(new)
    if loading_method and identity.get('equipment') in equipment_registry.FREE_BARS:
        slot['loading_method'] = loading_method
    method = equipment_registry.bar_loading(db_path, machine_capture.session_gym(db_path, sid), identity.get('equipment'), slot=slot)
    if method:
        slot['loading_method'] = method
        identity = resolve(new, slot=slot)
    selected = (machine_capture.session_machine(db_path, sid, new)
                if identity.get('load_type') in ('pin', 'plate') else None)
    if selected and identity.get('load_type') in ('pin', 'plate'):
        resource = equipment_registry._machine_row(db_path, selected[0]) or {}
        if resource.get('loading_method'):
            slot['loading_method'] = resource['loading_method']
            identity = resolve(new, slot=slot)
    for key in ('equipment', 'laterality', 'load_form', 'load_basis', 'implement_count',
                'load_type', 'loading_method', 'posture', 'support_station'):
        if identity.get(key) is not None:
            slot[key] = identity[key]
    ent = lift_entry(db_path, program, slot, rx, sid)
    if basis:
        ent['dose_basis'] = basis
    ent['kind'] = ent.get('kind') or implement.kind_of(db_path, new, equipment=facts.get('equipment'))
    if facts.get('laterality') == 'unilateral':
        ent['unilateral'] = {'mode': 'both_one_record', 'weak_side_first': True}
    ent["rest_sec"] = old_ent.get("rest_sec") or ent.get("rest_sec")
    is_hold = rx._is_isometric_hold(ent, db_path)
    if old_ent.get("rep_range") and not ent.get("rep_range") and not is_hold:
        ent["rep_range"] = old_ent["rep_range"]
    if old_ent.get("target_rir") and not is_hold:
        ent["target_rir"] = old_ent["target_rir"]
    import machine_capture
    selected = (machine_capture.session_machine(db_path, sid, new)
                if identity.get('load_type') in ('pin', 'plate') else None)
    import swap_recommendation
    swap_recommendation.apply(ent, old_ent, old, new, db_path, sid,
                              selected[0] if selected else None, rx, slot,
                              program=program)
    if is_hold:
        ent.pop('target_rir', None)
    if (not ent.get('kg') and ent.get('kind') in _LOADABLE_KINDS
            and not rx._is_isometric_hold(ent, db_path)):
        # No reviewed transfer reaches it: the lift still opens on the same
        # marked start a planned one would, never on 0 kg (AHLT-78). An unread
        # pin stack keeps its photo ask beside that estimate (owner
        # 2026-11-16); naming no kind lets the existing regional anchors and
        # ratios reach it, under the unread-stack ceiling.
        import start_estimate as SE
        pending = bool(ent.get('stack_pending'))
        found = SE.live_start(db_path, sid, rx, new,
                              dict(slot, name=new, stack_pending=pending),
                              None if pending else ent['kind'], transfer=True)
        if found:
            SE.evidence(ent, found, display)
            if ent.get('estimate_source') == 'no_basis':
                ent.pop('estimate_source')
    import live_load
    execution = live_load.calf_history_view(dict(slot, display=display), db_path, sid)
    ent["display"] = execution.get('display') or display
    for key in ('unilateral', 'rep_unit', 'history_variant'):
        if key in execution:
            ent[key] = execution[key]
    plan_swap_warmups(db_path, sid, new, ent)
    return ent


def plan_swap_warmups(db, sid, name, ent):
    """Rebuild preparation after the swap replaces the provisional load.

    Use the new identity/grid and the served estimate, never the outgoing
    lift's ramp. An untried substitute starts at its estimate as working set
    one, behind the ordinary ramp; an explicit warm-up skip omits the ramp.
    """
    if _script('rx-calc')._is_isometric_hold(ent, db):
        ent['warmups'] = []
        return
    # A bodyweight lift carries no load; its ramp is still planned (the
    # smallest step above bodyweight only bounds the bodyweight rows).
    kg = ent.get('kg') or (2.5 if ent.get('kind') == 'bodyweight' else None)
    if not kg:
        return
    import preparation_skip
    slot = dict(ent, name=name, weight_kg=kg, target_reps=ent.get('reps'))
    skipped = preparation_skip.warmup_skipped(db, sid, name)
    rows = [] if skipped else _ramp_warmups(db, slot, float(kg), sid)
    if not rows and not skipped:
        rows = _inferred_warmups(db, slot, float(kg), kind=ent.get('kind'))
    import implement
    # One rule for 'easier' (AHLT-94): an assist warm-up carries MORE counterweight.
    rows = [row for row in rows
            if implement.easier_load(ent.get('kind'), row['kg'], kg, ent.get('bar_kg'))]
    ent['warmups'] = rows
    ent['ramp_managed'] = True


def prepare_caution_swap(sid, st, old, new, display, ent, db, program):
    """Project an allowed mild-caution swap and its prep into this session only.

    The composer supplies the same site-specific drills as a planned/free day.
    The shared prep reader then gates every loaded row through the real F14 lane.
    """
    import free_session as FS
    import ui_labels as UL
    plan, cx = FS.context(db, "gym")
    profiles = plan.care_profiles(cx)
    sites = [site for site, lift in plan.caution_lifts(cx, [new])
             if lift and profiles[site].get("severity") == "mild"]
    if not sites:
        return None
    rx = _script("rx-calc")
    slot = dict(ent, name=new, display=display, weight_kg=ent.get("kg"),
                rep_range=ent.get("rep_range") or [ent["reps"], ent["reps"]])
    prep = FS.prep_day(db, [slot], "gym", program)
    if not prep["prep"]:
        raise F.FlowError("swap_prep_missing", new)
    for drill in prep["prep"]:
        drill["live_slot"] = ent["slot"]
    eff = FS.effective_path(program, db, int(sid))
    data = rx.load_yaml(eff)
    day = st["split"]
    slots = data["days"][day]["exercises"]
    data["days"][day]["exercises"] = [slot if ex["name"] == old else ex for ex in slots]
    if st.get("free"):
        data["prep_day"] = prep
        path = eff
    else:
        import session_day_trim as DT
        path = DT.path_for(db, sid)
        data.setdefault("_day_trim", dict(source=os.path.abspath(program), day=day,
                                         date=_session_date(db, sid), removed=[], budget=None))
        owned = rx.load_prep(eff)
        import copy
        owned = copy.deepcopy(owned)
        owned.setdefault("drills", {}).update(prep["drills"])
        target = owned.setdefault("days", {}).setdefault(day, {})
        existing = target.setdefault("prep", [])
        for item in prep["prep"]:
            if not any(d.get("code") == item["code"] and d.get("live_slot") == item["live_slot"]
                       for d in existing):
                existing.append(item)
        data["_session_prep"] = owned
    FS.save(path, data)
    drills = " / ".join(UL.exercise_ko(d["code"]) for d in prep["prep"])
    parts = UL.i18n("health.plan.caution_prep", lift=display, drills=drills, reul=plan.josa(drills, "reul"))
    return UL.i18n("health.plan.caution_line", site=" / ".join(UL.site_ko(s) for s in sites), parts=parts)


def _forget_last_reported(sid):
    with F._Lock(sid):
        st = F.load(sid)
        if st and st.pop('last_reported', None):
            F.save(sid, st)


def swap_with_weight(sid, old, new, kg, **kw):
    """Swap, then the weight said in the same message goes to the NEW lift's
    working sets; sets already reported stay where they are (AHLT-146)."""
    before = set((F.load(sid) or {}).get('order') or [])
    got = swap_exercise(sid, old, new, **kw)
    if kg is None or got is None or got.get('refused'):
        return got
    added = [n for n in F.load(sid)['order'] if n not in before]
    if len(added) != 1:
        print('FLOW_SWAP_WEIGHT_PENDING kg=%s -- not applied yet; once the new lift is on screen: '
              'flow step %s --event weight' % (F._fmt(kg), sid))
        return got
    _step_and_post(sid, 'weight', dict(lift=added[0], kg=float(kg), scope='working', named=True))
    return got


def swap_exercise(sid, old, new, display=None, reason=None, db_path=None,
                  program=None, post_it=True, owner_words=None, shaped=None):
    """Owner names a different exercise for the one in hand: swap it in as its OWN
    exercise (named as the owner said it) and post the new lift's whole entry --
    cue card, table, live card, armed keyboard -- by code, in this one call.
    Returns the frame, or {"refused": site} at the safety gate."""
    st = F.load(sid)
    if st is None or old not in st["plan"]:
        return None
    _forget_last_reported(sid)
    env = st.get("env") or {}
    db_path = db_path or env.get("db")
    program = program or env.get("program")
    import exercise_catalog
    loading_method = exercise_catalog.named_axes(owner_words or new).get('loading_method')
    try:
        new, display = resolve_catalog(new, db_path, shaped, display, sid=sid)
    except exercise_catalog.EquipmentChoiceRequired as choice:
        with F._Lock(sid):
            state = F.load(sid)
            state['equipment_resolution'] = dict(old=old, reason=reason,
                owner_words=owner_words, card=choice.card, options=choice.options)
            frame = equipment_choice_frame(sid, state)
            F.save(sid, state)
        if post_it:
            post(sid, frame, db_path, program)
        return frame
    if new in st['order'] and (old not in st['order'] or old == new or F._was_left(st, new)):
        event = 'reopen_lift' if F._not_in_hand(st, new) else 'refresh'
        frame = _step_and_post(sid, event, {'lift': new}, db_path, program, False)
        frame['refresh_pin'] = True
        if post_it:
            frame['delivery'] = post(sid, frame, db_path, program)
        return frame
    site = swap_blocked(db_path, new, st["facts"].get("pain", ())) if db_path else None
    if site:
        return {"refused": site, "card": [F._t("health.flow.swap_refused", new=display, site=site)]}
    ent = _swap_entry(sid, st, old, new, display, db_path, program, loading_method=loading_method)
    frame = _step_and_post(sid, "swap_lift", {"old": old, "new": new, "display": display,
                                              "plan": ent, "reason": reason,
                                              "owner_words": owner_words,
                                              "defer_entry": False},
                           db_path, program, post_it)
    frame['refresh_pin'] = not (F.BAR_QUESTIONS | {'bar_calibration'}).intersection(frame.get('facts') or [])
    if post_it and frame['refresh_pin']:
        from free_session import effective_path
        import tap_followup
        if not tap_followup.defer_pin(new):
            _script('exercise-enter').do_refresh_card(db_path,
                effective_path(program, db_path, int(sid)), int(sid), new)

    return frame


def equipment_choice_frame(sid, state):
    question = state['equipment_resolution']
    rows = [[F._btn(label, F._cb(sid, state, 'equipment', code))]
            for code, label in question['options']]
    return F._frame(sid, state, question['card'], rows)


def resolve_catalog(name, db_path=None, shaped=None, display=None, sid=None):
    """Resolve a lift identity: the shipped catalog, then the kit's
    ax_exercise / taxonomy rows (items 9/10: the catalog is a cache, not a
    whitelist), then an agent-supplied `shaped` identity registered in the kit
    in this same call. The identity is never swapped for a nearest other lift;
    a lift the shipped labels cannot name keeps the owner's/kit's own name
    (`display`). Only a name nothing knows, with no shape, needs a resolve step."""
    import exercise_catalog as catalog
    import ui_labels
    if catalog._bare_preacher(name):
        name = catalog.preacher_choice(db_path, sid)
    if not catalog.resolve_name(name, db_path):
        # A code the agent made up for words the catalog already knows
        # ("plate_hack_squat" shown as 핵스쿼트) is that catalog lift (AHLT-79).
        import exercise_warehouse
        for words in (display, (shaped or {}).get('ko')):
            known = words and catalog.resolve_name(words, db_path)
            if known:
                name, display = known, words
                shaped = None if not exercise_warehouse.lookup(known) else shaped
                break
    found = catalog.resolve_or_register(name, db_path, shaped)
    if found is None:
        raise F.FlowError('catalog_resolution_required',
                          ui_labels.i18n('health.swap.implement_ask', name=name))
    resolved, ko, source = found
    method = catalog.named_axes(name).get('loading_method')
    if method and db_path and sid is not None:
        import equipment_registry as ER
        import machine_capture as MC
        from exercise_identity import resolve
        equipment = resolve(resolved).get('equipment')
        gym = MC.session_gym(db_path, sid)
        if equipment in ER.FREE_BARS and gym is not None:
            ER.record_bar(db_path, gym, equipment, loading_method=method, sid=sid)
    if source == 'catalog':
        return resolved, ui_labels.exercise_ko(resolved)
    if not ko:
        ko = (display if display and not re.search(r'[a-z]+_[a-z]', display)
              else (name if not re.search(r'[a-z]+_[a-z]', str(name)) else None))
    if ko:
        catalog.remember(resolved, ko, source)
    return resolved, ko or resolved


def edit_exercise(sid, name, variant=None, laterality=None, post_it=True, weight_kg=None):
    """Typed active-session edit: update the session plan, table, pin and card."""
    from free_session import effective_path, save
    import session_day_trim as trim
    st = F.load(sid)
    if not st or name not in st['order']:
        raise F.FlowError('unknown_lift', str(name))
    if laterality not in (None, 'single', 'bilateral'):
        raise F.FlowError('laterality', str(laterality))
    if weight_kg is not None:
        import math
        weight_kg = float(weight_kg)
        if not math.isfinite(weight_kg) or weight_kg <= 0:
            raise F.FlowError('weight_invalid', str(weight_kg))
    new, display = resolve_catalog(variant or name)
    env = st['env']; rx = _script('rx-calc')
    effective = effective_path(env['program'], env['db'], int(sid))
    data = rx.load_yaml(effective)
    slots = data['days'][st['split']]['exercises']
    slot = next((ex for ex in slots if ex['name'] == name), None)
    if slot is None:
        slot = next((ex for ex in slots if ex.get('slot') == st['plan'][name].get('slot')), None)
    if slot is None:
        raise F.FlowError('unknown_slot', name)
    from exercise_identity import resolve, compatible
    before_identity = resolve(slot['name'], slot=slot)
    slot.update(name=new, display=display)
    if laterality == 'single':
        slot['laterality'] = 'unilateral'
        slot['unilateral'] = {'mode': 'both_one_record', 'weak_side_first': True}
        import ui_labels
        slot['display'] = ui_labels.exercise_laterality_name(display, 'unilateral')
    elif laterality == 'bilateral':
        slot.pop('unilateral', None)
        slot['laterality'] = 'bilateral'  # explicit owner choice beats a historical default
        if slot.pop('history_variant', None):
            slot.pop('rep_unit', None)
    changed = not compatible(before_identity, resolve(new, slot=slot))
    if changed:
        # A seed and every derived load belong to the former execution.
        slot['weight_kg'] = None
        for key in ('history_variant', 'rx_basis', 'target_reps', 'increase_guard'):
            slot.pop(key, None)
        slot['execution_changed'] = True
    # The existing session trim path is the active-session plan projection.
    path = trim.path_for(env['db'], sid)
    data.setdefault('_day_trim', dict(source=os.path.abspath(env['program']),
        day=st['split'], date=_session_date(env['db'], sid), removed=[], budget=None))
    from session_state import bound
    save(path, bound(data, env['db'], sid))
    if new != name:
        swap_exercise(sid, name, new, reason='occupied', post_it=False)
    with F._Lock(sid):
        state = F.load(sid)
        if changed:
            import live_load as LL
            from pathlib import Path
            for stale in (LL.override_path(sid, new), LL.calib_path(sid, new)):
                Path(stale).unlink(missing_ok=True)
            state['facts']['weights'].pop(new, None)
            for key in ('selected_load', 'set_choice', 'variant'):
                state.pop(key, None)
            state.update(rest=None, pending=None)
            # Resolve the edited prescription from compatible full rows; a
            # load-less execution enters the existing calibration path.
            rows = _script('set-table').fetch_prescription(rx, str(path),
                _session_date(env['db'], sid), env['db'], sid, rotation_day=st['split'])
            prescribed = dict(slot, **(rows.get(new) or {}))
            entry = lift_entry(env['db'], str(path), prescribed, rx, sid)
            if prescribed.get('weight_kg') is None:
                entry.update(kg=None, est=False, warmups=[], estimate_source='no_basis')
                for key in ('estimate', 'targets', 'projection_override', 'external_weight',
                            'start_rung', 'start_formula'):
                    entry.pop(key, None)
            state['plan'][new] = entry
        # An identity edit retires the issued card even when the edited
        # execution has no load yet and refresh cannot render a replacement.
        state.pop('current_frame', None)
        state['plan'][new].update(display=slot['display'],
                                  unilateral=slot.get('unilateral'),
                                  laterality=slot.get('laterality'))
        if laterality == 'bilateral' and state['plan'][new].pop('history_variant', None):
            state['plan'][new].pop('rep_unit', None)
        if weight_kg is not None:
            # This number describes the NEW execution. Apply it after retiring
            # the old execution's estimates, before rendering either surface.
            state['facts']['weights'][new] = weight_kg
            persist_weight(state, new, weight_kg, reset_capacity=changed)
        F.save(sid, state)
    frame = _step_and_post(sid, 'refresh', {}, env['db'], env['program'], False)
    frame['refresh_pin'] = True
    if post_it:
        post(sid, frame, env['db'], env['program'])
    return frame


def close_remaining(st, name):
    """R5: mark the exercise's unlogged sets skipped in the session's own record
    (session-closeout's exercise-exit resolution: the table and the close card
    show them as [-], not as an open set). Best-effort: the ledger already
    closed the lift, a miss only leaves the marker unwritten."""
    env = st.get("env") or {}
    if not env.get("db"):
        return False
    try:
        mod = _script("session-closeout")
        mod.resolve_exercise(env["db"], int(st["sid"]), name, "owner_skip",
                             env.get("program"))
        return True
    except Exception:  # noqa: BLE001
        return False


def reopen_resolution(st, name):
    mod = _script('session-closeout')
    try:
        os.unlink(mod.exercise_closed_path(st['sid'], name))
    except FileNotFoundError:
        pass
    reopen_session(st['sid'])


def reopen_session(sid):
    """An explicit reopen restores this session's gate, unlike a stray set."""
    state = _state_dir()
    tombstone = os.path.join(state, '.session-closed')
    try:
        with open(tombstone) as fh:
            closed = fh.read().strip()
        if closed == str(sid):
            os.unlink(tombstone)
    except FileNotFoundError:
        pass
    marker = os.path.join(state, '.active-session')
    with open(marker + '.tmp', 'w') as fh:
        fh.write(str(sid))
    os.replace(marker + '.tmp', marker)


def _auto_close_path(sid):
    return os.path.join(_state_dir(), '.auto-close', '%d.json' % int(sid))


def _remember_auto_close(sid, db_path):
    """Save the workout row immediately before the no-post-block close.

    Closing is normally terminal and legitimately writes more than the session
    type (measurement provenance and optional lifecycle columns).  A last-set
    undo is different: it is a correction of the event that caused that close,
    so the complete pre-close workout row is the rollback boundary.
    """
    path = _auto_close_path(sid)
    if os.path.exists(path):
        return path
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute('SELECT * FROM workouts WHERE id=?', (int(sid),)).fetchone()
    if row is None:
        return None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(dict(row), fh, ensure_ascii=False, sort_keys=True)
    os.replace(tmp, path)
    return path


def reopen_auto_close(sid, db_path=None):
    """Reverse a close caused by recording the final set, if there was one."""
    path = _auto_close_path(sid)
    try:
        with open(path, encoding='utf-8') as fh:
            before = json.load(fh)
    except (OSError, ValueError):
        return False
    st = F.load(sid) or {}
    db_path = db_path or (st.get('env') or {}).get('db')
    if not db_path:
        return False
    columns = [key for key in before if key != 'id']
    with sqlite3.connect(db_path) as conn:
        conn.execute('UPDATE workouts SET %s WHERE id=?' % ','.join(
            '%s=?' % key for key in columns), [before[key] for key in columns] + [int(sid)])
        conn.commit()
    # The final lift's resolution and the post-state receipt are derived from
    # the close.  The ordinary undo path will rebuild the owed set surface.
    if st.get('lift'):
        try:
            reopen_resolution(st, st['lift'])
        except Exception:  # noqa: BLE001 -- DB rollback is authoritative
            reopen_session(sid)
    else:
        reopen_session(sid)
    with F._Lock(sid):
        flow = F.load(sid)
        if flow is not None and flow.get('state') == F.S8:
            flow.update(state=F.S7, rest=None, pending=None)
            flow['version'] = int(flow.get('version', 0)) + 1
            F.save(sid, flow)
    try:
        import post_blocks
        post = post_blocks.read(sid)
        if post is not None:
            post.pop('closeout_complete', None)
            post_blocks.write(post)
        import inplace_delivery
        inplace_delivery.drop_record(_state_dir(), 'closeout-card:%s' % sid)
    except Exception:  # noqa: BLE001 -- cosmetic receipts never block undo
        pass
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    return True


def stop_post_blocks(sid, now=None):
    import post_blocks as PB
    mod = _script('session-post')
    with mod.post_lock(sid):
        state = PB.read(sid)
        if state is not None:
            PB.stop(state, now)
            PB.write(state)


def drop_implement(sid, tool):
    """AHLT-87: every prep / cooldown drill needing `tool` becomes one hitting
    the same target without an implement. False when none needed it."""
    import post_blocks as PB
    import prep_swap
    with F._Lock(sid):
        st = F.load(sid)
        env = st.get('env') or {}
        if not (env.get('db') and env.get('program') and st.get('split')):
            return False
        swapped = prep_swap.drop_prep(sid, st, tool, _script('rx-calc'), _script('set-table'))
        mod = _script('session-post')
        with mod.post_lock(sid):
            cooled = prep_swap.drop_cooldown(sid, st, tool)
        F.save(sid, st)
    if not swapped and not cooled:
        return False
    if swapped and st.get('prep'):
        _step_and_post(sid, 'prep_redraw', {})
    state = PB.read(sid)
    block, row = PB.current(state) if state else (None, None)
    if cooled and st['state'] == F.S7 and block and block['key'] == 'cooldown':
        subprocess.run([sys.executable, os.path.join(HERE, 'session-post'), 'next', str(sid),
                        '--db', env['db'], '--program', env['program']], timeout=180)
    return True


def go_to_cooldown(sid, st):
    """Straight to the stretch: finisher / cardio blocks are skipped first."""
    import post_blocks as PB
    env = st.get('env') or {}
    if env.get('db') and env.get('program') and st.get('split'):
        mod = _script('session-post')
        with mod.post_lock(sid):
            state = PB.ensure(sid, st['split'], env['program'], db_path=env['db'])
            for block in state.get('blocks') or []:
                if block['key'] != 'cooldown':
                    PB.mark(state, block['key'], PB.ST_SKIPPED)
            PB.write(state)
    _step_and_post(sid, 'to_cooldown', {})


def finish_stop(sid):
    st = F.load(sid) or {}
    env = st.get('env') or {}
    if not env.get('db'):
        return 0
    argv = [sys.executable, os.path.join(HERE, 'session-post'), 'stop', str(sid), '--db', env['db']]
    if env.get('program'):
        argv += ['--program', env['program']]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=180)
    print(result.stdout, end='')
    return result.returncode


def refresh_card(sid, db_path=None, program=None):
    """Re-render a load change immediately; no rest timer is restarted."""
    st = F.load(sid)
    if st is None or not st.get("lift") or st["state"] not in (F.S3, F.S4, F.S5):
        return None
    return _step_and_post(sid, "refresh", {}, db_path, program)


def start_post_blocks(sid, db_path=None, program=None, code=None):
    """The lifts are over (S7): the program's next post-lift block starts by
    code, not by a model turn or an offer (owner 2026-10-19 -- with no cardio
    that is the first cooldown stretch card). Once per session; a session
    with no post-lift block (session-post exit 3) posts nothing. Best-effort:
    a miss never fails the logged set."""
    st = F.load(sid) or {}
    env = st.get("env") or {}
    db_path = db_path or env.get("db")
    program = program or env.get("program")
    if not db_path:
        return None
    try:
        import post_blocks
        mark = os.path.join(post_blocks.state_dir(), ".post-blocks",
                            "%d.auto" % int(sid))
        if os.path.exists(mark):
            return None
        argv = [sys.executable, os.path.join(HERE, "session-post"), "next",
                str(sid), "--db", db_path]
        if program:
            argv += ["--program", program]
        code = code or st.get("split")
        if code:
            argv += ["--code", str(code)]
        p = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        if p.returncode == 0 and 'POST_HOLD' in (p.stdout or ''):
            return 0    # skipped-lift ask is open: no blocks opened, no marker
        if p.returncode == 0:
            os.makedirs(os.path.dirname(mark), exist_ok=True)
            open(mark, "w").close()
            print(p.stdout, file=sys.stderr)
        elif p.returncode == 3:
            # No planned finisher/cardio/cooldown exists.  The final set is the
            # final action, so close now; sessions with post blocks continue to
            # close only after those blocks through session-post.
            _remember_auto_close(sid, db_path)
            close = [sys.executable, os.path.join(HERE, 'session-post'), 'stop',
                     str(sid), '--db', db_path]
            if program:
                close += ['--program', program]
            if code:
                close += ['--code', str(code)]
            done = subprocess.run(close, capture_output=True, text=True, timeout=180)
            if done.stdout:
                print(done.stdout, file=sys.stderr)
            return done.returncode
        return p.returncode
    except Exception:  # noqa: BLE001 -- the logged set stands
        return None


def _prefetch_watch(sid):
    """A stop tap closes the session: the watch pull runs beside it (AHLT-116)."""
    env = (F.load(sid) or {}).get('env') or {}
    if env.get('db'):
        try:
            _script('session-closeout').prefetch_watch(
                env['db'], sid, env.get('program'), _state_dir())
        except Exception as exc:  # noqa: BLE001 -- the close pulls for itself
            print('WARN watch prefetch: %s' % exc, file=sys.stderr)


def _step_and_post(sid, event, args, db_path=None, program=None, post_it=True,
                   return_receipt=False):
    if event == 'stop':
        _prefetch_watch(sid)
    frame = F.locked_step(sid, event, args)
    receipt = None
    if post_it:
        receipt = post(sid, frame, db_path, program)
        frame["delivery"] = receipt
        if frame.get("state") == F.S7 and event != 'question':
            start_post_blocks(sid, db_path, program, args.get("code"))
        elif frame.get('state') == F.S8 and event == 'stop':
            finish_stop(sid)
    return receipt if return_receipt else frame


# ---------------------------------------------------------------------------
# verb hooks
# ---------------------------------------------------------------------------
def _clean_display(display):
    """A drill's display without its implement-load parenthetical
    (a "(machine 2.5kg)" suffix is dropped): the set row and the
    now-line carry the load, so a carried load cannot leave a stale copy."""
    return re.sub(r'\s*\([^()]*\d\s*kg\)\s*$', '', str(display or '')).strip()


def lift_primer_snapshot(sid, name, db, program, state=None):
    """The lift's primer as engine Steps, rendered (candidate B): the checklist
    table, the short set card, the done button and the literal set-add actions.
    Built fresh from the live prescription + the engine state each time, so
    nothing stale survives a typed load (D1/D2). `state` = the flow state in
    hand (a caller inside the session lock), else the saved one."""
    import card_lib
    import movement_catalog as MC
    import prep_cues
    import preparation_skip as PS
    import step_engine as E
    import ui_labels as UL
    arm, rx, st = _script('set-arm'), _script('rx-calc'), _script('set-table')
    from free_session import effective_path
    program = effective_path(program, db, int(sid))
    prog = rx.load_yaml(program)
    day = arm.find_day_code(prog, db, sid, name)
    slot = arm.find_slot(prog, db, sid, name) or {}
    plan = [(seq, d) for seq, d in st.prep_plan_ordered(st.live_prep_drills(
        rx, program, day, slot.get('slot'), db_path=db, session_id=sid))
        if d.get('lift_primer')]
    if not plan:
        return None
    flow = state if state is not None else (F.load(sid) or {})
    est = E.ensure_state(flow)
    groups = {}
    for seq, drill in plan:
        groups.setdefault(MC.drill_identity(drill['code']), []).append((seq, drill))
    multi = len(groups) > 1
    done = set(arm.logged_seqs(db, sid, name))
    lang = UL.lang()
    shown = UL.exercise_display(name, slot.get('display'), code=lang, slot=slot)
    steps, actions = [], []

    def carried(d):
        # D1/D2: the stated load rides the drill, so the row the tap writes is it
        if d.get('load_kg') is None or d.get('code') not in est['loads']:
            return d
        return dict(d, load_kg=est['loads'][d['code']])
    for unit in groups.values():
        drill = unit[0][1]
        code = drill['code']
        kg_of = lambda d: est['loads'].get(code, d.get('load_kg'))   # noqa: E731 -- the carry
        dose = (card_lib.prep_dose_text(st.prep_target_spec(drill),
                prep_cues.pack_cue(code, lang).get('dose')) if lang == 'ko' else
                prep_cues.dose_text(st.prep_target_spec(drill), lang, code))
        name_text = _clean_display(drill.get('display') or UL.plan_drill_ko(code)) if lang == 'ko' \
            else UL.exercise_display(code, code=lang)
        stated = dict(drill, display=name_text)
        if drill.get('load_kg') is not None:
            stated['load_kg'] = kg_of(drill)
        cue = prep_cues.card_lines(stated, st.prep_target_spec(drill), lang, load_in_title=False)
        pend = [(seq, d) for seq, d in unit if seq not in done
                and not PS.prep_skipped(db, sid, name, seq, d)]
        tool = stated.get('implement')
        if multi:
            # one row per drill: its tap records every prescribed set of it
            label = dose + ((E_t('health.step.times_sets', n=len(unit))) if len(unit) > 1 else '')
            sets = [E.make_set(unit[0][0], label, status=E.DONE if not pend else E.PENDING)]
        else:
            sets = [E.make_set(seq, dose, kg_of(d) if d.get('load_kg') is not None else None, tool,
                               status=(E.DONE if seq in done else E.SKIPPED
                                       if PS.prep_skipped(db, sid, name, seq, d) else E.PENDING))
                    for seq, d in unit]
        step = E.make_step('primer', code, name_text, sets, block='prep:%s' % name,
                           host=shown, cue=cue)
        step['multi'] = multi        # one row per drill: the count says drills, not sets
        steps.append(step)
        actions.append([dict(seq=seq, argv=st.prep_set_argv(sid, name, slot.get('slot'), seq, carried(d))[1:])
                        for seq, d in pend])
    cur = E.cursor(steps)
    if cur is None:
        return dict(table='', card=[], button='', skip_actions=[], actions=[], complete=True, key=name)
    i, k = cur
    parts = E.frame_parts(steps, est)
    # the multi-drill unit's actions cover every pending set of the drill; a
    # single drill's repeated sets are one action each (the visible one)
    current = actions[i] if multi else actions[i][:1] if actions[i] else []
    active_seq = current[0]['seq'] if current else None
    identity = next((MC.drill_identity(d['code']) for seq, d in plan if seq == active_seq), None)
    skip_actions = [dict(seq=seq, argv=st.prep_set_argv(sid, name, slot.get('slot'), seq, carried(d))[1:])
                    for seq, d in plan if MC.drill_identity(d['code']) == identity
                    and seq not in done and not PS.prep_skipped(db, sid, name, seq, d)]
    return dict(table='\n'.join(parts['table']), card=parts['card'],
                button=parts['keyboard'][0][0]['text'], skip_actions=skip_actions,
                actions=current, key=name, complete=False,
                step=steps[i], set=k, group=i)


def log_prep(sid, st, arg='', kg=None, reps=None):
    """THE prep write path (step engine `log`): the done tap (`arg` = a
    nearby-weight tap's kg, else nothing) and typed "kg x reps" both land here,
    so the carry, the row, the how-to bookkeeping and the done quote cannot
    differ between them. Returns the process-style exit code."""
    import step_engine as E
    env, prep = st.get('env') or {}, st['prep']
    name = prep['lift']
    if arg and kg is None:
        kg = float(arg)
    typed = reps is not None
    view = lift_primer_snapshot(sid, name, env['db'], env['program'], state=st) if prep.get('primer') else None
    if prep.get('primer'):
        if not view or view['complete']:
            print('FLOW_REFUSED code=prep_not_pending')
            return 2
        actions = view['actions'][:1] if typed else view['actions']
        step, k0 = view['step'], view['set']
    else:
        actions = [dict(seq=prep['seq'], argv=list(prep['argv']))]
        step, k0 = prep.get('step') or E.make_step(
            'mat', 'prep', 'prep', [E.make_set(prep['seq'])]), 0
    # The engine's one write first (carry, how-to bookkeeping, the done quote the
    # next card leads with): set-add's own arm may post that card before this
    # function returns. A refused row restores the saved slice.
    with F._Lock(sid):
        saved = F.load(sid)
        if saved['version'] != st['version']:
            raise F.FlowError('stale_input', str(sid))
        before = copy.deepcopy(saved.get('step'))
        state = E.ensure_state(saved)
        wrote = E.log(state, step, k0, kg=kg, reps=reps)
        state['last_done'] = E.done_quote(step, k0, wrote)
        F.save(sid, saved)

    def refuse(detail):
        with F._Lock(sid):
            saved = F.load(sid)
            saved['prep'] = prep
            saved['step'] = before
            F.save(sid, saved)
        print(detail)
        return 2
    for action in actions:
        argv = list(action['argv'])
        if typed:
            argv[4] = str(reps)
        if kg is not None:
            if '--weight' in argv:
                argv[argv.index('--weight') + 1] = str(kg)
            else:
                argv += ['--weight', str(kg)]
        with F._Lock(sid):
            saved = F.load(sid)
            saved['prep'] = dict(prep, seq=action['seq'], argv=argv)
            F.save(sid, saved)
        result = _run_prep(sid, F.load(sid), '', no_arm=bool(prep.get('primer')))
        if result.returncode:
            return refuse('FLOW_REFUSED code=set_add_failed detail=%s' % (result.stderr or result.stdout)[-200:])
        if _stored_row_id(env.get('db'), sid, argv[1], action['seq']) is None:
            return refuse('FLOW_REFUSED code=set_not_stored')
    # the rows changed: reads memoized earlier in this request (the primer
    # view above) must not answer the next frame's "is prep complete?"
    import request_cache
    request_cache.clear()
    if prep.get('primer'):
        with F._Lock(sid):
            saved = F.load(sid)
            saved['prep'] = prep
            F.save(sid, saved)
    if not typed and not prep.get('primer'):
        print('FLOW_TAP_LOGGED prep seq=%s' % actions[-1]['seq'])    # token as before: the mat done-tap only
    if not prep.get('primer'):
        return 0           # set-add's own arm posts the next drill / the lift
    if prep_owed_card(sid, name, env['db'], env['program']) is not PrepDelivery.NONE:
        return 0
    frame = F.locked_step(sid, 'enter', {'lift': name})
    post(sid, frame, env['db'], env['program'])
    return 0


def advance_lift_primer(sid, st, skip=False):
    """Skip the visible primer drill (a stale skip tap); a done tap is
    `log_prep`."""
    import preparation_skip as PS
    env, prep = st['env'], st['prep']
    name = prep['lift']
    view = lift_primer_snapshot(sid, name, env['db'], env['program'], state=st)
    for action in (view or {}).get('skip_actions', []):
        PS.skip(env['db'], sid, env['program'], 'prep_drill', name, action['seq'])
    if prep_owed_card(sid, name, env['db'], env['program']) is not PrepDelivery.NONE:
        return 0
    frame = F.locked_step(sid, 'enter', {'lift': name})
    post(sid, frame, env['db'], env['program'])
    return 0


def skip_prep_by_word(sid, st):
    """A spoken skip ("건너뛰기", "스킵") on an open prep card (mat drill or lift
    primer) skips that one drill and advances -- the card carries no skip
    button, the words are the only way, and they are handled here, by code."""
    import preparation_skip as PS
    env, prep = st['env'], st['prep']
    if prep.get('gear_question') or prep.get('implement_question'):
        return None
    name = prep.get('lift')
    if prep.get('primer'):
        return advance_lift_primer(sid, st, skip=True)
    try:
        PS.skip(env['db'], sid, env['program'], 'prep_drill', name, prep.get('seq'))
    except ValueError:
        return None
    if prep_owed_card(sid, name, env['db'], env['program']) is not PrepDelivery.NONE:
        return 0
    frame = F.locked_step(sid, 'enter', {'lift': name, 'preparation_skipped': True})
    post(sid, frame, env['db'], env['program'], quiet=False)
    return 0


def E_t(key, **kw):
    import step_engine
    return step_engine._t(key, **kw)


def E_ensure(flow):
    import step_engine
    return step_engine.ensure_state(flow)


def _prep_render(sid, name, cue, argv, button, db_path, program, primer):
    """(table text, card lines, button, cursor step) of a prep card, by the
    step engine (candidate B): the checklist re-sent with the current row
    marked, the how-to (first set of a movement only) and a one-button
    keyboard. `cue` = the drill's cue lines (prep_cues, set-arm)."""
    import step_engine as E
    flow = F.load(sid) or {}
    if primer:
        view = lift_primer_snapshot(sid, name, db_path, program, state=flow)
        if view and not view['complete']:
            return view['table'], view['card'], view['button'], view['step']
    kind = 'mat' if len(argv) > 2 and str(argv[2]) == 'session' else 'equipment'
    try:
        rows, ex_ko, nav = _script('exercise-enter').prep_table_data(
            db_path, program, int(sid), name, kind)
    except Exception:  # noqa: BLE001 -- no table: the card still goes out
        rows, ex_ko, nav = [], None, []
    if not rows:
        return '', list(cue), button, None
    steps = E.steps_from_rows(rows, table_kind=kind, nav='\n'.join(nav) if nav else None,
                              cue_for=lambda i: cue)
    for st_ in steps:
        st_['exercise_ko'] = ex_ko
    parts = E.frame_parts(steps, E.ensure_state(flow))
    if parts['step'] is None:
        return '', list(cue), button, None
    hold = '--hold-sec' in argv
    return ('\n'.join(parts['table']), parts['card'],
            button if hold else parts['keyboard'][0][0]['text'], steps[parts['step']])


def post_prep_card(sid, name, table, card, argv, seq, button, near, db_path, program,
                   drill_code=None, lift_primer=False):
    """One prep drill's card on the ledger: the prep table, then the drill (title
    outside, the cue quoted) with its done button; the button's tap runs `argv`
    (the drill's literal set-add) with no model turn. Returns the receipt."""
    if F.load(sid) is None:
        return None
    with F._Lock(sid):
        saved = F.load(sid)
        lead = saved.pop('prep_lead', [])
        handoff = saved.get('set_end_handoff')
        F.save(sid, saved)
    prefix = list(lead)
    notice = (((F.load(sid) or {}).get("plan") or {}).get(name) or {}).get("caution_notice")
    if notice:
        prefix = [notice] + prefix
    question = None
    if db_path and len(argv) > 2 and str(argv[2]) == 'session':
        import training_gear as gear
        gear.sync_tools(db_path, program)
        question = gear.question(db_path, _session_date(db_path, sid), 'mat',
            gear.place(db_path, sid, program_path=program), sid)
    implement_question = None
    if drill_code and not question:
        try:
            import implement_preference
            implement_question = implement_preference.halo_question(
                db_path, [{'code': drill_code}])
        except Exception:  # noqa: BLE001 -- an ask never blocks the drill
            implement_question = None
    table, card, button, step = _prep_render(sid, name, list(card), argv, button, db_path,
                                             program, lift_primer)
    card = prefix + list(card)
    with F._Lock(sid):
        saved = F.load(sid)
        done = [(E_ensure(saved)).pop('last_done')] if E_ensure(saved).get('last_done') else []
        F.save(sid, saved)
    frame = F.locked_step(sid, "prep", {"primer": bool(lift_primer), "lift": name, "argv": list(argv), "seq": seq,
                                        "table": table, "card": list(card),
                                        "button": button, "near": list(near or []),
                                        "gear_question": question, "step": step, "done": done,
                                        "implement_question": implement_question})
    if handoff:
        # The lift that just ended hands its done block and final table over; the
        # prep checklist (the frame's own table) follows it in the same table message.
        frame['done'] = handoff.get('done') or frame.get('done')
        if handoff.get('table'):
            frame['completed_table'] = {k: handoff[k] for k in ('table', 'table_lift', 'projection')
                                        if k in handoff}
    receipt = post(sid, frame, db_path, program)
    if receipt and not receipt.get('posted'):
        # Bounded retry of the same saved frame; only confirmed delivery settles it.
        receipt = post(sid, frame, db_path, program)
    if receipt and receipt.get('posted'):
        # Prep frames intentionally omit lift so their table is not replaced.
        # Their delivered card still establishes which lift new messages address.
        _stamp_lift_delivery(sid, name)
    if handoff and receipt and receipt.get('posted'):
        with F._Lock(sid):
            saved = F.load(sid)
            saved.pop('set_end_handoff', None)
            F.save(sid, saved)
    return receipt


def entry_prep_pending(sid, st, name):
    """Read the same entry gate as prep-card, without posting under a flow lock."""
    env = st.get('env') or {}
    db, program = env.get('db'), env.get('program')
    if (not db or not program or not os.path.isfile(db) or not os.path.isfile(program)
            or any(r['new'] == name for r in st.get('swaps', []))
            or ((st.get('plan') or {}).get(name) or {}).get('performed')):
        return False
    arm = _script('set-arm')
    if not arm.dgn918_enabled():
        return False
    from free_session import effective_path
    program = effective_path(program, db, int(sid))
    return not arm.prep_lane_open(_script('rx-calc'), program, db, sid, name,
                                  next_seq=0)[0]


def prep_owed_card(sid, name, db_path, program):
    """Post the lift's first owed ENTRY prep drill as a ledger card. True when a
    card went out (the lift's entry waits for the drills); False when no entry
    prep is owed. The cardio-first handoff returns 'before_lifts' separately.
    The one place that decides prep is set-arm's prep gate."""
    try:
        argv = [sys.executable, os.path.join(HERE, "set-arm"), "prep-card", str(sid), name,
                "--db", db_path, "--program", program]
        p = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        if "PREP_TAP_POSTED" in (p.stdout or ""):
            return PrepDelivery.DELIVERED
        if "reason=post_failed" in (p.stdout or ""):
            print("PREP_CARD delivery=defect reason=post_failed", file=sys.stderr)
            return PrepDelivery.UNDELIVERED
        if p.returncode != 0:
            return PrepDelivery.UNDELIVERED
        from session_preferences import before_lifts
        if before_lifts(sid, name, db_path, program):
            return PrepDelivery.BEFORE_LIFTS
        return PrepDelivery.NONE
    except Exception:  # noqa: BLE001
        return PrepDelivery.UNDELIVERED


from enum import Enum


class PrepDelivery(Enum):
    NONE = 'none'
    DELIVERED = 'delivered'
    UNDELIVERED = 'undelivered'
    BEFORE_LIFTS = 'before_lifts'

    def __bool__(self):
        # Both an owed delivered drill and an undelivered drill block entry.
        return self is not PrepDelivery.NONE


def on_enter(sid, name, db_path, program, post_it=True):
    """exercise-enter: the lift's entry screen. A lift already entered (ledger
    lift == name) is not re-entered: re-running exercise-enter posts nothing."""
    st = F.load(sid)
    if st is None:
        return None
    env = st.get("env") or {}
    db_path = db_path or env.get("db")
    program = program or env.get("program")
    from session_preferences import before_lifts
    if before_lifts(sid, name, db_path, program):
        return None
    ensure_lift(sid, name, db_path, program)
    st = F.load(sid)
    if (st.get("lift") == name and st["state"] not in (F.S1, F.S2)
            and not st.get("variant")) or name in st["closed"]:
        return None
    return _step_and_post(sid, "enter", {"lift": name}, db_path, program, post_it)


def on_set_added(sid, name, set_seq, reps, weight, rir, db_path, program,
                 return_receipt=False, post_it=True, reclass_from_seq=None, next_kg=None):
    """set-add: the set is committed; log it on the ledger and post the next
    screen. Rows that are not a lift's set (session-level prep, drills) are
    ignored by the caller."""
    st = F.load(sid)
    if st is None or int(set_seq) <= PREP_SEQ_BASE:     # a prep drill is the prep card's, not a lift's set
        return None
    ensure_lift(sid, name, db_path, program)
    st = F.load(sid)
    if name in st["closed"]:
        with F._Lock(sid):
            fresh = F.load(sid)
            fresh['closed'].remove(name)
            F.save(sid, fresh)
    if st.get("lift") != name or st["state"] in (F.S1, F.S2, F.S6, F.S7):
        # set-add on a lift the owner never "entered" through the ledger (the
        # agent logged a set directly): enter silently -- the set's own frame is
        # the screen, an entry card after the fact would only be noise.
        F.locked_step(sid, "enter", {"lift": name})
        st = F.load(sid)
    kind = "working" if int(set_seq) >= 1 else "warmup"
    if kind == 'working' and weight is not None:
        import progression_guard
        decision = st['plan'][name].get('increase_guard') or {}
        try:
            progression_guard.record(db_path, name, decision.get('machine'), int(sid),
                                     decision, float(weight))
        except OSError:
            import inplace_delivery
            inplace_delivery.record_defect(_state_dir(), name, 'increase_retry_not_persisted')
    args = {"lift": name, "kind": kind, "seq": int(set_seq), "reps": reps}
    if reclass_from_seq is not None:
        args.update(reclass_from_seq=int(reclass_from_seq), next_kg=next_kg)
    if weight is not None:
        args["kg"] = float(weight)
    if rir is not None:
        args["rir"] = int(rir)
    # Anchor the rest to the stored completion time, including retries and
    # delayed reports. The delivery time is independent of when the set ended.
    recorded_at = None
    try:
        import datetime
        with sqlite3.connect(db_path) as conn:
            bound = ('rir_is_lower_bound' if 'rir_is_lower_bound' in
                     {r[1] for r in conn.execute('PRAGMA table_info(workout_sets)')} else '0')
            row = conn.execute("SELECT recorded_at,id," + bound + ",set_kind,weight_kg,reps,rir FROM workout_sets WHERE session_id=? "
                               "AND exercise_name=? AND set_seq=?",
                               (sid, name, set_seq)).fetchone()
            conn.row_factory = sqlite3.Row
            stored = conn.execute('SELECT id,set_seq,set_kind FROM workout_sets WHERE session_id=? '
                                  'AND exercise_name=? AND set_seq>?',
                                  (sid, name, PREP_SEQ_BASE)).fetchall()
            args['stored_rows'] = [dict(r) for r in stored]
            if row:
                args['row_id'] = row[1]
                args['rir_is_lower_bound'] = row[2]
                args.update(saved_kind=row[3], kind='warmup' if row[3] in ('ramp', 'bw') else 'working',
                            kg=row[4], reps=row[5], rir=row[6])
        if row and row[0]:
            recorded_at = datetime.datetime.fromisoformat(row[0].replace("Z", "+00:00")).timestamp()
    except (ValueError, OSError, sqlite3.Error):
        pass
    if recorded_at is not None:
        args["recorded_at"] = recorded_at
    return _step_and_post(sid, "set_logged", args, db_path, program, post_it=post_it,
                          return_receipt=return_receipt)


def _resolve_named_lift(st, named):
    """The lift the owner named, exactly (key or shown name); never a guess."""
    if named in st['plan']:
        return named
    hits = [n for n in st['order'] if F._disp(st, n) == named or st['plan'][n].get('display') == named]
    return hits[0] if len(hits) == 1 else None


def _stored_row_id(db, sid, name, seq):
    if not db:
        return None
    try:
        with sqlite3.connect(db) as conn:
            got = conn.execute('SELECT id FROM workout_sets WHERE session_id=? AND '
                               'exercise_name=? AND set_seq=?', (sid, name, seq)).fetchone()
    except sqlite3.Error:
        return None
    return got[0] if got else None


def _run_repair_write(sid, st, name, row, token, stored, conn, receipts, extra=()):
    """set-add for one repaired row: --correct over a stored row, a plain write
    for a missed one; --no-arm always (a backfilled set owes no rest)."""
    env = st.get('env') or {}
    ent = st['plan'][name]
    argv = [sys.executable, os.path.join(HERE, 'set-add'), str(sid), name,
            str(ent.get('slot') if ent.get('slot') is not None else 'session'),
            str(row['seq']), str(int(row['reps'])), '--no-arm', '--flow-repair', token]
    if row.get('kg') is not None:
        argv += ['--weight', str(row['kg'])]
    if row.get('rir') is not None:
        argv += ['--rir', str(row['rir'])]
    if stored:
        argv += ['--correct']
        prior = dict(conn.execute('SELECT * FROM workout_sets WHERE session_id=? AND '
            'exercise_name=? AND set_seq=?', (sid, name, row['seq'])).fetchone())
        if prior.get('set_kind'):
            argv += ['--set-kind', prior['set_kind']]
        if prior.get('machine_ref'):
            argv += ['--machine', prior['machine_ref']]
    argv += list(extra)
    for key in ('db', 'program'):
        if env.get(key):
            argv += ['--' + key, env[key]]
    from contextlib import redirect_stdout, redirect_stderr
    from io import StringIO
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = _script('set-add').main(argv[2:], repair_conn=conn, repair_receipts=receipts)
    return subprocess.CompletedProcess(argv, rc or 0, out.getvalue(), err.getvalue())


def _repair_rows_saved(db, sid, name, rows):
    """True when every repair row is already stored with the identical value."""
    if not db:
        return False
    conn = sqlite3.connect(db)
    try:
        for r in rows:
            got = conn.execute('SELECT weight_kg, reps, rir FROM workout_sets WHERE session_id=? '
                'AND exercise_name=? AND set_seq=?', (sid, name, int(r['seq']))).fetchone()
            rir = None if r.get('rir') is None else int(str(r['rir']).rstrip('+'))
            if not got or (got[0], got[1], got[2]) != (r['kg'], r['reps'], rir):
                return False
        return True
    finally:
        conn.close()


def repair(sid, named, rows, post_it=True, rack=None, owner_words=None, keep_owed=False,
           display=None, sets=None, before=None, shaped=None):
    """Missed-set / wrong-value repair as ONE transaction (owner #26): every
    row of the ONE named lift is written by set-add (a correction of a stored
    row uses --correct, a missed row is a new write, neither arms a rest),
    then the ledger folds them in and posts ONE frame (summary + current
    screen).  A second lift, an unnamed lift or a partial write refuses."""
    import uuid
    st = F.load(sid)
    if st is None:
        raise F.FlowError('no_session', str(sid))
    if st['state'] not in F.ACTIVE:
        raise F.FlowError('session_closed', str(sid))
    env = st.get('env') or {}
    name = _resolve_named_lift(st, named)
    # A set of a lift today's session does not hold: the lift joins it.
    joining = name is None
    if joining:
        import exercise_catalog
        if not shaped and not exercise_catalog.resolve_name(named, env.get('db')):
            raise F.FlowError('repair_unnamed_lift', str(named))
        name, display = resolve_catalog(named, env.get('db'), shaped, display, sid=sid)
        joining = name not in st['plan']
    if not rows:
        raise F.FlowError('repair_no_rows', str(named))
    normalized = []
    for r in rows:
        seq = r['seq']
        if str(seq).startswith('w'):
            # Match set-table's durable labels: w1 is DB seq -1, w2 is -2.
            # Ledger insertion order can change while rows are recovered.
            seq = -int(str(seq)[1:])
        seq = int(seq)
        if seq <= PREP_SEQ_BASE or int(r['reps']) < 1:
            raise F.FlowError('repair_row_format', str(seq))
        normalized.append(dict(r, seq=seq))
    rows = normalized
    # AHLT-119: a command-line row says its unit; unsaid on a pound stack = lb
    if any('unit' in r for r in rows):
        import stack_unit
        env = st.get('env') or {}
        pound = stack_unit.unit_for(env.get('db'), sid, name) == 'lb'
        for r in rows:
            unit = r.pop('unit', 'kg')
            r['kg'] = (stack_unit.lb_to_kg(r['kg']) if unit == 'lb' or not unit and pound
                       else stack_unit.canonical(r['kg']))
    if len({r['seq'] for r in rows}) != len(rows):
        raise F.FlowError('repair_row_format', 'duplicate set identity')
    import ui_labels
    entry = (_added_entry(sid, st, name, display, sets, env.get('db'), env.get('program'))
             if joining else st['plan'][name])
    if not ui_labels.prescription_is_hold(entry) and any(r['seq'] >= 1 and r.get('rir') is None for r in rows):
        raise F.FlowError('repair_pending_rir', str(name))
    db = env.get('db')
    # A lift that is already closed, in a session past its lifts (S6/S7), has no
    # screen left to re-post: the zercher table and the skipped-lift question
    # must not come back (owner 2026-11-16 09:20).  Rows already saved as asked
    # are a no-op; a genuinely different value is still written, just silently.
    lift_closed = name in st.get('closed', ())
    if lift_closed and rack is None and _repair_rows_saved(db, sid, name, rows):
        with F._Lock(sid):
            saved = F.load(sid)
            _settle_inputs(saved, _input_rows(saved, sid))
            F.save(sid, saved)
        return dict(st, noop=True, delivery={'posted': False, 'reason': 'repair_noop'})
    if lift_closed and st['state'] in (F.S6, F.S7):
        post_it = False
    # A newly reported set takes its lift in hand (the lift left stays open).
    taking = joining
    if not taking and F.lift_takes_input(st, name) and (_lift_in_hand(st) != name or st.get('prep')):
        with sqlite3.connect(db) as conn:
            kept = {r[0] for r in conn.execute('SELECT set_seq FROM workout_sets WHERE session_id=? '
                                               'AND exercise_name=?', (sid, name))}
        taking = any(r['seq'] >= 1 and r['seq'] not in kept for r in rows)
    add_rec = None
    if joining:
        _before, add_rec = _insert_lift(sid, st, name, before, display, sets, db,
                                        env.get('program'), performed=True)
    if taking:
        with F._Lock(sid):
            saved = F.load(sid)
            saved['plan'][name]['performed'] = True
            _keep_left_mat(saved, name)
            F.save(sid, saved)
        F.locked_step(sid, 'enter', {'lift': name})
        st = F.load(sid)
    token = uuid.uuid4().hex
    with F._Lock(sid):
        saved = F.load(sid)
        if rack is not None:
            if saved['plan'][name].get('kind') != 'dumbbell':
                raise F.FlowError('rack_fact', 'repair must name a dumbbell lift')
            import dumbbell_rack
            try:
                dumbbell_rack.apply(saved, rack, owner_words, rack.get('date'))
            except (ValueError, TypeError) as exc:
                raise F.FlowError('rack_fact', str(exc))
        saved['repair'] = {'lift': name, 'token': token}
        F.save(sid, saved)
    done = []
    frame = None
    receipts = []
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    committed = False
    try:
        conn.execute('BEGIN IMMEDIATE')
        for r in rows:
            seq = int(r['seq'])
            stored = conn.execute('SELECT id FROM workout_sets WHERE session_id=? AND '
                'exercise_name=? AND set_seq=?', (sid, name, seq)).fetchone()
            p = _run_repair_write(sid, st, name, dict(r, seq=seq), token, stored is not None, conn, receipts)
            if p.returncode != 0:
                raise F.FlowError('repair_write_failed', 'seq=%s %s' % (
                    seq, (p.stderr or p.stdout)[-200:].strip()))
            row = dict(r, seq=seq, was_stored=stored is not None)
            got = conn.execute('SELECT * FROM workout_sets WHERE session_id=? AND '
                'exercise_name=? AND set_seq=?', (sid, name, seq)).fetchone()
            expected_rir = None if r.get('rir') is None else int(str(r['rir']).rstrip('+'))
            if not got or (got['weight_kg'], got['reps'], got['rir']) != (r['kg'], r['reps'], expected_rir):
                raise F.FlowError('repair_write_failed', 'stored row differs: seq=%s' % seq)
            row['row_id'] = got['id']
            done.append(row)
        conn.commit()
        committed = True
        import execution_identity
        import request_cache
        request_cache.clear()
        for receipt in receipts:
            execution_identity.finish(conn, receipt)
    except BaseException:
        if not committed:
            conn.rollback()
            done = []
            import execution_identity
            for receipt in receipts:
                (execution_identity._root() / ('pending-' + receipt['token'] + '.json')).unlink(missing_ok=True)
        raise
    finally:
        conn.close()
        with F._Lock(sid):
            saved = F.load(sid)
            saved.pop('repair', None)
            if done:
                if not keep_owed:
                    saved.get('reps_owed', {}).pop(name, None)
                _settle_inputs(saved, _input_rows(saved, sid))
            F.save(sid, saved)
            if done:
                frame = F.step(sid, 'repair', {'lift': name, 'rows': done})
        if done:
            _drop_held(sid, saved_raw=True)
            if add_rec:
                frame = add_scope_frame(sid, F.load(sid), frame, add_rec)
            if post_it:
                frame['delivery'] = post(sid, frame, env.get('db'), env.get('program'))
                if frame.get('state') == F.S7:
                    start_post_blocks(sid, env.get('db'), env.get('program'))
    return frame


def on_set_removed(sid, name, set_seq, db_path=None, program=None):
    """set-undo: the DB row is gone -- drop it from the ledger and post the
    current screen (table -> card -> the one live keyboard). Returns True when
    the ledger took over the screen (the old undo keyboard stands down)."""
    st = F.load(sid)
    if st is None or name not in st["plan"]:
        return False
    reopen_auto_close(sid, db_path)
    frame = F.locked_step(sid, "undo", {"lift": name, "seq": int(set_seq)})
    if "undo_closed_session" in (frame.get("facts") or []):
        return True    # the closed session's screen stays; the ledger row is gone
    if frame.get("card"):
        post(sid, frame, db_path, program)
        return True
    return False


# ---------------------------------------------------------------------------
# taps
# ---------------------------------------------------------------------------
def parse_callback(data):
    parts = str(data).split("|")
    if (len(parts) not in (4, 5, 6) or parts[0] != "flow"
            or (len(parts) == 6 and parts[5] not in ('c', 'p'))
            or len(str(data).encode('utf-8')) > 64):
        return None
    try:
        version = int(parts[2])
    except ValueError:
        return None
    return {"sid": parts[1], "ver": version, "event": parts[3],
            "arg": parts[4] if len(parts) > 4 else "",
            'commit': len(parts) == 6 and parts[5] == 'c'}


def _run_set_add(sid, st, name, seq, reps, kg, rir, correct=False):
    ent = (st["plan"].get(name) or {})
    env = st.get("env") or {}
    argv = [sys.executable, os.path.join(HERE, "set-add"), str(sid), name,
            str(ent.get("slot") if ent.get("slot") is not None else "session"),
            str(seq), str(reps)]
    argv += ['--flow-version', str(st['version'])]
    import ui_labels
    if ui_labels.prescription_is_hold(ent):
        argv += ['--set-kind', 'hold', '--hold-sec', str(reps)]
        rir = None
    if correct:
        argv += ['--correct', '--set-kind', 'ramp']
    if kg or kg == 0 and st.get('lift') == name and F._empty_machine(st):
        argv += ["--weight", str(kg)]
    if rir is not None:
        argv += ["--rir", str(rir)]
    if (st.get("pending") or {}).get("completion"):
        argv += ["--flow-completion"]
    if env.get("db"):
        argv += ["--db", env["db"]]
    if env.get("program"):
        argv += ["--program", env["program"]]
    # Reuse the request's imports and connection pool. Spawning another full
    # engine here duplicated schema/prescription work on every committing tap.
    # Keep set-add's CLI validation, generation guard and write hooks intact.
    from contextlib import redirect_stdout, redirect_stderr
    from io import StringIO
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = _script('set-add').main(argv[2:])
    # The writer's set receipt stays internal, but a delivery defect must reach
    # both typed and button callers with its runnable recovery command.
    for line in out.getvalue().splitlines():
        if line.startswith('FLOW_DELIVERY_DEFECT'):
            print(line)
    return subprocess.CompletedProcess(argv, rc or 0, out.getvalue(), err.getvalue())


def _run_prep(sid, st, arg, no_arm=False):
    """The prep done button: run the drill's stored set-add argv. A nearby-weight
    tap (`arg` = kg) records that weight instead of the prescribed one."""
    prep = st["prep"]
    argv = list(prep["argv"])
    if arg:
        if "--weight" in argv:
            i = argv.index("--weight")
            argv[i + 1] = str(arg)
        else:
            argv += ["--weight", str(arg)]
    env = st.get("env") or {}
    cmd = [sys.executable, os.path.join(HERE, "set-add")] + argv
    cmd += ['--flow-version', str(st['version'])]
    if no_arm:
        cmd += ['--no-arm']
    if env.get("db"):
        cmd += ["--db", env["db"]]
    if env.get("program"):
        cmd += ["--program", env["program"]]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=180)


def _resume_gear_prep(sid, st):
    """Rebuild the owed prep from the selected, already-prepared variant."""
    env = st['env']
    lift = st['prep'].get('lift')
    with F._Lock(sid):
        saved = F.load(sid)
        saved['prep'] = None
        F.save(sid, saved)
    outcome = prep_owed_card(sid, lift, env['db'], env['program'])
    return 0 if outcome == PrepDelivery.DELIVERED else 2


def _inbound_lift(st):
    """Bind a typed message by Telegram's per-chat message order. The bridge's
    `ts` is processing time, so it must never stand in for owner send time."""
    root = os.environ.get('LIFEKIT_INSTANCE_ROOT') or os.path.dirname(os.path.dirname(HERE))
    try:
        with open(os.path.join(root, '.telegram_bot', 'inbound-context.json')) as fh:
            incoming = json.load(fh)
        if incoming.get('source') != 'message' or incoming.get('forwarded'):
            return None
        chat_screens = [r for r in st.get('lift_screens', [])
                        if str(r['chat_id']) == str(incoming.get('chat_id'))]
        screens = [r for r in chat_screens if int(r['message_id']) < int(incoming['message_id'])]
        if screens:
            return max(screens, key=lambda r: int(r['message_id']))['lift']
        if chat_screens:
            return '@before_first_card'
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def _input_rows(st, sid, db=None):
    db = db or (st or {}).get('env', {}).get('db')
    if not db:
        return []
    with sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True) as conn:
        return conn.execute('SELECT id,exercise_name,set_seq,weight_kg,reps,rir FROM '
                            'workout_sets WHERE session_id=? ORDER BY id', (sid,)).fetchall()


def _input_message():
    """Identify retries of one owner send without conflating repeated sets."""
    root = os.environ.get('LIFEKIT_INSTANCE_ROOT') or os.path.dirname(os.path.dirname(HERE))
    try:
        with open(os.path.join(root, '.telegram_bot', 'inbound-context.json')) as fh:
            incoming = json.load(fh)
        if incoming.get('source') == 'message' and not incoming.get('forwarded'):
            return dict(chat_id=str(incoming['chat_id']), message_id=int(incoming['message_id']))
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def _reported_load_matches(st, name, actual, reported):
    return actual == reported or (actual is None and reported == 0
                                  and F._lift(st, name).get('kind') == 'bodyweight')


def _settle_inputs(st, rows):
    for item in st.get('owner_inputs', []):
        if item.get('status') != 'waiting':
            continue
        selection = item.get('pending') or {}
        matching = [list(r) for r in rows if
                r[1] == item['lift'] and _reported_load_matches(st, r[1], r[3], selection.get('kg'))
                and (selection.get('reps') is None or r[4] == selection.get('reps'))]
        if matching:
            item.update(status='saved', rows=matching)

    # A refusal is not a second performed set. A later accepted observation
    # of its addressed set supersedes it, even when the owner sends a new
    # message (or supplies RIR and thereby reclassifies a ramp as working).
    # Require a later SAVE receipt backed by the DB, never just a matching
    # old row. Legacy receipts have no target: only the next saved observation
    # of that lift can resolve them, and its load/reps must agree.
    inputs = st.get('owner_inputs', [])
    for index, item in enumerate(inputs):
        if item.get('status') != 'rejected' or item.get('superseded'):
            continue
        later = next((r for r in inputs[index + 1:]
                      if r.get('status') == 'saved' and r.get('lift') == item.get('lift')), None)
        if not later:
            continue
        backed = [list(r) for r in rows if list(r) in later.get('rows', [])]
        if not backed:
            continue
        target = item.get('target')
        legacy = 'target' not in item
        same_target = target and target == later.get('target')
        same_card = (item.get('card_version') is not None
                     and item['card_version'] == later.get('card_version'))
        observation = item.get('observation')
        if observation is None and legacy:  # pre-target receipt migration
            match = (F.typed_match('load_reps', item.get('raw', ''))
                     or F.typed_match('load_reps_words', item.get('raw', '')))
            if match:
                observation = dict(kg=float(match[1]), reps=int(match[2]))
        same_observation = observation and any(
            _reported_load_matches(st, r[1], r[3], observation.get('kg'))
            and r[4] == observation.get('reps') for r in backed)
        if same_target or same_observation and (same_card or legacy):
            item.update(status='saved', rows=backed, settled_by='superseded')


def _input_target(st, parsed):
    """The addressed row before the command runs; no write or guessed result."""
    if not st or not parsed:
        return None
    prep = st.get('prep')
    if prep:
        argv = prep.get('argv', [])
        target = F.prep_equipment_target(st)
        if target:
            return dict(lift=target['drill_code'], parent_lift=prep.get('lift'),
                        slot=target['slot'], seq=target['prep_seq'])
        return dict(lift=prep.get('lift'), seq=int(argv[3])) if len(argv) > 3 else None
    name = st.get('lift')
    if not name:
        return None
    if 'reps' in parsed:
        active = st.get('pending') or F.decide(st, name) or {}
        nxt = F.typed_result_target(st, name, parsed.get('kg', active.get('kg')), parsed.get('rir'),
                                    full='rir' in parsed)
    else:
        nxt = st.get('pending') or F.decide(st, name)
    if not nxt:
        return None
    seq = nxt.get('db_seq', nxt['seq'] if nxt['kind'] == 'working' else -nxt['seq'])
    return dict(lift=name, seq=seq)


_NOT_A_LIFT = ('세트', '웜업', '본세트', '무게', '횟수', '회', 'rir', 'kg', '키로', '킬로', '그램')


def _other_lift_name(raw):
    """The leading Korean/Latin word of `어덕션 47키로 15회` -- a name, then numbers."""
    m = re.match(r'\s*([가-힣A-Za-z][가-힣A-Za-z ]{1,24}?)\s*\d', str(raw))
    name = m.group(1).strip() if m else ''
    if len(name) < 2 or name.lower() in _NOT_A_LIFT or name.endswith(('세트', '회')):
        return None
    return name


def _bare_number(raw):
    """`20키로`, `20`, `47.5 kg`: one number, optional unit, nothing else."""
    return bool(re.fullmatch(r'\s*\d+(?:\.\d+)?\s*(?:kg|KG|킬로그램|키로그램|킬로|키로)?\s*', str(raw)))


# "B로 할게" / "A 말고 B" for a lift still in today's plan is a swap, never an
# add plus a skip (AHLT-83).
_INSTEAD = (
    re.compile(r'(?:(?P<old>.+?)\s*(?:말고|대신(?:에)?)\s*)(?P<new>.+?)(?:(?:으)?로)?'
               r'(?:\s*(?:할게|할게요|할래|할래요|바꿀게|바꿀게요|바꿔|바꿔줘))?[.!]?'),
    re.compile(r'(?P<new>.+?)(?:으)?로\s*(?:할게|할게요|할래|할래요|바꿀게|바꿀게요|바꿔|바꿔줘)[.!]?'),
    re.compile(r"(?:i(?:'ll| will)?\s+)?(?:do|switch to)\s+(?P<new>.+?)\s+instead"
               r"(?:\s+of\s+(?P<old>.+?))?[.!]?", re.I),
)


def _movement_of(code, db):
    """The declared movement family (calf_raise, squat, ...), or None."""
    import exercise_catalog as C
    row = C.CATALOG.get(code) or C.CLOSE_GAPS.get(code)
    if row:
        return row['movement']
    if db:
        import swap_recommendation
        return swap_recommendation._declared_family(db, code)
    from movement_semantics import get
    return get(code).get('movement')


def instead_swap(st, raw):
    """(old, new) when the owner's words name a replacement for one lift still
    in today's plan, else None. Ambiguous or unknown words are not guessed."""
    import exercise_catalog as C
    import ui_labels
    if not st or st.get('prep') or st.get('state') not in F.ACTIVE:
        return None
    said = str(raw).strip()
    match = next((m for m in (p.fullmatch(said) for p in _INSTEAD) if m), None)
    if not match:
        return None
    db = (st.get('env') or {}).get('db')
    left = [n for n in st['order'] if n not in st['closed']]
    names = {n: [F._disp(st, n), ui_labels.exercise_ko(n), n.replace('_', ' ')] for n in left}
    key = C._name_key

    def planned(words):
        hits = [n for n in left if key(words) in {key(v) for v in names[n]}
                or C.resolve_name(words, db) == n]
        return hits[0] if len(hits) == 1 else None

    words = match.group('new').strip()
    old = None
    if match.groupdict().get('old'):
        old = planned(match.group('old').strip())
        if not old:
            return None
    found = []
    for lift in [old] if old else left:
        # The words as a whole name, then as a bare qualifier ("스탠딩") of
        # the planned lift's own name.
        spoken = [words]
        for label in names[lift]:
            tokens = [t for t in label.split() if t not in ('머신', 'Machine')]
            spoken += [' '.join(tokens[:i] + [words] + tokens[i + 1:])
                       for i in range(len(tokens) - 1)]
        for phrase in spoken:
            new = C.resolve_name(phrase, db)
            if new and new not in st['order'] and (old or _movement_of(new, db)
                    and _movement_of(new, db) == _movement_of(lift, db)):
                found.append((lift, new))
                break
    if len(found) > 1:
        found = [pair for pair in found if pair[0] == st.get('lift')]
    return found[0] if len(found) == 1 else None


def _lift_in_hand(st):
    return ((st or {}).get('prep') or {}).get('lift') or (st or {}).get('lift')


def _store_named_set(sid, st, route):
    """A complete set (with its RIR) of a named lift that is not on screen is
    stored to that lift. None when it is not exactly that."""
    import ui_labels
    name = route['lift']
    db = (st.get('env') or {}).get('db')
    if (route['rir'] is None or route['kg'] is None or route['kg'] <= 0 or not db
            or (name == st.get('lift') and not st.get('prep'))
            or ui_labels.prescription_is_hold(st['plan'][name])
            or F.implausible_typed_load(st, name, route['kg'])):
        return None
    with sqlite3.connect(db) as conn:
        top = conn.execute('SELECT MAX(set_seq) FROM workout_sets WHERE session_id=? AND '
                           'exercise_name=? AND set_seq>=1', (sid, name)).fetchone()[0] or 0
    if route['first'] and top:
        return None     # "1세트" over a stored set 1 is not a new set
    frame = repair(sid, name, [dict(seq=top + 1, kg=route['kg'], reps=route['reps'],
                                    rir=route['rir'])], keep_owed=True)
    return _say_stored(name, top + 1, frame)


def _keep_left_mat(saved, name):
    """A mat card left open because `name` is taken in hand stays with the lift
    it was open for (set-table.live_prep_drills), so it is owed again there."""
    prep = saved.get('prep') or {}
    argv = prep.get('argv') or []
    if prep.get('lift') and prep['lift'] != name and len(argv) > 2 and str(argv[2]) == 'session':
        saved['mat_host'] = prep['lift']


def _take_in_hand(sid, name, kg):
    """Open `name`'s set card because the owner reported a set of it. An open
    prep or mat card of the lift left stays owed and unlogged; the lift left is
    not closed. False when its entry asks something of its own first (that
    question is posted)."""
    st = F.load(sid)
    env = st.get('env') or {}
    if st.get('lift') == name and not st.get('prep') and st.get('state') in (F.S3, F.S4, F.S5):
        return True
    with F._Lock(sid):
        saved = F.load(sid)
        saved['plan'][name]['performed'] = True
        _keep_left_mat(saved, name)
        F.save(sid, saved)
    frame = F.locked_step(sid, 'enter', {'lift': name})
    with F._Lock(sid):
        saved = F.load(sid)
        ready = (saved.get('lift') == name and not saved.get('prep') and not saved.get('variant')
                 and saved.get('state') in (F.S3, F.S4, F.S5)
                 and not any(saved.get(k) for k in F.BAR_QUESTIONS)
                 and not F._increase_pending(saved, name))
        if ready:
            nxt = F.decide(saved, name) or {}
            # A load at the working weight over a pending warm-up is a working
            # set; so is a report of reps alone (no load to call it a warm-up).
            if (nxt.get('kind') == 'warmup'
                    and (kg is None or not F.typed_load_below_working(saved, name, kg))):
                F._advance_warmups(saved, name, working=True, reason='heavier_log')
                F.save(sid, saved)
    if not ready:
        post(sid, frame, env.get('db'), env.get('program'), quiet=False)
    return ready


def _run_set(sid, raw, route, sent_at):
    """The `set` route: the lift is taken in hand, then the one set path runs."""
    st = F.load(sid)
    name = route['lift']
    hand = _lift_in_hand(st)
    prep = st.get('prep') or {}
    import ui_labels
    # A closed lift, a timed lift, or "1세트" over a stored set: nothing to open.
    timed = ui_labels.prescription_is_hold(st['plan'][name])
    # A timed lift takes typed seconds ("플랭크 20초 완료"); a rep or load typed
    # for it still waits for its timer.
    if (not F.lift_takes_input(st, name) or timed and route['form'] != 'seconds'
            or route['named'] and route['first'] and F._working(st, name)):
        print('FLOW_TEXT_IGNORED reason=not_card_input')
        return 0
    if name == hand and prep and not prep.get('primer') and F._OUTCOME_SET.fullmatch(route['text']):
        # `60x8` / `8-2` over the lift's own prep: on to its sets, as before. A
        # block that cannot be closed leaves the words to the card.
        done = _prep_card_set_text(sid, st)
        return _text(sid, route['text'], sent_at=sent_at, routed=done)
    if not _take_in_hand(sid, name, route['kg']):
        print('FLOW_TEXT_REJECTED VISIBLE=new REPLY=owed -- not saved yet: the card asks something first.')
        return 2
    if timed:
        # The typed seconds complete the next timed set through the tapped
        # completion's one commit path (no RIR is asked of a hold).
        with F._Lock(sid):
            saved = F.load(sid)
            nxt = F.decide(saved, name)
            if not nxt:
                print('FLOW_TEXT_IGNORED reason=not_card_input')
                return 0
            saved['pending'] = dict(nxt, reps=route['reps'], owner_typed=True, completion=True)
            F.save(sid, saved)
            version = saved['version']
        return tap('flow|%s|%d|complete|' % (sid, version))
    text = route['text']
    if route['form'] == 'reps':
        text = '%d회' % route['reps']
    return _text(sid, text, sent_at=sent_at, routed=True)


def _say_stored(name, seq, frame):
    if (frame.get('delivery') or {}).get('posted'):
        print('FLOW_TEXT_SAVED lift=%s set=%d -- the engine posted it; your whole reply is '
              'exactly NO_PUSH.' % (name, seq))
    else:
        print('FLOW_TEXT_SAVED lift=%s set=%d VISIBLE=none REPLY=owed -- stored, nothing new on '
              'screen: say so in one sentence.' % (name, seq))
    return 0


def text(sid, raw, sent_at=None, rack=None, interpreted=None):
    """A handled command is not evidence of a write (P3).

    Keep a durable input receipt for closeout, and split numeric outcomes using
    the actual stored rows. These protocol tokens are not new owner UI copy.
    """
    from contextlib import redirect_stdout
    from io import StringIO
    import emit
    held = (F.load(sid) or {}).get('held_set')
    if held and (held.get('message') is None or held['message'] != _input_message()):
        _drop_held(sid)
    import stack_unit                    # AHLT-119: the agent may state lb
    interpreted = stack_unit.from_lb_key(interpreted)
    st = F.load(sid)
    named = interpreted is None and instead_swap(st, raw)
    if named:
        got = swap_exercise(sid, named[0], named[1], owner_words=str(raw)) or {}
        if got.get('refused'):
            print('FLOW_REFUSED code=swap_safety detail=%s' % got['refused'])
            return 2
        print('FLOW_TEXT_HANDLED')
        return 0
    # The one route for typed numbers. The model's structured result is routed
    # by the same rules, so it can never put a load onto a mat card either.
    route = F.typed_route(st, raw) if rack is None else dict(route='control')
    if interpreted is not None and isinstance(interpreted, dict) and st and st.get('prep'):
        if route['route'] not in ('set', 'off_plan') and {'kg', 'reps'} <= set(interpreted):
            value = '%skg %s회' % (interpreted['kg'], interpreted['reps'])
            if 'rir' in interpreted:
                value += ' RIR %s' % interpreted['rir']
            route = F.typed_route(st, value)
    if route['route'] == 'set' and (route['lift'] not in st['plan'] or not (
            F.lift_takes_input(st, route['lift']) or route['rir'] is not None)):
        route = dict(route='control')     # a closed lift cannot be entered
    if route['route'] == 'set':
        interpreted = None
    if route['route'] == 'bulk':
        import reps_owed
        try:
            name, _receipt = reps_owed.ask(sid, route['lift'], route['sets'], kg=route['kg'],
                                           owner_words=str(raw))
        except F.FlowError as exc:
            print('FLOW_REFUSED code=%s detail=%s' % (exc.code, exc.detail))
            print('FLOW_TEXT_REJECTED VISIBLE=none REPLY=owed -- not saved: tell the owner.')
            return 2
        print('FLOW_REPS_ASKED sid=%s lift=%s -- the question and its buttons are on the '
              "owner's screen; reply exactly NO_PUSH." % (sid, name))
        return 0
    if interpreted is None and rack is None:
        try:
            stored = None
            if route['route'] == 'set' and route['named']:
                stored = _store_named_set(sid, st, route)
            elif route['route'] == 'off_plan' and route['rir'] is not None:
                env = st.get('env') or {}
                name, display = resolve_catalog(route['code'], env.get('db'), None, route['words'], sid=sid)
                frame = _store_off_plan(sid, name, display, route['rest'])
                stored = None if frame is None else _say_stored(name, 1, frame)
        except F.FlowError as exc:
            print('FLOW_REFUSED code=%s detail=%s' % (exc.code, exc.detail))
            print('FLOW_TEXT_REJECTED VISIBLE=none REPLY=owed -- not saved: tell the owner.')
            return 2
        if stored is not None:
            return stored
    message = _input_message()
    # The words as the card takes them (a trailing "했어" is not a value).
    words = route.get('text') if route['route'] in ('control', 'card') else None
    words = words if words and route.get('weight') is None else str(raw)
    parsed_before = F.parse_text(st, words) if st else None
    observation = interpreted if isinstance(interpreted, dict) else parsed_before
    try:
        target = (None if route['route'] == 'set' and route['named']
                  else _input_target(st, observation))
    except (F.FlowError, KeyError, TypeError, ValueError):
        target = None
    before = _input_rows(st, sid)
    output = StringIO()
    del emit.VISIBILITY[:]
    with redirect_stdout(output):
        try:
            if route['route'] == 'set':
                rc = _run_set(sid, raw, route, sent_at)
            elif route['route'] == 'weight':
                frame = _step_and_post(sid, 'weight', {'lift': route['lift'], 'kg': route['kg'],
                                                       'named': True}, post_it=False)
                receipt = post(sid, frame, quiet=False)
                print('FLOW_TEXT_HANDLED')
                rc = 0 if receipt and receipt.get('posted') else 2
            elif route['route'] == 'none':
                print('FLOW_TEXT_IGNORED reason=%s' % route['reason'])
                rc = 0
            else:
                rc = _text(sid, words, sent_at=sent_at, rack=rack, interpreted=interpreted)
        except F.FlowError as exc:
            print('FLOW_REFUSED code=%s detail=%s' % (exc.code, exc.detail))
            rc = 2
    after_state = F.load(sid)
    after = _input_rows(after_state, sid)
    changed = [r for r in after if r not in before]
    pending = (after_state or {}).get('pending') or (after_state or {}).get('selected_load')
    parsed = F.parse_text(st, words) if st else None
    if not changed and parsed and parsed.get('event') == 'warmup_rir':
        last = st['logs'][st['lift']][-1]
        changed = [r for r in after if r[1:5] == (st['lift'], last['seq'], last['kg'], last['reps'])
                   and r[5] == int(parsed['arg'])]
    numeric = bool(interpreted is not None
                   or route['route'] == 'set'
                   or parsed and any(k in parsed for k in ('kg', 'reps', 'rir'))
                   and route['route'] != 'weight' and route.get('weight') is None
                   or parsed and parsed.get('event') in ('rir', 'warmup_rir'))
    dropped = 'superseded' in output.getvalue().lower()
    equipment = bool(parsed and parsed.get('event') == 'prep_equipment')
    status = ('saved' if changed else 'rejected' if rc or dropped
              else 'handled' if equipment else 'waiting' if numeric
              else 'ignored' if 'FLOW_TEXT_IGNORED' in output.getvalue() else 'handled')
    set_like = F.typed_match('set_like', raw)
    if status == 'ignored' and (set_like or F.typed_leading_set(raw)):
        status = 'rejected'
    if status == 'rejected':
        rc = 2
    body = output.getvalue()
    reason = re.search(r'^FLOW_TEXT_IGNORED reason=(\S+)', body, re.M)
    body = '\n'.join(line for line in body.splitlines()
                     if not line.startswith(('FLOW_TEXT_HANDLED', 'FLOW_TEXT_IGNORED')))
    if body:
        print(body.rstrip())
    # The held-load ask is already on the owner's screen: the model must see the
    # silent HANDLED verdict, not WAITING (whose skill rule is "re-ask at once in
    # one Korean sentence"). The ledger keeps "waiting" so close-out still lists
    # the unsaved number.
    posted_card = 'FRAME_POSTED' in output.getvalue() and re.search(r'\bcard=ok\b', output.getvalue())
    # A recognised next-warm-up command is never a lift name ("다음웜업 60"):
    # a refused one is answered in words.
    off = (_off_plan_set(st, raw) if status in ('rejected', 'ignored') and interpreted is None
           and not (parsed and parsed.get('event') == 'next_load') else None)
    if route['route'] in ('set', 'weight'):
        off = None
    other = off[0] if off else (
        _other_lift_name(raw) if status == 'rejected' and st and st.get('lift')
        and not (parsed and parsed.get('event') == 'next_load') else None)
    if other:
        # A typed set that names a lift today's session does not hold: the words
        # are held, and adding that lift stores them.
        print('FLOW_OTHER_LIFT name=%s current=%s -- not saved yet. If it is an exercise: resolve '
              'it once (service/health/ax-jit resolve-exercise --name) then ONE service/health/flow '
              'add %s <code> --before %s; that call itself stores the typed set. Do not resubmit these numbers. '
              'If it cannot be added, tell the owner in one sentence that the set is not saved. '
              'REPLY=owed' % (other, _lift_in_hand(st), sid, _lift_in_hand(st)))
    shown = 'handled' if status == 'waiting' and ('FLOW_LOAD_UNCONFIRMED' in output.getvalue() or posted_card) else status
    if other:
        shown, rc = 'handled', 0
    if _bare_number(raw) and (status == 'ignored' or status == 'rejected' and st and any(
            st.get(key) for key in F.BAR_QUESTIONS)):
        # A lone number (a weight with no reps, nothing the card on screen takes)
        # is not a set and not a question: the card already on screen stays the
        # one ask, so the model says nothing of its own. The ledger keeps it.
        shown, rc = 'handled', 0
    if shown == 'handled' and status != 'handled':
        # The card the engine posted (or the held-load ask) is the visible
        # answer: plain HANDLED, the model adds nothing (NO_PUSH).
        print('FLOW_TEXT_HANDLED')
    else:
        print(_text_verdict(status, reason.group(1) if reason else None,
                            emit.screen_changed(list(emit.VISIBILITY))))
    if after_state and (numeric or equipment or dropped or status == 'rejected' or off):
        with F._Lock(sid):
            saved = F.load(sid)
            inputs = saved.setdefault('owner_inputs', [])
            receipt = dict(raw=raw, lift=route['lift'] if route['route'] == 'set' else
                           target['lift'] if equipment and target else st.get('lift'), status=status,
                           pending=pending, rows=[list(r) for r in changed],
                           target=target, card_version=st.get('version'), superseded=dropped)
            if observation and 'kg' in observation and 'reps' in observation:
                receipt['observation'] = {k: observation[k] for k in ('kg', 'reps')}
            if message:
                receipt['message'] = message
            if changed and message:
                for item in inputs:
                    # Same owner message: a resend (same raw) or an in-place edit
                    # (different raw) replaces the rejected text, which is gone.
                    if (item.get('status') == 'rejected' and item.get('message') == message
                            and item.get('lift') == st.get('lift')):
                        item.update(status='saved', rows=receipt['rows'], settled_by='retry')
            inputs.append(receipt)
            if off:
                saved['held_set'] = dict(raw=raw, rest=off[2], message=message, code=off[1])
                if off[1]:
                    saved['last_reported'] = off[1]
            # A later RIR answer settles earlier weight/reps selections.
            if changed:
                _settle_inputs(saved, changed)
            F.save(sid, saved)
    return rc


def _prep_card_set_text(sid, st):
    """A working-set value typed while a lift's own prep card is open means the
    owner went on to the sets: close the lift's prep block through the same
    writer as the skip button and open the entry. True when that happened."""
    prep = (st or {}).get('prep') or {}
    env = (st or {}).get('env') or {}
    name = prep.get('lift')
    if not name or not env.get('db') or not env.get('program'):
        return False
    import preparation_skip as PS
    try:
        PS.skip(env['db'], sid, env['program'], 'prep_block', name, prep.get('seq'))
    except ValueError:
        return False
    if prep_owed_card(sid, name, env['db'], env['program']) is not PrepDelivery.NONE:
        return False
    frame = F.locked_step(sid, 'enter', {'lift': name, 'preparation_skipped': True})
    post(sid, frame, env['db'], env['program'], quiet=False)
    return True


_CONDITION_CLEAR_WORDS = re.compile(
    r'(?:이상\s*없(?:음|어|어요|습니다|다)|아니\s*이상\s*없(?:어|어요)?|괜찮(?:음|아|아요|습니다)|'
    r'멀쩡(?:해|해요|함)?|문제\s*없(?:음|어|어요|습니다)|컨디션\s*(?:좋(?:음|아|아요)|괜찮(?:아|아요|음)))'
    r'\s*[.!]?', re.U)


def _typed_condition_clear(st, raw):
    """Callback of the pending condition card's "clear" button when the typed
    text is that answer, else None. Only while that card is the current frame."""
    if st.get('state') not in F.ACTIVE or st.get('lift') or st.get('prep'):
        return None
    text = str(raw).strip()
    if not (text == F._t('health.start.condition_clear') or _CONDITION_CLEAR_WORDS.fullmatch(text)):
        return None
    for row in (st.get('current_frame') or {}).get('keyboard') or []:
        for button in row:
            data = button.get('callback_data') or ''
            if data.startswith('flow|') and '|condition|clear' in data:
                return data
    return None


def _text_verdict(status, reason, screen):
    """The final `FLOW_TEXT_<status>` line of `flow text`, with what the owner
    can see. Owner rule: a typed message always gets a visible answer. When
    this call changed nothing on screen (ignored, waiting on an unchanged
    card, a re-versioned identical card) the line carries VISIBLE=none and
    REPLY=owed: the model writes one short owner sentence, never NO_PUSH.
    screen: 'shown' | 'none' | None (no post ran in this process)."""
    line = 'FLOW_TEXT_%s' % status.upper()
    if status == 'ignored':
        line += ' reason=%s' % (reason or 'not_card_input')
    if screen is None and status in ('ignored', 'waiting', 'rejected'):
        screen = 'none'
    if screen:
        line += ' VISIBLE=%s' % screen
    if screen == 'none' or status in ('ignored', 'waiting', 'rejected'):
        line += ' REPLY=owed'
    return line


def _text(sid, raw, sent_at=None, rack=None, interpreted=None, routed=False):
    """The prompt hook's typed input uses the keyboard's selected row and RIR writer.
    sent_at: when the owner sent the message (epoch seconds), when known."""
    st = F.load(sid)
    if rack is None and interpreted is None and not routed:
        import reps_owed
        if reps_owed.typed_fill(sid, raw):
            print('FLOW_TEXT_HANDLED')
            return 0
    if (st and rack is None and interpreted is None and st.get('state') in F.ACTIVE
            and F.END_LINE.fullmatch(str(raw).strip())):
        # The owner's end line: the engine closes at once, whatever is pending
        # (post blocks, unfinished lifts); nothing waits on a side step.
        _step_and_post(sid, 'stop', {})
        print('FLOW_TEXT_HANDLED -- the engine closed the session and posted its summary; '
              'say nothing.')
        return 0
    if (st and rack is None and interpreted is None and st.get('state') in F.ACTIVE
            and st['state'] != F.S7 and F.STRETCH_LINE.fullmatch(str(raw).strip())):
        go_to_cooldown(sid, st)
        print('FLOW_TEXT_HANDLED -- the lifts are closed and the cooldown follows; say nothing.')
        return 0
    if (st and rack is None and interpreted is None and st.get('prep')
            and (st.get('env') or {}).get('db') and F.SKIP_WORDS.fullmatch(str(raw).strip())):
        done = skip_prep_by_word(sid, st)
        if done is not None:
            print('FLOW_TEXT_HANDLED -- the drill was skipped and the next card is posted; say nothing.')
            return done
    if st and rack is None and interpreted is None:
        cb = _typed_condition_clear(st, raw)
        if cb:
            # The owner typed the condition card's "no issues" answer: the
            # same code path as its button, so no model round trips.
            return _tap(cb)
    # `routed`: the route already chose the lift, so no card binding applies.
    bound_lift = _inbound_lift(st) if st and sent_at is None and not routed else None
    if bound_lift and bound_lift == ((st or {}).get('prep') or {}).get('lift'):
        # A prep card's delivery is stamped with its host, even before entry
        # sets st['lift']. That stamp addresses this pending drill.
        bound_lift = None
    if (bound_lift and bound_lift != st.get('lift')
            and not F.SKIP_WORDS.fullmatch(str(raw).strip())
            and not F.lift_takes_input(st, bound_lift)):
        # The screen this message was bound to belongs to a lift that cannot
        # take a set any more (closed or finished, or no card of its own was
        # ever registered): the owner is answering the card on screen now.
        # Dropping it as "superseded" left typed sets unsaved and blocked the
        # session close (r12 workout closeout).
        bound_lift = None
    if bound_lift and bound_lift != st.get('lift'):
        # A completed/left card cannot redirect a delayed command to a new lift.
        if F.SKIP_WORDS.fullmatch(str(raw).strip()) and bound_lift in st['plan'] and bound_lift not in st['closed']:
            _step_and_post(sid, 'skip_lift', {'lift': bound_lift})
        else:
            print('FLOW_SKIP_SUPERSEDED -- the addressed card has ended; nothing changed. Say nothing.')
        print('FLOW_TEXT_HANDLED')
        return 0
    if (st and sent_at is not None and not routed and F._skip_target_at(st, sent_at)[1]
            and not F.SKIP_WORDS.fullmatch(str(raw).strip())):
        print('FLOW_TEXT_HANDLED -- addressed card superseded; nothing changed. Say nothing.')
        return 0
    if rack is not None:
        # The agent supplied a structured interpretation. Prose is evidence,
        # never an action trigger and never mined for weights by this code.
        if not st or st.get('state') not in F.ACTIVE:
            raise F.FlowError('no_active_session', str(sid))
        frame = _step_and_post(sid, 'rack_update', dict(rack, owner_words=raw))
        print('FLOW_TEXT_HANDLED')
        return 0 if not frame.get('card') or (frame.get('delivery') or {}).get('posted') else 2
    if st and rack is None and st.get('state') in F.ACTIVE:
        import prep_swap
        tool = prep_swap.dropped_implement(raw)
        if tool and drop_implement(sid, tool):
            print('FLOW_TEXT_HANDLED -- the drills that needed it were replaced and the card '
                  'is posted; say nothing.')
            return 0
    if st and st.get('state') in F.ACTIVE:
        import prep_swap
        request = prep_swap.request(st, raw, _script('rx-calc'))
        if request:
            frame = _step_and_post(sid, 'swap_prep', request)
            print('FLOW_TEXT_HANDLED')
            return 0 if (frame.get('delivery') or {}).get('posted') else 2
    question = ((st or {}).get('prep') or {}).get('gear_question') or {}
    if question.get('items'):
        import training_gear
        try:
            training_gear.record_list(st['env']['db'], question, raw,
                _session_date(st['env']['db'], sid))
        except ValueError:
            print('FLOW_TEXT_IGNORED reason=gear_answer_unread')
            return 0
        return _resume_gear_prep(sid, st)
    if (st and sent_at is not None and F.SKIP_WORDS.fullmatch(str(raw).strip())
            and F._skip_target_at(st, sent_at)[1]):
        # Sent before the current lift's card reached the owner: the word
        # belongs to the lift he was looking at, whatever card is now shown.
        frame = _step_and_post(sid, 'skip_lift', {'sent_at': sent_at})
        if 'skip_superseded' in (frame.get('facts') or []):
            print('FLOW_SKIP_SUPERSEDED -- the lift the owner meant had already ended '
                  'before his message; nothing was skipped. Say nothing.')
        print('FLOW_TEXT_HANDLED')
        return 0
    if interpreted is not None:
        if not isinstance(interpreted, dict) or set(interpreted) not in (
                {'kg', 'reps'}, {'kg', 'reps', 'rir'}):
            raise F.FlowError('invalid_result', 'expected kg/reps with optional rir; use only the issued card fields')
        # The model interprets prose; the existing numeric grammar and writer
        # still validate its explicit result. Raw owner evidence is unchanged.
        value = ('%s %s' if st and st.get('prep') else '%sx%s') % (
            interpreted['kg'], interpreted['reps'])
        if 'rir' in interpreted:
            value += '-%s' % interpreted['rir']
        parsed = F._parse_card_text(st, value) if st else None   # the contract is kg
        if not parsed or {k for k in parsed if k != 'prep_result'} != set(interpreted):
            raise F.FlowError('invalid_result', 'result is not valid for this card')
    else:
        parsed = F.parse_text(st, raw) if st else None
    if parsed and parsed.get('event') == 'prep_equipment':
        print('FLOW_PREP_EQUIPMENT ' + json.dumps(parsed, ensure_ascii=False, sort_keys=True))
        frame = _step_and_post(sid, 'prep_equipment', parsed)
        return 0 if not frame.get('card') or (frame.get('delivery') or {}).get('posted') else 2
    if (st and not st.get('prep') and parsed and parsed.get('kg') is not None
            and not (isinstance(parsed, F.CardLoad) and F._unit(st, st.get('lift')) == 'lb')
            and st.get('state') in (F.S3, F.S4, F.S5) and st.get('lift')):
        # dev.12 (b): a typed load far outside the lift's range is neither logged
        # nor planned from until the owner repeats it (the confirmation).
        with F._Lock(sid):
            cur = F.load(sid)
            held = cur.get('load_confirm') or {}
            kg = float(parsed['kg'])
            if (cur['version'] == st['version'] and cur.get('lift') == st.get('lift')
                    and F.implausible_typed_load(cur, cur['lift'], kg)
                    and not (held.get('lift') == cur['lift'] and held.get('kg') == kg)):
                cur['load_confirm'] = dict(lift=cur['lift'], kg=kg, raw=str(raw)[:40])
                F.save(sid, cur)
                hold = True
            else:
                hold = False
                if cur.get('load_confirm'):
                    cur.pop('load_confirm', None)
                    F.save(sid, cur)
                    st = F.load(sid)
        if hold:
            # Owner-approved ask (2026-11-16), posted by the engine above the
            # unchanged set card; the model says nothing extra.
            frame = F.locked_step(sid, 'refresh', {})
            ask = F._t('health.flow.typed.load_unconfirmed', kg=F._fmt(kg))
            if F._unit(cur, cur['lift']) == 'lb':
                import stack_unit
                ask = stack_unit.to_lb(ask)
            frame = dict(frame, card=[ask] + list(frame.get('card') or []))
            receipt = post(sid, frame, quiet=False)
            print('FLOW_LOAD_UNCONFIRMED kg=%s -- not logged and not used for planning; '
                  'the owner repeats the number to confirm it. The ask is already on the '
                  'owner\'s screen: your whole reply is exactly NO_PUSH.' % F._fmt(kg))
            print('FLOW_TEXT_HANDLED')
            return 0 if not frame.get('card') or receipt and receipt.get('posted') else 2
    if parsed and parsed.get('prep_result'):
        # A typed performed prep set confirms exactly ONE row (a checklist
        # done-tap may cover a drill; a measured text result never does). It is
        # the same `log` as the done tap, with the owner's numbers.
        if F.load(sid)['version'] != st['version']:
            raise F.FlowError('stale_input', str(sid))
        return log_prep(sid, st, kg=parsed['kg'], reps=parsed['reps'])
    if parsed is None:
        if (st and st.get('state') in (F.S3, F.S4, F.S5) and st.get('lift')
                and re.fullmatch(r'(?:[0-9\s./x+,-]|kg|킬로그램|키로그램|킬로|키로|회|rir)+', str(raw), re.I)
                and re.search(r'\d', str(raw))):
            # A malformed numeric value for the issued card is still a value
            # error. Digits embedded in prose never select this branch.
            print('FLOW_TEXT_NOT_RECORDED raw=%s -- no set was logged; this is not a '
                  'result the card can take (weight, reps, reps-RIR or RIR). Do NOT '
                  'log it any other way or chain another write.' % str(raw).strip()[:40])
            return 2
        print('FLOW_TEXT_IGNORED reason=%s' % (
            'no_session' if not st else 'session_not_active'
            if st.get('state') not in F.ACTIVE else 'not_card_input'))
        return 0
    if parsed.get('event') in ('skip_warmups', 'skip_lift', 'finish_lift', 'next_load', 'dash_ask'):
        frame = _step_and_post(sid, 'text', {'raw': raw, 'sent_at': sent_at, 'input_lift': st.get('lift')})
        receipt = frame.get('delivery') or {}
        result = 0 if not frame.get('card') or receipt.get('posted') else 2
    elif parsed.get('event') == 'warmup_rir':
        row = st['logs'][st['lift']][-1]
        rir = parsed['arg'] + ('+' if parsed['rir_is_lower_bound'] else '')
        p = _run_set_add(sid, st, st['lift'], row['seq'], row['reps'], row['kg'], rir,
                         correct=True)
        if p.returncode != 0:
            print('FLOW_REFUSED code=set_add_failed detail=%s' % (p.stderr or p.stdout)[-200:])
            result = 2
        else:
            result = 0
    elif 'rir' in parsed:
        # Capture silently: a complete result must never post another RIR ask.
        with F._Lock(sid):
            bound_version, bound_name = st['version'], st['lift']
            st = F.load(sid)
            if st['lift'] != bound_name or st['version'] != bound_version:
                print('FLOW_TEXT_HANDLED -- addressed card superseded; nothing changed. Say nothing.')
                return 0
            if st.get('repair'):
                raise F.FlowError('repair_in_progress', str(sid))
            nxt = F.typed_result_target(st, st['lift'], parsed['kg'], parsed['rir'], full=True)
            st['pending'] = dict(nxt, kg=parsed['kg'], reps=parsed['reps'], full_typed=True)
            F.save(sid, st)
        result = tap('flow|%s|%s|rir|%s' % (sid, st['version'], parsed['rir']), numeric_reply=True)
    elif parsed.get('event') == 'rir':
        result = tap('flow|%s|%s|rir|%s' % (sid, st['version'], parsed['arg']), numeric_reply=True)
    else:
        try:
            if 'reps' in parsed:
                with F._Lock(sid):
                    saved = F.load(sid)
                    if saved['version'] != st['version'] or saved['lift'] != st['lift']:
                        raise F.FlowError('stale_input', str(sid))
                    kg = parsed.get('kg', (saved.get('pending') or F.decide(saved, saved['lift']))['kg'])
                    target = F.typed_result_target(saved, saved['lift'], kg)
                    if target['kind'] == 'warmup':
                        saved['pending'] = dict(target, reps=parsed['reps'])
                        saved['state'] = F.S4
                        F.save(sid, saved)
                if target['kind'] == 'warmup':
                    return tap('flow|%s|%s|reps|%s' % (sid, saved['version'], parsed['reps']),
                               numeric_reply=True)
                # A working row: the typed load and reps are the weight and reps
                # selection of the one set card -- no RIR yet, nothing written.
                # A reps-only reply carries the answered card's stored kg
                # across the selection's prescription refresh. It is not a
                # typed weight to canonicalize or round through the lb grid.
                frame = F.locked_step(sid, 'select', dict(kg=kg, reps=parsed['reps'], typed=True,
                    card_load=isinstance(parsed, F.CardLoad) or 'kg' not in parsed))
                receipt = post(sid, frame, quiet=False)
                return 0 if receipt and receipt.get('posted') else 2
            frame = F.locked_step(sid, 'text', {'raw': raw})
            receipt = post(sid, frame, quiet=False)
            result = 0 if not frame.get('card') or receipt and receipt.get('posted') else 2
        except F.FlowError as exc:
            print('FLOW_REFUSED code=%s detail=%s' % (exc.code, exc.detail))
            result = 2
    print('FLOW_TEXT_HANDLED' if result == 0 else 'FLOW_TEXT_REFUSED')
    return result


import request_cache


@request_cache.scoped
def tap(data, numeric_reply=False):
    # Keep read reuse inside this request only. Set-add clears it on commit.
    import tap_followup
    with tap_followup.collect() as jobs:
        result = _dispatch_tap(data, numeric_reply)
        cb = parse_callback(data)
        if result == 0 and cb:
            tap_followup.enqueue(cb['sid'], jobs)
        return result


def _dispatch_tap(data, numeric_reply=False):
    """Remember only successful, current-generation taps, including DB writers."""
    cb = parse_callback(data)
    st = F.load(cb['sid']) if cb else None
    import inplace_delivery
    expired = inplace_delivery.expired_flow_action(_state_dir(), data) if cb else False
    current = (cb and st and cb['ver'] == st['version'] and not expired
               and st.get('last_applied_tap') != F.tap_key(cb, cb['ver']))
    current_commit = current and (cb.get('commit') or cb['event'] in F.COMMIT_TAPS
                                  or cb['event'] in ('weight', 'reps'))
    if current_commit:
        with inplace_delivery.committing(_state_dir(), data) as finish:
            result = _tap(data, numeric_reply)
            # A tap that changed nothing (the circled count again) leaves the
            # keyboard on screen live; only a tap that moved the card consumes it.
            finish(result == 0 and (F.load(cb['sid']) or {}).get('version') != st['version'])
    else:
        result = _tap(data, numeric_reply)
    if (result == 0 and st and cb['ver'] == st['version'] and not expired
            and st.get('last_applied_tap') != F.tap_key(cb, cb['ver'])):
        with F._Lock(cb['sid']):
            saved = F.load(cb['sid'])
            saved['last_applied_tap'] = F.tap_key(cb, cb['ver'])
            F.save(cb['sid'], saved)
    return result


def _replay_tap(cb):
    with F._Lock(cb['sid']):
        st = F.load(cb['sid'])
        frame = F.stale_tap(cb['sid'], st, cb)
        return _post_replay(cb['sid'], frame)


def _post_replay(sid, frame):
    import emit
    if frame.get('stale_tap'):
        if not emit.post(frame, sid).get('posted'):
            print('FLOW_REFUSED code=stale_card_delivery_failed')
            return 2
        print('FLOW_TAP_STALE')
    else:
        print('FLOW_TAP_REPLAY')
    return 0


def _post_start_stale(flow, sid, key, row):
    """Why a post_start tap must do nothing, or None when it is the live card.
    The tap carries the block/row it was posted for; it acts only while that
    exact block/row is the session's current pending one (never a done or
    skipped block, never after stop/close, never another block)."""
    import post_blocks as PB
    if flow.get('state') in (F.S1, F.S2, F.S3, F.S4, F.S5, F.S8):
        return 'flow_%s' % flow.get('state')
    if flow.get('skipped_offer'):
        return 'skipped_offer_open'
    st = PB.read(sid)
    if st is None or st.get('stopped_at'):
        return 'stopped'
    b, i = PB.current(st)
    if b is None or b.get('key') != key:
        return 'not_current_block'
    if row == '-':
        target, want = b, None
    else:
        try:
            want = int(row)
        except ValueError:
            return 'bad_row'
        target = (b.get('rows') or [None] * (want + 1))[want] if 0 <= want < len(b.get('rows') or []) else None
    if target is None or (row != '-' and want != i):
        return 'not_current_row'
    if target.get('status') != PB.ST_PENDING:
        return 'status_%s' % target.get('status')
    return None


# Events whose `_tap` branch depends on the refresh that precedes it (see _tap).
PRE_REFRESH_EVENTS = frozenset(('warmup_reclass', 'preparation_skip', 'fatigue',
                                'implement', 'equipment', 'add_scope'))


def _dash_tap(sid, st, cb):
    """An ask button writes exactly its label, through the same commit the typed
    full result takes (AHLT-151): the card's load x N reps at RIR M, or N kg x M
    reps (a warm-up commits at once; a working card selects and waits for RIR)."""
    n, m = cb['arg'].split('-')
    with F._Lock(sid):
        saved = F.load(sid)
        if saved['version'] != cb['ver']:
            return _replay_tap(cb)
        nxt = F.decide(saved, saved['lift'])
        if not nxt or nxt.get('kg') is None:
            return 2
        if cb['event'] == 'dash_reps':
            kg, reps = float(nxt['kg']), int(n)
            target = F.typed_result_target(saved, saved['lift'], kg, m, full=True)
            saved['pending'] = dict(target, kg=kg, reps=reps, full_typed=True)
            F.save(sid, saved)
            follow = 'rir|%s' % m
        elif nxt['kind'] == 'warmup':
            target = F.typed_result_target(saved, saved['lift'], F.dash_load_kg(saved, n))
            saved['pending'] = dict(target, reps=int(m))
            saved['state'] = F.S4
            F.save(sid, saved)
            follow = 'reps|%s' % m
        else:
            follow, load = None, F.dash_load_kg(saved, n)
    if follow:
        return tap('flow|%s|%s|%s' % (sid, saved['version'], follow), numeric_reply=True)
    frame = F.locked_step(sid, 'select', dict(kg=load, reps=int(m), typed=True))
    receipt = post(sid, frame, quiet=False)
    return 0 if receipt and receipt.get('posted') else 2


def _tap(data, numeric_reply=False):
    """Route one flow button. Returns a process exit code (0 ok, 2 refused)."""
    cb = parse_callback(data)
    if cb is None:
        print("FLOW_REFUSED code=bad_callback detail=%s" % data)
        return 2
    sid = cb["sid"]
    st = F.load(sid)
    if st is None and cb['event'] != 'owed':       # owed reps outlive the ledger
        print("FLOW_REFUSED code=no_session detail=%s" % sid)
        return 2
    if st and st.get('last_applied_tap') == F.tap_key(cb, st['version']):
        print('FLOW_TAP_REPLAY')
        return 0
    if cb['event'] == 'owed':
        import reps_owed
        try:
            return reps_owed.tap(cb)
        except F.FlowError as exc:
            print('FLOW_REFUSED code=%s detail=%s' % (exc.code, exc.detail))
            return 2
    if cb['ver'] != st['version'] and cb['event'] != 'post_start':
        return _replay_tap(cb)
    import inplace_delivery
    if inplace_delivery.expired_flow_action(_state_dir(), data):
        print("FLOW_TAP_REPLAY expired_action")
        return 0
    env = st.get("env") or {}
    if cb['event'] in ('dash_load', 'dash_reps') and st.get('lift') and not st.get('prep'):
        return _dash_tap(sid, st, cb)
    if (cb['event'] == 'gear' and cb['ver'] == st['version']
            and ((st.get('prep') or {}).get('gear_question') or {}).get('items')):
        if cb['arg'] != 'no':
            print('FLOW_REFUSED code=gear_choice_not_pending')
            return 2
        import training_gear
        training_gear.record_list(env['db'], st['prep']['gear_question'],
                                 day=_session_date(env['db'], sid))
        return _resume_gear_prep(sid, st)
    # A hold-timer start reads the saved ledger (or the post-block state), never
    # this refreshed copy: refreshing first only delays the timer (AHLT-112).
    # AHLT-114: the refresh below warms the request's read cache and, for the events
    # in PRE_REFRESH_EVENTS, is read or written around by the branch itself. Every
    # other event reaches `session_flow.step` straight (no write in between), which
    # refreshes before it builds its frame, so a second refresh only repeated that
    # read (0.5-0.9 s a tap, twice in close). The listed events keep it:
    #   warmup_reclass    reads the plan fields it writes (`logs`, kind, `set_choice`)
    #   preparation_skip  writes the skip, then steps; a whole-prep skip drops the
    #                     request's reads, so the step applies the cut (AHLT-115)
    #   fatigue, implement, equipment, add_scope
    #                     write (child process, preference, swap, scope) before they
    #                     continue in this process on the same cache
    if cb['event'] in PRE_REFRESH_EVENTS:
        refresh_prescriptions(st)
    try:
        if cb['event'] == 'hold_start':
            import ui_labels
            with F._Lock(sid):
                st = F.load(sid)
                if cb['ver'] != st['version']:
                    frame = F.stale_tap(sid, st, cb)
                    return _post_replay(sid, frame)
                name = st.get('lift')
                nxt = F.decide(st, name) if name else None
                if not nxt or not ui_labels.prescription_is_hold(F._lift(st, name)):
                    raise F.FlowError('hold_not_pending', str(name))
                if st.get('hold_timer') == [name, nxt['seq']]:
                    return 0
                st['hold_timer'] = [name, nxt['seq']]
                F.save(sid, st)
            # The already-shipped hold carrier owns countdown + completion;
            # flow owns the set card and the between-set rest as usual.
            _step_and_post(sid, 'refresh', {}, env.get('db'), env.get('program'))
            with F._Lock(sid):
                active = F.load(sid)
                active['pending'] = dict(nxt, completion=True)
                F.save(sid, active)
            arm = _script('set-arm')
            payload = arm.build_hold_next_payload(sid, name, nxt['seq'], nxt['reps'],
                                                  env['db'], env['program'])
            result = arm.run_hold_set(payload['cmd'][2:])
            if result:
                with F._Lock(sid):
                    active = F.load(sid)
                    active.pop('hold_timer', None)
                    active['pending'] = None
                    F.save(sid, active)
                _step_and_post(sid, 'refresh', {}, env.get('db'), env.get('program'))
            return result
        if cb['event'] == 'equipment' and st.get('equipment_resolution'):
            question = st['equipment_resolution']
            if cb['arg'] not in dict(question['options']):
                raise F.FlowError('equipment_choice_not_pending', cb['arg'])
            swap_exercise(sid, question['old'], cb['arg'], reason=question.get('reason'),
                          owner_words=question.get('owner_words'))
            return 0
        if cb['event'] == 'add_scope' and cb['arg'] in ('program', 'today'):
            frame = answer_add_scope(sid, cb['arg'])
            if frame is not None:
                post(sid, frame, env.get('db'), env.get('program'), quiet=False)
            return 0
        if cb['event'] == 'implement' and (st.get('prep') or {}).get('implement_question'):
            # Answered on the halo's own prep card: record once, then re-post
            # that same drill with the chosen implement (the only keyboard).
            import implement_preference
            implement_preference.record_implement_preference(env['db'], cb['arg'])
            with F._Lock(sid):
                saved = F.load(sid)
                lift = (saved.get('prep') or {}).get('lift')
                saved['prep'] = None
                F.save(sid, saved)
            prep_owed_card(sid, lift, env['db'], env['program'])
            return 0
        if cb['event'] == 'implement' and st.get('implement_question'):
            import implement_preference
            implement_preference.record_implement_preference(env['db'], cb['arg'])
            move = (_start_move(sid, env['db'], env['program'], st.get('split'))
                    if st['order'] else {})
            frame = F.locked_step(sid, 'implement_choice',
                                  {'choice': cb['arg'], 'start_move': move})
            post(sid, frame, env.get('db'), env.get('program'), quiet=False)
            return 0
        if cb['event'] == 'fatigue' and cb['ver'] == st['version']:
            cmd = [sys.executable, os.path.join(HERE, 'fatigue-brief'), 'pick',
                   '--session', str(sid), '--pick', cb['arg']]
            if env.get('db'):
                cmd += ['--db', env['db']]
            if env.get('program'):
                cmd += ['--program', env['program']]
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if p.returncode:
                print('FLOW_REFUSED code=fatigue_pick_failed detail=%s' % (p.stderr or p.stdout)[-200:])
                return 2
            frame = F.locked_step(sid, 'condition', {'choice': 'show'})
            post(sid, frame, env.get('db'), env.get('program'), quiet=False)
            return 0
        if cb["event"] == "variant" and cb["ver"] == st["version"] and st.get("variant"):
            cmd = [sys.executable, os.path.join(HERE, "exercise-variant"), str(sid),
                   st["variant"], cb["arg"], "--db", env["db"], "--program", env["program"]]
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            print(p.stdout, end="")
            return p.returncode
        if cb["event"] == "preparation_skip" and cb["ver"] == st["version"]:
            import preparation_skip as PS
            kind = cb["arg"]
            if (st.get("prep") or {}).get("primer") and kind == "prep_drill":
                return advance_lift_primer(sid, st, skip=True)
            prep = st.get("prep") or {}
            name = prep.get("lift") or st.get("lift")
            try:
                PS.skip(env["db"], sid, env["program"], kind, name, prep.get("seq"))
            except ValueError as exc:
                raise F.FlowError('preparation_not_planned', str(exc))
            if kind != "warmup" and prep_owed_card(sid, name, env["db"], env["program"]):
                return 0
            frame = F.locked_step(sid, "enter", {"lift": name, "preparation_skipped": True})
            post(sid, frame, env.get("db"), env.get("program"), quiet=False)
            return 0
        if cb['event'] == 'cardio_choice' and cb['ver'] == st['version']:
            cmd = [sys.executable, os.path.join(HERE, 'session-post'), 'cardio-choice',
                   str(sid), '--pick', cb['arg']]
            for key in ('db', 'program'):
                if env.get(key):
                    cmd += ['--' + key, env[key]]
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            print(p.stdout, end='')
            return p.returncode
        if cb['event'] == 'post_start':  # any frame version; gated by block/row status
            key, row = cb['arg'].split(':')
            why = _post_start_stale(st, sid, key, row)
            if why:
                print('FLOW_TAP_STALE post_start=%s' % why)
                return 0
            cmd = [sys.executable, os.path.join(HERE, 'session-post'), 'start', str(sid), key]
            if row != '-':
                cmd += ['--row', row]
            for k in ('db', 'program'):
                if env.get(k):
                    cmd += ['--' + k, env[k]]
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
            print(p.stdout, end='')
            return p.returncode
        if cb['event'] == 'prep_start' and cb['ver'] == st['version'] and st.get('prep'):
            import prep_hold
            return prep_hold.start(sid)
        if cb["event"] == "prep" and cb["ver"] == st["version"] and st.get("prep"):
            return log_prep(sid, st, cb["arg"])
        if (cb['ver'] == st['version'] and cb['event'] in ('enter', 'next_lift')
                and cb['arg'] and env.get('db') and env.get('program')):
            outcome = prep_owed_card(sid, cb['arg'], env['db'], env['program'])
            if outcome is PrepDelivery.UNDELIVERED:
                print('FLOW_REFUSED code=prep_delivery_failed retry=prep-card')
                return 2
            if outcome is not PrepDelivery.NONE:
                print('FLOW_TAP_PREP lift=%s delivery=%s' % (cb['arg'], outcome.value))
                return 0
        if (cb["ver"] == st["version"] and cb["event"] == "warmup_reclass"
                and st.get("lift") and env.get("db")):
            # R2 yes: the DB row moves to the warm-up lane through the verb that
            # owns it (set-reclass -> set-add hooks keep the ledger honest), then
            # the next working set goes heavier.
            name = st["lift"]
            work = [r for r in st["logs"].get(name, []) if r["kind"] == "working"]
            if work:
                seq = work[-1].get("seq") or len(work)
                argv = [sys.executable, os.path.join(HERE, "set-reclass"), str(sid), name,
                        str(seq), "--to", "ramp", "--db", env["db"]]
                if env.get('program'):
                    argv += ['--program', env['program']]
                choice = st.get('set_choice') or {}
                assisted = F._lift(st, name).get('kind') == 'assisted'
                if choice and ((choice['heavier'] < work[-1]['kg']) if assisted
                               else (choice['heavier'] > work[-1]['kg'])):
                    argv += ['--next-weight', str(st['set_choice']['heavier'])]
                p = subprocess.run(argv, capture_output=True, text=True, timeout=180)
                if p.returncode != 0:
                    print("FLOW_REFUSED code=reclass_failed detail=%s" % (p.stderr or p.stdout)[-200:])
                    return 2
                # set-reclass preserves the row id, reconciles the ledger and
                # publishes its final load projection once.
                print(p.stdout, end='')
                return 0
        if cb['event'] in ('reps', 'rir') and not st.get('prep') and st.get('lift'):
            # RIR commits the circled defaults even if reps were never tapped.
            with F._Lock(sid):
                st = F.load(sid)
                if cb['ver'] != st['version']:
                    frame = F.stale_tap(sid, st, cb)
                    return _post_replay(sid, frame)
                nxt = F.decide(st, st['lift'])
                loaded = nxt and (nxt['kg'] or F._lift(st).get('kind') in ('bodyweight', 'assisted'))
                if loaded and ((cb['event'] == 'rir' and not st.get('pending')) or
                               (cb['event'] == 'reps' and F._plain_warmup(F._lift(st), nxt)
                                and not (st.get('pending') or {}).get('owner_typed'))):
                    nxt = F.result_target(st, st['lift'], nxt['kg'])
                    st['pending'] = dict(nxt, reps=int(cb['arg'])) if cb['event'] == 'reps' else dict(nxt)
                    F.save(sid, st)
        if cb['event'] == 'complete':
            F.locked_step(sid, 'tap', dict(ver=cb['ver'], event='complete'))
            st = F.load(sid)
        warmup_reps = (cb['event'] == 'reps' and st.get('pending')
                       and (F._plain_warmup(F._lift(st), st['pending'])
                            or (st['pending'].get('owner_typed')
                                and st['pending']['kind'] == 'warmup')))
        if cb["ver"] == st["version"] and (cb["event"] in ("rir", "complete") or warmup_reps) and st.get("pending"):
            name = st["lift"]
            nxt = F.decide(st, name)
            reps = st["pending"]["reps"]
            pending = st['pending']
            if pending.get('owner_typed') and cb['event'] == 'rir':
                target = F.typed_result_target(st, name, pending['kg'], cb['arg'],
                                               full=bool(pending.get('full_typed')))
                pending = dict(pending, **dict(target, reps=reps))
                with F._Lock(sid):
                    saved = F.load(sid)
                    saved['pending'] = pending
                    F.save(sid, saved)
            nxt = dict(nxt, **{k: pending[k] for k in ('kg', 'kind', 'seq') if k in pending})
            if pending.get('db_seq') is not None:
                seq = pending['db_seq']
            elif nxt['kind'] == 'working':
                seq = nxt['seq']
            else:
                warms = st['plan'][name].get('warmups') or []
                idx = nxt['seq'] - 1
                seq = warms[idx].get('seq', -nxt['seq']) if idx < len(warms) else -nxt['seq']
            rir = '4+' if warmup_reps else cb['arg'] if cb['event'] == 'rir' else None
            # Already-posted flow buttons used value "4" for the label "4+".
            # Typed exact 4 keeps its meaning; both generations of button keep +.
            if rir == '4' and not numeric_reply:
                rir = '4+'
            before_rows = _input_rows(st, sid)
            p = _run_set_add(sid, st, name, seq, reps, nxt["kg"], rir)
            if p.returncode != 0:
                print("FLOW_REFUSED code=set_add_failed detail=%s" % (p.stderr or p.stdout)[-200:])
                return 2
            stored = _input_rows(st, sid)
            expected_rir = None if rir is None else int(str(rir).rstrip('+'))
            matches = [row for row in stored if row[1] == name
                       and _reported_load_matches(st, name, row[3], nxt['kg'])
                       and row[4:6] == (reps, expected_rir)
                       and (row not in before_rows or row[2] == seq)]
            if not matches:
                print('FLOW_REFUSED code=set_not_stored')
                return 2
            with F._Lock(sid):
                saved = F.load(sid)
                _settle_inputs(saved, matches)
                F.save(sid, saved)
            print("FLOW_TAP_LOGGED lift=%s seq=%s" % (name, matches[-1][2]))
            return 0
        if cb['event'] == 'stop':
            _prefetch_watch(sid)
        frame = F.locked_step(sid, "tap", {"ver": cb["ver"], "event": cb["event"], "arg": cb["arg"]})
    except F.FlowError as exc:
        print("FLOW_REFUSED code=%s detail=%s" % (exc.code, exc.detail))
        return 2
    import emit
    receipt = post(sid, frame, env.get("db"), env.get("program"), quiet=False)
    if frame.get('state') == F.S7:
        start_post_blocks(sid)
    elif frame.get('state') == F.S8:
        return finish_stop(sid)
    return 0 if receipt else 0
