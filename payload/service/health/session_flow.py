#!/usr/bin/env python3
"""session_flow.py -- THE ledger of a live workout session (design sections 2-5).

ONE entry (`step`), ONE place that computes the next screen, ONE frame out. The
poster (emit.py) shows frames; nothing else posts a session surface. Every piece
this module calls (cue, rest, implement, live_load) is a pure owner that posts
nothing.

States (design 3.1)
  S1 PLAN  S2 PREP  S3 ENTRY  S4 SET_READY  S5 RESTING  S6 LIFT_DONE
  S7 POST  S8 CLOSED          (S0 IDLE = no flow file)

Events
  flow events   start, enter, set_logged, rest_done, next_lift, undo, tap
  owner intents (accepted in EVERY state S1-S7, design 3.2):
                split_choose, claim, skip_lift, swap_lift, reorder, weight,
                missing, minutes, warmup_reclass, pain, stop, question,
                stack_unknown, stack_photo, stack_pick, correct
  An unknown event is refused with a NAMED code (FlowError.code), never ignored.

Frame (what `step` returns)
  {version, state, lift, table, card:[lines], keyboard:[rows], say_slot:{kind,..},
   timer:{sec,n}|None, facts:[...], repost}
  table -> card -> keyboard is the only order (emit.py). The agent says one line
  at most, and only when say_slot.kind is not "none"; it never restates the table,
  card, weight, cue or next set.

Memory of stated facts (R-T6/R-T7): a weight the owner named sticks for the lift,
a weight the gym lacks never comes back (it is also taught to the venue profile),
the start-weight line is said once per lift and never after the lift's first set.
"""
import copy
import json
import math
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

S1, S2, S3, S4, S5, S6, S7, S8 = ("PLAN", "PREP", "ENTRY", "SET_READY",
                                  "RESTING", "LIFT_DONE", "POST", "CLOSED")
ACTIVE = (S1, S2, S3, S4, S5, S6, S7)

FLOW_EVENTS = ("implement_choice", "variant_ask", "refresh", "start", "condition", "enter",
               "set_logged", "rest_done", "next_lift", "undo", "tap", "prep", "text")
INTENTS = ("split_choose", "claim", "skip_lift", "swap_lift", "swap_prep", "reorder",
           "weight", "missing", "minutes", "warmup_reclass", "pain", "stop",
           "question", "prep_equipment", "stack_unknown", "stack_photo", "fixed_bar_photo", "bar_weight_photo", "stack_pick", "correct", "capture_set",
           "reopen_lift", "reopen_all", "repair", "rack_update", "finish_lift", "select",
           "to_cooldown", "prep_redraw", "reps_ask", "reps_filled")

# Korean and English kg words shared by every typed-weight parser (owner voice).
KG_UNITS = 'kg|킬로그램|키로그램|킬로|키로'
# An owner's end-of-session line ("집갈래", "그만할래", "오늘 여기까지"). The engine
# matches it itself: it closes the session at once -- side steps (post blocks)
# are skipped, unfinished lifts are not marked done, the summary goes out.
END_LINE = re.compile(
    r'(?:집\s*(?:에\s*)?갈\s*(?:래|게)(?:요)?|그만\s*할\s*래(?:요)?'
    r'|오늘(?:은)?\s*여기\s*까지(?:\s*(?:할래|할게|하자))?(?:요)?)\s*[.!~]*', re.U)
# "Let's stretch and go" mid-workout (owner 2026-11-25, AHLT-86): every lift
# still open closes in one step and the cooldown starts. The end-of-session
# lines above keep their own meaning (no cooldown).
STRETCH_LINE = re.compile(
    r"(?:(?:이제\s*)?(?:마무리\s*)?스트레칭\s*(?:하자|할래|할게|하고\s*(?:갈래|갈게|가자|끝낼래))(?:요)?"
    r"|(?:let'?s stretch|i'?ll stretch)(?: and (?:go|leave))?)\s*[.!~]*", re.I)
SKIP_WORDS = re.compile(r'(?:\uac74\ub108\ub6f0\uae30|\uc2a4\ud0b5)[.!]?', re.I)   # typed lift-skip words (owner 2026-11-09)
SAY_NONE, SAY_ANSWER, SAY_LEAD, SAY_NOTICE = "none", "answer", "lead", "notice"
ABANDON_SEC = 12 * 3600
WARMUP_ASK_RIR = 3          # legacy fallback when the target RIR band is unknown
DEFAULT_REST_SEC = 120


class FlowError(Exception):
    def __init__(self, code, detail=""):
        Exception.__init__(self, "%s %s" % (code, detail))
        self.code, self.detail = code, detail


# ---------------------------------------------------------------------------
# copy + state file
# ---------------------------------------------------------------------------
def _t(key, **kw):
    try:
        import ui_labels
        return ui_labels.i18n(key, **kw)
    except Exception:  # noqa: BLE001
        return ""


def _fmt(v):
    import implement
    return implement.fmt(v)


def flow_dir():
    base = (os.environ.get("LIFEKIT_HEALTH_STATE_DIR")
            or os.path.join(HERE, "..", "..", "files", "program"))
    return os.path.join(base, ".flow")


def _path(sid):
    return os.path.join(flow_dir(), "%s.json" % re.sub(r"[^A-Za-z0-9_.-]", "_", str(sid)))


def load(sid, now=None):
    """The session's flow state, or None (S0). A state untouched for 12 h is
    abandoned: dropped, so a new session starts clean."""
    from session_state import guard, identity, matches
    if not guard(sid):
        return None
    try:
        with open(_path(sid), encoding="utf-8") as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        return None
    db = (st.get('env') or {}).get('db')
    if db and (st.get('_session_identity') or identity(db, sid)) and not matches(st, db, sid):
        return None
    if (now or time.time()) - float(st.get("touched", 0)) > ABANDON_SEC:
        try:
            os.remove(_path(sid))
        except OSError:
            pass
        return None
    if ((st.get('facts') or {}).get('prep_loads')
            or isinstance((st.get('prep') or {}).get('primer'), dict)):
        import step_engine
        step_engine.migrate_flow_state(st)   # a dev.16 state resumes on the step engine
    _restore_owed(sid, st)
    return st


def _restore_owed(sid, st):
    """The session's stored owed sets win over the ledger's copy (AHLT-146)."""
    import session_state
    entries = session_state.owed(sid)
    if entries is None:
        return
    st['reps_owed'] = entries
    for name, entry in entries.items():
        if name not in st['plan']:
            st['plan'][name] = dict(entry['plan'])
            st['order'].append(name)


def save(sid, st, now=None):
    from session_state import bind, bound, identity
    db = (st.get('env') or {}).get('db')
    if identity(db, sid):
        bind(db, sid)
        bound(st, db, sid)
    st["touched"] = now or time.time()
    os.makedirs(flow_dir(), exist_ok=True)
    tmp = _path(sid) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh, ensure_ascii=False)
    os.replace(tmp, _path(sid))
    if 'reps_owed' in st:      # a ledger that never owed leaves the record alone
        import reps_owed
        import session_state
        owed = st['reps_owed']
        session_state.write_owed(db, sid, owed, [
            '%s %s' % (_disp(st, n), reps_owed.summary(e)) for n, e in owed.items()])


def lift_closed(sid, lift):
    """True once the lift is finished or skipped in this session's ledger."""
    st = load(sid)
    return bool(st) and lift in st.get("closed", [])


# ---------------------------------------------------------------------------
# plan access
# ---------------------------------------------------------------------------
def _lift(st, name=None):
    name = name or st.get("lift")
    return (st.get("plan") or {}).get(name) or {}


def _unit(st, name=None):
    """'lb' when this lift's stack is a pound stack (AHLT-119), else None.
    Held on the lift entry once known; otherwise read from the per-stack
    store by the lift's registered machine, so a later session on the same
    stack shows lb without being told again."""
    ent = _lift(st, name)
    if ent.get('weight_unit') == 'lb':
        return 'lb'
    import stack_unit
    lat = ent.get('lattice') or {}
    if (lat.get('machine') and not lat.get('observed')
            and stack_unit.adopt_label((st.get('env') or {}).get('db'), lat['machine'],
                                       lat.get('points'))):
        ent['weight_unit'] = 'lb'
        return 'lb'
    if not stack_unit.any_pound():
        return None
    machine = ((ent.get('lattice') or {}).get('machine')
               or (((st.get('facts') or {}).get('stacks') or {}).get(name or st.get('lift')) or {}).get('machine'))
    if not machine:
        try:
            import machine_capture as MC
            hit = MC.machine_for((st.get('env') or {}).get('db'), st.get('sid'), name or st.get('lift'))
            machine = hit[0] if hit else None
        except Exception:  # noqa: BLE001
            machine = None
    unit = stack_unit.unit_of(machine)
    if unit:
        ent['weight_unit'] = unit
    return unit


def _wnum(st, name, kg):
    """The number a button/choice shows for kg: pounds on a pound stack."""
    if _unit(st, name) == 'lb':
        return '%d' % int(round(float(kg) / 0.45359237))
    return _fmt(kg)


def _assisted(st, name=None):
    return _lift(st, name).get("kind") == "assisted"


def _disp(st, name):
    import implement
    ent = _lift(st, name)
    if (ent.get('history_variant') or {}).get('exercise', '').startswith('smith_'):
        # This execution inherits the related smith_machine identity; do not rebuild
        # its approved display into a generic unilateral machine name.
        return ent.get('display') or '스미스 시티드 카프 레이즈'
    import ui_labels
    # The card speaks the user's language; exercise_display defaults to Korean.
    shown = ui_labels.exercise_display(_implement_identity(ent, name), ent.get('display'), slot=ent,
                                       code=ui_labels.lang())
    tempo = ui_labels.prescription_tempo(ent)
    return shown + (' ' + tempo if tempo else '')


def _day(st):
    """The session's date (KST) -- half of the cue memory's key."""
    import datetime
    return (datetime.datetime.utcfromtimestamp(float(st.get("created") or time.time()))
            + datetime.timedelta(hours=9)).date().isoformat()


def _log(st, name):
    return st["logs"].setdefault(name, [])


def _working(st, name):
    return [s for s in _log(st, name) if s["kind"] == "working"]


def _warm(st, name):
    return [s for s in _log(st, name) if s["kind"] == "warmup"]


def typed_match(key, value):
    from pathlib import Path
    patterns = json.loads(Path(__file__).with_name('typed_input_patterns.json').read_text())
    return re.fullmatch(patterns[key], str(value).strip(), re.I)


def typed_leading_set(value):
    """A set-like observation followed by trailing prose is still an owner
    input that was not saved; it must not vanish from the unsaved list."""
    from pathlib import Path
    patterns = json.loads(Path(__file__).with_name('typed_input_patterns.json').read_text())
    raw = str(value).strip()
    return (re.match(patterns['load_reps_rir'], raw, re.I)
            or re.match(patterns['load_reps'], raw, re.I)
            or re.match(patterns['load_reps_words'], raw, re.I))


LOAD_CONFIRM_RATIO = 2.0            # dev.12 (b): typed load > 2x the planned/last load
DUMBBELL_MAX_PER_HAND_KG = 80.0     # dev.12 (b): absolute per-hand dumbbell bound


def implausible_typed_load(st, name, kg):
    """True when a typed load is far outside the lift's plausible range, so it
    waits for the owner's confirmation before it is logged or planned from."""
    if kg is None or not math.isfinite(float(kg)) or float(kg) <= 0:
        return False
    ent = _lift(st, name)
    if ent.get('kind') in ('bodyweight', 'assisted'):
        return False
    if ent.get('kind') == 'dumbbell' and float(kg) > DUMBBELL_MAX_PER_HAND_KG:
        return True
    nxt = decide(st, name) or {}
    first = decide(st, name, working_seq=1) or {}
    card = max([float(v) for v in (ent.get('kg'), first.get('kg')) if v], default=0.0)
    if card > 0 and float(kg) <= card:
        return False                                  # the issued card's own load, even an estimate
    # Yardstick for a working set: the issued card (even an estimate) and recent
    # working logs; warm-up rows are never a yardstick.
    refs = [r.get('kg') for r in _working(st, name)[-3:]] + [card, nxt.get('kg')]
    ref = max([float(v) for v in refs if v], default=0.0)
    return ref > 0 and float(kg) > LOAD_CONFIRM_RATIO * ref


def _lighter_than(st, name, a, b):
    """True when load `a` is the easier (warm-up side) of `a` and `b`. On an
    assisted lift more counterweight is easier (AHLT-94); elsewhere less kg."""
    if _lift(st, name).get('kind') == 'assisted':
        return float(a) > float(b)
    return float(a) < float(b)


def _heavier_rung_ahead(st, name, kg):
    """True when a prescribed ladder warm-up harder than `kg` exists."""
    if kg is None:
        return False
    return any(w.get('kg') is not None and _lighter_than(st, name, kg, w['kg'])
               for w in (_lift(st, name).get('warmups') or []))


def typed_load_below_working(st, name, kg):
    """True when a typed load sits below the lift's working load: a warm-up.

    Every lift kind: a prescribed ladder warm-up heavier than the typed load
    means the typed load is itself a warm-up, whatever the working load says
    (an estimated working load can sit below the ladder's top rung, and a
    calibration ramp's probe rows are ladder rungs too: live 2026-11-16 leg
    curl, probes 22.5..40 kg, "35키로 12회" then "RIR 1"). R-NO-SILENT-REFILE-1116.
    The amended row itself is on the ledger: probes count after one more.
    """
    ent = _lift(st, name)
    if _heavier_rung_ahead(st, name, kg):
        return True
    top = decide(st, name, working_seq=1)
    top_kg = float(top['kg'] or 0)
    return top_kg > 0 and kg is not None and _lighter_than(st, name, kg, top_kg)


def typed_result_target(st, name, kg, rir=None, full=False):
    """Typed observations use the lift's reserve target, never load or reps.

    Without reserve, a prescribed warm-up keeps its row identity. A working
    row waits on the existing RIR controls until reserve arrives.
    """
    ent = _lift(st, name)
    active = decide(st, name)
    # A full typed result (weight, reps and RIR in one message) sent while a
    # prescribed warm-up is the active set is that warm-up's result: the row
    # keeps its ladder place and its RIR; working sets are never touched
    # (R-NO-SILENT-REFILE-1116, owner D5 2026-11-16).
    if full and rir is not None and active and active['kind'] == 'warmup':
        top_kg = decide(st, name, working_seq=1)['kg']
        full = (top_kg > 0 and _lighter_than(st, name, kg, top_kg)  # at/above the working load it is a working set
                or _heavier_rung_ahead(st, name, kg))   # below a rung: still a warm-up
    if (rir is None or full) and active and active['kind'] == 'warmup':
        row = ent['warmups'][active['seq'] - 1]
        return dict(active, kg=float(kg), owner_typed=True,
                    db_seq=row.get('seq', -active['seq']))
    target = ent.get('target_rir')
    if not target:
        import ui_labels
        if active and ui_labels.prescription_is_hold(ent):
            # A timed hold has no RIR: its typed seconds are the next set as served.
            return dict(active, owner_typed=True)
        raise FlowError('missing_rir_target', name)
    upper = max(float(v) for v in target)
    reserve = None if rir is None else float(str(rir).rstrip('+'))
    working = reserve is None or (reserve <= upper and not
        (str(rir).endswith('+') and reserve == upper))
    if active and (active['kind'] == 'working' or reserve is not None and not full):
        # R-NO-SILENT-REFILE-1116: the card served this row as WORKING; an
        # off-band result goes to the set choice, never to the warm-up lane.
        # A measured result at or above the working load, typed over a pending
        # warm-up, is the first working set (owner 2026-10-09: its RIR decides).
        working = True
    seq = max((r.get('seq', 0) for r in _working(st, name)), default=0) + 1
    nxt = dict(decide(st, name, working_seq=seq), kg=float(kg), owner_typed=True,
               kind='working' if working else 'warmup', seq=seq, db_seq=seq)
    if not working:
        from flow_adapter import PREP_SEQ_BASE
        used = [r['seq'] for r in _warm(st, name) if PREP_SEQ_BASE < r.get('seq', 0) <= 0]
        db_seq = min([0] + used) - 1
        nxt.update(seq=len(_warm(st, name)) + 1, db_seq=db_seq)
    return nxt


def _strip_exercise_prefix(raw, code, db=None, names=()):
    """Resolve a spoken prefix through the shared catalog for any exercise."""
    from exercise_catalog import resolve_name
    words = str(raw).strip().split()
    for end in range(len(words) - 1, 0, -1):
        prefix = ' '.join(words[:end])
        if prefix in names or resolve_name(prefix, db) == code:
            return ' '.join(words[end:])
    return str(raw).strip()


def result_target(st, name, kg):
    """Bind a reported load to its set, without recording or skipping anything.

    The working target wins over an unfinished warm-up ladder, including
    legacy calibration rows issued at the working load.
    Otherwise a heavier planned rung keeps its own DB identity even if
    lighter rungs were never performed.
    """
    nxt = decide(st, name)
    if not nxt or nxt['kind'] != 'warmup' or kg is None:
        return nxt
    ent = _lift(st, name)
    rows = ent.get('warmups') or []
    index = nxt['seq'] - 1
    current = rows[index]
    target = dict(nxt, kg=float(kg), db_seq=current.get('seq', -nxt['seq']))
    if ent.get('kind') in ('assisted', 'bodyweight'):
        return target
    # Owner 2026-11-09: a set at (or above) the working weight is a working set.
    working = decide(st, name, working_seq=1)
    if working['kg'] > 0 and float(kg) >= working['kg']:
        return dict(working, kg=float(kg), db_seq=1)
    for i, row in enumerate(rows[index:], index):
        if abs(float(row['kg']) - float(kg)) < 1e-6:
            return dict(target, seq=i + 1, db_seq=row.get('seq', -i - 1))
    if float(kg) > float(current['kg']):
        # An intermediate reported load is its own performed warm-up, not a
        # completion of the lower prescription or the still-owed higher rung.
        used = [row.get('seq', -i) for i, row in enumerate(rows, 1)]
        used += [r['seq'] for r in ent.get('skipped_warmups') or []]
        used += [r['seq'] for r in _warm(st, name) if r.get('seq') is not None]
        return dict(target, db_seq=min([0] + used) - 1)
    return target


def _advance_warmups(st, name, kg=None, working=False, reason='heavier_log'):
    """Close bypassed warm-ups as skipped; only real sets enter the log."""
    ent = _lift(st, name)
    rows = ent.get('warmups') or []
    if not rows or (reason != 'owner_request' and not working
                    and ent.get('kind') == 'bodyweight'):
        return
    logged = _warm(st, name)
    done = {r.get('seq') for r in logged}
    pending, skipped = [], ent.setdefault('skipped_warmups', [])
    for i, row in enumerate(rows, 1):
        seq = row.get('seq', -i)
        if seq in done:
            continue
        # An easier rung than the load just done is bypassed: less kg, or on
        # an assisted lift more assist (AHLT-94, counterweight axis).
        if working or (kg is not None and _lighter_than(st, name, row['kg'], kg)):
            if not any(r['seq'] == seq for r in skipped):
                skipped.append(dict(row, seq=seq, state='skipped', reason=reason))
        else:
            pending.append(row)
    # Keep the count-based cursor's completed prefix, but never manufacture a
    # performed row for a skipped rung. Preserve check metadata on real rows.
    by_seq = {row.get('seq', -i): row for i, row in enumerate(rows, 1)}
    completed = [dict(by_seq.get(r.get('seq')) or {}, kg=r['kg'], reps=r['reps'],
                      seq=r.get('seq')) for r in logged]
    ent['warmups'] = completed + pending
    if working:
        ent['warmups_closed'] = True


def _cap_warmups(st, name):
    """Warm-ups stay below the work set, including the minimum grid point."""
    if not name or name in st['closed'] or name not in st['plan'] or _working(st, name):
        return
    ent = _lift(st, name)
    import load_space
    if (ent.get('kind') not in ('barbell', 'dumbbell', 'stack')
            and not load_space.coarse_plate_machine((st.get('env') or {}).get('db'), name, dict(ent, name=name))):
        return
    rows = ent.get('warmups') or []
    done = len(_warm(st, name))
    if done >= len(rows):
        return
    kg = float((decide(st, name, working_seq=1) or {}).get('kg') or 0)
    if kg <= 0:
        return
    # An unmeasured lever's one-point grid is not a minimum: its warm-ups stay.
    floor = 0 if ent.get('unmeasured_plate_grid') else min(_grid(st, name, kg) or [kg])
    pending = rows[done:]
    keep = [] if kg <= floor + 1e-9 else [r for r in pending if float(r['kg']) < kg - 1e-9]
    if len(keep) != len(pending):
        ent['warmups'] = rows[:done] + keep


def _edit_next_warmup(st, name, kg):
    """Owner-set load for the next pending warm-up row only (owner 2026-11-16
    "next warm-up 60"). Later pending rungs are re-planned above it on the
    shared barbell ramp, so the ladder stays monotonic below the work set.
    Returns False when no warm-up is pending."""
    ent = _lift(st, name)
    rows = list(ent.get('warmups') or [])
    done = len(_warm(st, name))
    if _working(st, name) or done >= len(rows):
        return False
    work = float((decide(st, name, working_seq=1) or {}).get('kg') or 0)
    kg = float(kg)
    if not math.isfinite(kg) or kg <= 0 or (work and kg >= work - 1e-9):
        raise FlowError('warmup_load_invalid', '%s >= work %s' % (kg, work))
    seq = rows[done].get('seq', -(done + 1))
    edited = dict(rows[done], kg=kg, seq=seq, owner_set=True)
    later = [r for r in rows[done + 1:] if float(r['kg']) > kg + 1e-9]
    bar = float(ent.get('bar_kg') or ent.get('base') or 0)
    if ent.get('kind') == 'barbell' and work and bar and kg >= bar:
        import light_load
        db = (st.get('env') or {}).get('db')
        plates = light_load.plate_inventory(db, st.get('sid'), ent.get('lattice'))
        rungs = light_load.barbell_ramp(work, bar, plates, _grid(st, name, work), start=kg)[1:]
        later = [dict(kg=w, reps=0) for w in rungs]
    elif work and kg < work and ent.get('kind') != 'barbell':
        import implement
        import load_space
        db = (st.get('env') or {}).get('db')
        slot = dict(ent, name=name)
        if load_space.coarse_plate_machine(db, name, slot):
            rungs = load_space.space(db, st.get('sid'), name, slot).ramp_from(work, kg)
            later = [dict(kg=w, reps=0) for w in rungs if w > kg + 1e-9]
    for i, row in enumerate(later, 1):
        row['seq'] = seq - i
    pending = [edited] + later
    try:
        import flow_adapter
        table = flow_adapter._script('set-table')
        full = rows[:done] + pending
        taper = table.ramp_taper_reps(
            [dict(weight_kg=float(r['kg']), label='bw' if r.get('seq') == 0 else 'r1') for r in full],
            work, ent.get('reps'))
        for row, reps in zip(pending, taper[done:]):
            row['reps'] = int(reps)
    except Exception:  # noqa: BLE001 -- keep the rows' own reps
        for row in later:
            row['reps'] = row.get('reps') or int(edited.get('reps') or 5)
    ent['warmups'] = rows[:done] + pending
    ent['ramp_managed'] = True
    selected = st.get('selected_load') or {}
    if selected.get('lift') == name and selected.get('kind') == 'warmup':
        st.pop('selected_load', None)
    return True


def _remaining_order(st):
    return [n for n in st["order"] if n not in st["closed"]]


def _next_lift_name(st):
    rest = [n for n in _remaining_order(st) if n != st.get("lift")]
    return rest[0] if rest else None


# ---------------------------------------------------------------------------
# the load: ONE decider (facts + grid + guard)
# ---------------------------------------------------------------------------
def _grid(st, name, center=None):
    """Settable weights for the lift: the dumbbell rack is the venue's (learned
    set > learned step > default, minus gaps -- implement.venue_dumbbell_points);
    stack points use rx-calc's shared reader; other implements use their step,
    minus learned gaps."""
    import load_space
    import implement
    ent = _lift(st, name)
    kind = ent.get("kind")
    if ent.get('unmeasured_plate_grid'):
        return [float(center)] if center and center > 0 else []
    gaps = set(st["facts"]["gaps"].get(name, []))
    if kind == implement.DUMBBELL:
        pts = implement.venue_dumbbell_points(db_path=(st.get("env") or {}).get("db"),
                                               session_id=st.get("sid"))
    else:
        pts = load_space.flow_points(ent, kind == implement.BARBELL, center, gaps)
    if _unit(st, name) == 'lb':             # a step grid lands on stored values
        import stack_unit
        pts = sorted({stack_unit.grid_point(p) for p in pts})
    return [p for p in pts if p not in gaps] or pts


def _snap(st, name, kg, prefer="up"):
    pts = _grid(st, name, kg)
    if not pts:     # a fixed rack whose weights are unknown: the start offer stands (AHLT-177)
        return kg
    import load_space
    return load_space.nearest_point(kg, pts, 'lighter' if prefer == "down" else 'heavier')


def decide(st, name, working_seq=None):
    """The next set of `name`: {kind, kg, reps, display, seq} or None when the
    lift has ended -- no load line is ever composed after that (R-E9/R-L1)."""
    import implement
    if name in st["closed"]:
        return None
    ent = _lift(st, name)
    kind = ent.get("kind")
    warm_done = len(_warm(st, name))
    warms = ent.get("warmups") or []
    if working_seq is None and warm_done < len(warms) and not _working(st, name):
        w = warms[warm_done]
        kg, reps, sk = float(w["kg"]), int(w.get("reps") or 5), "warmup"
        seq = warm_done + 1
    else:
        sk, seq = "working", working_seq or max((r.get('seq', i) for i, r in enumerate(_working(st, name), 1)), default=0) + 1
        target = (ent.get("targets") or {}).get(str(seq))
        stated = st["facts"]["weights"].get(name)
        ov = ent.get('projection_override') or {}
        import rep_targets
        adapted = rep_targets.adaptation(ent, seq)
        if adapted and (ov.get('observed_capacity') or ov.get('capacity_from_seq')):
            stated = None  # a prior observation cannot replace this set's prescription
        if (stated is None and kind == implement.ASSISTED and not ent.get('kg')
                and not (target and target[0])):
            # Legacy ledgers keep the owner's counterweight outside the
            # zero-load program slot, before the first set has any facts.
            stated = ent.get('external_weight')
            if stated is None:
                stated = (ent.get('projection_override') or {}).get('weight_kg')
        kg = float(stated if stated is not None else ent.get("kg") or 0)
        reps = int(ent.get("reps") or 8)
        adj = ent.get("preparation_adaptation") or {}
        if seq in adj.get("set_seqs", []):
            if stated is None:
                kg = float(adj.get("weight_kg") or kg)
            reps = int(adj.get("target_reps") or reps)
        if target is not None:
            # A target built before the start estimate existed has no load:
            # the lift's own start stands, never 0 (AHLT-94 r3).
            kg = float(stated if stated is not None else
                       (target[0] if target[0] is not None else kg))
            reps = int(target[1] or reps)
        if (target is None and stated is None and seq not in adj.get("set_seqs", []) and kg
                and kind not in (implement.ASSISTED, implement.BODYWEIGHT)):
            kg = _snap(st, name, kg, "down")        # the prescription lands on THIS gym's grid
    no_heavier = False
    selected = st.get('selected_load') or {}
    if (working_seq is None and selected.get('lift') == name
            and selected.get('kind') == sk and selected.get('seq') == seq):
        kg = selected['kg']
    elif sk == "working":
        ov = ent.get("projection_override") or {}
        if (not adapted and ov.get("observed_capacity")
                and seq >= int(ov.get("capacity_from_seq") or 1)):
            import flow_adapter
            import live_load
            ov = live_load.capacity_override(flow_adapter._script("rx-calc"), ent, ov,
                                             points=_grid(st, name, kg))
            if ("no_heavier" in ov and ov.get("weight_kg") is not None
                    and ov.get("reps") is not None):
                kg, reps = float(ov["weight_kg"]), int(ov["reps"])
                no_heavier = ov["no_heavier"]
    if ent.get('unmeasured_plate_grid'):
        no_heavier = False  # an unknown increment is not a measured maximum
    import rep_targets
    rep_slot = rep_targets.for_set(ent, seq) if sk == 'working' else ent
    rr = rep_targets.band(rep_slot, reps) if sk == 'working' else [reps, reps]
    if sk == 'working':
        # An accepted keep choice serves its own band. Code projections still
        # stay inside the plan band when no owner choice is active.
        reps = rep_targets.clamp(rep_slot, reps)
    # A registered assist stack is just as discrete as every other pin stack.
    # Keep its counterweight positive internally, but snap every source of a
    # prescription (base, warm-up, target, adaptation, or selected override)
    # before any table/card surface can render it.  _snap preserves the shared
    # nearest-point convention: ties go to the larger pin value.
    lattice = ent.get('lattice') or {}
    registered_stack = kind == implement.STACK and (lattice.get('type') == 'points' or lattice.get('machine'))
    if kg and not st.get('selected_load') and not (st.get('pending') or {}).get('reps') and (kind in (implement.ASSISTED, implement.DUMBBELL) or registered_stack):
        kg = _snap(st, name, kg)
    if kind in (implement.ASSISTED, implement.BODYWEIGHT):
        shown = implement.wt_text(kind, kg if kg else None, _unit(st, name))
    elif kg:
        shown = implement.display(kind, kg, unit=_unit(st, name), exercise=_implement_identity(ent, name), bar_kg=ent.get('bar_kg'), loading_method=ent.get('loading_method'), mass_unknown=ent.get('bar_mass_unknown', False))
    else:
        shown = _t("health.flow.wt_open")       # no weight on file: never a made-up "0kg"
    return {"kind": sk, "kg": kg, "reps": reps, "rep_range": list(rr),
            "display": shown, "seq": seq,
            "no_heavier": no_heavier,
            "wt_plain": (_t("health.flow.btn.weight", kg=_fmt(kg)) if _unit(st, name) != 'lb' else _wnum(st, name, kg) + 'lb') if kg else shown}


def _implement_identity(ent, name):
    from movement_semantics import get
    identity = ent.get('cue_name') or name
    from exercise_identity import resolve
    return identity if resolve(identity).get('equipment') else None


def _rest_sec(st, name):
    return int(_lift(st, name).get("rest_sec") or DEFAULT_REST_SEC)


# ---------------------------------------------------------------------------
# rendering: table, keyboard, cards
# ---------------------------------------------------------------------------
COMMIT_TAPS = frozenset((
    'rir', 'complete', 'prep', 'prep_start', 'post_start', 'preparation_skip',
    'enter', 'next_lift', 'condition', 'fatigue', 'gear', 'plates', 'implement', 'variant',
    'increase', 'swap_program', 'swap_today', 'add_scope', 'load_change', 'dash_load', 'dash_reps',
    'warmup_reclass', 'keep_working', 'stop', 'swap_lift', 'cardio_choice',
    'resume_skipped', 'continue_planned', 'bar_weight_unknown',
    'bar_kind', 'bar_kind_unknown', 'fixed_bar_weights_unknown',
))


def _cb(sid, st, event, arg="", frame_version=None, commit=None):
    version = st["version"] + 1 if frame_version is None else frame_version
    data = "flow|%s|%s|%s|%s" % (sid, version, event, arg)
    is_commit = event in COMMIT_TAPS if commit is None else commit
    # `|c` locks the WHOLE keyboard at the bridge until our card edit arrives;
    # `|p` replaces only the tapped row. Every set-card tap (weight, reps, RIR)
    # is `|c`: nothing can interleave (owner 2026-11-23 07:59). Only the RIR tap
    # (or a plain warm-up's reps) writes a row.
    data += '|c' if is_commit else '|p'
    # Never truncate a routing key or its transport flag (Telegram counts bytes).
    if len(data.encode('utf-8')) > 64:
        raise FlowError('callback_too_long', event)
    return data


def _quote(lines):
    """A cue's lines as ONE blockquote under the card's title line (owner
    2026-10-13 06:44): every line, so the quote reads as a single block."""
    return ["> %s" % ln for ln in lines if ln]


TIP_MILESTONES = (30,)      # owner 2026-10-29: tip rides the 30s marker


def _attach_tip(sid, st, tip, seq, rest_sec):
    """An unconsumed tip rides the 30s marker, or rest-done for rests <=30s.

    The later approved post-set card may consume it first (21-FINAL).
    """
    lines = [ln for ln in (tip or {}).get("lines", [])[:1] if ln]
    avail = [m for m in TIP_MILESTONES if m < int(rest_sec or 0)]
    if not lines:
        return
    if not avail:                  # rest <= 30s: no marker exists; rest-done carries it
        st["rest"]["tip"] = {"text": "\n".join(lines), "at": "done", "sent": False}
        return
    st["rest"]["tip"] = {"text": "\n".join(lines), "at": 30, "sent": False}


def tip_line(text):
    """Plain `팁: <tip>` line (marker second line, rest-done line)."""
    return _t("health.flow.tip_line", tip=text)


def take_done_tip(st, raw=False):
    """The rest-DONE `팁:` line for a rest with no 60/30s marker, once, or None."""
    tip = (st.get("rest") or {}).get("tip")
    if not tip or tip.get("sent") or tip.get("at") != "done":
        return None
    tip["sent"] = True
    return tip["text"] if raw else tip_line(tip["text"])


def take_tip(st, milestone):
    """The tip text to append to the rest milestone message `milestone`
    ("⏱ N초 전 ..."), once, or None. Legacy unsent 60s assignments also wait
    for the 30s marker."""
    tip = (st.get("rest") or {}).get("tip")
    m = re.match(r"\s*\u23f1\s*(\d+)\ucd08 \uc804", milestone or "")
    if not tip or tip.get("sent") or not m:
        return None
    n = int(m.group(1))
    if n == 30 and tip["at"] in (30, 60):
        return tip_line(tip["text"])
    return None


def _btn(text, data):
    return {"text": text, "callback_data": data}


def hold_button(text, data, seconds):
    """A hold-timer start button: while its tap is handled it reads as the timer
    starting, with the hold's own seconds, never the generic waiting wording."""
    import inplace_delivery as D
    button = _btn(text, data)
    if D.WAITING_FIELD:
        button[D.WAITING_FIELD] = _t('health.hold.btn.waiting', sec=int(seconds))
    return button


# The frame carries a slot, not a table: set-table is the ONE table builder and
# flow_adapter.post fills the slot with its render (drops it when that fails).
TABLE_SLOT = "\u2063table"


def _weight_row(sid, st, name, nxt, window=None):
    """Q1 (owner 2026-10-09): the weight the engine chose, circled, among its
    neighbours on this gym's grid. One tap overrides it (event `weight`)."""
    if not nxt or _lift(st, name).get("kind") == "bodyweight":
        return []
    import implement
    assisted = _lift(st, name).get("kind") == implement.ASSISTED
    kg = nxt["kg"]
    pts = _grid(st, name, kg)
    if nxt.get('kind') == 'warmup' and _lift(st, name).get('kind') == implement.BARBELL:
        import load_policy
        coarse = load_policy.rules()['check']['easy_barbell_step_kg']
        pts = [p for p in pts if abs(p / coarse - round(p / coarse)) < 1e-9]
    if not kg:
        # Item 19 (owner 2026-11-01, the button wall): no estimate means no
        # basis, and a rack of every grid point is not one. The family estimate
        # (swap_recommendation.estimate_family) supplies the centre when there
        # is any basis; without one the weight is typed, never a button wall.
        return []
    if _lift(st, name).get('unmeasured_plate_grid'):
        # The lever's sled and step are unknown, but plates still go on in
        # pairs: offer one pair down and up of 2.5 kg a side (AHLT-80).
        pts = sorted({p for p in (kg - 5, kg, kg + 5) if p > 0})
    if kg not in pts:
        pts = sorted(pts + [kg])
    i = pts.index(kg)
    # At a grid edge (an always-estimate start on the grid minimum, owner
    # 2026-11-01) the row still shows three buttons: the window slides inward.
    first = max(0, min(i - 1, len(pts) - 3))
    near = list(window) if window and kg in window else pts[first:first + 3]
    if _lift(st, name).get('stack_pending'):
        # Unregistered pins: neighbours would invent a grid (owner
        # 2026-11-16 07:48, 45/50/55 on a 5/15/25 stack). Offer the estimate.
        near = [kg]
    def label(p):
        if assisted:
            return ('● ' if p == kg else '') + (_wnum(st, name, p) + 'lb' if _unit(st, name) == 'lb' else _fmt(p) + 'kg')
        plain = (_wnum(st, name, p) + 'lb' if _unit(st, name) == 'lb'
                 else _t("health.flow.btn.weight", kg=_fmt(p)))
        return ("●" + plain) if p == kg else plain
    return [[_btn(label(p),
                  _cb(sid, st, "weight", _fmt(p), commit=True)) for p in near]]


def _set_keyboard(sid, st, name, nxt, window=None):
    if not nxt:
        return []
    import ui_labels
    if ui_labels.prescription_is_hold(_lift(st, name)):
        if st.get('hold_timer') == [name, nxt['seq']]:
            return []
        return [[hold_button(_set_prompt(_lift(st, name), nxt, (st.get('env') or {}).get('db')),
                             _cb(sid, st, 'hold_start'), nxt['reps'])]]
    if st.get('set_choice'):
        return _choice_keyboard(sid, st)
    if not _has_load(st, name, nxt):
        return _weight_row(sid, st, name, nxt)
    rows = _weight_row(sid, st, name, nxt, window) + _reps_keyboard(sid, st, nxt)
    # Warm-ups commit on reps at RIR 4+; only a working row asks RIR.
    if _plain_warmup(_lift(st, name), nxt):
        return rows
    return rows + _rir_keyboard(sid, st)


def _reps_window(st, nxt):
    """The five reps the card's reps row shows."""
    return [int(b['callback_data'].split('|')[4])
            for b in _reps_keyboard('-', st, nxt)[0]]


def _next_target_reps(nxt):
    """The count preselected inside the next card's served rep band."""
    return int(nxt['reps'])


def _reps_keyboard(sid, st, nxt):
    import rep_targets
    reps = _next_target_reps(nxt)
    # Owner 2026-11-11 06:02: center all five consecutive buttons on ●,
    # independently of the prescription band; slide upward only below 1.
    selected = int((st.get('pending') or {}).get('reps', reps))
    window = rep_targets.button_window(selected)
    buttons = [_btn(('● ' if r == selected else '')
                    + _t('health.flow.btn.reps', n=r),
                    _cb(sid, st, 'reps', str(r), commit=True)) for r in window]
    return [buttons]


def _reasoned(c):
    """AHLT-84 / owner 2026-11-26 13:37: a rep/RIR raise or lower ask states
    its reason. Assisted loads, holds and band-less lifts keep their copy."""
    return bool(c.get('reason'))


def _choice_ask(st):
    c = st['set_choice']
    if _reasoned(c):
        why = c['reason']
        down = c['next_kg'] < c['kg']
        return '%s\n%s' % (
            _t('health.flow.choice.why_target', reps=why['reps'], rir=why['rir'],
               done_reps=why['done_reps'], done_rir=why['done_rir']),
            _t('health.flow.choice.why_' + ('down' if down else 'up'),
               kg=_choice_kg(st, c['next_kg'])))
    if c.get('first_easy'):
        return _t('health.flow.choice.first_easy')
    if c.get('direction', 'up') == 'up':
        return _t('health.flow.choice.ask_up')
    return _t('health.flow.choice.ask_' + c.get('direction', 'up'),
              a=c.get('more_lo', c['reps']), b=c.get('more_hi', c['reps']))


def _choice_kg(st, kg):
    """A choice button's load: assist keeps its minus display (-25 -> '-25')."""
    return ('-' + _fmt(kg)) if _assisted(st) else _fmt(kg)


def _choice_keyboard(sid, st):
    """Owner #16 order: keep / working + change / warm-up + change."""
    c = st['set_choice']
    change = 'lighter' if c.get('direction') == 'down' else 'heavier'
    next_kg = _choice_kg(st, c['next_kg'] if 'next_kg' in c else c['heavier'])
    n = len(_working(st, st['lift']))
    if _reasoned(c):
        way = 'down' if c['next_kg'] < c['kg'] else 'up'
        rows = [[_btn(_t('health.flow.choice.btn_' + way, kg=next_kg),
                      _cb(sid, st, 'load_change'))],
                [_btn(_t('health.flow.choice.btn_keep', kg=_choice_kg(st, c['kg'])),
                      _cb(sid, st, 'keep_working'))]]
        if way == 'up' and n == 1:
            # Owner 13:37: only set 1 offers to re-file it as a warm-up.
            rows.append([_btn(_t('health.flow.choice.btn_warmup_up', kg=next_kg),
                              _cb(sid, st, 'warmup_reclass'))])
        return rows
    keep = [_btn(_t('health.flow.choice.more', kg=_choice_kg(st, c['kg']),
                    n=n,
                    reps=_prescription_reps(st, st['lift']),
                    rir=_prescription_rir(st, st['lift'])), _cb(sid, st, 'keep_working'))]
    if change == 'lighter':
        # A too-hard set is never re-filed as a warm-up: keep or step down.
        return [keep, [_btn(_t('health.flow.choice.lighter', kg=next_kg),
                            _cb(sid, st, 'load_change'))]]
    if c.get('first_easy'):
        return [keep, [_btn(_t('health.flow.choice.heavier', kg=next_kg),
                            _cb(sid, st, 'warmup_reclass'))]]
    return [keep,
            [_btn(_t('health.flow.choice.working_change_heavier', kg=next_kg, n=n),
                  _cb(sid, st, 'load_change'))],
            [_btn(_t('health.flow.choice.heavier', kg=next_kg),
                  _cb(sid, st, 'warmup_reclass'))]]


def _rir_db(st):
    return (st.get("env") or {}).get("db")


def _rir_keyboard(sid, st):
    """Owner 2026-10-30: the working row is RIR 0 through RIR 4+."""
    import ui_labels
    buttons = [_btn(label,
                    _cb(sid, st, 'rir', '4+' if v == '4' else v))
               for label, v in ui_labels.rir_buttons(_rir_db(st))]
    return [buttons]


def _rir_ask(sid, st):
    """THE RIR ask (health.rir.ask.rir, owner 2026-10-11) + the explainer for
    the owner's first sessions -- ui_labels.rir_ask_text, one copy for every path."""
    import ui_labels
    return ui_labels.rir_ask_text(_rir_db(st), os.path.dirname(flow_dir()), sid)


def _rir_shown(st, rir, lower_bound=False):
    import ui_labels
    return "-" if rir is None else ui_labels.rir_value(
        ui_labels.observed_rir(dict(rir=rir, rir_is_lower_bound=lower_bound)), _rir_db(st))


def _target_band(st, name, s=None):
    """The served numbered rep target and the lift's RIR band."""
    ent = _lift(st, name)
    tr = ent.get("target_rir") or []
    target = (s or {}).get("target_reps")
    if target is None:
        nxt = decide(st, name, working_seq=int((s or {}).get("seq") or len(_working(st, name)) or 1))
        target = nxt["reps"] if nxt else ent.get("reps")
    import rep_targets
    rr = (s or {}).get('target_rep_range') or rep_targets.band(ent, target)
    try:
        lo, hi = int(rr[0]), int(rr[-1])
        rlo, rhi = int(tr[0]), int(tr[-1])
    except (TypeError, ValueError, IndexError):
        return None
    return (lo, hi), (rlo, rhi)


def effort_verdict(st, name, s):
    """How one logged working set compares with the target, reps AND RIR
    together (owner 2026-10-19 R10: 33 x 20 @RIR 3 against 15 @RIR 0-1 is far
    easier than the RIR alone says). None without a RIR or a target."""
    if s.get("kind") != "working" or s.get("rir") is None:
        return None
    band = _target_band(st, name, s)
    if band is None:
        return None
    (lo, hi), (_rlo, rhi) = band
    capacity = int(s['reps']) + int(s['rir'])
    low, high = lo + _rlo, hi + rhi
    if low <= capacity <= high:
        return 'on'
    if capacity < low:
        return 'harder'
    return 'much_easier' if capacity - high >= 5 else 'easier'


def _goal_text(st, name, s):
    (lo, hi), (rlo, rhi) = _target_band(st, name, s)
    goal = (_t("health.flow.goal_range", lo=lo, hi=hi) if lo != hi
            else _t("health.flow.goal_one", n=lo))
    rir = "%d-%d" % (rlo, rhi) if rlo != rhi else "%d" % rlo
    return goal, rir


def _effort_line(st, name, s):
    """The reply states reps AND RIR against the target (R10)."""
    verdict = effort_verdict(st, name, s)
    if verdict is None:
        return None
    goal, rir_t = _goal_text(st, name, s)
    import ui_labels
    shown = _rir_shown(st, s.get("rir"), s.get("rir_is_lower_bound"))
    return _t("health.flow.effort." + verdict, reps=int(s["reps"]),
              rir=shown, p="은" if ui_labels._has_final(shown) else "는",
              goal=goal, rt=rir_t)


def _pace(st, name, s, nxt):
    """R12: one coherent way to reach the target at the SAME weight after an
    easier-than-target set -- more reps, or a slower tempo -- never "reps + push
    to RIR 0-1". None when the weight changes or the set was not easier."""
    verdict = effort_verdict(st, name, s)
    if (verdict not in ("easier", "much_easier") or not nxt
            or nxt["kind"] != "working" or abs(nxt["kg"] - float(s["kg"])) > 1e-6):
        return None
    (lo, hi), (rlo, rhi) = _target_band(st, name)
    if lo + rlo <= int(s['reps']) + int(s['rir']) <= hi + rhi:
        return None  # the next served band is already achieved; no extra push
    top = hi
    spare_lo, spare_hi = int(s["rir"]) - rhi, int(s["rir"]) - rlo
    a, b = int(s["reps"]) + max(spare_lo, 1), int(s["reps"]) + max(spare_hi, 1)
    if a <= top:
        b = min(b, top)
        return _t("health.flow.pace.reps", a=a, b=b) if a != b else \
            _t("health.flow.pace.reps_one", n=a)
    return _t("health.flow.pace.tempo", n=top)


def _next_line(st, name, rest=True):
    nxt = decide(st, name)
    if not nxt:
        return None
    from rest import fmt_sec
    tail = _t("health.flow.next_rest", rest=fmt_sec(_rest_sec(st, name))) if rest else ""
    if nxt["kind"] != "working":
        # R4: the card follows the table's FIRST UNLOGGED row, set-up and ramp
        # rows included -- never the working weight while a ramp row is owed.
        # The line names the kind (warm-up) and never borrows working RIR/rest.
        line = _t('health.flow.next_warm', wt=nxt['display'], reps=nxt['reps'])
    else:
        line = _t('health.flow.next', lift=_disp(st, name), wt=_prescription_weight(st, name, nxt),
                  reps=_prescription_reps(st, name, nxt), rir=_prescription_rir(st, name), rest=tail)
    line = '**%s**' % line
    if nxt.get("no_heavier"):
        line += "\n" + _t("health.live.next.no_heavier")
    delta = _plate_line(st, name, nxt)
    return (delta + '\n' if delta else '') + line


def _plate_line(st, name, nxt):
    if _lift(st, name).get('bar_mass_unknown') or _lift(st, name).get('loading_method') == 'fixed':
        return ''
    if not nxt or _lift(st, name).get('kind') != 'barbell' or not st.get('env', {}).get('db'):
        return ''
    import flow_adapter as A
    rows = _log(st, name)
    import implement
    bar = _lift(st, name).get('bar_kg')
    previous = rows[-1]['kg'] if rows else (bar if bar is not None else implement.BAR_KG)
    return A._script('set-arm').plate_cue_line(st['env']['db'], name, nxt['kg'],
                                              'standard', prev_weight=previous, bar_kg=bar)


def _rep_slot(st, name, nxt):
    """The units of the lift with the exact band served by this decision."""
    import rep_targets
    ent = _lift(st, name)
    rr = nxt.get('rep_range') or (rep_targets.band(ent, nxt['reps'])
                                 if nxt.get('kind') == 'working'
                                 else [nxt['reps'], nxt['reps']])
    return dict(ent, rep_range=rr, owner_rep_range=None)


def _prescription_reps(st, name, nxt=None):
    import ui_labels
    ent = _lift(st, name)
    nxt = nxt or decide(st, name)
    text = (ui_labels.prescription_reps(_rep_slot(st, name, nxt), nxt['reps'])
            if nxt else ui_labels.prescription_reps(ent, ent.get('reps')))
    if ent.get('last_set_max') and (not nxt or nxt.get('kind') == 'working'):
        text += ' \u00b7 ' + _t('health.progression.last_set_max')
    return text


def _prescription_weight(st, name, nxt):
    # Keep plate/per-hand/assist units; a pin's prescription is simply its kg.
    return nxt['wt_plain'] if _lift(st, name).get('kind') == 'stack' else nxt['display']


def _prescription_rir(st, name):
    import ui_labels
    ent = _lift(st, name)
    if ui_labels.prescription_is_hold(ent):
        return ''
    return ui_labels.prescription_rir(ent.get('target_rir') or [_target_rir_text(st, name)],
                                      (st.get('env') or {}).get('db'))


def _target_rir_text(st, name):
    import live_load
    tr = _lift(st, name).get('target_rir') or [live_load.rules()['band']['rir_default']]
    return str(tr[0]) if tr[0] == tr[-1] else '%s-%s' % (tr[0], tr[-1])


def _target_effort_text(st, name):
    import ui_labels
    db = (st.get('env') or {}).get('db')
    value = _target_rir_text(st, name)
    return ('RIR ' + value if ui_labels.rir_mode(db) == 'rir'
            else ui_labels.rir_value(value, db))


def _record_line(st, name, s, seq):
    import implement
    ent = _lift(st, name)
    kind = ent.get("kind")
    import stack_unit
    s = dict(s, kg=stack_unit.shown_kg(st.get('sid'), name, s["kg"]))
    shown = (implement.wt_text(kind, s["kg"] if s["kg"] else None)
             if kind in ("assisted", "bodyweight") else
             implement.display(kind, s["kg"], exercise=_implement_identity(ent, name), bar_kg=ent.get('bar_kg'), loading_method=ent.get('loading_method'), mass_unknown=ent.get('bar_mass_unknown', False)) if s["kg"] else _t("health.flow.wt_open"))
    if s["kind"] == "warmup":
        return _t("health.flow.record_warmup", lift=_disp(st, name), wt=shown, reps=s["reps"])
    return _t("health.flow.record", lift=_disp(st, name), set=seq, wt=shown,
              reps=s["reps"], rir=_rir_shown(st, s.get("rir"), s.get("rir_is_lower_bound")))


# ---------------------------------------------------------------------------
# frame assembly
# ---------------------------------------------------------------------------
def _carried_rows(st, name, targets):
    """The open working set may carry a load that is not the program's pick: a
    set waiting for its RIR across a stack re-read, or a typed weight. Its row
    reads that load, as its card does, and the later rows read what the
    program prescribes once it is logged: `_log` keeps such a load for them
    (AHLT-128)."""
    pending, chosen = st.get('pending') or {}, st.get('selected_load') or {}
    if not pending and chosen.get('lift') != name:
        return
    nxt = decide(st, name) or {}
    seq = nxt.get('seq')
    if nxt.get('kind') != 'working' or str(seq) not in targets:
        return
    if abs(nxt['kg'] - decide(st, name, working_seq=seq)['kg']) < 1e-6:
        return
    targets[str(seq)] = nxt
    logged = dict(st, pending=None, selected_load=None, facts=dict(
        st['facts'], weights=dict(st['facts']['weights'], **{name: nxt['kg']})))
    for n in targets:
        if int(n) > seq:
            targets[n] = decide(logged, name, working_seq=int(n)) or {}


def table_projection(st, name):
    """Shared table inputs, including the conservative first-record guide."""
    targets = {str(n): (decide(st, name, working_seq=n) or {})
               for n in range(1, int(_lift(st, name).get('sets') or 0) + 1)}
    if st.get('lift') == name:
        _carried_rows(st, name, targets)
    proj = json.loads(json.dumps(dict(entry=_lift(st, name), logs=_log(st, name), targets=targets)))
    sel = st.get('selected_load') or {}
    rows = proj['entry'].get('warmups') or []
    done = len(_warm(st, name))
    if sel.get('lift') == name and sel.get('kind') == 'warmup' and done < len(rows) and not _working(st, name):
        # The owner's load on the issued warm-up row is the row the table shows
        # (AHLT-150: the card said 40 while the table kept the planned 25).
        rows[done] = dict(rows[done], kg=float(sel['kg']))
    return proj


_SKIP_LABEL = re.compile(u"\uac74\ub108|\uc2a4\ud0b5|skip", re.IGNORECASE)


def _guard_prep_skip(st, keyboard):
    """R-SKIP1: decided by what the card is (the ledger holds a prep card:
    mat prep, lift primer, warm-up or any future one), never by which builder
    made it. Skip is chat-only, so no button may route to or be labelled a skip."""
    if st.get('state') != S2 or not st.get('prep'):
        return
    for row in keyboard or []:
        for b in row:
            if ('|preparation_skip|' in b.get('callback_data', '')
                    or _SKIP_LABEL.search(b.get('text', ''))):
                raise FlowError('prep_skip_button', 'preparation cards carry no skip button (R-SKIP1)')


def _frame(sid, st, card, keyboard=None, say=None, timer=None, table_for=None,
           facts=None, repost=False):
    """Bump the version and build the frame. The ledger is saved by the caller
    (step) after this returns, so a frame is never emitted for an unsaved state."""
    _guard_prep_skip(st, keyboard)
    st["version"] += 1
    name = table_for if table_for is not None else st.get("lift")
    table = TABLE_SLOT if (table_for is not None and name in st["plan"]) else None
    projection = None
    if table_for is not None and name in st['plan']:
        projection = table_projection(st, name)
        if name not in st['closed'] and st.get('env', {}).get('db'):
            import flow_adapter
            projection['decision_line'] = flow_adapter._script('set-table').load_decision_line(
                sid, name, override=projection['entry'].get('projection_override') or {})
    return {"version": st["version"], "state": st["state"], "lift": st.get("lift"),
            "table": table, "card": [c for c in card if c],
            "projection": projection,
            "keyboard": keyboard or [],
            "say_slot": say or {"kind": SAY_NONE},
            "timer": timer, "facts": facts or [], "repost": repost}


def _pending_swap(st, name):
    return next((r for r in reversed(st.get('swaps') or [])
                 if r['new'] == name and not r.get('decision')), None)


BAR_QUESTIONS = frozenset(('bar_kind_question', 'fixed_bar_weights_question', 'bar_weight_question'))


def _bar_entry_offer(sid, st, name, entering=False):
    # A saved question cannot leave condition/prep or interrupt another lift.
    import load_space
    if st.get('prep') or (not entering and
            (st['state'] != S3 or st.get('lift') != name)):
        return None
    import ui_labels
    import equipment_registry as ER
    import machine_capture as MC
    from exercise_identity import resolve
    if not name or name in st['closed'] or not entering and st['state'] in (S7, S8):
        for key in BAR_QUESTIONS:
            st.pop(key, None)
        return None
    db = (st.get('env') or {}).get('db')
    if not db:
        return None
    ent = _lift(st, name)
    equipment = resolve(name, slot=ent).get('equipment')
    gym = MC.session_gym(db, sid)
    if equipment not in ER.FREE_BARS or gym is None:
        return _bar_weight_offer(sid, st, name)
    ent['bar_gym'] = gym
    method = ER.bar_loading(db, gym, equipment, slot=ent)
    bundle = ui_labels._bundle(ui_labels.lang())
    rec = ER.equipment_facts(db, gym, equipment)
    key = None
    template = None
    if not method:
        template = bundle.get('health.gear.bar_kind_ask')
        if (isinstance(template, dict) and all(template.get(k) for k in ('text', *ER.BAR_KINDS))
                and (st.get('bar_kind_question') or not rec.get('bar_kind_asked'))):
            key = 'bar_kind_question'
    else:
        changed = ent.get('loading_method') != method
        ent['loading_method'] = method
        if method == 'fixed':
            st.pop('bar_weight_question', None)
            ent.pop('bar_kg', None)
            ent.pop('base', None)
            ent.pop('step', None)
            if int(sid) not in rec.get('sessions', []):
                ER.record_bar(db, gym, equipment, loading_method=method, sid=sid)
            ent['lattice'] = ER.bar_lattice(db, sid, name, equipment, slot=ent)
            if changed:
                _rebuild_bar_load(sid, st, name)
            template = bundle.get('health.gear.fixed_bar_weights_ask')
            if (isinstance(template, str) and template and not ent['lattice']['points']
                    and (st.get('fixed_bar_weights_question') or not rec.get('fixed_bar_weights_asked'))):
                key = 'fixed_bar_weights_question'
    if key:
        for other in BAR_QUESTIONS - {key}:
            st.pop(other, None)
        if not st.get(key):
            ER.record_bar(db, gym, equipment, asked=('bar_kind_asked' if key == 'bar_kind_question' else 'fixed_bar_weights_asked'))
        st[key] = dict(lift=name, gym=gym, equipment=equipment)
        st.update(lift=name, state=S3, pending=None, rest=None)
        params = dict(lift=_disp(st, name), equipment=_t('health.exercise.equipment.' + equipment),
                      bar=_t('health.exercise.equipment.' + equipment))
        if key == 'bar_kind_question':
            rows = [[_btn(template[k].format(**params), _cb(sid, st, 'bar_kind', k))] for k in ER.BAR_KINDS]
            text = template['text'].format(**params)
            unknown = 'bar_kind_unknown'
        else:
            rows = []
            text = template.format(**params)
            unknown = 'fixed_bar_weights_unknown'
        rows.append([_btn(_t('health.plan.c_tools_unknown'), _cb(sid, st, unknown))])
        return _frame(sid, st, [text], rows, facts=[key])
    for key in ('bar_kind_question', 'fixed_bar_weights_question'):
        st.pop(key, None)
    unknown = (rec.get('bar_load_unknown')
               or (not method and rec.get('bar_kind_asked')
                   and bundle.get('health.gear.bar_kind_ask')))
    offer = None if unknown else _bar_weight_offer(sid, st, name)
    if offer is not None:
        return offer
    # A missing or declined tare answer cannot authorize an assumed tare. Kind-unknown
    # answers and fixed racks also use this same measured-total calibration.
    lat = ER.bar_lattice(db, sid, name, equipment, slot=ent)
    if method != 'fixed' and (rec.get('bar_load_unknown')
            or (not method and rec.get('bar_kind_asked') and bundle.get('health.gear.bar_kind_ask'))
            or (method == 'plate_loaded' and lat is None
            and bundle.get('health.gear.bar_kind_ask'))):
        if not rec.get('bar_load_unknown'):
            ER.record_bar(db, gym, equipment, asked='bar_load_unknown', sid=sid)
        import flow_adapter
        lat = load_space.resolve_lattice(dict(ent, name=name), db, sid)[0]
        ent['bar_mass_unknown'] = True
        ent.pop('bar_kg', None)
        ent['lattice'] = lat
        if lat.get('base') is not None:
            ent.update(base=lat['base'], step=lat['step'])
            ent.pop('bar_calibration', None)
        elif not _log(st, name):
            _clear_bar_estimate(st, name)
    elif method == 'fixed' and not ent.get('lattice', {}).get('points'):
        _clear_bar_estimate(st, name)
    elif lat is not None and lat.get('base') is not None:
        import flow_adapter
        lat = load_space.resolve_lattice(dict(ent, name=name), db, sid)[0]
        ent.pop('bar_mass_unknown', None)
        ent.pop('bar_calibration', None)
        ent.update(lattice=lat, base=lat['base'], step=lat['step'], bar_kg=lat['base'])
    return None


def _clear_bar_estimate(st, name):
    """An unknown bar mass is never assumed as a gym fact, but the lift keeps
    its start weight (owner 2026-12-11 08:01/08:02, AHLT-177): the bar's own
    numbers go, the first logged total recalibrates (_observe_bar_load)."""
    ent = _lift(st, name)
    for key in ('bar_kg', 'base', 'step', 'projection_override', 'preparation_adaptation'):
        ent.pop(key, None)
    ent.update(warmups=[], bar_calibration=True, bar_mass_unknown=True)
    if not ent.get('kg'):
        import flow_adapter
        flow_adapter.estimate_now(st, name)


def _observe_bar_load(sid, st, name, kg):
    import load_space
    import equipment_registry as ER
    from exercise_identity import resolve
    import flow_adapter as A
    ent = _lift(st, name)
    equipment = resolve(name, slot=ent).get('equipment')
    db = (st.get('env') or {}).get('db')
    if not db or equipment not in ER.FREE_BARS:
        return
    rec = ER.record_bar_load(db, sid, name, equipment, kg, slot=ent)
    if not rec:
        return
    lat = ER.bar_lattice(db, sid, name, equipment, slot=ent)
    if lat is not None:
        ent['lattice'] = lat
        if lat.get('anchor_only'):
            # Resolve through rx-calc so the owner's light plates refine step.
            lat = load_space.resolve_lattice(dict(ent, name=name), db, sid)[0]
            ent.update(lattice=lat, base=lat['base'], step=lat['step'], bar_mass_unknown=True)
        ent.pop('bar_calibration', None)


def _rebuild_bar_load(sid, st, name):
    import load_space
    import flow_adapter as A
    ent = _lift(st, name)
    rx = A._script('rx-calc')
    if ent.get('loading_method') == 'fixed':
        for key in ('bar_kg', 'base', 'step'):
            ent.pop(key, None)
    ent.pop('lattice', None)
    ent.pop('bar_calibration', None)
    ent['lattice'] = load_space.resolve_lattice(dict(ent, name=name), st['env']['db'], sid)[0]
    origin = ent.get('swap_origin')
    if origin:
        import swap_recommendation
        old_ent = dict(st['plan'].get(origin['old']) or {}, **origin['entry'])
        swap_recommendation.apply(ent, old_ent, origin['old'], name, st['env']['db'], sid, None, rx, ent,
                                        program=st['env'].get('program'))
        A.plan_swap_warmups(st['env']['db'], sid, name, ent)
    else:
        for key in ('start_formula', 'start_rung', 'estimate', 'targets'):
            ent.pop(key, None)
        ent['warmups'] = []
        if ent.get('kg') and ent['lattice'].get('points'):
            ent['kg'] = load_space.snap_to_lattice(ent['kg'], ent['lattice'])
        elif ent.get('est'):
            ent['kg'] = None
        A.estimate_now(st, name)
    ent.pop('recommendation_shown', None)


def _answer_bar_kind(sid, st, method, now):
    import equipment_registry as ER
    q = st.pop('bar_kind_question', None)
    if not q:
        raise FlowError('bar_kind_not_pending')
    if not method:
        ER.record_bar(st['env']['db'], q['gym'], q['equipment'], asked='bar_load_unknown', sid=sid)
    if method:
        if method not in ER.BAR_KINDS:
            raise FlowError('bad_bar_kind')
        ER.record_bar(st['env']['db'], q['gym'], q['equipment'], loading_method=method, sid=sid)
        _lift(st, q['lift'])['loading_method'] = method
        _rebuild_bar_load(sid, st, q['lift'])
    return _begin_lift(sid, st, q['lift'], now)


def _answer_fixed_bar_weights(sid, st, points, now):
    import equipment_registry as ER
    q = st.get('fixed_bar_weights_question')
    if not q:
        raise FlowError('fixed_bar_weights_not_pending')
    if points is not None:
        try:
            ER.record_bar(st['env']['db'], q['gym'], q['equipment'], loading_method='fixed', points=points, sid=sid)
        except (TypeError, ValueError):
            raise FlowError('bad_fixed_bar_weights')
        _rebuild_bar_load(sid, st, q['lift'])
    st.pop('fixed_bar_weights_question', None)
    return _begin_lift(sid, st, q['lift'], now)


def _bar_weight_offer(sid, st, name):
    """Ask at load entry only; absent local approved copy preserves legacy flow.

    No English fallback can activate another locale's question.
    """
    import ui_labels
    template = ui_labels._bundle(ui_labels.lang()).get('health.gear.bar_weight_ask')
    if not template or not name or name in st['closed']:
        st.pop('bar_weight_question', None)
        return None
    import equipment_registry as ER
    import machine_capture as MC
    from exercise_identity import resolve
    db = (st.get('env') or {}).get('db')
    if not db:
        return None
    equipment = resolve(name, slot=_lift(st, name)).get('equipment')
    gym = MC.session_gym(db, sid)
    if (equipment not in ('ez_bar', 'smith_machine', 'barbell') or gym is None
            or ER.bar_loading(db, gym, equipment, slot=_lift(st, name)) == 'fixed'
            or equipment == 'barbell' and ER.bar_loading(db, gym, equipment, slot=_lift(st, name)) != 'plate_loaded'):
        return None
    if ER.bar_lattice(db, sid, name, equipment, slot=_lift(st, name)) is not None:
        st.pop('bar_weight_question', None)
        return None
    pending = st.get('bar_weight_question')
    if not pending or pending.get('lift') != name:
        if ER.equipment_facts(db, gym, equipment).get('bar_weight_asked'):
            return None
        ER.note_bar_weight_asked(db, gym, equipment)
        st['bar_weight_question'] = dict(lift=name, gym=gym, equipment=equipment)
    st.update(lift=name, state=S3, pending=None, rest=None)
    question = template.format(lift=_disp(st, name),
                               equipment=_t('health.exercise.equipment.' + equipment),
                               bar=_t('health.exercise.equipment.' + equipment))
    rows = [[_btn(_t('health.plan.c_tools_unknown'),
                  _cb(sid, st, 'bar_weight_unknown'))]]
    return _frame(sid, st, [question], rows, facts=['bar_weight_question'])


def _answer_bar_weight(sid, st, args, now):
    import load_space
    import equipment_registry as ER
    import flow_adapter as A
    question = st.get('bar_weight_question')
    if not question:
        raise FlowError('bar_weight_not_pending')
    name = question['lift']
    ent = _lift(st, name)
    if args.get('kg') is not None:
        kg = float(args['kg'])
        if not math.isfinite(kg) or kg < 0:
            raise FlowError('bad_bar_weight')
        db = st['env']['db']
        # Reuse this resource's existing total-load increment; no inventory guess.
        rx = A._script('rx-calc')
        lat, _ = load_space.resolve_lattice(dict(ent, name=name), db, sid)
        step = load_space.total_step(lat)
        ER.record_equipment(db, question['gym'], question['equipment'], kg,
                            step[1] if step else load_space.NO_GRID_STEP_KG)
        ent.pop('lattice', None)
        lat, _ = load_space.resolve_lattice(dict(ent, name=name), db, sid)
        ent.update(lattice=lat, base=kg, bar_kg=kg)
        origin = ent.get('swap_origin')
        if origin:
            import swap_recommendation
            old_ent = dict(st['plan'].get(origin['old']) or {}, **origin['entry'])
            swap_recommendation.apply(ent, old_ent, origin['old'], name, db, sid,
                                      None, rx, ent)
            A.plan_swap_warmups(db, sid, name, ent)
        else:
            for key in ('start_formula', 'start_rung', 'estimate', 'targets'):
                ent.pop(key, None)
            ent['warmups'] = []
            if ent.get('est'):
                ent['kg'] = None
            A.estimate_now(st, name)
        ent.pop('recommendation_shown', None)
    elif question['equipment'] in ER.FREE_BARS:
        ER.record_bar(st['env']['db'], question['gym'], question['equipment'], asked='bar_load_unknown', sid=sid)
    st.pop('bar_weight_question', None)
    return _begin_lift(sid, st, name, now)


def _stack_ask(st, name):
    """The photo ask for an unregistered pin stack, or None once said or once
    the owner answered which machine this is. Only a lift that already has a
    set reaches it; before the first set card _stack_gate_frame asks."""
    ent = _lift(st, name)
    if not ent.get('stack_pending') or ent.get('stack_asked') or ent.get('stack_answered'):
        return None
    ent['stack_asked'] = True
    return _t('health.swap.stack_photo', name=_disp(st, name))


def _stack_gated(st, name):
    """True while `name` owes the machine answer before its first set card."""
    ent = (st.get('plan') or {}).get(name) or {}
    return bool(ent.get('stack_pending') and not ent.get('stack_answered')
                and not _log(st, name) and name not in st.get('closed', []))


def _stack_line(db, ulid):
    """The numbers a machine is recognised by: its first four stack numbers
    and, when known, the top one. A stated increment has no known top."""
    import load_space
    import flow_adapter
    import machine_capture
    import stack_unit
    rx = flow_adapter._script('rx-calc')
    lattice = machine_capture.stated_lattice(db, ulid, rx)
    points = load_space.grid_pins(lattice)
    step = load_space.base_step(lattice) if not points else None
    if not points and not step:
        return _t('health.swap.stack_line_unknown')
    # AHLT-94: a stack its own record labels in pounds is listed in its pounds (AHLT-119),
    # as its set card will read once picked -- never '2.27 ... 46.72kg'.
    unit = stack_unit.unit_of(ulid) or stack_unit.stated_by_label(db, ulid, points) or 'kg'
    shown = (lambda v: stack_unit.printed([v])[0] if v and unit == 'lb' else v)
    if points:
        points = stack_unit.printed(points) if unit == 'lb' else points
        head, top = load_space.stack_head(points)
    else:
        head, top = load_space.stack_head(base=shown(step[0]), step=shown(step[1]))
    numbers = ' · '.join(_fmt(v) for v in head)
    if step:
        return '%s … %s' % (numbers, unit)
    if top is None:
        return numbers + unit
    return '%s … %s%s' % (numbers, _fmt(top), unit)


def _swap_dose_line(ent):
    """The swapped-in lift's sets x reps and where they come from (AHLT-147)."""
    if not (ent.get('dose_basis') and ent.get('rep_range')):
        return None
    import ui_labels
    return _t('health.flow.swap_dose.' + ent['dose_basis'], sets=ent['sets'],
              reps=ui_labels.prescription_reps(ent))


def _stack_gate_frame(sid, st, name, lead=None, ack=None):
    """Owner 2026-11-20 / 2026-12-03 14:26: ask which machine BEFORE the first
    set card, one button per registered machine that fits this lift, each
    listed with its stack numbers (12-03 19:16). A tapped machine with no
    stack on record asks its photo and still offers the others as the way
    back. With no other fitting machine the photo ask stands alone. The set
    card follows the answer."""
    import equipment_registry
    import flow_adapter
    import machine_capture
    ent = _lift(st, name)
    db = (st.get('env') or {}).get('db')
    st.update(lift=name, state=S3, pending=None, rest=None, prep=None, stack_gate=name)
    st.pop('set_choice', None)
    st['facts']['stacks'][name] = {'state': 'unknown'}
    # Armed, not shown: a result typed instead of an answer still has its load.
    flow_adapter.estimate_now(st, name)
    _cap_warmups(st, name)
    named = ent.get('stack_named')      # [ulid, name]: tapped, stack not on record
    machines = [m for m in equipment_registry.fitting_machines(
        db, machine_capture.session_gym(db, sid), _implement_identity(ent, name) or name,
        done_as=(name,))
        if not named or m[0] != named[0]]
    ask = (_t('health.swap.stack_new', name=named[1]) if named else
           _t('health.swap.stack_pick' if machines else 'health.swap.stack_new',
              name=_disp(st, name)))
    if machines:
        ask = '\n'.join([ask, _t('health.swap.stack_list_head')] + [
            _t('health.swap.stack_list_line', name=label, stack=_stack_line(db, ulid))
            for ulid, label in machines])
    if ack:                             # one block: the line right above the ask
        ask = '\n'.join([ack, ask])
    card = [lead] if isinstance(lead, str) else list(lead or [])
    fr = _frame(sid, st, card + [ask], facts=['stack_gate'])
    fr['keyboard'] = [[_btn(label, _cb(sid, st, 'machine', ulid, frame_version=fr['version']))]
                      for ulid, label in machines]
    return fr


def _answer_stack_machine(sid, st, ulid, now):
    """One tap names the machine: hold it for the session and use its stack. A
    machine with no stack on record is asked for its photo, never carded, and
    nothing is saved to it until the owner answers for it (_keep_named)."""
    import load_space
    import equipment_registry
    import flow_adapter
    import machine_capture as MC
    import stack_unit
    name = st.get('lift')
    ent = _lift(st, name)
    db = st['env']['db']
    labels = dict(equipment_registry.fitting_machines(
        db, MC.session_gym(db, sid), _implement_identity(ent, name) or name,
        done_as=(name,)))
    if st.get('stack_gate') != name or ulid not in labels:
        raise FlowError('machine_choice_not_pending', str(ulid))
    rx = flow_adapter._script('rx-calc')
    lattice = MC.stated_lattice(db, ulid, rx)
    points = load_space.grid_pins(lattice)
    step = load_space.base_step(lattice) if not points else None
    # a unit said for another tapped machine does not follow the way back
    if (points or step) or (ent.get('stack_named') or [ulid])[0] != ulid:
        if ent.get('stack_unit_said'):
            _hold_unit(st, name, None)
    if not points and not step:
        ent['stack_named'] = [ulid, labels[ulid]]
        return _stack_gate_frame(sid, st, name)
    ent.pop('stack_named', None)
    _pick_machine(st, sid, name, ulid)
    args = dict(points=points, registered=True) if points else dict(step_kg=step[1], registered=True)
    if stack_unit.unit_of(ulid):          # stored kg -> the stack's own numbers
        args['unit'] = 'lb'
        if points:
            args['points'] = stack_unit.printed(points)
        else:
            args['step_kg'] = stack_unit.printed([step[1]])[0]
    return _on_stack_photo(sid, st, args, now)


def _pick_machine(st, sid, name, ulid):
    """Save `ulid` as this lift's machine."""
    import machine_capture as MC
    db = st['env']['db']
    MC.pick(db, sid, name, ulid=ulid)
    execution = (_lift(st, name).get('history_variant') or {}).get('exercise')
    if execution and execution != name:
        MC.pick(db, sid, execution, ulid=ulid)


def _hold_unit(st, name, unit):
    """The unit said before the stack is known. It stays in the session (typed
    loads read in it) until the machine it belongs to is saved."""
    ent = _lift(st, name)
    for key in ('stack_unit_said', 'weight_unit'):
        if unit:
            ent[key] = unit
        else:
            ent.pop(key, None)


def _keep_named(st, sid, name):
    """The owner answered for the tapped machine (photo, increment, unit or
    'no photo'): only now is it saved."""
    named = ((st.get('plan') or {}).get(name) or {}).pop('stack_named', None)
    if named:
        _pick_machine(st, sid, name, named[0])
        said = _lift(st, name).get('stack_unit_said')
        if said:
            _set_stack_unit(st, name, named[0], said)


def named_machine(sid, exercise):
    """The tapped, not yet saved machine of `exercise`, or None: a set typed
    instead of a photo was done on it."""
    st = load(sid) or {}
    for name, ent in (st.get('plan') or {}).items():
        if exercise in (name, (ent.get('history_variant') or {}).get('exercise')):
            if ent.get('stack_named'):
                if ent.get('stack_unit_said'):      # the set goes to it: so does the unit
                    import stack_unit
                    stack_unit.remember(ent['stack_named'][0], ent['stack_unit_said'])
                return ent['stack_named'][0]
    return None


def _stack_photo_frame(sid, st, name, lead=None):
    import flow_adapter
    st['facts']['stacks'][name] = {'state': 'unknown'}
    flow_adapter.estimate_now(st, name)
    _cap_warmups(st, name)
    nxt = decide(st, name)
    card = [lead] if isinstance(lead, str) else list(lead or [])
    ask = None if _log(st, name) else _stack_ask(st, name)
    playable = bool(nxt and (nxt['kg'] or _has_load(st, name, nxt) and nxt.get('kind') == 'warmup'))
    if playable:
        card = _after(card, _set_card(st, name, nxt))
    if ask:     # the photo ask stays a card line beside the start weight (AHLT-177)
        card.append(ask)
    return _frame(sid, st, card, _set_keyboard(sid, st, name, nxt), table_for=name)


def _swap_program_frame(sid, st, lead=None):
    """A load/stack answer precedes this independent program question."""
    import swap_recommendation
    name = st['lift']
    ent = _lift(st, name)
    rec = dict(_pending_swap(st, name))
    # The program slot still names the chain's first lift (AHLT-83).
    if rec.get('origin') and rec.get('origin_display'):
        rec.update(old=rec['origin'], old_display=rec['origin_display'])
    import ui_labels
    from exercise_identity import resolve
    for role in ('old', 'new'):
        slot = _lift(st, rec[role])
        identity = resolve(_implement_identity(slot, rec[role]), slot=slot)
        rec[role + '_display'] = ui_labels.exercise_laterality_name(
            rec[role + '_display'], identity.get('laterality'))
    card = list(lead) if isinstance(lead, list) else ([lead] if lead else [])
    question = [_t('health.flow.swap_ask' if _ends_open(rec['new_display'])
                   else 'health.flow.swap_ask_euro', new=rec['new_display'])]
    if ent.get('swap_check') and not ent.get('recommendation_shown') and ent.get('kg'):
        # The program question below already says "<new> changed"; the
        # recommendation's own "changed" line would say it twice in one card
        # (owner 2026-11-16 07:48, R-NO-DUP-QUESTION-1116).
        changed = swap_recommendation.i18n('health.swap.changed', name=ent.get('display'))
        card = [line for line in swap_recommendation.lines(ent)[:2]
                if line != changed] + card
        ent['recommendation_shown'] = True
    question += _quote([st.get('split') or '',
                       '• %s → %s' % (rec['old_display'], rec['new_display'])])
    # emit already supports a separate decision message. Only its own answer
    # buttons are active; set entry resumes after that answer.
    yes = _t('health.flow.btn.swap_program')
    if rec.get('recommend'):
        yes += _t('health.flow.btn.recommended')
    fr = _frame(sid, st, card or question, [], table_for=name)
    if card:
        fr['decision'] = question
    fr['keyboard'] = [[_btn(yes, _cb(sid, st, 'swap_program', frame_version=fr['version']))],
                      [_btn(_t('health.flow.btn.swap_today'),
                            _cb(sid, st, 'swap_today', frame_version=fr['version']))]]
    return fr


def _logged_working_card(sid, st, name, s, seq, nxt, tip):
    """Owner-confirmed set end (2026-11-09 08:16): returns (done block, next
    card). The done block and the next-set card are separate messages."""
    coaching = (_t('health.live.next.no_heavier') if nxt.get('no_heavier') else
                (st.get('pace') or {}).get(name) or next(iter(tip.get('lines') or []), None))
    view = dict(style='logged', rest=s.get('kind') == 'working', coaching=coaching)
    return ('\n'.join(_done_block(st, name, s, seq)),
            _logged_next_card(sid, st, name, nxt, view))


def _shown_load(st, name, nxt, entry=True):
    """The set card's load bullet text for `nxt` -- the ONE place it is built."""
    import implement
    ent = _lift(st, name)
    if ent.get('kind') == 'stack':
        import stack_unit
        pound = _unit(st, name) == 'lb' or stack_unit.lb_value(nxt['kg'])
        load = implement.lb_text(nxt['kg']) if pound else '%skg' % _fmt(nxt['kg'])
        return _marked_load(st, name, nxt, load)
    shown = implement.display(ent.get('kind'), nxt['kg'], unit=_unit(st, name), exercise=_implement_identity(ent, name),
                              bar_kg=ent.get('bar_kg'), loading_method=ent.get('loading_method'),
                              mass_unknown=ent.get('bar_mass_unknown', False))
    return _marked_load(st, name, nxt, (nxt.get('display') or shown) if entry else shown)


def _marked_load(st, name, nxt, load):
    return _t('health.flow.load_estimate', load=load) if _unmarked_estimate(st, name, nxt) else load


def _unmarked_estimate(st, name, nxt):
    """The planned load is a guess and its load line says so, whether or not a
    basis line above says it too: the owner could not photograph the stack
    (until a set is done), or the lift was swapped in with no record of its own
    (until its first working set is done, AHLT-130)."""
    ent = _lift(st, name)
    unphotographed = ent.get('stack_estimate') and ent.get('stack_pending') and not _log(st, name)
    swapped = (ent.get('swap_origin') and ent.get('est') and not _working(st, name)
               and ent.get('start_rung') not in (None, 'own_history'))
    return bool((unphotographed or swapped) and nxt.get('kg') == ent.get('kg'))


def _card_with_load(st, name, nxt, card):
    """The issued card with its load line (and plate cue) and its reps line
    following the selection -- the engine's reps for that load, the same count
    the reps rail marks; the tip and the ask stay as issued. None when the card
    has no set block to edit."""
    out = list(card or [])
    for i, item in enumerate(out):
        lines = item.split('\n')
        head = next((k for k, ln in enumerate(lines) if ln.startswith('\u27a1\ufe0f ')), None)
        if head is None:
            continue
        bullet = next((k for k in range(head + 1, len(lines)) if lines[k].startswith('\u00b7 ')), None)
        if bullet is None:
            return None
        lines[bullet] = '\u00b7 ' + _shown_load(st, name, nxt)
        if bullet + 1 < len(lines) and lines[bullet + 1].startswith('\u00b7 ') and nxt.get('reps'):
            import ui_labels
            lines[bullet + 1] = '\u00b7 ' + (
                ui_labels.prescription_reps(dict(_lift(st, name), rep_range=[nxt['reps']] * 2), nxt['reps'])
                if nxt.get('kind') == 'warmup' else _prescription_reps(st, name, nxt))
        delta = _plate_line(st, name, nxt)
        if bullet - head == 2:
            lines[head + 1:bullet] = [delta] if delta else []
        elif delta:
            lines.insert(head + 1, delta)
        out[i] = '\n'.join(lines)
        return out
    return None


def _logged_next_card(sid, st, name, nxt, view):
    """Owner-authored 2026-10-30 next-set card, preserving explicit line breaks.

    Entry, repair, rest completion and set logs share this builder.
    Warm-up and working logs retain the owner 2026-11-01 held
    warmup-card-shape: next head -> bullets -> rest -> tip -> ask.  21-FINAL:
    the next-set bullets attach to the tip, then one blank line, then the ask.
    There is no second one-line next row."""
    import implement
    import ui_labels
    from rest import fmt_sec
    ent = _lift(st, name)
    next_warm = nxt.get('kind') == 'warmup'
    entry = view.get('style') == 'entry'
    bar = next_warm and (_lift(st, name).get('warmups') or [{}] * nxt['seq'])[nxt['seq'] - 1].get('seq') == 0
    lines = [_t('health.flow.logged.next_warmup_bar' if bar else
                'health.flow.logged.next_warmup' if next_warm else 'health.flow.logged.next',
                lift=_disp(st, name), n=_warm_no(st, name, bar, 1) if next_warm else nxt['seq'])]
    delta = _plate_line(st, name, nxt)
    if delta:
        lines.append(delta)
    shown = _shown_load(st, name, nxt, entry)
    reps = (ui_labels.prescription_reps(dict(ent, rep_range=[nxt['reps']] * 2), nxt['reps'])
            if next_warm and not entry else _prescription_reps(st, name, nxt))
    bullets = [shown, reps]
    if not next_warm and not ui_labels.prescription_is_hold(ent):
        bullets.append(_target_effort_text(st, name))
    lines += [_t('health.flow.logged.bullet', text=b) for b in bullets]
    if view.get('rest'):
        # Only a working set arms a rest (R-E12); a warm-up never shows one.
        lines.append(_t('health.flow.logged.rest', rest=fmt_sec(_rest_sec(st, name))))
    if view.get('coaching'):
        lines.append(_t('health.flow.logged.tip', tip=view['coaching']))
    if (entry and ent.get('warmup_unavailable') and not next_warm
            and not _working(st, name) and not ent.get('warmups_closed')):
        lines.append(_t('health.flow.warmup_unavailable'))
    db = (st.get('env') or {}).get('db')
    lines += ['', _set_prompt(ent, nxt, db)]
    explain = (not next_warm if entry else not _plain_warmup(ent, nxt)) and not (
        nxt and nxt.get('kind') == 'warmup')
    if (explain and not ui_labels.prescription_is_hold(ent)
            and ui_labels.rir_mode(db) == 'rir'
            and ui_labels.rir_explainer_due(os.path.dirname(flow_dir()), sid)):
        lines.append(_t('health.flow.logged.gloss'))
    return '\n'.join(lines)


def _warm_no(st, name, bar=False, ahead=0):
    """A warm-up's number in done order, the table's w1, w2. The empty-bar rung
    is the table's "set" row: it has no number (0), so no two rungs share one.
    The one numbering for the table, the card and the done line."""
    return 0 if bar else sum(1 for r in _warm(st, name) if r.get('seq') != 0) + ahead


def _done_block(st, name, s, seq):
    """Owner 2026-11-09 08:16: head and one detail line; warm-ups omit RIR.
    The next card alone states the target."""
    import implement
    import ui_labels
    ent = _lift(st, name)
    import stack_unit
    s = dict(s, kg=stack_unit.shown_kg(st.get('sid'), name, s['kg']))
    if ent.get('kind') in ('assisted', 'bodyweight'):
        shown = implement.wt_text(ent.get('kind'), s['kg'] if s['kg'] else None)
    elif ent.get('kind') == 'stack':
        import stack_unit
        shown = implement.lb_text(s['kg']) if stack_unit.lb_value(s['kg']) else '%skg' % _fmt(s['kg'])
    else:
        shown = implement.display(ent.get('kind'), s['kg'], exercise=_implement_identity(ent, name), bar_kg=ent.get('bar_kg'), loading_method=ent.get('loading_method'), mass_unknown=ent.get('bar_mass_unknown', False))
    bullets = [shown, ui_labels.prescription_reps(
        dict(ent, rep_range=[s['reps'], s['reps']]), s['reps'])]
    if s.get('kind') != 'warmup' and not ui_labels.prescription_is_hold(ent):
        value = ui_labels.observed_rir(s)
        db = _rir_db(st)
        bullets.append('RIR ' + value if ui_labels.rir_mode(db) == 'rir'
                       else ui_labels.rir_value(value, db))
    head = ('health.flow.logged.head' if s.get('kind') != 'warmup' else
            'health.flow.logged.head_warmup' if seq else 'health.flow.logged.head_warmup_bar')
    return [_t(head, lift=_disp(st, name), n=seq),
            _t('health.flow.logged.done_bullet', text=' · '.join(bullets))]


def _current_frame(sid, st, lead=None):
    """Re-render the current screen (stale tap, correct, weight change)."""
    import flow_adapter
    if st.get('prep_swap'):
        import prep_swap
        return prep_swap.frame(sid, st, lead)
    if st.get('prep'):
        return _prep_frame(sid, st, lead)
    if st['state'] == S1:
        return _on_start(sid, st, {}, time.time())
    if st.get('equipment_resolution'):
        import flow_adapter
        return flow_adapter.equipment_choice_frame(sid, st)
    if any(st.get(key) for key in BAR_QUESTIONS):
        question = next(st[key] for key in BAR_QUESTIONS if st.get(key))
        offer = _bar_entry_offer(sid, st, question['lift'])
        if offer is not None:
            return offer
    if st.get('skipped_offer'):
        offer = _skipped_offer(sid, st, st['skipped_offer'].get('lead'))
        if offer is not None:
            return offer
    if st.get('plate_question'):
        return _plate_question_frame(sid, st)
    if st.get('stack_gate') and st['stack_gate'] == st.get('lift') and _stack_gated(st, st['lift']):
        return _stack_gate_frame(sid, st, st['lift'], lead)
    if (st.get('prep') or {}).get('gear_question'):
        return _prep_frame(sid, st)
    name = st.get('lift')
    if (name and _lift(st, name).get('stack_pending') and not _lift(st, name).get('stack_asked')
            and not (decide(st, name) or {}).get('kg')):
        return _stack_photo_frame(sid, st, name, lead)
    # A swapped-in lift skipped before any set owes no program question (QA
    # 2026-11-25): it is never raised later out of place. Resuming the lift
    # and finishing its sets asks it in its own turn.
    if (name in st['closed'] and _pending_swap(st, name)
            and (name not in st.get('skipped', []) or _working(st, name))):
        return _swap_program_frame(sid, st, lead)
    if st.get('set_choice'):
        return _frame(sid, st, [_choice_ask(st)], _choice_keyboard(sid, st))
    if _increase_pending(st, name):
        return _increase_frame(sid, st, name)
    if st.get("variant"):
        import entry_setup
        question = entry_setup.question(st["env"]["db"], sid, name, _disp(st, name),
                                        slot=_lift(st, name))
        if question:
            return _variant_frame(sid, st, question, lead)
    if name:
        import flow_adapter
        flow_adapter.estimate_now(st, name)   # always estimate (owner 2026-11-01)
        _cap_warmups(st, name)
    nxt = decide(st, name) if name else None
    card = [lead]
    if nxt and _has_load(st, name, nxt):
        # A loaded-hand choice made mid-lift reaches the very next card as its tip.
        import cue
        side_tip = cue.take_side_tip(sid, _lift(st, name).get('cue_name') or name) if name else None
        # a re-render of the live card keeps the tip it was issued with
        side_tip = side_tip or _card_tip((st.get('current_frame') or {}).get('card'))
        card = _after(card, _set_card(st, name, nxt, tip=side_tip))
    elif st["state"] in (S3, S4, S5):
        card = _load_ask(card, st, name, nxt)
    fr = _frame(sid, st, card, _set_keyboard(sid, st, name, nxt) if st["state"] in (S3, S4, S5) else [],
                table_for=name, repost=True)
    return flow_adapter.add_scope_frame(sid, st, fr)


def _card_tip(card):
    """The tip text of an issued set card (the one `health.flow.logged.tip`
    line), or None."""
    head, _, tail = _t('health.flow.logged.tip', tip='\0').partition('\0')
    for item in card or []:
        for line in str(item).split('\n'):
            if line.startswith(head) and line.endswith(tail) and len(line) > len(head) + len(tail):
                return line[len(head):len(line) - len(tail) if tail else None]
    return None


def _plain_warmup(ent, nxt):
    """Every warm-up row commits on its reps (no RIR row, no check row)."""
    return bool(nxt and nxt.get('kind') == 'warmup')


def _set_prompt(ent, nxt, db_path=None):
    import ui_labels
    if ui_labels.prescription_is_hold(ent):
        import flow_adapter
        return flow_adapter._script('set-arm').HOLD_SET_NEXT_BTN % (nxt['seq'], nxt['reps'])
    if nxt and nxt.get('kind') == 'warmup':
        # Owner 2026-11-12 14:49: every warmup card asks the reps only.
        text = _t('health.flow.set_ask.warmup')
    else:
        text = _t('health.flow.logged.ask')
    return text if ui_labels.rir_mode(db_path) == 'rir' else text.replace('RIR', ui_labels.rir_word(db_path))


def _after(card, block):
    """Append a set-card block under a lead-in with the one blank line between
    (empty list items are filtered from frames, so the blank rides the text)."""
    card = [c for c in card if c]
    if not card:
        return list(block)
    return card[:-1] + [card[-1] + '\n\n' + block[0]] + list(block[1:])


def _set_card(st, name, nxt, tip=None):
    """Render the current target through the shared next-set card builder."""
    pending = st.get('pending') or {}
    if (nxt['kind'] == 'warmup' and pending.get('kind') == 'warmup'
            and pending.get('seq') == nxt['seq']):
        nxt = dict(nxt, reps=pending['reps'], rep_range=[pending['reps']] * 2)
    return [_logged_next_card(st['sid'], st, name, nxt,
                              dict(style='entry', coaching=tip))]


def _new_state(sid, args, now):
    plan = {}
    order = []
    for ent in args.get("lifts") or []:
        ent = dict(ent)
        plan[ent["name"]] = ent
        order.append(ent["name"])
    return {"sid": sid, "version": int(args.get('version_floor', 0)), "state": S1, "lift": None, "plan": plan,
            "order": order, "closed": [], "logs": {}, "rest": None,
            "pending": None, "split": args.get("split"), "free": bool(args.get("free")),
            "adopted": bool(args.get("adopted")),
            "claim": None, "minutes": None, "created": now,
            "env": dict(args.get("env") or {}),
            "said": {"start_weight": [], "pain": []},
            "facts": {"weights": {}, "gaps": {}, "stacks": {}, "pain": [], "questions": 0}}


# ---------------------------------------------------------------------------
# step: the one entry
# ---------------------------------------------------------------------------
def _bind_card_load(st, args):
    """A reps / RIR tap logs the load marked on the card it was tapped on
    (AHLT-128). The refresh before a tap re-derives the prescription, which can
    move off that mark without a new card (a stack re-read mid-card). When it
    did, lend the mark to this tap as the selected load. Returns what was lent."""
    current = st.get('current_frame') or {}
    pending = st.get('pending') or {}
    name = st.get('lift')
    if (args.get('event') not in ('reps', 'rir', 'complete') or st.get('prep')
            or not name or current.get('version') != st['version']
            or int(args.get('ver', st['version'])) != st['version']
            or pending.get('full_typed') or pending.get('owner_typed')):
        return None
    marked = next((float(b['callback_data'].split('|')[4])
                   for row in current.get('keyboard') or [] for b in row
                   if b.get('text', '').startswith('\u25cf')
                   and b.get('callback_data', '').split('|')[3:4] == ['weight']), None)
    nxt = decide(st, name) if marked is not None else None
    if not nxt:
        return None
    if pending.get('kg') is not None:
        pending['kg'] = marked
    if abs(nxt['kg'] - marked) < 1e-6:
        return None
    st['selected_load'] = dict(lift=name, kind=nxt['kind'], seq=nxt['seq'], kg=marked)
    return st['selected_load']


def step(sid, event, args=None, now=None):
    """Apply one event to the session ledger and return the Frame to show.
    Raises FlowError with a named code for an unknown event or a violated gate."""
    args = args or {}
    now = now or time.time()
    if event not in FLOW_EVENTS and event not in INTENTS:
        raise FlowError("unknown_event", event)
    st = load(sid, now)
    if st is None:
        if event != "start":
            raise FlowError("no_session", "send event=start first")
        st = _new_state(sid, args, now)
    elif event == "start":
        raise FlowError("already_started", str(sid))
    if st.get('repair') and event != 'repair':
        raise FlowError('repair_in_progress', str(sid))
    if event == 'tap' and int(args.get('ver', st['version'])) != st['version']:
        return stale_tap(sid, st, args)
    if st["state"] == S8 and event not in ("claim", "reopen_lift", "question", "stop",
                                            "reopen_all") and not (
            event == "undo" and (args or {}).get("seq") is not None):
        raise FlowError("session_closed", str(sid))
    if st.get("env") and event != "prep":
        import flow_adapter
        # A just-committed row must reach the handler as an event, not a replay.
        flow_adapter.refresh_prescriptions(st, restore_warmups=event != 'set_logged')
        _cap_warmups(st, st.get('lift'))
    tap_identity = tap_key(args, st['version']) if event == 'tap' else None
    # AHLT-145: everything but the code's own events (and chat the ledger does
    # not read) marks the session as holding the owner's input.
    if event not in ('start', 'refresh', 'rest_done') and (
            event != 'text' or parse_text(st, args.get('raw', ''))):
        st['owner_input'] = True
    handler = globals().get("_on_" + event)
    lift_before = st.get('lift')
    held = st.get('selected_load')
    shown = _bind_card_load(st, args) if event == 'tap' else None
    frame = handler(sid, st, args, now)
    if shown and st.get('selected_load') is shown:      # lent to this tap only
        st['selected_load'] = held
    if event == 'tap':
        frame['tapped'] = True     # an edit under the owner's finger is seen
    if event in ('enter', 'next_lift') and (st.get('step') or {}).get('last_done'):
        # candidate B: the last prep set's done quote leads the lift's card
        last = st['step'].pop('last_done')
        if not frame.get('done'):
            frame['done'] = [last]
    if st.get('lift') != lift_before and st.get('lift'):
        # When each lift's card opened: a typed lift command sent before it
        # belongs to the previous lift (owner 2026-11-09 08:21). Delivery
        # later moves the stamp to the time the card reached the owner.
        st['lift_prev'] = lift_before
        st.setdefault('lift_since', {})[st['lift']] = now
        st.pop('lift_delivered', None)
    import ui_labels
    frame["keyboard"] = ui_labels.keyboard_rows(frame.get("keyboard") or [])
    _pound_frame(sid, st, frame)
    if event == 'tap' and 'prescribed_completion' not in frame.get('facts', []):
        st['last_applied_tap'] = tap_identity
    if frame.get('card'):
        issued = decide(st, st['lift']) if st.get('lift') in st['plan'] else None
        st['current_frame'] = dict(frame, card_set=issued and [issued['kind'], issued['seq']])
    save(sid, st, now)
    return frame


def _issued_loads(st, name):
    """(load of the set the issued card names, load of working set 1), decided
    here once so every line of that card reads what the table rows read."""
    nxt = decide(st, name) or {}
    now_kg = (st.get('pending') or {}).get('kg')
    if now_kg is None:
        now_kg = nxt.get('kg')
    if not _lift(st, name).get('sets') or st.get('lift') != name:
        return now_kg, now_kg
    rows = table_projection(st, name)['targets']
    start = (rows.get('1') or {}).get('kg')
    kind, seq = (st.get('current_frame') or {}).get('card_set') or (None, None)
    # The new grid may open with a warm-up the issued working card never had.
    if kind == 'working' and (kind, seq) != (nxt.get('kind'), nxt.get('seq')):
        now_kg = (rows.get(str(seq)) or {}).get('kg', now_kg)
    return now_kg, start


def _reword_issued_card(sid, st, name, pound=True):
    """The card issued before a stack re-read is edited again when it is
    retired: its load line and its reference line read the loads the set
    carries now (AHLT-128), in lb once the stack is known as pounds."""
    import emit
    import inplace_delivery as D
    import stack_unit
    lead = set((st.get('current_frame') or {}).get('entry_lead') or [])
    now_kg, start = _issued_loads(st, name)

    def pin(match):
        kg = now_kg if now_kg is not None else _snap(st, name, float(match[1]))
        return '%dlb' % stack_unit.lb_num(kg) if pound else stack_unit.kg_text(abs(kg))

    # The reference line ends on the starting load: the one working set 1 has.
    ent = _lift(st, name)
    if start:
        ent = dict(ent, kg=start)
    refs = {}
    import start_estimate
    said = start_estimate.basis_line(ent)
    if not said and ent.get('swap_origin') and ent.get('estimate_source'):
        import swap_recommendation
        said = '\n'.join(swap_recommendation.lines(ent))
    for line in (said or '').split('\n'):
        if re.search(r'\d\s?kg', line):
            refs[re.split(r'\d', line)[0]] = stack_unit.to_lb(line) if pound else line

    unit = 'kg' if pound else '(?:kg|lb)'

    def line_now(line):
        if line in lead:
            return line
        if line.startswith('\u00b7 '):
            return re.sub(r'(\d+(?:\.\d+)?)\s?%s(?![A-Za-z])' % unit, pin, line)
        if re.search(r'\d\s?%s' % unit, line):
            return refs.get(re.split(r'\d', line)[0], line)
        return line

    def reword(text):
        if _disp(st, name) not in text:
            return text                     # another lift's card keeps its unit
        return '\n'.join(line_now(line) for line in text.split('\n'))

    D.reword_record(emit._state_dir(), D.surface_key('card', sid), reword)


def _pound_frame(sid, st, frame):
    """Copy about a pound stack that was composed with a kg template (rest
    card, choices, gap and progression lines) reads in lb (AHLT-119). The
    finished lift's lead lines keep their own unit."""
    name = st.get('lift')
    if st.get('state') not in (S3, S4, S5) or not name or _unit(st, name) != 'lb':
        return
    if 'stack_gate' in (frame.get('facts') or []):
        return                              # each listed machine keeps its own unit
    import stack_unit
    lead = list(frame.get('entry_lead') or [])
    _reword_issued_card(sid, st, name)
    for key in ('card', 'decision'):  # 'done' is composed in each set's own unit
        if frame.get(key):
            frame[key] = [item if item in lead else stack_unit.to_lb(item) for item in frame[key]]
    frame['keyboard'] = [[dict(b, text=stack_unit.to_lb(b['text'])) for b in row]
                         for row in frame.get('keyboard') or []]
    # the agent's own lines: the receipt names the unit it has to speak
    frame['facts'] = list(frame.get('facts') or [])
    if 'pound_stack_speak_lb_only' not in frame['facts']:
        frame['facts'].append('pound_stack_speak_lb_only')


class _Lock(object):
    """One writer at a time per session: a tap, a set-add hook and the detached
    rest-done worker can all call `step` in the same second."""
    def __init__(self, sid):
        self.sid = sid
        self.fh = None

    def __enter__(self):
        import fcntl
        os.makedirs(flow_dir(), exist_ok=True)
        self.fh = open(_path(self.sid) + ".lock", "a")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        import fcntl
        try:
            fcntl.flock(self.fh, fcntl.LOCK_UN)
        finally:
            self.fh.close()


def locked_step(sid, event, args=None, now=None):
    """`step` under the session lock -- the entry every live caller uses."""
    # Post controls always take the post lock before the flow lock, including
    # an owner stop that entered through flow rather than session-post.
    stopping = event == 'stop' or (event == 'tap' and (args or {}).get('event') == 'stop')
    if stopping and not (args or {}).get('post_stopped'):
        import flow_adapter
        mod = flow_adapter._script('session-post')
        import post_blocks as PB
        with mod.post_lock(sid):
            with _Lock(sid):
                flow = load(sid, now)
                if event == 'tap' and flow and int((args or {}).get('ver', flow['version'])) != flow['version']:
                    return step(sid, event, args, now)
                state = PB.read(sid)
                if state is not None:
                    PB.stop(state, now)
                    PB.write(state)
                return step(sid, event, dict(args or {}, post_stopped=True), now)
    with _Lock(sid):
        return step(sid, event, args, now)


def add_lifts(sid, entries, env=None, now=None):
    """Register plan entries the ledger does not hold yet (a free session's
    lift, a lift added mid-session). Not an owner event: no frame, no version.
    Returns the names added."""
    with _Lock(sid):
        st = load(sid, now)
        if st is None:
            raise FlowError("no_session", "send event=start first")
        added = []
        for ent in entries:
            ent = dict(ent)
            if ent["name"] in st["plan"]:
                continue
            st["plan"][ent["name"]] = ent
            st["order"].append(ent["name"])
            added.append(ent["name"])
        if env:
            st.setdefault("env", {}).update(env)
        save(sid, st, now)
        return added


def show(sid):
    st = load(sid)
    if st is None:
        return None
    return {"state": st["state"], "version": st["version"], "lift": st.get("lift"),
            "closed": st["closed"], "order": st["order"], "facts": st["facts"],
            "rest": st["rest"], "logs": st["logs"]}


# ---- flow events ----------------------------------------------------------
def _header_split(sid, st):
    """The start card header's session name. A recover session has no split
    (its ledger is a free one), so it takes its row's own makeup tag; a free
    session names the regions it trains (AHLT-145)."""
    env = st.get('env') or {}
    db = env.get('db')
    if db:
        import free_session
        if free_session.is_recover(db, sid):
            return free_session.SUPPLEMENT
        if st.get('free'):
            return free_session.header_label(env.get('program'), db, int(st['sid']))
    return st.get('split') or ''


def _on_start(sid, st, args, now):
    st["state"] = S1
    n = len(st["order"])
    st['implement_question'] = args.get('implement_question', st.get('implement_question'))
    st['start_card'] = args.get('start_card', st.get('start_card'))
    move = args.get('start_move') or st.get('start_move') or {}
    st['start_move'] = move
    # A saved pre-2026-11-01 ledger may still hold the opening implement ask;
    # new opens never set it (the halo's own prep card asks, flow_adapter).
    question = st['implement_question']
    if question:
        kb = [[_btn(label, _cb(sid, st, 'implement', choice))]
              for choice, label in question['choices']]
        return _frame(sid, st, [question['say']], kb)
    card = list(move.get('lines') or st.get('start_card') or
                [_t('health.flow.plan', split=_header_split(sid, st), n=n)])
    if move.get('say'):
        card.append('\n'.join(('> ' if move.get('say_quote') else '') + part
                              for part in move['say'].split('\n')))
    choices = move.get('choices') or []
    if choices:
        kb = [[_btn(c['label'], _cb(sid, st, 'fatigue', c['pick']))] for c in choices]
    else:
        card.append(_t('health.start.condition_question'))
        kb = _condition_keyboard(sid, st)
    return _frame(sid, st, card, kb)


def _on_implement_choice(sid, st, args, now):
    """Resume today's start flow after the pre-mat implement question."""
    if not st.get('implement_question') or args.get('choice') not in ('dumbbell', 'kettlebell'):
        raise FlowError('implement_choice_not_pending', str(args.get('choice')))
    st['implement_question'] = None
    return _on_start(sid, st, args, now)


def _condition_keyboard(sid, st):
    return [[_btn(_t('health.start.condition_pain'), _cb(sid, st, 'condition', 'pain'))],
            [_btn(_t('health.start.condition_fatigue'), _cb(sid, st, 'condition', 'fatigue'))],
            [_btn(_t('health.start.condition_clear'), _cb(sid, st, 'condition', 'clear'))]]


def _on_condition(sid, st, args, now):
    """Owner 2026-07-31 / buttons 2026-08-22: condition is a distinct turn."""
    choice = args.get('choice')
    if choice == 'show':
        return _frame(sid, st, [_t('health.start.condition_question')],
                      _condition_keyboard(sid, st))
    if choice == 'clear' and st['order']:
        return _on_enter(sid, st, {'lift': st['order'][0]}, now)
    if choice == 'pain':
        return _frame(sid, st, [_t('health.start.condition_pain_route')], [])
    if choice == 'fatigue':
        return _frame(sid, st, [_t('health.start.condition_fatigue_route')], [])
    raise FlowError('bad_condition', str(choice))


def _plate_question_frame(sid, st):
    # An older persisted ledger may still contain the retired entry gate.
    st.pop('plate_question', None)
    return _begin_lift(sid, st, st['lift'], time.time())


def _entry_plates(sid, st, name):
    # Plate availability is deferred until workout wrap-up (owner 11:36).
    import training_gear as gear
    db = st.get('env', {}).get('db')
    if db:
        gear.queue_blocked(db, sid, _lift(st, name))
    return None


def _begin_lift(sid, st, name, now):
    """S3 ENTRY: table + FULL cue (once) + the start-weight line (once) + what
    to do now + the first set's keyboard."""
    import cue
    import entry_setup
    import flow_adapter
    # Query the existing prep gate before entry questions have side effects.
    # post() delivers the owed drill outside the flow lock; this empty frame
    # is internal and never becomes the owner's next action.
    if flow_adapter.entry_prep_pending(sid, st, name):
        st.update(lift=name, state=S3, pending=None, rest=None)
        return _frame(sid, st, [], facts=['entry_prep_pending'])
    st['prep'] = None
    st.pop('skipped_offer', None)
    for key in BAR_QUESTIONS:
        if (st.get(key) or {}).get('lift') != name:
            st.pop(key, None)
    import machine_capture
    execution_name = ((_lift(st, name).get('history_variant') or {}).get('exercise')
                      or name)
    if machine_capture.stack_entry_pending(_lift(st, name),
            (st.get('env') or {}).get('db'), sid, execution_name,
            flow_adapter._script('rx-calc')):
        st['facts']['stacks'][name] = {'state': 'unknown'}
    offer = _bar_entry_offer(sid, st, name, entering=True)
    if offer is not None:
        return offer
    db = (st.get("env") or {}).get("db")
    question = entry_setup.question(db, sid, name, _disp(st, name),
                                    slot=_lift(st, name)) if db else None
    if question:
        return _on_variant_ask(sid, st, dict(question, lift=name), now)
    st.pop("variant", None)
    st['lift'], st['state'] = name, S3
    st.pop('set_choice', None)
    st.pop('selected_load', None)
    st['pending'] = None
    st['rest'] = None
    st["prep"] = None
    plate_frame = _entry_plates(sid, st, name)
    if plate_frame:
        return plate_frame
    if _stack_gated(st, name):
        return _stack_gate_frame(sid, st, name)
    st.pop('stack_gate', None)
    if _increase_pending(st, name):
        return _increase_frame(sid, st, name)
    import flow_adapter
    flow_adapter.estimate_now(st, name)       # always estimate (owner 2026-11-01)
    _cap_warmups(st, name)
    nxt = decide(st, name)
    c = cue.card(sid, _lift(st, name).get("cue_name") or name, 0, day=_day(st),
                 slot=_lift(st, name).get("cue_slot"))
    card = [_t("health.flow.entry_head", lift=_disp(st, name))] + _quote(c["lines"])
    ent = _lift(st, name)
    if _swap_dose_line(ent):
        card.insert(1, _swap_dose_line(ent))
    if _lift(st, name).get('training_gear'):
        card.append(_t('health.gear.use', items=_t('health.gear.use_sep').join(
            _t('health.gear.item.' + value) for value in _lift(st, name)['training_gear'])))
    if _lift(st, name).get("caution_notice"):
        card.insert(0, _lift(st, name)["caution_notice"])
    evidence = _lift(st, name).get("estimate")
    if evidence and not _lift(st, name).get("swap_check") and not _lift(st, name).get("start_formula"):
        import live_load
        card.append(live_load.estimate_say(_disp(st, name), evidence, ""))
    elif _lift(st, name).get("start_rung") and not _lift(st, name).get("swap_check"):
        import start_estimate
        basis = start_estimate.basis_line(_lift(st, name))
        if basis:
            card.append(basis)
    ent = _lift(st, name)
    # Owner 2026-12-02 06:52: the photo ask never comes after a card; an unread
    # stack was asked before the first one (_stack_gate_frame).
    if ent.get('stack_pending'):
        ent['stack_asked'] = True
    if (ent.get('swap_check') and ent.get('recommendation_shown') and ent.get('stack_pending')
            and ent.get('start_rung')):
        import start_estimate
        basis = start_estimate.basis_line(ent)
        if basis:
            card.append(basis)
    if ent.get('swap_check') and not ent.get('recommendation_shown'):
        import swap_recommendation
        recommendation = swap_recommendation.lines(ent)
        if _pending_swap(st, name):
            # Guide only: the "<new> changed" line and the weight-reps-RIR ask
            # would be a second question beside the reps ask (AHLT-77).
            changed = swap_recommendation.i18n('health.swap.changed', name=ent.get('display'))
            card = [l for l in recommendation[:2] if l != changed] + card
        else:
            card = [recommendation[0]] + card if not ent.get('kg') else recommendation + card
        ent['recommendation_shown'] = True
    # the "now" line below carries the weight: one weight per instruction (R-T5)
    if nxt and _has_load(st, name, nxt):
        card = _after(card, _set_card(st, name, nxt))
    card = _load_ask(card, st, name, nxt)
    if st.get('stack_gate_lead'):
        card.insert(0, st.pop('stack_gate_lead'))
    fr = _frame(sid, st, card, _set_keyboard(sid, st, name, nxt), table_for=name)
    return flow_adapter.add_scope_frame(sid, st, fr)


def _increase_pending(st, name):
    ent = _lift(st, name)
    return ((ent.get('increase_guard') or {}).get('status') == 'awaiting_choice'
            and not ent.get('increase_answer') and not st['logs'].get(name))


def _increase_frame(sid, st, name):
    decision = _lift(st, name)['increase_guard']
    values = dict(new=_fmt(decision['attempted_load']), prev=_fmt(decision['previous_load']))
    rows = [[_btn(_t('health.progression.choose_previous', **values),
                  _cb(sid, st, 'increase', 'previous'))],
            [_btn(_t('health.progression.choose_planned', **values),
                  _cb(sid, st, 'increase', 'planned'))]]
    return _frame(sid, st, [_t('health.progression.floor_question', **values)], rows)


def _prep_frame(sid, st, lead=None):
    """S2 PREP: the stored prep drill as a frame -- the prep table, then ONE card
    (title outside, the cue quoted) with its one, bare done button. The prescribed
    load remains in the card and argv, but load choices belong to working sets.
    Built from `st["prep"]`, so a stale tap re-renders it."""
    p = st["prep"]
    if p.get('gear_question'):
        question = p['gear_question']
        rows = [[_btn(c['label'], _cb(sid, st, 'gear', c['pick']))]
                for c in question['choices']]
        fr = _frame(sid, st, [question['say']], rows)
        fr['lift'] = None
        return fr
    if p.get('implement_question'):
        # The halo's own prep card asks the implement, only when none is recorded.
        question = p['implement_question']
        rows = [[_btn(label, _cb(sid, st, 'implement', choice))]
                for choice, label in question['choices']]
        fr = _frame(sid, st, ([lead] if lead else []) + list(p['card']) + [question['say']],
                    rows, repost=bool(lead))
        fr['table'] = p.get('table') or None
        fr['lift'] = None
        return fr
    hold = '--hold-sec' in p['argv']
    rows = [[hold_button(_t('health.post.btn.start'), _cb(sid, st, 'prep_start', ''),
                         p['argv'][p['argv'].index('--hold-sec') + 1])
             if hold else _btn(p['button'], _cb(sid, st, 'prep', ''))]]
    # Owner rule: the prep card carries no skip buttons (skip taps stay handled
    # in flow_adapter for stale cards only).
    fr = _frame(sid, st, ([lead] if lead else []) + list(p["card"]), rows, repost=bool(lead))
    fr["table"] = p.get("table") or None
    fr["lift"] = None                  # the table is the prep table: never swapped for a lift's
    if p.get('done'):
        fr['done'] = list(p['done'])   # candidate B: the done quote leads the next card
    return fr


def _on_prep(sid, st, args, now):
    """One prep drill's card (R-PR3/R-PR4/R-PR5). The drill's literal set-add
    argv rides the ledger, so its done button is code-routed (no model turn):
    tap -> set-add prep row -> the next drill's card."""
    if (st["state"] == S2 and (st.get("prep") or {}).get("seq") == int(args["seq"])
            and (st["prep"].get("lift") == args.get("lift"))):
        import emit
        if emit.last_emitted(sid) >= st['version']:
            return _silent(st, 'prep_refire')
        return _prep_frame(sid, st)  # retry the undelivered saved drill
    st["state"] = S2
    st["rest"] = None
    st["prep"] = {"argv": [str(a) for a in args["argv"]], "seq": int(args["seq"]),
                  "lift": args.get("lift"), "table": args.get("table"),
                  "card": list(args["card"]), "button": args["button"],
                  "near": [float(w) for w in args.get("near") or []],
                  "gear_question": args.get('gear_question'),
                  "implement_question": args.get('implement_question'),
                  "primer": bool(args.get("primer")), "step": args.get("step"),
                  "done": list(args.get("done") or [])}
    st.pop('variant', None)  # a held setup question must be rebuilt after prep
    lead = _t("health.preparation.skip_say") if st.pop("preparation_skip_notice", False) else None
    return _prep_frame(sid, st, lead=lead)


def _on_variant_ask(sid, st, args, now):
    name = args["lift"]
    if st.get("variant") == name:
        return _silent(st, "variant_pending")
    st["variant"], st["lift"], st["state"] = name, name, S2
    st["prep"], st["rest"] = None, None
    return _variant_frame(sid, st, args)


def _variant_frame(sid, st, question, lead=None):
    rows = [[_btn(label, _cb(sid, st, "variant", variant))]
            for variant, label in question["options"]]
    return _frame(sid, st, ([lead] if lead else []) + question["card"], rows)


def _on_enter(sid, st, args, now):
    name = args.get("lift") or (_remaining_order(st) or [None])[0]
    st.pop('last_reported', None)
    if name not in st["plan"]:
        raise FlowError("unknown_lift", str(name))
    if name in st["closed"]:
        raise FlowError("lift_closed", name)
    frame = _begin_lift(sid, st, name, now)
    skipped = st.pop("preparation_skip_notice", False) or args.get("preparation_skipped")
    if skipped and 'stack_gate' in frame.get('facts', []):
        st['stack_gate_lead'] = _t("health.preparation.skip_say")  # with the set card
    elif skipped and not _increase_pending(st, name):
        frame["card"].insert(0, _t("health.preparation.skip_say"))
    return frame


def _on_next_lift(sid, st, args, now):
    st.pop('last_reported', None)
    if st.get('skipped_offer') and not args.get('lift'):
        return _current_frame(sid, st)
    nxt = args.get("lift") or _next_lift_name(st)
    if nxt is None:
        return _post_lifts(sid, st, st.get("lift"), [])
    return _begin_lift(sid, st, nxt, now)


def _unfinished_skipped(st, exclude=()):
    """Closed by skip, still owed work; completed lifts never reappear, and a
    lift skipped in this same step is never offered back (owner 2026-11-09)."""
    # AHLT-153: only a lift the owner put off (passed / later:true) is owed;
    # a lift he shortened or dropped counts as finished.
    return [n for n in st['order'] if n in st.get('passed', []) and n not in exclude
            and n in st.get('skipped', []) and n in st['closed'] and n not in st.get('reps_owed', {})
            and len(_working(st, n)) < int(_lift(st, n).get('sets') or 0)]


def _skipped_offer(sid, st, lead=None, exclude=()):
    """Pause before advancing, gated on owner-approved, locale-local copy.

    The owner selected candidate 1 and its line breaks on 2026-11-04 08:51.
    A missing locale-local key still keeps this flow inert.
    """
    # A passed-over lift is offered at most once (AHLT-85); a re-render of the
    # open offer keeps it.
    open_names = (st.get('skipped_offer') or {}).get('names') or []
    names = [n for n in _unfinished_skipped(st, exclude)
             if n not in st.get('passed_offered', []) or n in open_names]
    if not names:
        st.pop('skipped_offer', None)
        return None
    import ui_labels
    template = ui_labels._bundle(ui_labels.lang()).get('health.flow.skipped_ask')
    if not template:
        return None
    question = template.format(names=', '.join(_disp(st, n) for n in names))
    nxt = _next_lift_name(st)
    st['passed_offered'] = sorted(set(st.get('passed_offered', []))
                                  | (set(names) & set(st.get('passed', []))))
    st.update(state=S6, rest=None, pending=None, prep=None)
    st['skipped_offer'] = dict(names=names, next=nxt, lead=list(lead or []))
    rows = [[_btn(_t('health.flow.skipped_btn.resume', lift=_disp(st, n)),
                  _cb(sid, st, 'resume_skipped', n))] for n in names]
    rows.append([_btn(_t('health.flow.skipped_btn.next', lift=_disp(st, nxt)) if nxt
                      else _t('health.flow.skipped_btn.wrap'),
                      _cb(sid, st, 'continue_planned'))])
    # Keep exactly one empty line after the completed block. _frame filters
    # empty card entries, so the separator belongs to the question string.
    return _frame(sid, st, list(lead or []) + [("\n" if lead else "") + question], rows,
                  table_for=st.get('lift'), facts=['skipped_offer'])


def _lift_finished(sid, st, name, now, record):
    """S6: the lift ends. From here `decide` answers None for it, so no load
    line, start weight or closer can be composed about it again."""
    st.pop('last_reported', None)
    st["closed"].append(name)
    st["state"] = S6
    st["rest"] = None
    offer = _skipped_offer(sid, st, [record])
    if offer is not None:
        return offer
    if _pending_swap(st, name):
        # AHLT-77: the program question is its own message, after the sets.
        st['lift'] = name
        return _swap_program_frame(sid, st, [record])
    nxt = _next_lift_name(st)
    if nxt is None:
        return _post_lifts(sid, st, name, [record])
    # The transition is itself the next lift's entry.  Do not stop at an S6
    # start button: that made the owner acknowledge a transition the ledger
    # can perform deterministically.  _begin_lift keeps the R-L2-selected OPEN
    # lift and gives this same message its first outstanding row (warm-up when
    # one exists) and the normal set controls.
    transition = _t("health.flow.lift_done", lift=_disp(st, name), next=_disp(st, nxt))
    frame = _begin_lift(sid, st, nxt, now)
    frame["card"][:0] = [record, transition]
    frame['entry_lead'] = [record, transition]
    return frame


def _post_lifts(sid, st, name, lead, offer_skipped=True, exclude=()):
    """S7 POST: every lift is done or skipped. The cooldown / cardio cards are
    session-post's; this frame only says the sets are over and offers the close."""
    for key in BAR_QUESTIONS:
        st.pop(key, None)
    if offer_skipped:
        offer = _skipped_offer(sid, st, lead, exclude)
        if offer is not None:
            return offer
    st["state"] = S7
    st["rest"] = None
    card = list(lead) + [_t("health.flow.all_done")]
    return _frame(sid, st, card, [], table_for=name)


def _on_set_logged(sid, st, args, now):
    st.pop('last_reported', None)
    import cue
    import rest as R
    name = args.get("lift") or st.get("lift")
    if st["state"] in (S1, S2, S6, S7) or not name or name in st["closed"]:
        raise FlowError("no_open_lift", str(st["state"]))
    if _increase_pending(st, name):
        _lift(st, name)['increase_answer'] = 'typed'
    nxt = decide(st, name)
    if args.get('kind') is None and args.get('kg') is not None and nxt['kind'] == 'warmup':
        nxt = result_target(st, name, args['kg'])
        args = dict(args, seq=nxt.get('db_seq', args.get('seq')))
    kind = args.get("kind") or nxt["kind"]
    seq_in = args.get("seq")
    if kind == 'warmup' and seq_in is None and nxt['kind'] == 'warmup':
        # Explicit warmup events still need the planned row's durable identity.
        # Otherwise rebuilding the ladder leaves the performed row pending.
        target = result_target(st, name, args.get('kg'))
        current = _lift(st, name)['warmups'][nxt['seq'] - 1]
        seq_in = (target.get('db_seq') if target['kind'] == 'warmup' else None) or current.get('seq', -nxt['seq'])
    reclass_warmup = args.get("reclass_from_seq") is not None and kind == "warmup"
    if args.get("reclass_from_seq") is not None and 'stored_rows' not in args:
        old = int(args["reclass_from_seq"])
        old_kind = "working" if old >= 1 else "warmup"
        st["logs"][name] = [r for r in _log(st, name)
                            if not (r["kind"] == old_kind and r.get("seq") == old)]
    reclass_working = kind == 'working' and any(
        r['kind'] == 'warmup' and r.get('row_id') == args.get('row_id')
        for r in _log(st, name)) if args.get('row_id') is not None else False
    reconciled = False
    if 'stored_rows' in args:
        stored = {r['id']: r['set_seq'] for r in args['stored_rows']}
        by_seq = {seq: rid for rid, seq in stored.items()}
        kept = []
        before_rows = json.dumps(_log(st, name), sort_keys=True)
        for row in _log(st, name):
            rid = row.get('row_id') or by_seq.get(row.get('seq'))
            if rid not in stored:
                continue
            row.update(row_id=rid, seq=stored[rid],
                       kind='working' if stored[rid] >= 1 else 'warmup')
            if not any(r['row_id'] == rid for r in kept):
                kept.append(row)
        st['logs'][name] = kept
        reconciled = json.dumps(kept, sort_keys=True) != before_rows
    if seq_in is not None:
        # The DB row's set_seq (set-add's key). A re-fire of the same row, or a
        # correction of it, rewrites the ledger row in place -- never a second row.
        for row in _log(st, name):
            if ((args.get('row_id') is not None and row.get('row_id') == args['row_id'])
                    or (row['kind'] == kind and row.get('seq') == int(seq_in))):
                if reclass_working:
                    # A missing-RIR probe was completed in place by the writer.
                    # Rebuild that one flow row with its final working identity.
                    _log(st, name).remove(row)
                    break
                changed = reconciled
                if reconciled and kind == 'warmup':
                    st['rest'] = None
                    st['state'] = S4
                    st.pop('set_choice', None)
                for key, cast in (("kg", float), ("reps", int), ("rir", int),
                                  ("rir_is_lower_bound", int)):
                    if args.get(key) is not None and row.get(key) != cast(args[key]):
                        row[key] = cast(args[key])
                        changed = True
                _observe_bar_load(sid, st, name, row['kg'])
                if reclass_warmup:
                    return _on_warmup_reclass(sid, st,
                        {"ledger_done": True, "next_kg": args.get("next_kg")}, now)
                return _current_frame(sid, st) if changed else _silent(st, "set_refire")
    if st["rest"]:
        st["rest"]["spoke"] = True          # the owner is past this rest (R-R3)
    if args.get("kg") is not None:
        import stack_unit
        args = dict(args, kg=stack_unit.canonical(float(args["kg"])))
    kg = float(args["kg"]) if args.get("kg") is not None else nxt["kg"]
    s = {"kind": kind, "kg": kg, "reps": int(args.get("reps") or nxt["reps"]),
         "rir": args.get("rir"), "rir_is_lower_bound": int(args.get("rir_is_lower_bound") or 0),
         "at": args.get("recorded_at", now)}
    if args.get('saved_kind'):
        s['saved_kind'] = args['saved_kind']
    if (st.get('pending') or {}).get('owner_typed'):
        s['owner_typed'] = True
    import ui_labels
    if ui_labels.prescription_is_hold(_lift(st, name)):
        s.update(hold_sec=s['reps'], rir=None, rir_is_lower_bound=0)
        st.pop('hold_timer', None)
    if seq_in is not None:
        s['seq'] = int(seq_in)
    if args.get('row_id') is not None:
        s['row_id'] = args['row_id']
    work_rx = decide(st, name, int(seq_in) if seq_in is not None else len(_working(st, name)) + 1) \
        if kind == "working" else None
    if work_rx:
        # Capture before this observation can update the next-set capacity.
        s["target_reps"] = work_rx["reps"]
        s['target_rep_range'] = list(work_rx['rep_range'])
    if (work_rx and args.get("kg") is not None
            and abs(kg - work_rx["kg"]) > 1e-6
            and (seq_in is None or _lift(st, name).get("load_from_seq") != int(seq_in))):
        # A new code decision derived FROM this logged row belongs to the next
        # set. Otherwise the actual load the owner named still sticks (R-T6).
        st["facts"]["weights"][name] = kg
        import flow_adapter
        flow_adapter.persist_weight(st, name, kg)
    selected = st.get('selected_load') or {}
    s['owner_named'] = ((selected.get('lift') == name and selected.get('kind') == 'working')
                        or (_lift(st, name).get('projection_override') or {}).get('by') == 'owner')
    if kind == 'working' and _lift(st,name).get('owner_rep_range'):
        _lift(st,name).pop('owner_rep_range')
    _log(st, name).append(s)
    _observe_bar_load(sid, st, name, kg)
    ent = _lift(st, name)
    if (kind == 'warmup' and s.get('owner_typed') and s.get('rir') is not None
            and not s['rir_is_lower_bound']
            and not _working(st, name) and kg >= float(ent.get('kg') or 0)):
        # Measured capacity still informs the next prescription when RIR
        # classifies the observation as warmup. Never revert a heavier typed
        # load to an old light target or file this row as a working set.
        import flow_adapter
        flow_adapter.persist_reserve(st, name, dict(s, seq=0),
                                     decide(st, name, working_seq=1))
    if reclass_warmup:
        return _on_warmup_reclass(sid, st,
            {"ledger_done": True, "next_kg": args.get("next_kg")}, now)
    _advance_warmups(st, name, kg=kg, working=kind == 'working')
    if kind == "working":
        ent = _lift(st, name)
        if ent.get('estimate_confidence') == 'estimate' and s.get('rir') is not None:
            # An estimated load, measured by this first working set (R-INSESSION-RAISE-1116).
            s['calibration_set'] = True
            ent.update(estimate_confidence='lower_bound' if s['rir_is_lower_bound'] else 'calibrated',
                       calibrated_from=dict(kg=kg, reps=s['reps'], rir=s['rir']))
        import flow_adapter
        flow_adapter.persist_reserve(st, name, s, work_rx)
    st['pending'] = None
    st.pop('selected_load', None)
    st.pop('set_choice', None)
    if kind == 'warmup':
        # A completed probe can lower the working load. Publish the remaining
        # ladder from that decision before offering another weight button.
        import flow_adapter
        flow_adapter.refresh_prescriptions(st)
        _cap_warmups(st, name)
    seq = int(s.get('seq') or len(_working(st, name))) if kind == "working" else _warm_no(st, name, s.get('seq') == 0)
    # Owner layout (2026-10-23 07:32): the completed set stays in the quote;
    # the next-set line sits below it, outside the quote, in bold.
    record = '\n'.join(_done_block(st, name, s, seq))
    if kind == "working" and len(_working(st, name)) >= int(_lift(st, name).get("sets") or 0):
        return _finish_with_table(sid, st, name, now, record)
    nxt2 = decide(st, name)
    tip = cue.card(sid, _lift(st, name).get("cue_name") or name,
                   ("w" if nxt2["kind"] == "warmup" else "s") + str(nxt2["seq"]),
                   day=_day(st), slot=_lift(st, name).get("cue_slot"), tip_only=True)
    st.setdefault("pace", {}).pop(name, None)
    if kind == "working":
        pace = _pace(st, name, s, nxt2)
        if pace:
            st["pace"][name] = pace
    ask = _build_set_choice(st, name, s, seq)
    # Owner-confirmed set end (2026-11-09 08:16): the done block, the table and
    # the next card (or the choice question) are three separate messages.
    done, card = '\n'.join(_done_block(st, name, s, seq)), []
    if not ask:
        # One builder for warm-up and working logs; its next-set bullets are
        # the only next row (no _set_card + _next_line duplicate).
        done, nxt_card = _logged_working_card(sid, st, name, s, seq, nxt2, tip)
        card = [nxt_card]
    timer = None
    if kind == "working":                      # a warm-up never arms a rest (R-E12)
        sec = _rest_sec(st, name)
        st["rest"] = R.arm(len(_working(st, name)), sec, s["at"])
        _attach_tip(sid, st, tip, len(_working(st, name)), sec)
        if not ask and st['rest'].get('tip'):
            # Owner 2026-10-30 / 21-FINAL (2026-11-01): the approved card
            # already carries this set's one tip; markers must not repeat it.
            # See docs/reports/2026-11-01-set-ledger-and-card-r2/REPORT.md.
            st['rest']['tip']['sent'] = True
        st["state"], timer = S5, {"sec": sec, "n": len(_working(st, name)),
                                 "due_at": s["at"] + sec}
    else:
        st["state"] = S4
    kb = _set_keyboard(sid, st, name, nxt2)
    fr = _frame(sid, st, card, kb, timer=timer, table_for=name)
    fr['done'] = [done]
    if ask:
        fr['decision'] = [_choice_ask(st)]
    return fr


def _prep_cut_load(st, name, seq, kg):
    """True when `kg` is the load a whole-prep skip cut for this one set and no
    owner load stands: it belongs to that set only, never to the later ones."""
    import rep_targets
    ent = _lift(st, name)
    cut = rep_targets.adaptation(ent, seq).get('weight_kg')
    return bool(cut and kg is not None and cut < float(ent.get('kg') or 0)
                and abs(float(kg) - cut) < 1e-6
                and st['facts']['weights'].get(name) is None
                and (ent.get('projection_override') or {}).get('by') != 'owner')


def _build_set_choice(st, name, s, seq):
    """Ordinary and recovered observations use the same load/classification choice."""
    kg, kind = s['kg'], s['kind']
    band = _target_band(st, name, s)
    # One grid step, one explicit answer, on every working-set boundary.
    # Reps + reserve describe capacity; a short rep count alone cannot lower it.
    ask = False
    if kind == 'working' and band and s.get('rir') is not None:
        (lo, hi), (rlo, rhi) = band
        capacity = int(s['reps']) + int(s['rir'])
        # Only an estimated first set asks warm-up-or-main; an owner-named
        # load keeps the plain ask (owner 10/20, 10/30).
        first_easy = (seq == 1 and int(s['rir']) >= WARMUP_ASK_RIR
                      and s.get('calibration_set')
                      and (int(s['rir']) > rhi or s.get('rir_is_lower_bound') and int(s['rir']) >= rhi))
        direction = ('up' if first_easy or capacity > hi + rhi else
                     'down' if capacity < lo + rlo - 2 else None)
        if direction == 'up' and _prep_cut_load(st, name, seq, kg):
            direction = None  # the next set already goes back up
        points = _grid(st, name, kg)
        # Assist is inverse: a harder next set is LESS assistance (owner #16).
        harder = [p for p in points if (p < kg if _assisted(st, name) else p > kg)]
        easier = [p for p in points if (p > kg if _assisted(st, name) else p < kg)]
        candidates = harder if direction == 'up' else easier if direction == 'down' else []
        if candidates:
            import load_space
            proposed = load_space.nearest_point(kg, candidates, None)
            if direction == 'down' and not _assisted(st, name):
                # AHLT-84: the proposed load is the one predicted to land in
                # the range (band floor, band-high RIR), not just one step.
                import live_load
                fits = live_load.set_e1rm(kg, int(s['reps']), int(s['rir'])) / (1 + (lo + rhi) / 30.0)
                proposed = max((p for p in candidates if p <= fits + 1e-9),
                               default=min(candidates))
            if direction == 'up' and not _assisted(st, name):
                proposed = _measured_raise(st, name, s, band, candidates, proposed)
            more_lo = max(1, int(s['reps']) + int(s['rir']) - rhi)
            more_hi = max(more_lo, int(s['reps']) + int(s['rir']) - rlo)
            st['set_choice'] = dict(kg=kg, heavier=proposed, next_kg=proposed,
                direction=direction, reps=more_lo, more_lo=more_lo, more_hi=more_hi,
                row_id=s.get('row_id'), first_easy=bool(first_easy))
            import ui_labels
            if not (_assisted(st, name) or ui_labels.prescription_is_hold(_lift(st, name))):
                st['set_choice']['reason'] = dict(
                    reps=_t('health.flow.btn.reps', n=lo if lo == hi else '%s-%s' % (lo, hi)),
                    rir=rlo if rlo == rhi else '%s-%s' % (rlo, rhi),
                    done_reps=int(s['reps']),
                    # "4+" is the open-ended RIR button; a typed 5 stays 5.
                    done_rir=str(s['rir']) + ('+' if int(s['rir']) == 4 else ''))
            ask = True
    elif (kind == 'working' and not band and s.get('rir') is not None
          and seq == 1 and s['rir'] >= WARMUP_ASK_RIR
          and not _prep_cut_load(st, name, seq, kg)):
        # Preserve the existing first-set calibration when the program has no
        # target band; there is no known capacity interval to compare against.
        heavier = [p for p in _grid(st, name, kg)
                   if (p < kg if _assisted(st, name) else p > kg)]
        if heavier:
            import load_space
            step_up = load_space.nearest_point(kg, heavier, None)
            st['set_choice'] = dict(kg=kg, heavier=step_up, next_kg=step_up,
                direction='up', reps=int(s['reps']), more_lo=int(s['reps']),
                more_hi=int(s['reps']), row_id=s.get('row_id'), first_easy=True)
            ask = True
    return ask


def _measured_raise(st, name, s, band, heavier, one_step):
    """Owner 2026-11-16 07:37: a load measured in THIS session jumps to the
    load its set predicts; next-session progression stays one grid step.

    In-session measurement = a set logged while the lift was calibrating
    (first record), or a working set whose reps + RIR exceed the band top by
    more than the existing calibration margin. The set's e1RM (the pack's
    one formula) is back-solved at the band floor with the band-high RIR,
    the back-solve the calibration rules use, bounded by the existing
    next-weight search window (live_load.json next.search_high) and
    snapped DOWN onto the reachable grid. Within one step the one step
    stays. Owner example: 18 kg x 15 @ RIR 3, band 5-8 @ RIR 2-3 ->
    e1RM 28.8 -> 22.7 -> 22 kg on a 2 kg grid.
    """
    import live_load as LL
    (lo, hi), (rlo, rhi) = band
    rules = LL.rules()
    capacity = int(s['reps']) + int(s['rir'])
    # R-OLD-R3: once a working set of this lift already landed in the band
    # this session the load is established; a later easy set is not a new
    # measurement (one step stays).
    established = any(lo <= int(r['reps']) <= hi and r.get('seq') != s.get('seq')
                      for r in _working(st, name) if r.get('reps') is not None)
    measuring = (s.get('calibration_set')
                 or (not established
                     and capacity > hi + rhi + int(rules['calibration']['margin_reps'])))
    if not measuring:
        return one_step
    kg = float(s['kg'])
    predicted = LL.set_e1rm(kg, int(s['reps']), int(s['rir'])) / (1 + (lo + rhi) / 30.0)
    cap = kg * float(rules['next']['search_high'])
    reach = [p for p in heavier if p <= min(predicted, cap) + 1e-9]
    best = max(reach) if reach else one_step
    return best if best > one_step else one_step


def _silent(st, fact):
    """A frame that posts nothing (a re-fired write, a stale rest-done)."""
    return {"version": st["version"], "state": st["state"], "lift": st.get("lift"),
            "table": None, "card": [], "keyboard": [], "say_slot": {"kind": SAY_NONE},
            "timer": None, "facts": [fact], "repost": False}


STALE_TAP_NOTICE = '지난 카드 버튼이에요. 지금 카드를 다시 보내 드릴게요.'


def tap_key(args, version):
    return [int(args.get('ver', version)), args.get('event'), str(args.get('arg', ''))]


def stale_tap(sid, st, args):
    """An applied tap is idempotent; a different old button gets a visible answer.

    Reuse the saved card so prep/start/decision screens keep their own controls.
    Reposting does not invalidate selections already queued for this version.
    """
    if st.get('last_applied_tap') == tap_key(args, st['version']):
        return _silent(st, 'tap_replay')
    frame = st.get('current_frame')
    # The transport's receipt also covers post-block and free-session cards,
    # plus ledgers created before frame snapshots. Prefer what actually shipped.
    import inplace_delivery as D
    delivered = []
    for key, rec in D.session_actions(os.path.dirname(flow_dir()), sid):
        if ':retire:' in key:
            continue
        callbacks = [b['callback_data'].split('|') for row in rec['buttons'] for b in row]
        if any(len(c) >= 4 and c[0] == 'flow' and c[1] == str(sid)
               and c[2] == str(st['version']) for c in callbacks):
            delivered.append(rec)
    if delivered:
        rec = max(delivered, key=lambda r: r.get('sent_at', 0))
        frame = dict(_silent(st, 'stale_tap'), card=[rec['body']], keyboard=rec['buttons'])
    if not frame:
        # Ledgers created before current-frame snapshots were introduced.
        frame = (_prep_frame(sid, st) if st.get('prep') else
                 _on_start(sid, st, {}, time.time()) if st['state'] == S1 else
                 _current_frame(sid, st))
        st['current_frame'] = frame
        save(sid, st)
    frame = json.loads(json.dumps(frame))
    frame.update(version=st['version'], table=None, timer=None,
                 card=[STALE_TAP_NOTICE] + list(frame.get('card') or []),
                 facts=['stale_tap'], stale_tap=True)
    return frame


def _on_rest_done(sid, st, args, now):
    import rest as R
    # n comes from the ledger's own timer (emit spawns the worker with it), never
    # from set-arm's DB set_seq: the two counts differ whenever a warm-up rung or
    # a prep row precedes the working sets, which used to silence rest-done.
    n = int((st["rest"] or {}).get("n", -1)) if args.get("n") is None else int(args["n"])
    text = R.fire(st["rest"], n, now) if st["state"] == S5 else None
    if text is None:                           # stale or already spoken: silence
        return _silent(st, "rest_done_suppressed")
    st["state"] = S4
    name = st["lift"]
    nxt = decide(st, name)
    if st.get('set_choice'):
        dtip = take_done_tip(st)
        fr = _frame(sid, st, [text] + ([dtip] if dtip else []), _choice_keyboard(sid, st))
        fr['decision'] = [_choice_ask(st)]
        fr['rest_done'] = True
        return fr
    dtip = take_done_tip(st, raw=True)
    # The set card IS the next set; the old one-line bold next row under it
    # was a duplicate (owner 2026-11-01 held warmup-card-shape).
    card = _after([text], _set_card(st, name, nxt, tip=dtip))
    # No table: nothing was logged since the last one, so the owner's latest table
    # is still the newest; re-posting it would be a duplicate message (R-T1 is
    # "after each logged row").
    # The weight row stays the one the owner was looking at (AHLT-118).
    fr = _frame(sid, st, card, _set_keyboard(sid, st, name, nxt, window=_offered_weights(st)))
    fr['rest_done'] = True
    return fr


def _on_tap(sid, st, args, now):
    """Route a live keyboard tap; distinguish duplicates from old cards."""
    ver = int(args.get("ver", st["version"]))
    ev, arg = args.get("event"), args.get("arg", "")
    if ver != st["version"]:
        return stale_tap(sid, st, args)
    if ev == 'rest_done':
        return _on_rest_done(sid, st, {}, now)
    if ev == 'machine':
        return _answer_stack_machine(sid, st, arg, now)
    if ev == 'bar_kind':
        return _answer_bar_kind(sid, st, arg, now)
    if ev == 'bar_kind_unknown':
        return _answer_bar_kind(sid, st, None, now)
    if ev == 'fixed_bar_weights_unknown':
        return _answer_fixed_bar_weights(sid, st, None, now)
    if (st['state'] == S3 and not st.get('prep')
            and (st.get('bar_kind_question') or st.get('fixed_bar_weights_question'))
            and ev not in ('stop', 'enter', 'next_lift')):
        return _current_frame(sid, st)
    if ev == 'bar_weight_unknown':
        return _answer_bar_weight(sid, st, {}, now)
    if ev in ('resume_skipped', 'continue_planned'):
        offer = st.get('skipped_offer')
        if not offer:
            raise FlowError('skipped_choice_not_pending', str(ev))
        if ev == 'resume_skipped':
            if arg not in offer['names'] or arg not in _unfinished_skipped(st):
                raise FlowError('skipped_choice_not_pending', str(arg))
            return _on_reopen_lift(sid, st, {'lift': arg}, now)
        nxt = offer['next']
        st.pop('skipped_offer', None)
        return (_begin_lift(sid, st, nxt, now) if nxt else
                _post_lifts(sid, st, st.get('lift'), [], offer_skipped=False))
    if st.get('plate_question') and ev != 'plates':
        return _plate_question_frame(sid, st)
    if ev == 'plates':
        q = st.get('plate_question')
        if not q or arg not in ('place', 'carry', 'no'):
            raise FlowError('gear_choice_not_pending', str(arg))
        import training_gear as gear
        import flow_adapter
        db = st['env']['db']
        gear.load_step(db, q['place'])
        if gear.known(db, q['place'], q['item']) is not None:
            return _plate_question_frame(sid, st)
        gear.record(db, q['place'], q['item'], arg,
                    flow_adapter._session_date(db, sid), args.get('step_kg'))
        flow_adapter.resolve_plate_answer(st, q)
        st.pop('plate_question')
        return _begin_lift(sid, st, st['lift'], now)
    if ev == 'gear':
        question = (st.get('prep') or {}).get('gear_question')
        if not question or arg not in ('place', 'carry', 'no'):
            raise FlowError('gear_choice_not_pending', str(arg))
        import training_gear as gear
        import flow_adapter
        db = st['env']['db']
        if question.get('items'):
            if arg != 'no':
                raise FlowError('gear_choice_not_pending', str(arg))
            gear.record_list(db, question, day=flow_adapter._session_date(db, sid))
        else:
            gear.record(db, question['place'], question['item'], arg,
                        flow_adapter._session_date(db, sid))
        st['prep'].pop('gear_question')
        return _prep_frame(sid, st)
    if ev == 'complete':
        nxt = decide(st, st['lift'])
        if not nxt or (not nxt['kg'] and _lift(st).get('kind') not in ('bodyweight', 'assisted')):
            return _current_frame(sid, st)
        typed = st.get('pending') or {}
        import ui_labels
        if (typed.get('owner_typed') and typed.get('reps') and typed.get('seq') == nxt['seq']
                and ui_labels.prescription_is_hold(_lift(st))):
            nxt = dict(nxt, reps=int(typed['reps']), owner_typed=True)   # a hold's typed seconds
        st['pending'] = dict(nxt, completion=True)
        return _silent(st, 'prescribed_completion')
    if ev == "reps":
        nxt = decide(st, st['lift'])
        nxt = result_target(st, st['lift'], nxt['kg'])
        if not nxt['kg'] and _lift(st, st['lift']).get('kind') not in ('bodyweight', 'assisted'):
            return _current_frame(sid, st)
        # A value on the issued set card is past exercise entry. Reposting
        # ENTRY would run the preparation gate again and replace this card.
        previous_reps = (st.get('pending') or {}).get('reps', nxt['reps'])
        _open_selection(st)
        st['pending'] = dict(nxt, reps=int(arg))
        if _plain_warmup(_lift(st), nxt):
            warms = _lift(st).get('warmups') or []
            seq = nxt.get('db_seq', warms[nxt['seq'] - 1].get('seq', -nxt['seq']))
            return _on_set_logged(sid, st, dict(kind='warmup', seq=seq,
                kg=nxt['kg'], reps=int(arg), rir=4, rir_is_lower_bound=1), now)
        if st.get('current_frame') and int(arg) == previous_reps:
            # Re-selecting the already circled count changes nothing visible.
            # Keep this generation and its active RIR buttons; do not post the
            # identical card again (including typed "8회").
            return _silent(st, 'reps_selected')
        return _inplace_card(sid, st, st['lift'], nxt)
    if ev == "rir":
        p = st.get('pending') or decide(st, st['lift'])
        if not p or p['kind'] not in ('working', 'warmup'):
            return _current_frame(sid, st, lead=_t('health.flow.moved'))
        return _on_set_logged(sid, st, {'kg': p['kg'], 'kind': p['kind'],
                                       'seq': p.get('db_seq'),
                                       'reps': p['reps'], 'rir': int(str(arg).rstrip('+')),
                                       'rir_is_lower_bound': int(str(arg) == '4+')}, now)
    if ev == "set_logged" and str(arg).startswith("w:"):
        raise FlowError('input_required', 'weight -> reps -> RIR')
    if ev == "enter" or ev == "next_lift":
        return _on_next_lift(sid, st, {"lift": arg or None}, now) if ev == "next_lift" \
            else _on_enter(sid, st, {"lift": arg}, now)
    if ev == 'condition':
        return _on_condition(sid, st, {'choice': arg}, now)
    if ev == "weight":
        return _set_weight(sid, st, {"kg": float(arg)}, now)
    if ev == 'increase':
        name = st.get('lift')
        if not _increase_pending(st, name) or arg not in ('previous', 'planned'):
            return _current_frame(sid, st)
        import flow_adapter
        flow_adapter.choose_increase(st, name, arg)
        return _begin_lift(sid, st, name, now)
    if ev in ("swap_program", "swap_today"):
        return _on_swap_answer(sid, st, {"choice": ev.split("_", 1)[1]}, now)
    if ev in ('dash_load', 'dash_reps'):
        return _on_dash_answer(sid, st, ev, str(arg), now)
    if ev == 'load_change':
        choice = st.pop('set_choice', None)
        if choice:
            name = st['lift']
            st['facts']['weights'][name] = choice['next_kg']
            import flow_adapter
            flow_adapter.persist_weight(st, name, choice['next_kg'])
        return _current_frame(sid, st)
    if ev == "warmup_reclass":
        # The button sets exactly the load its label names (owner 13:37).
        choice = st.get('set_choice') or {}
        return _on_warmup_reclass(sid, st, {'next_kg': choice['next_kg']}
                                  if choice.get('next_kg') is not None else {}, now)
    if ev == 'keep_working':
        choice = st.pop('set_choice', None)
        if choice:
            name = st['lift']
            st['facts']['weights'][name] = choice['kg']
            ent = _lift(st, name)
            seq = len(_working(st, name)) + 1
            if _reasoned(choice) and choice.get('direction') == 'down':
                # Keeping the load keeps the programmed rep target; the set
                # just done never shrinks it out of range.
                planned = int((decide(st, name, seq) or {}).get('reps') or ent.get('reps')
                              or ent['rep_range'][0])
                band = ent.get('rep_range')
                if band:
                    planned = min(max(planned, int(band[0])), int(band[-1]))
                ent.pop('owner_rep_range', None)
            else:
                ent['owner_rep_range'] = [choice.get('more_lo',choice['reps']), choice.get('more_hi',choice['reps'])]
                ent['reps'] = planned = choice['reps']
            for n in range(seq, int(ent.get('sets') or 0) + 1):
                ent.setdefault('targets', {})[str(n)] = (choice['kg'], planned)
            if st.get('env', {}).get('db'):
                import flow_adapter as A
                ov = A._script('set-table').read_override(sid, name)
                ov.update(weight_kg=choice['kg'], reps=planned, by='owner')
                ov.pop('owner_rep_range', None)
                if ent.get('owner_rep_range'):
                    ov['owner_rep_range'] = ent['owner_rep_range']
                A._script('set-arm').write_override(sid, name, ov)
                ent['projection_override'] = ov
        return _current_frame(sid, st)
    if ev == "stop":
        return _on_stop(sid, st, {'post_stopped': args.get('post_stopped')}, now)
    raise FlowError("unknown_tap", str(ev))


def prose_weight_kg(raw):
    """One weight stated inside a sentence ("빈 바 무게 20키로야"): exactly one
    number, and it carries a unit. Anything with a second number is not prose
    this parser may guess at (a set, a time, a count)."""
    text = str(raw).strip()
    nums = re.findall(r'\d+(?:\.\d+)?', text)
    mass = re.search(r'(?<![\w.])(\d+(?:\.\d+)?)\s*(kg|킬로그램|키로그램|킬로|키로|lb|파운드)(?![a-z])', text, re.I)
    if len(nums) != 1 or not mass:
        return None
    if re.match(r'\s*(?:단위|간격|증분)', text[mass.end():]):
        return None   # "5키로단위" is a stack's step, never a load
    kg = float(mass[1])
    if mass[2].lower() in ('lb', '파운드'):
        kg = round(kg * 0.45359237, 1)
    return kg if math.isfinite(kg) and kg > 0 else None


def _bar_mass_kg(raw, *, photo=False):
    """Text defaults to kg; a photo must show one printed number and unit."""
    pattern = r'(\d+(?:\.\d+)?)\s*(kg|킬로그램|키로그램|킬로|키로|lb|파운드)'
    if photo:
        matches = list(re.finditer(r'(?<![\w.])' + pattern + r'(?!\w)', str(raw), re.I))
        mass = matches[0] if len(matches) == 1 else None
    else:
        mass = re.fullmatch(pattern + '?', str(raw).strip(), re.I)
    if not mass:
        return None if photo else prose_weight_kg(raw)
    kg = float(mass[1])
    if (mass[2] or '').lower() in ('lb', '파운드'):
        kg = round(kg * 0.45359237, 1)
    return kg if math.isfinite(kg) else None


def prep_equipment_target(st):
    """Identity of the pending drill action, independent of its host lift."""
    prep = st.get('prep') or {}
    argv = prep.get('argv') or []
    if (prep.get('gear_question') or prep.get('implement_question')
            or '--drill-code' not in argv or len(argv) < 5):
        return None
    return dict(drill_code=argv[argv.index('--drill-code') + 1],
                slot=argv[2], prep_seq=int(argv[3]))


def _bare_weight(raw):
    return re.fullmatch(
        r'(\d+(?:\.\d+)?)\s*(?:%s)\s*(?:야|이야|요|이에요|예요)?[.!]?' % KG_UNITS,
        str(raw).strip(), re.I)


_NAMED_WEIGHT = re.compile(
    r'(?P<who>[^\d]*[^\d\s])\s*(?<![\d.])(?P<load>(?P<kg>\d+(?:\.\d+)?)\s*'
    r'(?:(?:kg|킬로그램|키로그램|킬로|키로)\s*(?:(?:으)?로)?|(?:으)?로)'
    r'(?:\s*(?:할게(?:요)?|할래(?:요)?|바꿔(?:\s*줘)?(?:요)?|해\s*줘(?:요)?))?)[.!]?', re.I)


def named_weight(st, raw):
    """"<lift> 60으로": (the session lift those words name, kg, the load words).
    The lift is None when the words name a lift this session does not hold;
    the whole result is None when they name no lift at all."""
    match = _NAMED_WEIGHT.fullmatch(str(raw).strip())
    if not match or float(match['kg']) <= 4:
        return None
    who = re.sub(r'(?:\s*(?:무게|중량))?(?:은|는|을|를|도)?(?:\s*(?:무게|중량))?$', '',
                 match['who'].strip()).strip()
    hits, code = lift_hits(st, who)
    if len(hits) == 1:
        return hits[0], float(match['kg']), match['load']
    return (None, float(match['kg']), match['load']) if hits or code else None


def lift_hits(st, who):
    """(session lifts those words name, the catalog's reading of them)."""
    key = lambda words: re.sub(r'[\s_]+', '', str(words)).lower()
    if len(key(who)) < 2:
        return [], None
    from exercise_catalog import resolve_name
    code = resolve_name(who, (st.get('env') or {}).get('db'))
    names = {n: {key(n), key(_disp(st, n)), key(st['plan'][n].get('display') or n)}
             for n in st.get('order') or [] if n in st['plan']}
    # Exact shown name, then the catalog's reading, then a shortened name
    # ("체스트 프레스" for the machine's full one).
    hits = ([n for n in names if key(who) in names[n]]
            or [n for n in names if n == code]
            or [n for n in names if any(v.endswith(key(who)) for v in names[n])])
    current = (st.get('prep') or {}).get('lift') or st.get('lift')
    if current in hits:
        hits = [current]
    return hits, code


_TO_LOAD = re.compile(r'\d\s*(?:kg|킬로그램|키로그램|킬로|키로)?\s*(?:으)?로', re.I)
_BARE_TO = re.compile(r'(\d+(?:\.\d+)?)\s*(?:으)?로(?:\s*(?:할게(?:요)?|할래(?:요)?|'
                      r'바꿔(?:\s*줘)?(?:요)?|해\s*줘(?:요)?))?[.!]?')


class CardLoad(dict):
    """A set read from a reply that typed no weight: its `kg` is the card's own
    stored load, so it is never converted or asked about (AHLT-157)."""


def parse_text(st, raw):
    """The typed card input. On a pound stack the owner types the stack's own
    numbers (AHLT-119): a load without a kg word is pounds, stored as kg."""
    name = st.get('lift')
    if st.get('prep') or st.get('state') not in (S3, S4, S5) or not name \
            or _unit(st, name) != 'lb' or re.search('(?:%s)' % KG_UNITS, str(raw), re.I) \
            or any(st.get(key) for key in BAR_QUESTIONS):
        return _parse_card_text(st, raw)
    import stack_unit
    # a typed `lb` is a weight word: read it by the grammar a kg word takes
    bare = re.sub(r'(?<=\d)\s*(?:lbs?|\ud30c\uc6b4\ub4dc)(?![A-Za-z])', 'kg', str(raw), flags=re.I)
    parsed = _parse_card_text(st, bare)
    if not parsed:
        said = _parse_card_text(st, raw)    # prose with its own unit word
        numbers = re.findall(r'\d+(?:\.\d+)?', str(raw))
        if said and said.get('kg') and bare != str(raw) and len(numbers) == 1:
            said = dict(said, kg=stack_unit.lb_to_kg(numbers[0]))
        return said
    if 'owner_words' in parsed:
        parsed = dict(parsed, owner_words=str(raw).strip())    # as typed, not rewritten
    key = 'load' if parsed.get('event') == 'next_load' else 'kg'
    # a typed weight is always the stack's own number, even when it equals the
    # card's kg; the card's own load is already stored kg
    if parsed.get(key) and not isinstance(parsed, CardLoad):
        parsed = dict(parsed, **{key: stack_unit.lb_to_kg(parsed[key])})
    return parsed


def _rep_reach(st):
    """The most reps this lift ever asks: its served rep band top and the reps
    of the warm-ups it uses. A number above it is never a rep count."""
    import rep_targets
    ent = _lift(st)
    counts = [int(b) for b in rep_targets.band(ent, ent.get('reps')) if b]
    counts += [int(w['reps']) for w in ent.get('warmups') or [] if w.get('reps')]
    return max(counts or [0])


def _makeable(st, n, card):
    """N is a load this lift's machine or bar can make: the loads the pack
    computes for the lift (one reader, `_grid`) and the card's own load. A
    plate machine whose loads are not measured makes any load from its lightest
    known one up (its warm-ups, working load and logged sets): a plate stack
    has no rungs between them, but nothing under its lightest."""
    ent = _lift(st)
    if ent.get('unmeasured_plate_grid'):
        known = [card] + [float(w['kg']) for w in ent.get('warmups') or [] if w.get('kg')] \
            + [float(r['kg']) for r in _log(st, st['lift']) if r.get('kg')]
        return n >= min(k for k in known if k > 0)
    return any(abs(n - float(p)) < 1e-6 for p in list(_grid(st, st['lift'], card)) + [card])


def _dash_reading(st, load, reps, raw):
    """What a typed `N-M` means is decided by the card's kind (owner 2026-12-07
    10:20, AHLT-151). A warm-up card: load-reps. A working card: reps-RIR at
    the card's load. When that reading is impossible here it asks, never a
    silent other reading: a warm-up load the lift cannot make, a working-set
    RIR outside 0-4 or reps beyond what the lift ever asks.
    Returns 'load' (N kg x M reps), 'rir' (N reps at the card's load, RIR M)
    or 'ask'. Only a plain dash is ambiguous: `/`, `x`, a space, a decimal or
    a unit word is load x reps."""
    if not re.fullmatch(r'\d+\s*-\s*\d+', raw) or '.' in load:
        return 'load'
    nxt = decide(st, st['lift'])
    if not nxt or nxt.get('kg') is None:
        return 'load'
    n = float(load)
    if nxt.get('kind') == 'warmup':
        kg = n
        if _unit(st, st['lift']) == 'lb':       # typed pounds against kg loads
            import stack_unit
            kg = stack_unit.canonical(n * stack_unit.KG_PER_LB)
            kg = round(kg, stack_unit.KG_DIGITS)
        return 'load' if _makeable(st, kg, float(nxt['kg'])) else 'ask'
    # a rep count the lift never asks for is not a silent reps reading,
    # whether or not N is also a load this lift can make
    # (a set may overshoot its band, so up to twice the reach still reads as reps)
    absurd = n > 2 * _rep_reach(st)
    return 'rir' if 0 <= int(reps) <= 4 and not absurd else 'ask'


def _load_ok(st, load):
    """A typed 0 kg is a set only where 0 is a real load: a bodyweight or
    assisted lift, or an empty plate-loaded machine (AHLT-81/109)."""
    return (float(load) > 0 or _lift(st).get('kind') in ('bodyweight', 'assisted')
            or _empty_machine(st))


def _bodyweight_word_reps(st, raw):
    """`맨몸 6회` on a loaded lift is those reps at the card's own pending load,
    never 0 kg. A bodyweight or assisted lift keeps its own reading."""
    if _lift(st).get('kind') in ('bodyweight', 'assisted'):
        return None
    from pathlib import Path
    patterns = json.loads(Path(__file__).with_name('typed_input_patterns.json').read_text())
    if not re.search(patterns['bodyweight_word'], str(raw), re.I):
        return None
    count = _warmup_count(raw)
    nxt = decide(st, st['lift'])
    if count and nxt and nxt.get('kg'):
        return CardLoad(kg=float(nxt['kg']), reps=count)
    return None


def _outcome_only(raw):
    """`8-2` / `8회 2`: reps and RIR with no weight typed (the card's load applies)."""
    return (re.fullmatch(r'([1-9]\d*)\s*-\s*([0-4]\+?)', raw)
            or re.fullmatch(r'([1-9]\d*)\s*(?:%s)\s*[,/]?\s*(?:rir\s*)?([0-4]\+?)'
                            % _t('health.flow.typed.reps_word'), raw, re.I))


def _names_other_lift(st, raw):
    """Words before the number ("체스트 프레스 12회") that name a lift the pack
    knows (on the plan or in the lift inventory) other than the card's own:
    the count belongs to that lift and is kept for the later add (AHLT-146).
    Any other leading word ("맨몸", "웜업", "그냥") leaves the count to this
    card; no word list to grow."""
    m = re.match(r'\s*([가-힣][가-힣 ]{1,24}?)\s*\d', str(raw))
    if not m or len(m[1].strip()) < 2:
        return False
    who = m[1].strip()
    current = (st.get('prep') or {}).get('lift') or st.get('lift')
    key = lambda words: re.sub(r'[\s_]+', '', str(words)).lower()
    names = {n: {key(n), key(_disp(st, n)), key(st['plan'][n].get('display') or n)}
             for n in st.get('order') or [] if n in st['plan']}
    hits = [n for n in names if key(who) in names[n]]
    if hits:
        return hits != [current]
    # The lift inventory: a registered / catalog lift, read by exact name only
    # (the catalog's nearest-match fallback would call "맨몸" a squat).
    import exercise_catalog as ec
    db = (st.get('env') or {}).get('db')
    code = (ec._name_index().get(ec._name_key(ec.bar_loading_name(who)))
            or ((ec.kit_identity(db, who) if db else ec.cached_identity(who)) or {}).get('code'))
    if code:
        return code != current
    # A name the pack has not met yet is still a lift when its movement word
    # (the last word of a lift name: 프레스, 스쿼트, 컬 ...) is one the pack's
    # own lift names end in; read from the catalog and the plan, no hand list.
    words = who.split()
    labels = [_disp(st, n) for n in names] + [st['plan'][n].get('display') or n for n in names]
    import ui_labels
    labels += [ui_labels.exercise_ko(c) for c in set(ec._name_index().values())]
    tail = lambda label: re.sub(r'\([^)]*\)', ' ', str(label)).split()[-1:]
    movements = {w for label in labels for w in tail(label)}
    return len(words) >= 2 and words[-1] in movements


def _warmup_count(raw):
    """The one count a warm-up reply states, else None: a bare whole number or
    a sentence with a single number said as a count. A reply that names a load
    unit or carries a second number is not a bare count."""
    from pathlib import Path
    raw = str(raw).strip()
    if len(re.findall(r'\d+(?:\.\d+)?', raw)) != 1 or re.search(
            r'(?:%s|lbs?|\ud30c\uc6b4\ub4dc)(?![A-Za-z])' % KG_UNITS, raw, re.I):
        return None
    if re.fullmatch(r'[1-9]\d*', raw):
        return int(raw)
    patterns = json.loads(Path(__file__).with_name('typed_input_patterns.json').read_text())
    found = re.search(patterns['warmup_count_words'], raw, re.I)
    return int(found[1]) if found and int(found[1]) > 0 else None


def _parse_card_text(st, raw):
    """Complete set input or an explicit warm-up skip in a known input phase.
    Which lift typed numbers belong to is `typed_route`'s question."""
    prep = st.get('prep') or {}
    got = _parse_text(st, raw)
    if (got and set(got) == {'kg'} and not prep and st.get('lift') and _TO_LOAD.search(str(raw))
            and '웜업' not in str(raw) and not any(st.get(key) for key in BAR_QUESTIONS)
            and (decide(st, st['lift']) or {}).get('kind') == 'warmup'):
        got['scope'] = 'working'
    return got


def _parse_text(st, raw):
    named = (named_weight(st, raw) if st.get('state') in ACTIVE and not any(
        st.get(key) for key in BAR_QUESTIONS) else None)
    if named:
        # A weight goes to the lift it names, never to the one on screen.
        name, kg, load = named
        prep = st.get('prep') or {}
        if name is None:
            return None
        if prep or name != st.get('lift'):
            return None
        raw = load
    if st.get('prep'):
        prep = st['prep']
        # A stated load belongs to the visible preparation drill, even when an
        # older ledger still carries a deferred question for the main lift.
        if prep.get('gear_question') or prep.get('implement_question'):
            return None
        # A measured result is stored as typed even when the drill carried no
        # estimated load; only the bare-weight form needs that load slot.
        has_weight = '--weight' in prep.get('argv', [])
        value = str(raw).strip()
        argv = prep['argv']
        code = argv[argv.index('--drill-code') + 1] if '--drill-code' in argv else None
        value = _strip_exercise_prefix(value, code, (st.get('env') or {}).get('db'))
        performed = typed_match('prep_result', value)
        if performed and float(performed[1]) > 0 and int(performed[2]) > 0:
            return dict(prep_result=True, kg=float(performed[1]), reps=int(performed[2]))
        target = prep_equipment_target(st)
        increment = re.fullmatch(
            r'(\d+(?:\.\d+)?)\s*(?:%s)\s*(?:단위|씩|간격|증분)\s*'
            r'(?:야|이야|요|이에요|예요)?[.!]?' % KG_UNITS, value, re.I)
        if (target and increment and math.isfinite(float(increment[1]))
                and float(increment[1]) > 0):
            return dict(event='prep_equipment', step_kg=float(increment[1]), **target)
        weight = _bare_weight(value) or re.fullmatch(
            r'(\d+(?:\.\d+)?)\s*(?:kg|킬로그램|키로그램|킬로|키로)\s*(?:로\s*)?'
            r'(?:할게(?:요)?|할래(?:요)?)?[.!]?', value, re.I)
        if has_weight and weight and math.isfinite(float(weight[1])) and float(weight[1]) > 0:
            if target:
                return dict(event='prep_equipment', kg=float(weight[1]), **target)
            return {'kg': float(weight[1])}
        return None
    if st.get('state') not in (S3, S4, S5) or not st.get('lift'):
        return None
    raw = str(raw).strip()
    # A named observation is accepted only for the card's own lift.
    raw = _strip_exercise_prefix(raw, st['lift'], (st.get('env') or {}).get('db'),
                                names=(_disp(st, st['lift']), _lift(st).get('display')))
    if any(st.get(key) for key in BAR_QUESTIONS) and re.fullmatch(
            r'(?:잘\s*)?모르겠(?:어요|습니다|음)[.!]?|둘\s*다\s*(?:잘\s*)?모르겠어요[.!]?', raw):
        key = next(key for key in BAR_QUESTIONS if st.get(key))
        return {'bar_unknown': key}
    if st.get('bar_kind_question'):
        from exercise_catalog import named_axes
        method = named_axes(raw).get('loading_method')
        return {'bar_kind': method} if method else None
    if st.get('fixed_bar_weights_question'):
        if not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]+)?\s*(?:kg|킬로그램|키로그램|킬로|키로)?[\s,/]*)+', raw, re.I):
            return None
        points = [float(n) for n in re.findall(r'[0-9]+(?:\.[0-9]+)?', raw)]
        return {'fixed_bar_weights': points} if points and all(n > 0 for n in points) else None
    if st.get('bar_weight_question'):
        kg = _bar_mass_kg(raw)
        return {'kg': kg} if kg is not None else None
    nxt_kind = (decide(st, st['lift']) or {}).get('kind')
    if nxt_kind == 'warmup' and re.fullmatch(
            r'(?:바로\s*본\s*세트|웜업\s*그만|건너뛰기|\uc2a4\ud0b5)[.!]?', raw):
        return {'event': 'skip_warmups'}
    gap = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(?:%s)\s*(?:은|는|이|가)?\s*'
                       r'(?:없(?:어|어요|음|네|네요|습니다|다)|안\s*돼(?:요)?)[.!]?' % KG_UNITS, raw, re.I)
    if gap and math.isfinite(float(gap[1])) and float(gap[1]) > 0:
        # "10키로 없어": the gym lacks that load. It is a gap, never a selection.
        return {'event': 'missing', 'kg': float(gap[1]), 'owner_words': raw}
    later = typed_match('next_load', raw)
    if later and math.isfinite(float(later[2])) and float(later[2]) > 0:
        # Owner 2026-11-16 "next warm-up 60": a later set's load, not a result.
        return {'event': 'next_load', 'load': float(later[2]),
                'target': 'set' if '\uc138\ud2b8' in later[1] else 'warmup'}
    if nxt_kind == 'working' and SKIP_WORDS.fullmatch(raw):
        # Owner 2026-11-09: on a working row the same word skips the lift.
        return {'event': 'skip_lift'}
    if st.get('pending') and re.fullmatch(r'(?:[0-4]|4\+)', raw):
        return {'event': 'rir', 'arg': raw}
    working = re.fullmatch(
        r'(?:워킹\s*세트|본\s*세트|working\s*sets?)\s*'
        r'(\d+(?:\.\d+)?)\s*(?:kg|킬로그램|키로그램|킬로|키로)?\s*'
        r'(?:(?:로\s*)?(?:할거야|할\s*거야|할게(?:요)?|할래(?:요)?))?[.!]?', raw, re.I)
    if working and math.isfinite(float(working[1])) and float(working[1]) > 0:
        return {'kg': float(working[1]), 'scope': 'working'}
    # Until another set is logged, an effort-only reply corrects the last
    # warm-up. A pending reps selection keeps its existing bare-RIR meaning.
    effort = (re.fullmatch(r'RIR\s*([0-4])\s*(\+)?', raw, re.I)
              or re.fullmatch(r'([0-4])\s*개\s*남았어(?:요)?[.!]?', raw)
              or re.fullmatch(r'([0-3])', raw))
    log = _log(st, st['lift'])
    if effort and log and log[-1]['kind'] == 'warmup':
        if not (raw.endswith('+') and effort[1] != '4'):
            return {'event': 'warmup_rir', 'arg': effort[1],
                    'rir_is_lower_bound': int(raw.endswith('+'))}
    if nxt_kind == 'warmup':
        # A warm-up commits on its count alone, tapped or typed (AHLT-101): a
        # count said in words is that count at the card's own load. A bare
        # number is one only inside the card's reps row, as on every card;
        # outside it, it is a weight (AHLT-157).
        count = None if _names_other_lift(st, raw) else _warmup_count(raw)
        nxt = decide(st, st['lift'])
        if count and nxt and raw.isdigit() and count not in _reps_window(st, nxt):
            count = None
        if count and nxt and nxt.get('kg') is not None:
            return CardLoad(kg=float(nxt['kg']), reps=count)
    bare = _bodyweight_word_reps(st, raw)
    if bare:
        return bare
    triple = typed_match('load_reps_rir', raw)
    if triple and (float(triple[1]) > 0 or _empty_machine(st)) and (not triple[3].endswith('+') or triple[3] == '4+'):
        return {'kg': float(triple[1]), 'reps': int(triple[2]), 'rir': triple[3]}
    pair = typed_match('load_reps', raw)
    reading = _dash_reading(st, pair[1], pair[2], raw) if pair else None
    if reading == 'ask':
        return {'event': 'dash_ask', 'load': pair[1], 'reps': int(pair[2])}
    if reading == 'load' and _load_ok(st, pair[1]):
        return {'kg': float(pair[1]), 'reps': int(pair[2])}
    # At an armed prescription the owner may report only the outcome.  Do not
    # reinterpret `8-2` as a weight: it is reps-RIR at the card's shown load.
    outcome = _outcome_only(raw)
    if outcome and (not outcome[2].endswith('+') or outcome[2] == '4+'):
        nxt = decide(st, st['lift'])
        if nxt and nxt.get('kg') is not None:
            return CardLoad(kg=float(nxt['kg']), reps=int(outcome[1]), rir=outcome[2])
    pair = typed_match('load_reps_words', raw)
    if pair and int(pair[2]) > 0 and _load_ok(st, pair[1]):
        return {'kg': float(pair[1]), 'reps': int(pair[2])}
    weight = _bare_weight(raw)
    if weight:
        return {'kg': float(weight[1])}
    said = prose_weight_kg(raw)
    if said is not None:
        return {'kg': said}
    to = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(?:으)?로(?:\s*(?:할게(?:요)?|할래(?:요)?|'
                      r'바꿔(?:\s*줘)?(?:요)?|해\s*줘(?:요)?))?[.!]?', raw)
    if to and float(to[1]) > 4:
        # "60으로" (AHLT-148): a load, unless the number is on the card's own
        # reps row -- that one is left to the agent.
        nxt = decide(st, st['lift'])
        if nxt and not (to[1].isdigit() and int(to[1]) in _reps_window(st, nxt)):
            return {'kg': float(to[1])}
    if (re.fullmatch(r'\d+(?:\.\d+)?', raw)
            and float(raw) > 4 and (st.get('pending') or st.get('selected_load'))):
        # Outside the selected reps window a bare number replaces the load.
        nxt = decide(st, st['lift'])
        if nxt and (not raw.isdigit() or int(raw) not in _reps_window(st, nxt)):
            return {'kg': float(raw)}
    if not st.get('pending'):
        if st.get('selected_load') and re.fullmatch(r'[1-9]\d*\s*(?:회)?', raw):
            return {'reps': int(raw.removesuffix('회').strip())}
        nxt = decide(st, st['lift'])
        visible = nxt and (nxt.get('kg') or _lift(st).get('kind') in ('bodyweight', 'assisted'))
        only = re.fullmatch(r'([1-9]\d*)\s*(?:%s)' % _t('health.flow.typed.reps_word'), raw, re.I)
        if visible and only:
            # Reps-only at the card's prescribed weight (owner #18).
            return CardLoad(kg=float(nxt['kg'] or 0), reps=int(only[1]))
        if not st.get('selected_load') and re.fullmatch(r'\d+(?:\.\d+)?', raw):
            # A bare integer inside the card's own reps row is that reps
            # button typed; any other number keeps the weight shortcut.
            if visible and re.fullmatch(r'[1-9]\d*', raw) and int(raw) in _reps_window(st, nxt):
                return CardLoad(kg=float(nxt['kg'] or 0), reps=int(raw))
            return {'kg': float(raw)}
    return None


# ---- AHLT-146: the one place that decides where typed numbers go -------------
# Numbers go to the lift the owner named; with no name, to the lift reported
# last, else the lift in hand. An open prep / mat card takes only a value in its
# own unit. Pure: no writes; the only lookups are the catalog's names.
_DONE_TAIL = re.compile(r'(?<=[\d회+트초])\s*(?:했어요|했어|했습니다|했다|했음|함|끝냈어요|끝냈어|끝|완료)\s*[.!]?$')
_BULK = re.compile(r'(?:(\d+(?:\.\d+)?)\s*(?:%s)?\s*(?:(?:으)?로\s*)?)?([1-9]\d?)\s*(?:세트|셋트)' % KG_UNITS, re.I)
_REPS_ONLY = re.compile(r'([1-9]\d*)\s*(?:회|개|reps?)', re.I)
_SECS_ONLY = re.compile(r'([1-9]\d*)\s*(?:초|secs?|seconds?)', re.I)   # a hold's typed seconds
_OUTCOME_SET = re.compile(
    r'(?:\d+(?:\.\d+)?\s*(?:%s)?\s*[-/x]\s*[1-9]\d*(?:\s*[-/]\s*[0-4]\+?)?|[1-9]\d*\s*-\s*[0-4]\+?)'
    % KG_UNITS, re.I)
_FIRST_SET = re.compile(r'^1\s*세트\s*')


def set_values(rest):
    """The set the words report, or None: dict(text, kg, reps, rir, first,
    form). `text` is the set without a leading "1세트" or a trailing "했어"."""
    text = _DONE_TAIL.sub('', str(rest).strip()).strip()
    body = _FIRST_SET.sub('', text)
    out = dict(text=body, kg=None, reps=None, rir=None, first=body != text, form=None)
    triple = typed_match('load_reps_rir', body)
    if triple and (not triple[3].endswith('+') or triple[3] == '4+'):
        return dict(out, kg=float(triple[1]), reps=int(triple[2]), rir=triple[3], form='triple')
    outcome = re.fullmatch(r'([1-9]\d*)\s*-\s*([0-4]\+?)', body)
    if outcome and int(outcome[1]) <= 50:    # `8-2` is reps-RIR at the card's load
        return dict(out, reps=int(outcome[1]), rir=outcome[2], form='outcome')
    pair = typed_match('load_reps', body) or typed_match('load_reps_words', body)
    if pair and int(pair[2]) > 0:
        return dict(out, kg=float(pair[1]), reps=int(pair[2]), form='pair')
    only = _REPS_ONLY.fullmatch(body)
    if only:
        return dict(out, reps=int(only[1]), form='reps')
    secs = _SECS_ONLY.fullmatch(body)
    if secs:
        # Seconds name a hold's set only; _route drops them for a rep lift.
        return dict(out, reps=int(secs[1]), form='seconds')
    return None


def _is_hold_lift(st, name):
    import ui_labels
    return name in (st.get('plan') or {}) and ui_labels.prescription_is_hold(_lift(st, name))


def lift_takes_input(st, name):
    """True when `name` is a planned lift that still owes working sets."""
    plan = st.get('plan') or {}
    if name not in plan or name in (st.get('closed') or []):
        return False
    return len(_working(st, name)) < int(_lift(st, name).get('sets') or 0)


def _mat_prep(prep):
    argv = prep.get('argv') or []
    return bool(prep.get('primer')) or (len(argv) > 2 and str(argv[2]) == 'session')


def _drill_code(prep):
    argv = prep.get('argv') or []
    return argv[argv.index('--drill-code') + 1] if '--drill-code' in argv else None


def _prep_carries_load(prep):
    """A prep drill takes a typed kg x reps only when it can carry a load."""
    if _mat_prep(prep):
        return False
    if '--weight' in (prep.get('argv') or []):
        return True
    code = _drill_code(prep)
    if not code:
        return True
    from exercise_identity import resolve
    identity = resolve(code)
    return bool(identity.get('equipment')) and identity.get('load_form') != 'bodyweight'


_LOAD_ANSWER = re.compile(
    r'(?P<name>[^\d]*?)\s*(?P<kg>\d+(?:\.\d+)?)\s*(?:(?P<unit>%s)(?:\s*(?:으)?로)?|(?P<to>(?:으)?로))?'
    r'(?:\s*[,/]?\s*(?:rir|알아이알|아이알)\s*[:=]?\s*(?P<rir>[0-4]\+?))?'
    r'\s*(?:이었어|였어|이야|야|했어|으로 했어)?\s*[.!]?' % KG_UNITS, re.I)


def _said_reps_answer(st, said):
    """The weight (and RIR) that complete reps the owner already gave for the
    lift in hand (AHLT-146), as that set; else None."""
    kept = st.get('said_reps') or {}
    name = kept.get('lift')
    if (not name or st.get('prep') or name != st.get('lift') or not lift_takes_input(st, name)
            or len(_working(st, name)) != kept.get('done')):
        return None
    got = _LOAD_ANSWER.fullmatch(said)
    if not got or not (got['unit'] or got['to'] or got['rir']) or float(got['kg']) <= 0:
        return None
    who = got['name'].strip().rstrip(',').strip()
    if who and who not in ('무게', '무게는') and lift_hits(st, who)[0] != [name]:
        return None
    text = '%skg %d회%s' % (got['kg'], kept['reps'],
                           ' RIR %s' % got['rir'] if got['rir'] else '')
    values = set_values(text)
    return values and dict(values, route='set', lift=name, named=False)


def typed_route(st, raw):
    """`_route`, with a pound stack's typed numbers read as its own (AHLT-119):
    a load without a kg word for such a lift is pounds, handed on as kg."""
    route = _route(st, raw)
    name = route.get('lift')
    if (route['route'] in ('set', 'weight', 'bulk') and route.get('kg')
            and name in (st.get('plan') or {}) and _unit(st, name) == 'lb'
            and not re.search('(?:%s)' % KG_UNITS, str(raw), re.I)):
        import stack_unit
        route = dict(route, kg=stack_unit.lb_to_kg(route['kg']))
    return route


def _route(st, raw):
    """Where these typed words go. `route`:
      control  -- the card on screen / existing word handling, unchanged
      card     -- the open card's own answer (card=prep|owed|set)
      set      -- a set of `lift` (kg may be None for reps only)
      bulk     -- N sets without reps
      off_plan -- a named lift today's session does not hold
      weight   -- a weight change of `lift`
      none     -- nothing can take it; say so"""
    control = dict(route='control')
    if not st or st.get('state') not in ACTIVE:
        return control
    said = str(raw).strip()
    prep = st.get('prep') or {}
    if (not re.search(r'\d', said) or END_LINE.fullmatch(said) or STRETCH_LINE.fullmatch(said)
            or prep.get('gear_question') or prep.get('implement_question')
            or any(st.get(key) for key in BAR_QUESTIONS)):
        return control
    import reps_owed
    if reps_owed.typed_answer(st, said):
        return dict(route='card', card='owed')
    hand = prep.get('lift') or st.get('lift')
    rest_of = _said_reps_answer(st, said)
    if rest_of:
        return rest_of
    last = st.get('last_reported')
    if not lift_takes_input(st, last):
        last = None
    split = re.fullmatch(r'([^\d]*[^\d\s])\s*(?<![\d.])(\d.*?)', said, re.S)
    db = (st.get('env') or {}).get('db')

    # -- a weight change: "60으로", "<lift> 60으로"
    named = named_weight(st, said)
    if named:
        name, kg, load = named
        if name is None:
            return dict(route='none', reason='lift_not_in_session')
        if name == st.get('lift') and not prep:
            return dict(control, lift=name, text=load, weight=kg)
        return dict(route='weight', lift=name, kg=kg)
    to = _BARE_TO.fullmatch(said)
    if to and float(to[1]) > 4:
        target = last or hand
        if target in (st.get('plan') or {}) and (prep or target != st.get('lift')):
            return dict(route='weight', lift=target, kg=float(to[1]))
        return control

    # -- a named lift followed by numbers
    if split:
        who, rest = split[1].strip(), split[2]
        code_here = _drill_code(prep)
        if code_here and _strip_exercise_prefix(said, code_here, db) != said:
            return dict(route='card', card='prep')
        hits, code = lift_hits(st, who)
        values, bulk = set_values(rest), _BULK.fullmatch(_DONE_TAIL.sub('', rest.strip()).strip())
        if len(hits) == 1:
            if values and values['form'] == 'seconds' and not _is_hold_lift(st, hits[0]):
                return control
            if values:
                return dict(values, route='set', lift=hits[0], named=True)
            if bulk and not set_values(rest):
                return dict(route='bulk', lift=hits[0], sets=int(bulk[2]),
                            kg=None if bulk[1] is None else float(bulk[1]))
            return control
        if hits:
            return control
        part = ''.join(who.split()).lower()
        if (code in (st.get('plan') or {}) or any(
                part in ''.join(_disp(st, n).split()).lower() for n in st.get('plan') or {})):
            return control
        if code and values and values['form'] not in ('outcome', 'seconds'):
            return dict(values, route='off_plan', words=who, code=code, rest=rest)
        return control

    # -- numbers with no name
    values = set_values(said)
    if not values:
        return control
    if values['form'] == 'seconds' and not _is_hold_lift(st, last or hand):
        return control
    if prep:
        if _mat_prep(prep):
            if not values['kg']:
                return control
        elif not _OUTCOME_SET.fullmatch(values['text']):
            if values['kg'] is None:
                return control
            if _prep_carries_load(prep):
                return dict(route='card', card='prep')
        target = last or (hand if lift_takes_input(st, hand) else None)
        if not target:
            return dict(route='none', reason='no_lift_in_hand')
        return dict(values, route='set', lift=target, named=False)
    if last and last != st.get('lift'):
        return dict(values, route='set', lift=last, named=False)
    if not st.get('lift'):
        return dict(route='none', reason='no_lift_in_hand')
    return dict(route='card', card='set', text=values['text'])


def _has_load(st, name, nxt):
    """The target is a set to show: it has a load, the lift needs none, or it is
    the empty machine's 0 kg warm-up (AHLT-109)."""
    if nxt['kg'] or _lift(st, name).get('kind') in ('bodyweight', 'assisted'):
        return True
    if nxt.get('kind') != 'warmup':
        return False
    import load_space
    # a 0 kg rung the ramp planned is always a set card, never a typed-weight ask
    return bool(_empty_machine(st, name) or load_space.coarse_plate_machine(
        (st.get('env') or {}).get('db'), name, dict(_lift(st, name), name=name)))


def _load_ask(card, st, name, nxt):
    """A stack lift the start estimate has no basis for still says how to go
    on: the existing typed-weight ask stands where the set card would be, and
    the typed weight brings the card and its taps (AHLT-130)."""
    ask = _t('health.swap.ask')
    if (nxt and _lift(st, name).get('kind') == 'stack' and not _has_load(st, name, nxt)
            and ask not in '\n'.join(c for c in card if c)):
        return _after(card, [ask])
    return card


def _empty_machine(st, name=None):
    """The lift is a machine that is moved with nothing on it (an empty
    sled): a typed 0 kg set is a real warm-up there (AHLT-81)."""
    name = name or st.get('lift')
    ent = (st.get('plan') or {}).get(name) or {}
    if ent.get('kind') != 'stack':
        return False
    from exercise_identity import resolve
    identity = resolve(name, slot=ent)
    equipment = identity.get('equipment') or ''
    return (identity.get('loading_method') == 'plate_loaded' and equipment != 'smith_machine'
            and (equipment == 'machine' or equipment.endswith('_machine')))


def _on_text(sid, st, args, now):
    if args.get('input_lift') and args['input_lift'] != st.get('lift'):
        return _silent(st, 'skip_superseded')
    parsed = parse_text(st, args.get('raw', ''))
    if parsed and parsed.get('event') == 'prep_equipment':
        return _on_prep_equipment(sid, st, parsed, now)
    if parsed and 'bar_kind' in parsed:
        return _answer_bar_kind(sid, st, parsed['bar_kind'], now)
    if parsed and 'bar_unknown' in parsed:
        key = parsed['bar_unknown']
        if key == 'bar_kind_question':
            return _answer_bar_kind(sid, st, None, now)
        if key == 'fixed_bar_weights_question':
            return _answer_fixed_bar_weights(sid, st, None, now)
        return _answer_bar_weight(sid, st, {}, now)
    if parsed and 'fixed_bar_weights' in parsed:
        return _answer_fixed_bar_weights(sid, st, parsed['fixed_bar_weights'], now)
    if (parsed and parsed.get('event') in ('skip_lift', 'skip_warmups')
            and args.get('sent_at') is not None and _skip_target_at(st, args['sent_at'])[1]):
        # Typed before the current lift's card reached the owner: the word
        # belongs to the lift he was looking at, never to this newer one.
        return _on_skip_lift(sid, st, {'sent_at': args['sent_at']}, now)
    if parsed and parsed.get('event') == 'dash_ask':
        return _dash_ask_frame(sid, st, parsed)
    if parsed and parsed.get('event') == 'missing':
        import flow_adapter
        db = (st.get('env') or {}).get('db')
        return _on_missing(sid, st, dict(parsed, date=flow_adapter._session_date(db, sid) if db else None), now)
    if parsed and parsed.get('event') == 'skip_lift':
        return _on_skip_lift(sid, st, {'sent_at': args.get('sent_at')}, now)
    if parsed and parsed.get('event') == 'finish_lift':
        return _on_finish_lift(sid, st, {}, now)
    if parsed and parsed.get('event') == 'skip_warmups':
        _advance_warmups(st, st['lift'], working=True, reason='owner_request')
        st['pending'] = None
        st.pop('selected_load', None)
        return _current_frame(sid, st)
    if parsed and parsed.get('event') == 'next_load':
        if _edit_next_warmup(st, st['lift'], parsed['load']):
            st['pending'] = None
            frame = _current_frame(sid, st)
            frame['inplace'] = False
            return frame
        if parsed['target'] == 'set':
            return _on_weight(sid, st, {'kg': parsed['load']}, now)
        raise FlowError('no_pending_warmup', str(st.get('lift')))
    if parsed and parsed.get('event') == 'warmup_rir':
        row = _log(st, st['lift'])[-1]
        return _on_set_logged(sid, st, dict(row, rir=int(parsed['arg']),
            rir_is_lower_bound=parsed['rir_is_lower_bound']), now)
    if not parsed or parsed.get('event') == 'rir':
        raise FlowError('text_input_required', 'use flow text <sid> <weight/reps or RIR>')
    return _on_select(sid, st, parsed, now)


def _on_undo(sid, st, args, now):
    """Remove a logged set. With `seq` (set-undo's DB set_seq: >=1 working, <=0
    warm-up) the matching ledger row goes; without it, the lift's last row. A
    seq the ledger never held is a silent no-op (the row was not a ledger set)."""
    name = args.get("lift") or st.get("lift")
    log = _log(st, name) if name else []
    if args.get("seq") is not None:
        kind = "working" if int(args["seq"]) >= 1 else "warmup"
        hit = [r for r in log if r["kind"] == kind and r.get("seq") == int(args["seq"])]
        if not hit:
            return _silent(st, "undo_unknown_row")
        log.remove(hit[0])
        if st["state"] == S8:
            # set-undo after the close: the DB row is gone, so the ledger row
            # goes too; the closed session keeps its screen (no reopen).
            return _silent(st, "undo_closed_session")
    elif log:
        log.pop()
    else:
        raise FlowError("nothing_to_undo", str(name))
    if name in st["closed"]:
        st["closed"].remove(name)
    st["lift"] = name
    st["state"] = S4
    st["rest"] = None
    st["pending"] = None
    return _current_frame(sid, st)


# ---- owner intents (every state) -------------------------------------------
def _on_refresh(sid, st, args, now):
    # Retry an undelivered start card without trying to birth the ledger again.
    if st.get('implement_question'):
        return _on_start(sid, st, args, now)
    if st['state'] == S1 and not st.get('prep') and args.get('start_card'):
        return _on_start(sid, st, args, now)
    st['order'] = list(dict.fromkeys(st['order']))
    return _current_frame(sid, st, lead=args.get('lead'))


def resting(st):
    """The rest after the last logged set is still counting down."""
    rest = st.get('rest')
    return bool(st.get('state') == S5 and rest and not rest.get('spoke'))


def _open_selection(st):
    """A weight / reps selection answers the issued card and logs nothing, so a
    running rest stays running: only a committed set, or its own end, ends it
    (AHLT-118)."""
    if st['state'] in (S3, S4) or (st['state'] == S5 and not resting(st)):
        st['state'] = S4


def _card_kg(st, name, scope=None):
    """The load a weight statement would replace: the shown row's, or the
    working weight when a working-scope override lands on a warm-up row."""
    if not name or name not in (st.get('plan') or {}) or st.get('prep'):
        return None
    nxt = decide(st, name) or {}
    if scope == 'working' and nxt.get('kind') == 'warmup':
        return st['facts']['weights'].get(name) or _lift(st, name).get('kg')
    return nxt.get('kg')


def _weight_changed(st, name, kg):
    """The ack for a changed load; an assisted lift names the assist (AHLT-94)."""
    assisted = name in st.get('plan', {}) and _lift(st, name).get('kind') == 'assisted'
    return _t('health.flow.weight_changed_assist' if assisted else 'health.flow.weight_changed', kg=_fmt(kg))


def _announce_weight(st, frame, old, kg):
    """A said weight that changed the card (owner 2026-12-05): the old card
    stays and a new set card goes to the bottom, headed with the new load."""
    if (old is None or float(old) == float(kg) or not frame.get('card')
            or st.get('prep') or any(st.get(key) for key in BAR_QUESTIONS)):
        return frame
    head = _weight_changed(st, st.get('lift'), kg)
    frame.update(card=[head] + list(frame['card']), inplace=False, repost=True,
                 weight_head=[head, float(kg)])
    return frame


def _other_lift_weight(sid, st, name, kg):
    """A weight for a lift that is not in hand changes that lift only; the
    card of the lift in hand comes back under a line naming the changed one."""
    import flow_adapter
    if name in st['closed']:
        raise FlowError('lift_closed', str(name))
    st['facts']['weights'][name] = kg
    flow_adapter.persist_weight(st, name, kg)
    ent = _lift(st, name)
    ent['kg'] = kg
    db = (st.get('env') or {}).get('db')
    if db and not _working(st, name):
        flow_adapter._refresh_ramp(st, name, ent, ent, db, flow_adapter._script('rx-calc'),
                                   override=ent.get('projection_override'))
    head = '%s %s' % (_disp(st, name), _weight_changed(st, name, kg))
    frame = _current_frame(sid, st)
    frame.update(card=[head] + list(frame.get('card') or []), inplace=False, repost=True,
                 entry_lead=[head])
    return frame


def _on_weight(sid, st, args, now):
    """A weight said in words (typed, or the agent's `weight` event). A tap on
    the card's own weight row goes to _set_weight and edits that card."""
    kg = args.get('kg')
    name = args.get('lift')
    current = (st.get('prep') or {}).get('lift') or st.get('lift')
    if kg is not None and (name or current) in st['plan']:
        st['last_reported'] = name or current
    # A preparation card's lift has no set card yet: its named weight is
    # stored on the lift, never written onto the drill.
    if (kg is not None and name in st['plan'] and (current or args.get('named'))
            and (name != current or st.get('prep') and args.get('named'))
            and not any(st.get(key) for key in BAR_QUESTIONS)):
        return _other_lift_weight(sid, st, name, float(kg))
    old = None
    if kg is not None and not any(st.get(key) for key in BAR_QUESTIONS):
        old = _card_kg(st, args.get('lift') or st.get('lift'), args.get('scope'))
    frame = _set_weight(sid, st, args, now)
    return frame if old is None else _announce_weight(st, frame, old, float(kg))


def _set_weight(sid, st, args, now):
    """Owner says a weight ("use 20"): the owner's number becomes the lift's weight and STAYS it
    (R-T6) until the owner changes it. No arguing back."""
    if st.get('prep'):
        prep = st['prep']
        argv = prep.get('argv', [])
        if (prep.get('gear_question') or prep.get('implement_question')
                or '--weight' not in argv):
            raise FlowError('prep_weight_not_pending', 'no weighted preparation card')
        kg = float(args.get('kg', args.get('weight_kg')))
        if not math.isfinite(kg) or kg <= 0:
            raise FlowError('prep_weight_invalid', str(kg))
        i = argv.index('--weight') + 1
        old = float(argv[i])
        argv[i] = str(kg)
        # Keep the existing preparation copy; only its displayed load changes.
        prep['card'] = [re.sub(r'(?<![\d.])' + re.escape(_fmt(old)) + r'\s*kg\b',
                               _fmt(kg) + 'kg', line) for line in prep['card']]
        code = argv[argv.index('--drill-code') + 1] if '--drill-code' in argv else None
        import step_engine as E
        E.weight(E.ensure_state(st), dict(code=code or prep['lift']), kg)
        if prep.get('primer'):
            # The checklist, card and done-tap actions are rebuilt by the step
            # engine from the prescription + the stated load: table row, card,
            # button and the next set all follow it (D1/D2).
            import flow_adapter
            env = st.get('env') or {}
            fresh = flow_adapter.lift_primer_snapshot(
                sid, prep['lift'], env.get('db'), env.get('program'), state=st)
            if fresh and not fresh['complete']:
                prep.update(table=fresh['table'], card=fresh['card'], button=fresh['button'],
                            step=fresh['step'])
        # The table row and the card both show the new load: re-send them.
        return _prep_frame(sid, st)
    if st.get('bar_kind_question') or st.get('fixed_bar_weights_question'):
        return _current_frame(sid, st)
    if st.get('bar_weight_question'):
        return _answer_bar_weight(sid, st, args, now)
    name = args.get("lift") or st.get("lift")
    import stack_unit
    kg = float(args["kg"])
    if not args.get('card_load'):
        kg = stack_unit.canonical(kg)
        if _unit(st, name) == 'lb':
            kg = _whole_lb(kg)
    if _increase_pending(st, name):
        _lift(st, name)['increase_answer'] = 'typed'
    nxt = decide(st, name)
    if args.get('scope') == 'working':
        import flow_adapter
        ent = _lift(st, name)
        same = (st['facts']['weights'].get(name) == kg
                and ent.get('external_weight') == kg)
        if same and not st.get('pending') and not st.get('selected_load'):
            return _silent(st, 'working_weight_unchanged')
        ent['kg'] = kg
        st['facts']['weights'][name] = kg
        st.pop('selected_load', None)
        st.pop('set_choice', None)
        st['pending'] = None
        # An explicit target supersedes the estimate. Completed warm-ups
        # remain measurements; only the remaining ramp is rebuilt.
        ent.pop('estimate_confidence', None)
        flow_adapter.persist_weight(st, name, kg, reset_capacity=True)
        if not _working(st, name):
            flow_adapter._refresh_ramp(st, name, ent, ent, (st.get('env') or {}).get('db'),
                                       flow_adapter._script('rx-calc'),
                                       override=ent.get('projection_override'))
        return _current_frame(sid, st)
    if args.get('scope') == 'working' and nxt['kind'] == 'warmup':
        # A named working-load override is different from choosing the load
        # of the issued warm-up row. Rebuild its remaining approach ladder.
        import flow_adapter
        st['facts']['weights'][name] = kg
        flow_adapter.persist_weight(st, name, kg)
        st.pop('selected_load', None)
        st['pending'] = None
        flow_adapter.refresh_prescriptions(st)
        return _current_frame(sid, st)
    # Typed and tapped loads answer the same issued card as reps.
    _open_selection(st)
    st['selected_load'] = dict(lift=name, kind=nxt['kind'], seq=nxt['seq'], kg=kg)
    if st.get('pending'):
        st['pending']['kg'] = kg
    if nxt['kind'] == 'working':
        st.pop('set_choice', None)
        st['facts']['weights'][name] = kg
        import flow_adapter
        flow_adapter.persist_weight(st, name, kg)
        if (_lift(st, name).get('warmup_on_stated_weight') and not _working(st, name)
                and not _warm(st, name) and not _lift(st, name).get('warmups')
                and flow_adapter.plan_stated_warmups(st, name, kg)):
            # Item 25: the skeleton's first weight was the owner's; its warm-ups
            # come before set one, so the stated load is the working target.
            st.pop('selected_load', None)
    nxt = decide(st, name)
    # The owner's load changes every pending row as well as the active card;
    # the card itself is edited in place (owner 2026-11-09).
    return _inplace_card(sid, st, name, nxt)


def _without_entry_lead(frame):
    """The posted card minus what belongs to the finished lift: its finish line
    and transition (the frame's `entry_lead`). The current lift's header and
    cue lines stay exactly as issued (AHLT-109, owner 2026-12-02 16:49)."""
    lead = list(frame.get('entry_lead') or [])
    return [item for item in frame.get('card') or [] if item not in lead]


def _offered_weights(st):
    """The loads on the live card's weight row, in screen order."""
    current = st.get('current_frame') or {}
    return [float(b['callback_data'].split('|')[4])
            for row in current.get('keyboard') or [] for b in row
            if b.get('callback_data', '').split('|')[3:4] == ['weight']]


def _inplace_card(sid, st, name, nxt):
    """A weight / reps selection on the live set card (owner 2026-11-23 07:59):
    the card text and the keyboard are rebuilt from the engine's one view of
    the set -- the same builder as a fresh card -- so the text can never name
    a load the mark is not on. The weight row keeps the three loads on screen
    and only the mark moves; the reps row recenters. A load outside the rail
    posts the rebuilt card as a new one."""
    current = st.get('current_frame') or {}
    offered = _offered_weights(st)
    on_rail = bool(current.get('card') and current.get('keyboard')
                   and not current.get('decision')
                   and (nxt['kg'] in offered if _weight_row(sid, st, name, nxt) else True))
    shown = list((_without_entry_lead(current) if nxt['kind'] == 'warmup'
                  else current.get('card')) or [])
    head = current.get('weight_head')
    if head and head[1] != float(nxt['kg'] or 0):
        shown = [line for line in shown if line != head[0]]    # no stale head line
        head = None
    fresh = _set_card(st, name, nxt)
    head_of = lambda items: next((line for item in items for line in str(item).split('\n')
                                  if line.startswith('\u27a1\ufe0f ')), None)
    # The issued text is kept only while it is about this same set; a card left
    # from another set (the entry's warm-up) is built again.
    same_set = head_of(shown) == head_of(fresh)
    if not same_set:
        on_rail = False
    card = (_card_with_load(st, name, nxt, shown) if same_set else None) or fresh
    fr = _frame(sid, st, card,
                _set_keyboard(sid, st, name, nxt, window=offered if on_rail else None),
                table_for=name, repost=not on_rail)
    # a selection edits the posted table in place, on or off the rail: the
    # table is never a new message (typed and tapped take the same path)
    fr['inplace'], fr['table_edit'] = on_rail, True
    # the message text is re-sent only when the card text itself moved (a new
    # load); a mark-only change keeps the issued body untouched
    fr['replace_body'] = fr['card'] != list(current.get('card') or [])
    if head and head[0] in fr['card']:
        fr['weight_head'] = head
    return fr


def dash_load_kg(st, n):
    """The load an ask's `N` names, as stored kg: on a pound stack the owner
    typed pounds (AHLT-157)."""
    if _unit(st, st['lift']) != 'lb':
        return float(n)
    import stack_unit
    return stack_unit.lb_to_kg(n)


def _dash_ask_frame(sid, st, parsed):
    """`N-M` that is both a load x reps and a reps-RIR here: ask once, each
    button showing its reading exactly as it would be saved (AHLT-151)."""
    nxt = decide(st, st['lift'])
    n, m = parsed['load'], parsed['reps']
    arg = '%s-%s' % (n, m)
    rows = [[_btn(_t('health.flow.dash.as_load', kg=_fmt(dash_load_kg(st, n)), reps=m),
                  _cb(sid, st, 'dash_load', arg))]]
    if 0 <= m <= 4:   # a reading that cannot be saved is not offered
        rows.append([_btn(_t('health.flow.dash.as_reps', kg=_fmt(float(nxt['kg'])), reps=n, rir=m),
                          _cb(sid, st, 'dash_reps', arg))])
    return _frame(sid, st, [_t('health.flow.dash.ask', raw=arg)], rows, facts=['dash_ask'])


def _on_dash_answer(sid, st, ev, arg, now):
    """Each ask button commits exactly its label in one step (AHLT-151 r4):
    a warm-up card logs its set at once; a working card has no RIR on the
    load button, so it selects that load x reps and waits for the RIR."""
    n, m = arg.split('-')
    nxt = decide(st, st['lift'])
    if not nxt or nxt.get('kg') is None:
        return _current_frame(sid, st)
    if ev == 'dash_load':
        load = dash_load_kg(st, n)
        if nxt['kind'] != 'warmup':
            return _on_select(sid, st, {'kg': load, 'reps': int(m)}, now)
        target = typed_result_target(st, st['lift'], load)
        kg, reps, rir = load, int(m), 4
    else:
        target = result_target(st, st['lift'], nxt['kg'])
        kg, reps, rir = float(nxt['kg']), int(n), int(m)
    _open_selection(st)
    st['pending'] = dict(target, kg=kg, reps=reps)
    return _on_set_logged(sid, st, {'kg': kg, 'kind': target['kind'],
                                   'seq': target.get('db_seq'), 'reps': reps, 'rir': rir,
                                   'rir_is_lower_bound': 0}, now)


def _on_select(sid, st, args, now):
    """A typed load and/or reps on the set card is the same selection as the
    weight / reps taps (owner 2026-11-23: typed and tapped take one path): the
    load becomes the lift's load, the reps mark moves, one card is rebuilt by
    the one builder. It commits nothing; only the RIR (or a plain warm-up's
    reps) does."""
    frame = old = None
    if st.get('lift'):
        st['last_reported'] = st['lift']
    if args.get('kg') is not None:
        old = _card_kg(st, st.get('lift'), args.get('scope'))
        frame = _set_weight(sid, st, {'kg': args['kg'], 'scope': args.get('scope'),
                                           'card_load': args.get('card_load')}, now)
    if args.get('reps') is not None:
        frame = _on_tap(sid, st, {'event': 'reps', 'arg': str(args['reps'])}, now)
        if not frame.get('card'):
            # the circled count typed again: the same card goes out again, so
            # the delivery receipt says "nothing changed" instead of no receipt
            frame = _inplace_card(sid, st, st['lift'], decide(st, st['lift']))
    # typed is one NEW card at the typed load, on the rail or off it
    if args.get('typed'):
        frame = dict(frame, inplace=False, repost=True)
    if old is not None:
        frame = _announce_weight(st, frame, old, float(args['kg']))
    return frame


def _on_missing(sid, st, args, now):
    """Owner says "no 15, 14 or 16": the gym lacks it. Learn it, re-decide the SAME set at
    the load that fits the target reps and RIR from the previous set's record (owner
    2026-11-23: 28 kg x 15 RIR 3, target 8 RIR 2, "30 없어" -> 34), and give a fresh
    keyboard now (R-T7)."""
    import implement
    name = args.get("lift") or st.get("lift")
    kg = float(args["kg"])
    ent = _lift(st, name)
    shown = (decide(st, name) or {}).get('kg')         # the card's load before the gap
    gaps = st["facts"]["gaps"].setdefault(name, [])
    if kg not in gaps:
        gaps.append(kg)
    alts = args.get("alts")
    if ent.get("kind") == implement.DUMBBELL:
        if not (st.get('env') or {}).get('db'):
            # Pure ledger consumers have no kit/gym context. Retain their
            # legacy local grid; DB-backed owner sessions always use the kit.
            implement.mark_gap("dumbbell", kg, alts)
        else:
            import dumbbell_rack
            try:
                dumbbell_rack.apply(st, dict(missing=[kg], available=alts or []),
                                    args.get('owner_words'), args.get('date'))
            except ValueError as exc:
                raise FlowError('rack_fact', str(exc))
    # The missing load leaves the row and the rack above; the SAME card is
    # re-armed, only when the card was on that load, at the rack load nearest
    # the one the previous set's record says the target needs (no record: the
    # nearest load left).
    if args.get("pick") is not None:
        new = float(args["pick"])
    elif shown is None or float(shown) == kg:
        prev = next((r for r in reversed(_working(st, name)) if r.get('rir') is not None and r.get('kg')), None)
        want = kg
        if prev:
            import e1rm_rx
            import live_load
            tr = ent.get('target_rir') or [live_load.rules()['band']['rir_default']]
            want = e1rm_rx.backsolve_load(e1rm_rx.set_e1rm(float(prev['kg']), int(prev['reps']), int(prev['rir']))[0],
                                          int((decide(st, name) or {}).get('reps') or prev['reps']), tr[0])
        new = _snap(st, name, want, "down")
    else:
        new = float(shown)
    if float(shown or 0) == kg or args.get("pick") is not None:
        st.pop('selected_load', None)
        st['pending'] = None
    st["facts"]["weights"][name] = new
    import flow_adapter
    flow_adapter.persist_weight(st, name, new)
    lead = _t("health.flow.gap", kg=_fmt(kg), new=_t("health.flow.btn.weight", kg=_fmt(new)))
    fr = _current_frame(sid, st, lead=lead)
    fr["facts"] = ["gap:%s" % _fmt(kg)]
    return fr


def _on_warmup_reclass(sid, st, args, now):
    """Owner says the last set was a warm-up: re-file the last working set as a warm-up; the next
    set goes to the next weight."""
    st.pop('set_choice', None)
    name = st.get("lift")
    work = _working(st, name)
    if args.get("ledger_done") and _warm(st, name) and (
            not work or _warm(st, name)[-1].get("at", 0) >= work[-1].get("at", 0)):
        # the DB verb (set-reclass) already re-filed the row, and its set-add hook
        # logged it as a warm-up on this ledger: only the next load is owed
        last = _warm(st, name)[-1]
    else:
        if not work:
            raise FlowError("nothing_to_reclass", str(name))
        last = work[-1]
        last["kind"] = "warmup"
    ent = _lift(st, name)
    new_kg = st["facts"]["weights"].get(name) or ent.get("kg") or last["kg"]
    if args.get('next_kg') is not None:
        chosen = float(args['next_kg'])
        not_harder = chosen >= last['kg'] if _assisted(st, name) else chosen <= last['kg']
        if not_harder or chosen not in _grid(st, name, chosen):
            raise FlowError('invalid_next_load', str(chosen))
        new_kg = chosen
        st['facts']['weights'][name] = new_kg
    elif _assisted(st, name) and last["kg"] <= float(ent.get("kg") or 0):
        lower = [p for p in _grid(st, name, last["kg"]) if p < last["kg"]]
        if lower:
            new_kg = lower[-1]
            st["facts"]["weights"][name] = new_kg
    elif not _assisted(st, name) and last["kg"] >= float(ent.get("kg") or 0):
        pts = _grid(st, name, last["kg"])
        higher = [p for p in pts if p > last["kg"]]
        if higher:
            new_kg = higher[0]
            st["facts"]["weights"][name] = new_kg
    # The removed working observation cannot prescribe the remaining sets,
    # even when the rack has no heavier load.
    ent.pop("targets", None)
    import flow_adapter
    flow_adapter.persist_weight(st, name, new_kg, reset_capacity=True)
    flow_adapter.refresh_prescriptions(st)
    if args.get('next_kg') is not None:
        # Capacity/target recomputation may retire cached weight facts. The
        # owner's validated next load still wins over that refreshed estimate.
        st['facts']['weights'][name] = new_kg
    st["state"] = S4
    st["rest"] = None
    st["pending"] = None
    return _current_frame(sid, st)


def _skip_target_at(st, sent_at):
    """The lift whose card was on screen when the owner SENT a typed lift
    command (owner 2026-11-09 08:21: a slow tap opened the next lift between
    the send and the turn). Returns (lift or None, superseded)."""
    if sent_at is None:
        return st.get('lift'), False
    screens = st.get('lift_screens') or []
    shown = [r for r in screens if float(r['at']) <= float(sent_at)]
    if shown:
        target = max(shown, key=lambda r: float(r['at']))['lift']
    else:
        since = (st.get('lift_since') or {}).get(st.get('lift'))
        if since is None or float(sent_at) >= float(since):
            return st.get('lift'), False
        target = st.get('lift_prev')
    if target == st.get('lift'):
        return target, False
    if (target and target in st['plan'] and target not in st['closed']
            and len(_working(st, target)) < int(_lift(st, target).get('sets') or 0)):
        return target, True
    return None, True


def _on_finish_lift(sid, st, args, now):
    name = st['lift']
    if st.get('pending'):
        raise FlowError('pending_set', name)
    rows = _log(st, name)
    if not rows:
        return _on_skip_lift(sid, st, args, now)
    row = rows[-1]
    import flow_adapter
    stored = flow_adapter._input_rows(st, sid)
    if st.get('env', {}).get('db') and not any(
            r[1:3] == (name, row['seq']) and r[4:6] == (row['reps'], row.get('rir'))
            and flow_adapter._reported_load_matches(st, name, r[3], row['kg']) for r in stored):
        raise FlowError('set_not_stored', name)
    flow_adapter.close_remaining(st, name)
    record = '\n'.join(_done_block(st, name, row, row['seq'] if row['kind'] == 'working' else _warm_no(st, name, row.get('seq') == 0)))
    return _finish_with_table(sid, st, name, now, record)


def _finish_with_table(sid, st, name, now, record):
    fr = _lift_finished(sid, st, name, now, record)
    completed = dict(table=TABLE_SLOT,
                     projection=table_projection(st, name), table_lift=name)
    if fr.get('table') and fr.get('lift') != name:
        # Entry ownership follows the incoming lift. Keep the completed
        # observation separately for the existing three-message delivery.
        fr['completed_table'] = completed
    else:
        fr.update(completed)
    fr['done'] = [record]
    if st.get('skipped_offer'):
        st['skipped_offer']['lead'] = []
    fr['card'] = [line for line in fr['card'] if line != record]
    if fr['card']:
        fr['card'][0] = fr['card'][0].lstrip('\n')
    return fr


def _on_skip_lift(sid, st, args, now):
    st.pop('last_reported', None)
    if args.get('input_lift') and args['input_lift'] != st.get('lift'):
        target = args['input_lift']
        if target not in st['plan'] or target in st['closed']:
            return _silent(st, 'skip_superseded')
        args = dict(args, lift=target)
    if args.get('sent_at') is not None and not args.get('lift'):
        target, superseded = _skip_target_at(st, args['sent_at'])
        if superseded and target is None:
            # The lift the owner meant is already finished: never skip the
            # newer lift that appeared after he sent the message.
            return _silent(st, 'skip_superseded')
        if superseded:
            args = dict(args, lift=target)
    name = args.get("lift")
    if not name:
        current = st.get('lift')
        name = current if current in _remaining_order(st) else next(iter(_remaining_order(st)), None)
    elif name not in st['plan']:
        matches = [n for n in st['order'] if args['lift'] in (n, _disp(st, n))]
        name = matches[0] if len(matches) == 1 else name
    if name in st['closed']:
        raise FlowError('lift_already_closed', str(name))
    if name is None:
        return _post_lifts(sid, st, st.get('lift'), [])
    if name not in st["plan"]:
        raise FlowError("unknown_lift", str(name))
    left = 0
    if name not in st["closed"]:
        # owner 2026-10-19 R5: skipping with sets still owed closes THOSE sets as
        # skipped at once (the set table and the close card show [-], never an open
        # [\u25ba] or a held row), and the next exercise's card rides this same reply.
        left = max(int(_lift(st, name).get("sets") or 0) - len(_working(st, name)), 0)
        if left and _working(st, name):
            import flow_adapter
            flow_adapter.close_remaining(st, name)
        st["closed"].append(name)
        st.setdefault('skipped', []).append(name)
        if args.get('later') and name not in st.setdefault('passed', []):
            st['passed'].append(name)
        st["rest"] = None
        st['pending'] = None
        if _working(st, name) and _pending_swap(st, name):
            # A swapped-in lift ended after sets still owes its one program
            # question (AHLT-83), however it was closed.
            st['lift'], st['state'] = name, S6
            lead = [_t("health.flow.skipped_sets_last", lift=_disp(st, name), n=left)] if left else []
            return _swap_program_frame(sid, st, lead)
    nxt = next(iter(_remaining_order(st)), None)
    if nxt is None:
        st['lift'] = name
        fr = _post_lifts(sid, st, name, [_t('health.post.skipped', name=_disp(st, name))],
                         exclude=(name,))
        if left and _working(st, name):
            fr["card"].insert(0, _t("health.flow.skipped_sets_last", lift=_disp(st, name), n=left))
        return fr
    fr = _begin_lift(sid, st, nxt, now)
    if left and _working(st, name):
        fr["card"].insert(0, _t("health.flow.skipped_sets", lift=_disp(st, name), n=left,
                                next=_disp(st, nxt)))
    else:
        fr["card"].insert(0, _t("health.flow.skipped", lift=_disp(st, name), next=_disp(st, nxt)))
    fr['entry_lead'] = fr['card'][:1]
    return fr


def _not_in_hand(st, name):
    """An open lift that still owes sets and is not the one on screen."""
    return (lift_takes_input(st, name)
            and name != ((st.get('prep') or {}).get('lift') or st.get('lift')))


def _was_left(st, name):
    """The owner started `name` and went on to another lift (AHLT-146)."""
    return _not_in_hand(st, name) and (st.get('mat_host') == name or bool(_working(st, name)))


def _back_to(sid, st, name, now):
    """Back to an open lift, whatever verb said it: it is in hand again with the
    card it still owes; the lift left is neither closed nor marked skipped."""
    st.pop('last_reported', None)
    prep = st.get('prep') or {}
    if prep.get('lift') and prep['lift'] != name and _mat_prep(prep) and not prep.get('primer'):
        st['mat_host'] = prep['lift']
    st.update(prep=None, rest=None, pending=None)
    st.pop('set_choice', None)
    st.pop('selected_load', None)
    return _begin_lift(sid, st, name, now)


def _on_reopen_lift(sid, st, args, now):
    name = args.get('lift')
    if name not in st['plan']:
        raise FlowError('unknown_lift', str(name))
    if name not in st['closed']:
        if st['state'] != S8 and _not_in_hand(st, name):
            return _back_to(sid, st, name, now)
        return _current_frame(sid, st)
    if len(_working(st, name)) >= int(_lift(st, name).get('sets') or 0):
        raise FlowError('lift_already_complete', name)
    st['closed'].remove(name)
    st['skipped'] = [n for n in st.get('skipped', []) if n != name]
    if args.get('sets') is not None:
        sets = int(args['sets'])
        if sets <= len(_working(st, name)):
            raise FlowError('invalid_dose', str(sets))
        _lift(st, name)['sets'] = sets
    import flow_adapter
    flow_adapter.reopen_resolution(st, name)
    return _begin_lift(sid, st, name, now)


def _ends_open(word):
    """True when the word's last syllable has no final consonant or a final
    rieul (the short particle); false for any other final consonant."""
    ch = (word or "x")[-1]
    code = ord(ch) - 0xAC00
    jong = code % 28 if 0 <= code < 11172 else 0
    return jong in (0, 8)


def _on_swap_lift(sid, st, args, now):
    st.pop('last_reported', None)
    """The new lift is its OWN exercise on the slot (F4), remaining sets carried
    over; never a display-only rename. Owner-named swaps are always allowed (the
    safety gate is flow_adapter.swap_exercise's, before this event). The new lift
    gets every surface a planned one has (R9). The stack/load question is
    answered before the separate program question (owner 2026-10-30)."""
    old = args.get("old") or st.get("lift")
    import flow_adapter
    new, catalog_display = flow_adapter.resolve_catalog(args['new'])
    if new in st['order'] and (old not in st['order'] or old == new or _was_left(st, new)):
        st['order'] = list(dict.fromkeys(st['order']))
        if st['state'] != S8 and _not_in_hand(st, new):
            return _back_to(sid, st, new, now)
        return _current_frame(sid, st)
    if old not in st['order']:
        raise FlowError('swap_source_replaced', str(old))
    reason = args.get('reason')
    # A stated dislike outlives this session and this program. Record before
    # changing the slot so a failed preference write cannot silently lose it.
    import exercise_preferences
    import sqlite3
    try:
        exercise_preferences.note_swap((st.get('env') or {}).get('db'), old,
                                       reason, args.get('owner_words'), now)
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        raise FlowError('exercise_preference', str(exc)) from exc
    st.pop('equipment_resolution', None)
    old_ent = _lift(st, old)
    # only the SLOT carries over (position, sets, rep target, rest); the old
    # lift's weight, grid, ramp and prescription belong to the old lift
    ent = {k: old_ent[k] for k in ("slot", "sets", "reps", "rep_range", "target_rir",
                                   "rest_sec", "kind") if k in old_ent}
    plan_in = args.get("plan") or {}
    ent.update(plan_in)
    import ui_labels
    if ui_labels.prescription_is_hold(plan_in):
        # A hold takes no RIR; the old lift's rep band is not its seconds.
        ent.pop('target_rir', None)
        if 'rep_range' not in plan_in:
            ent.pop('rep_range', None)
    ent["name"] = new
    done = len(_working(st, old))
    # Item 23 (owner 2026-11-01 "왜 한세트애"): the swapped-in lift keeps the
    # owner's stated count, else the slot's count, else the role default --
    # never a one-set remainder.
    try:
        import rep_roles
        plan = args.get('plan') or {}
        ent["sets"] = rep_roles.swap_set_count(plan if plan.get('sets') else old_ent,
                                               args.get("sets"))
    except ImportError:          # a copied engine tree without rep_roles
        ent["sets"] = int(args.get("sets") or old_ent.get("sets") or 3)
    ent['display'] = args.get('display') or ent.get('display') or catalog_display
    if re.search(r'[a-z]+_[a-z]', ent['display']):
        ent['display'] = catalog_display
    old_disp = _disp(st, old)
    ent.pop('stack_asked', None)            # every entry asks again (11-25 07:47)
    st["plan"][new] = ent
    if new in st["closed"]:
        st["closed"].remove(new)
    if old in st["order"]:
        st['order'] = [new if n == old else n for n in st['order']]
    st['order'] = list(dict.fromkeys(st['order']))
    if old not in st["closed"] and not done:
        st["closed"].append(old)
    st["rest"] = None
    new_disp = _disp(st, new)
    env = st.get('env') or {}
    if st.get('free') and env.get('db'):
        import free_session
        free_session.swap_slot(env.get('program'), env['db'], int(sid), old, new, ent,
                               keep_old=bool(_log(st, old)))
    # One live swap record per slot (#12). The slot's ORIGINAL lift is carried
    # along the chain (bench -> lat -> chinup -> lat -> bench): a new swap
    # supersedes every older undecided row of that slot, and a swap whose new
    # lift IS the slot original closes every undecided row with no question.
    prior_rows = [r for r in st.get("swaps") or [] if r.get("new") == old]
    origin = (prior_rows[-1].get("origin") or prior_rows[-1].get("old")) if prior_rows else old
    if prior_rows and prior_rows[-1].get('decision') == 'program':
        origin = old                    # the program slot already names `old`
    origin_display = (prior_rows[-1].get('origin_display') or prior_rows[-1].get('old_display')
                      if origin != old else old_disp)
    rec = {"origin_display": origin_display, "old": old, "new": new, "old_display": old_disp, "new_display": new_disp,
           "reason": reason, "day": st.get("split"), "at": now, "origin": origin}
    back_to_origin = new == origin
    for prior in st.get("swaps") or []:
        if prior.get("decision") or (prior.get("origin") or prior.get("old")) != origin:
            continue
        prior["decision"] = "reverted" if back_to_origin else "superseded"
    ask = reason != "occupied" and not back_to_origin
    if ask:
        import flow_adapter
        rec["recommend"] = flow_adapter.note_swap(st, origin, new) >= 1
    elif back_to_origin:
        rec["decision"] = "reverted"       # back on the slot original: nothing to ask
    else:
        rec["decision"] = "today"          # a taken machine: this session only, no ask
    st.setdefault("swaps", []).append(rec)
    _pass_over(st, old, new)
    fr = _begin_lift(sid, st, new, now)
    if not ent.get('swap_check') and not ask:
        fr["card"].insert(0, _t("health.flow.swapped", old=old_disp, new=new_disp))
    return fr


def _on_swap_prep(sid, st, args, now):
    import prep_swap as PS
    import flow_adapter as A
    rec = dict(args)
    if rec.get('ask_equipment'):
        fr = _current_frame(sid, st)
        fr['decision'] = [_t('health.prep.swap_equipment_question')]
        if st.get('prep'):
            fr.update(inplace=True, replace_body=True)
        return fr
    expected = PS.variant(rec['old'], rec['equipment'])
    if rec.get('new') != expected:
        raise FlowError('prep_variant_mismatch', rec['old'])
    if not expected:
        rec['new'] = PS.custom_variant(st, rec, A._script('rx-calc'))
    PS.apply_today(sid, st, rec, A._script('rx-calc'), A._script('set-table'))
    st['prep_swap'] = rec
    PS.refresh(sid, st, A)
    return PS.frame(sid, st)


def _on_swap_answer(sid, st, args, now):
    """[change the program too] / [today only]: the one answer to the swap question."""
    if st.get('prep_swap'):
        import prep_swap as PS
        import flow_adapter as A
        rec = st['prep_swap']
        if args['choice'] == 'program':
            PS.apply_program(st, rec, A._script('rx-calc'))
        st.setdefault('prep_swaps', []).append(dict(rec, decision=args['choice']))
        st.pop('prep_swap')
        PS.refresh(sid, st, A)
        lead = _t('health.flow.swap_program_done' if args['choice'] == 'program'
                  else 'health.flow.swap_today_done', new=PS.display(rec['new']))
        return PS.frame(sid, st, lead)
    rec = next((r for r in reversed(st.get("swaps") or []) if not r.get("decision")), None)
    if rec is None:
        return _current_frame(sid, st, lead=_t("health.flow.moved"))
    if args["choice"] == "program":
        import flow_adapter
        ok = flow_adapter.apply_program_swap(st, rec)
        rec["decision"] = "program" if ok else "today"
        lead = _t("health.flow.swap_program_done" if ok else "health.flow.swap_program_failed",
                  new=rec["new_display"])
    else:
        rec["decision"] = "today"
        lead = _t("health.flow.swap_today_done", new=rec["new_display"])
    if rec['new'] in st['closed'] and st['state'] == S6:
        # AHLT-77: the question came after the sets; carry on to what is next.
        nxt = _next_lift_name(st)
        if nxt is None:
            return _post_lifts(sid, st, rec['new'], [lead])
        fr = _begin_lift(sid, st, nxt, now)
        fr['card'][:0] = [lead]
        return fr
    return _current_frame(sid, st, lead=lead)


def _pass_over(st, *targets):
    """AHLT-85: jumping from the lift in hand to another marks it passed. It is
    closed (never auto-posted as the next set) and comes back at most once, as
    the skipped offer with its buttons."""
    cur = st.get('lift')
    if (not cur or cur in targets or cur not in st['order'] or cur in st['closed']
            or st['state'] not in (S2, S3, S4, S5)):
        return
    st['closed'].append(cur)
    for key in ('skipped', 'passed'):
        if cur not in st.setdefault(key, []):
            st[key].append(cur)
    st.update(rest=None, pending=None, prep=None)
    for key in ('set_choice', 'selected_load', 'variant'):
        st.pop(key, None)


def _on_reorder(sid, st, args, now):
    name = args["lift"]
    if name not in st["order"]:
        raise FlowError("unknown_lift", name)
    cur = st.get("lift")
    if args.get("now", True) and _was_left(st, name):
        fr = _back_to(sid, st, name, now)
        fr["refresh_pin"] = True
        return fr
    if args.get("now", True):
        st.pop('last_reported', None)
        _pass_over(st, name)
        if name in st['closed'] and name in st.get('skipped', []):
            st['closed'].remove(name)
            st['skipped'].remove(name)
    st["order"].remove(name)
    idx = st["order"].index(cur) + 1 if cur in st["order"] else 0
    st["order"].insert(idx, name)
    fr = _begin_lift(sid, st, name, now) if args.get("now", True) else _current_frame(sid, st)
    fr["refresh_pin"] = True
    return fr


def _on_minutes(sid, st, args, now):
    """Owner says only 40 minutes are left: re-trim the REMAINING lineup to the window."""
    minutes = float(args["minutes"])
    st["minutes"] = minutes
    keep, used = [], 0.0
    for n in _remaining_order(st):
        ent = _lift(st, n)
        cost = int(ent.get("sets") or 3) * (_rest_sec(st, n) / 60.0 + 1.0)
        if keep and used + cost > minutes:
            continue
        keep.append(n)
        used += cost
    for n in _remaining_order(st):
        if n not in keep and n != st.get("lift"):
            st["closed"].append(n)
    return _current_frame(sid, st, lead=_t("health.flow.minutes", minutes=_fmt(minutes), n=len(keep)))


def _on_pain(sid, st, args, now):
    """D5 gate: a lift that loads the hurting site stops, with the substitute
    offered; otherwise the site is noted and the session continues."""
    import caution_sites
    site = caution_sites.canonical(args["site"])
    st["facts"]["pain"].append(site)
    name = st.get("lift")
    ent = _lift(st, name)
    if name and site in {caution_sites.canonical(s) for s in ent.get("loads") or []}:
        alt = ent.get("substitute")
        if name not in st["closed"]:
            st["closed"].append(name)
        card = [_t("health.flow.pain_stop", lift=_disp(st, name), alt=alt or "-")]
        kb = [[_btn(_t("health.flow.btn.alt", lift=alt), _cb(sid, st, "swap_lift", alt))]] if alt else []
        return _frame(sid, st, card, kb, say={"kind": SAY_NOTICE}, table_for=name)
    import ui_labels
    fr = _current_frame(sid, st, lead=_t('health.flow.pain_note', site=ui_labels.site_ko(site)))
    fr["say_slot"] = {"kind": SAY_NOTICE}
    return fr


def _finish(sid, st, now):
    st["state"] = S8
    owed = st.get('reps_owed') or {}      # performed, reps not in yet (AHLT-146)
    sets = (sum(len(_working(st, n)) for n in st["logs"])
            + sum(e['sets'] for e in owed.values()))
    lifts = len({n for n in st["logs"] if _working(st, n)} | set(owed))
    card = [_t("health.flow.stop_summary", sets=sets, lifts=lifts)]
    return _frame(sid, st, card, [], repost=True)


def _on_reopen_all(sid, st, args, now):
    """Undo a stop in ONE verb: every lift the stop (or a skip) closed with sets
    still owed is open again, with its closeout marker removed. Post blocks are
    reopened by session-post in the same verb. Never a new session-open."""
    import flow_adapter
    closed = list(dict.fromkeys((st.get('stop_closed') or []) + (st.get('skipped') or [])))
    names = [n for n in closed if n in st['closed'] and n in st['plan']
             and len(_working(st, n)) < int(_lift(st, n).get('sets') or 0)]
    st.pop('stop_closed', None)
    for n in names:
        st['closed'].remove(n)
        flow_adapter.reopen_resolution(st, n)
    st['skipped'] = [n for n in st.get('skipped') or [] if n not in names]
    st['reopened_all'] = list(names)
    flow_adapter.reopen_session(sid)
    if names:
        first = next(n for n in st['order'] if n in names)
        return _begin_lift(sid, st, first, now)
    if st['state'] == S8:
        st.update(state=S7, rest=None, pending=None, prep=None)
        st['version'] += 1
    return _silent(st, 'reopen_all_no_lift')


def _on_prep_redraw(sid, st, args, now):
    """The pending prep drill was replaced: re-read it and edit its card."""
    import flow_adapter
    import prep_swap
    prep_swap.refresh(sid, st, flow_adapter)
    if not st.get('prep'):
        return _current_frame(sid, st)
    fr = _prep_frame(sid, st)
    if not st['prep'].get('primer'):
        fr.update(inplace=True, replace_body=True)
    return fr


def _on_to_cooldown(sid, st, args, now):
    """The owner ended the lifting: every open lift closes at once, recorded as
    owner-ended (never offered back, no per-lift card); post blocks follow."""
    import flow_adapter
    st.pop('skipped_offer', None)
    for key in BAR_QUESTIONS:
        st.pop(key, None)
    for name in [n for n in st['order'] if n not in st['closed']]:
        if _working(st, name):
            flow_adapter.close_remaining(st, name)
        elif not _log(st, name):
            st.setdefault('skipped', []).append(name)
        st['closed'].append(name)
    st.update(rest=None, pending=None, prep=None)
    for key in ('set_choice', 'selected_load', 'prep_swap', 'variant'):
        st.pop(key, None)
    return _post_lifts(sid, st, st.get('lift'), [], offer_skipped=False)


def _on_stop(sid, st, args, now):
    """Owner says go home: skips everything left and closes with the summary, never a
    blocked close."""
    st.pop('skipped_offer', None)
    for key in BAR_QUESTIONS:
        st.pop(key, None)
    closed_now = [n for n in st["order"] if n not in st["closed"]]
    for n in closed_now:
        st["closed"].append(n)
        if not _log(st, n):
            # A lift with logged sets is never "skipped": the closeout keeps it
            # with its sets (owner #26); only untouched lifts are skipped.
            st.setdefault('skipped', []).append(n)
    # Stop undo reopens every lift this stop closed, logged or not (#18).
    st['stop_closed'] = closed_now
    st.update(rest=None, pending=None, prep=None)
    st.pop('set_choice', None)
    st.pop('selected_load', None)
    if not args.get('post_stopped'):
        import flow_adapter
        flow_adapter.stop_post_blocks(sid, now)
    frame = _finish(sid, st, now)
    frame['card'].append(_t('health.flow.stop_close'))
    return frame


def _on_question(sid, st, args, now):
    """State unchanged; the agent answers in ONE line; nothing is re-posted."""
    st["facts"]["questions"] += 1
    return {"version": st["version"], "state": st["state"], "lift": st.get("lift"),
            "table": None, "card": [args['answer']] if args.get('answer') else [],
            "keyboard": [], "timer": None, "facts": [],
            "say_slot": ({"kind": SAY_NONE} if args.get('answer') else
                         {"kind": SAY_ANSWER}),
            "repost": bool(args.get('answer'))}


def _on_split_choose(sid, st, args, now):
    st["split"], st["free"] = args["code"], False
    return _current_frame(sid, st)


def _on_claim(sid, st, args, now):
    st["claim"] = args["code"]
    st["split"] = args["code"]
    return {"version": st["version"], "state": st["state"], "lift": st.get("lift"),
            "table": None, "card": [], "keyboard": [], "timer": None, "facts": ["claim:%s" % args["code"]],
            "say_slot": {"kind": SAY_NONE}, "repost": False}


def _on_stack_unknown(sid, st, args, now):
    st["facts"]["stacks"][st.get("lift")] = {"state": "unknown"}
    _keep_named(st, sid, st['lift'])
    _lift(st, st['lift']).update(stack_answered=True, stack_estimate=True)
    return _begin_lift(sid, st, st['lift'], now)


def _on_bar_weight_photo(sid, st, args, now):
    if not st.get('bar_weight_question'):
        raise FlowError('bar_weight_not_pending')
    kg = _bar_mass_kg(args.get('label', ''), photo=True)
    if kg is None:
        # Preserve one approved question; no guessed value or extra prose.
        return _current_frame(sid, st)
    return _answer_bar_weight(sid, st, {'kg': kg}, now)


def _on_fixed_bar_photo(sid, st, args, now):
    return _answer_fixed_bar_weights(sid, st, args.get('points') or [], now)


def _on_rack_update(sid, st, args, now):
    if args.get('used_kg') is not None and _lift(st, st.get('lift')).get('kind') != 'dumbbell':
        raise FlowError('rack_fact', 'used weight must name a dumbbell lift')
    import dumbbell_rack
    try:
        dumbbell_rack.apply(st, args, args.get('owner_words'), args.get('date'))
    except (ValueError, TypeError) as exc:
        raise FlowError('rack_fact', str(exc))
    if args.get('used_kg') is not None:
        return _on_weight(sid, st, dict(kg=float(args['used_kg'])), now)
    return _current_frame(sid, st)


def _rack_photo(sid, st, args, now):
    import dumbbell_rack
    if args.get('confirmed') is not True:
        try:
            pts = dumbbell_rack.points(args.get('points') or [])
        except (ValueError, TypeError) as exc:
            raise FlowError('rack_fact', str(exc))
        st['rack_proposal'] = dict(points=pts, owner_words=args.get('owner_words'),
                                   date=args.get('date'))
        frame = _silent(st, 'rack_photo_proposed')
        frame['rack_proposal'] = dict(st['rack_proposal'])
        return frame
    proposal = st.get('rack_proposal')
    if not proposal or (args.get('points') is not None and
                        dumbbell_rack.points(args['points']) != proposal['points']):
        raise FlowError('rack_photo_not_proposed')
    frame = _on_rack_update(sid, st, dict(proposal, confirmed=True), now)
    st.pop('rack_proposal', None)
    return frame


def _on_prep_equipment(sid, st, args, now):
    target = prep_equipment_target(st)
    if not target or any(args.get(key) != value for key, value in target.items()):
        raise FlowError('prep_equipment_mismatch', 'pending drill action changed')
    if args.get('step_kg') is not None or args.get('points'):
        return _on_stack_photo(sid, st, args, now)
    return _on_weight(sid, st, args, now)


def _on_stack_unit(sid, st, args, now):
    """The owner (or the photo read) says the active lift's stack is in
    pounds (AHLT-119). Kept per stack, so the next session shows lb without a
    question; storage and the progression math stay kg. A stack just read
    with its printed numbers taken as kg is registered again in kg."""
    import machine_capture as MC
    import stack_unit
    name = st['lift']
    db = st['env']['db']
    if st.get('stack_gate') == name and _stack_gated(st, name) and not st.get('pending'):
        # A unit is not the stack: hold it, save no machine, and ask on. The
        # tapped machine keeps its photo ask and its way back.
        _hold_unit(st, name, stack_unit.normalize(args.get('unit')))
        unit = stack_unit.heard(args.get('unit'))
        # Owner 2026-12-03 21:01: a tapped machine's ask says the unit was heard.
        heard = unit and _lift(st, name).get('stack_named')
        return _stack_gate_frame(sid, st, name,
                                 ack=_t('health.swap.stack_unit_heard_' + unit) if heard else None)
    _keep_named(st, sid, name)
    hit = MC.machine_for(db, sid, name)
    lattice = _lift(st, name).get('lattice') or {}
    machine = (hit[0] if hit else None) or lattice.get('machine')
    if not machine:
        raise FlowError('stack_unit_unregistered', 'stack not registered yet')
    # An observed grid is performed history, already kg: only a read stack
    # can hold printed numbers.
    if stack_unit.normalize(args.get('unit')) == 'lb' and not lattice.get('observed') \
            and lattice.get('machine') == machine:
        pins = lattice.get('points') or ([lattice['step']] if lattice.get('step') else [])
        if pins and not stack_unit.is_converted(pins):
            read = dict(args, registered=False)
            read.pop('step_kg', None)
            if lattice.get('points'):
                read['points'] = list(pins)
            else:
                read['step_kg'] = pins[0]
            return _on_stack_photo(sid, st, read, now)
    # The way back (AHLT-132): a stack read as pounds holds its printed numbers
    # as converted kg; said to be kg, those numbers are registered again as
    # printed, so card and buttons show the stack's whole numbers in one unit.
    if stack_unit.heard(args.get('unit')) == 'kg' and stack_unit.unit_of(machine) \
            and not lattice.get('observed') and lattice.get('machine') == machine:
        pins = lattice.get('points') or ([lattice['step']] if lattice.get('step') else [])
        if pins and stack_unit.is_converted(pins):
            read = dict(args, registered=False)
            read.pop('step_kg', None)
            printed = stack_unit.printed(pins)
            if lattice.get('points'):
                read['points'] = printed
            else:
                read['step_kg'] = printed[0]
            return _on_stack_photo(sid, st, read, now)
    own = lattice if lattice.get('machine') == machine and not lattice.get('observed') else {}
    _set_stack_unit(st, name, machine, args.get('unit'),
                    stack_unit.grid_key(own.get('points'), own.get('step')))
    return _current_frame(sid, st)


def _whole_lb(kg):
    """A load on a pound stack as the whole pounds its card shows (AHLT-128)."""
    import stack_unit
    if kg <= 0 or stack_unit.lb_value(kg):
        return kg
    return stack_unit.lb_to_kg(stack_unit.lb_num(kg))


def _chosen_in_pounds(st, name):
    """A weight typed before the stack was known as pounds is held as the whole
    pounds its card now shows, so the row, the echo and the stored set read
    that same number (AHLT-128). It is not moved onto a pin."""
    chosen = st.get('selected_load') or {}
    old = chosen.get('kg')
    if chosen.get('lift') != name or not old:
        return
    kg = _whole_lb(old)
    if kg == old:
        return
    chosen['kg'] = kg
    if (st.get('pending') or {}).get('kg') == old:
        st['pending']['kg'] = kg
    weights = (st.get('facts') or {}).get('weights') or {}
    if weights.get(name) == old:
        weights[name] = kg


def _set_stack_unit(st, name, machine, unit, grid=None):
    import stack_unit
    held = stack_unit.remember(machine, unit, grid)
    ent = _lift(st, name)
    if held:
        ent['weight_unit'] = held
        _chosen_in_pounds(st, name)
    else:
        ent.pop('weight_unit', None)
        stack_unit.unmark_lifted(st.get('sid'), name)
    return held


def _reread_pounds(sid, st, name, machine, pins, step, since, switched):
    """Sets of this session already logged on this stack with its printed
    numbers were stored as kg: correct each through the flow-repair writer
    (set-add --correct), keeping the typed number in raw_input. `since` is the
    last row logged on a different stack; `switched` says this very call put
    another stack here, so a waiting load belongs to the old one. Returns how many rows changed."""
    import sqlite3
    import uuid
    import flow_adapter as A
    import execution_identity
    import request_cache
    import stack_unit

    def on_stack(kg):
        import load_space
        return load_space.on_pins(kg, pins, step)

    pending = st.get('pending') or {}
    chosen = st.get('selected_load') or {}
    db = st['env']['db']
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    receipts, fixed = [], {}
    try:
        conn.execute('BEGIN IMMEDIATE')
        rows = [dict(r) for r in conn.execute(
            'SELECT * FROM workout_sets WHERE session_id=? AND exercise_name=? AND id>? '
            'AND set_seq>? ORDER BY id', (sid, name, since, A.PREP_SEQ_BASE))]
        rows = [r for r in rows if r.get('machine_ref') in (None, machine)
                and r.get('reps') is not None]
        # a load off the printed numbers is not re-snapped, only shown in lb
        stack_unit.mark_lifted(sid, name, [
            r['weight_kg'] for r in rows if (r['weight_kg'] or 0) > 0
            and not on_stack(r['weight_kg']) and not stack_unit.lb_value(r['weight_kg'])],
            pins, step)
        rows = [r for r in rows if on_stack(r['weight_kg'])]
        if rows:
            token = uuid.uuid4().hex
            saved = load(sid) or dict(st)
            saved['repair'] = {'lift': name, 'token': token}
            for entry in (saved.get('logs') or {}).get(name) or []:
                entry.pop('owner_typed', None)      # a unit fix never re-files a rung
            save(sid, saved)
            try:
                for r in rows:
                    kg = stack_unit.lb_to_kg(r['weight_kg'])
                    rir = r.get('rir')
                    if rir is not None and r.get('rir_is_lower_bound'):
                        rir = '%s+' % rir
                    note = '[stack unit lb: stored %gkg was %glb]' % (r['weight_kg'], r['weight_kg'])
                    extra = ['--raw', ' '.join(filter(None, [r.get('raw_input'), note]))]
                    for flag, col in (('--target-reps', 'target_reps'), ('--hold-sec', 'hold_sec')):
                        if r.get(col) is not None:
                            extra += [flag, str(r[col])]
                    p = A._run_repair_write(sid, st, name, dict(seq=r['set_seq'], reps=r['reps'],
                                            kg=kg, rir=rir), token, True, conn, receipts, extra)
                    got = conn.execute('SELECT weight_kg FROM workout_sets WHERE id=?', (r['id'],)).fetchone()
                    if p.returncode != 0 or not got or got[0] != kg:
                        raise FlowError('stack_unit_reread_failed', 'seq=%s %s' % (
                            r['set_seq'], (p.stderr or p.stdout)[-200:].strip()))
                    fixed[r['id']] = (r['set_seq'], r['weight_kg'], kg)
            finally:
                saved = load(sid)
                saved.pop('repair', None)
                save(sid, saved)
        conn.commit()
        request_cache.clear()
        for receipt in receipts:
            execution_identity.finish(conn, receipt)
    except BaseException:
        conn.rollback()
        for receipt in receipts:
            (execution_identity._root() / ('pending-' + receipt['token'] + '.json')).unlink(missing_ok=True)
        raise
    finally:
        conn.close()
    # the ledger and the carried loads hold the same printed numbers
    olds = {old: kg for _seq, old, kg in fixed.values()}
    for row_id, (seq, old, kg) in fixed.items():
        for entry in _log(st, name):
            if (entry.get('row_id') == row_id or entry.get('seq') == seq) and entry.get('kg') == old:
                entry['kg'] = kg
    # a set typed but still waiting for its RIR is on the stack too, and so is
    # the weight the owner tapped (the override the table and the grid snap read)
    override = dict(_lift(st, name).get('projection_override') or {})
    tapped = override if override.get('by') == 'owner' else {}
    for held, key in ((pending, 'kg'), (chosen if chosen.get('lift') == name else {}, 'kg'),
                      (tapped, 'weight_kg')):
        if not switched and on_stack(held.get(key)):
            olds.setdefault(held[key], stack_unit.lb_to_kg(held[key]))
    for held, key in ((pending, 'kg'), (chosen if chosen.get('lift') == name else {}, 'kg')):
        if not switched and held.get(key) in olds:
            held[key] = olds[held[key]]
    if override.get('weight_kg') in olds and not switched:
        override['weight_kg'] = olds[override['weight_kg']]
        A._script('set-arm').write_override(sid, name, override)
        _lift(st, name).update(projection_override=override,
                               external_weight=override['weight_kg'])
    ent = _lift(st, name)
    if ent.get('kg') in olds:
        ent['kg'] = olds[ent['kg']]
    for key, target in (ent.get('targets') or {}).items():
        if target[0] in olds:
            ent['targets'][key] = [olds[target[0]], target[1]]
    weights = st['facts']['weights']
    if weights.get(name) in olds:
        weights[name] = olds[weights[name]]
    return len(fixed)


def _on_stack_photo(sid, st, args, now):
    if args.get('unit') and args.get('step_kg') is None and not args.get('points') \
            and args.get('increment') is None and not st.get('prep'):
        return _on_stack_unit(sid, st, args, now)
    target = prep_equipment_target(st)
    if st.get('prep') and not target:
        raise FlowError('prep_equipment_not_pending')
    if target:
        # Older skill callers supply the host lift. It is context only: all
        # equipment writes and the pending row belong to the visible drill.
        carried = {target['drill_code'], st['prep'].get('lift')}
        if args.get('lift') is not None and args['lift'] not in carried:
            raise FlowError('stack_lift_mismatch', str(args['lift']))
        if any(key in args and args[key] != value for key, value in target.items()):
            raise FlowError('prep_equipment_mismatch', 'pending drill action changed')
    # Structured equipment facts must address the active lift explicitly when
    # supplied by the agent. Existing photo callers may omit the lift.
    elif args.get('lift') is not None and args['lift'] != st.get('lift'):
        # The working card's catalog code, cue name and display are aliases
        # of its lift. A preparation drill was handled separately above.
        carried = {st.get('lift')}
        ent = (st.get('plan') or {}).get(st.get('lift')) or {}
        carried.update(ent.get(k) for k in ('name', 'cue_name', 'display'))
        if args['lift'] not in carried - {None}:
            raise FlowError('stack_lift_mismatch', str(args['lift']))
    if not target and st.get('fixed_bar_weights_question'):
        return _on_fixed_bar_photo(sid, st, args, now)
    if not target and _lift(st, st['lift']).get('kind') == 'dumbbell':
        return _rack_photo(sid, st, args, now)
    import machine_capture as MC
    import flow_adapter as A
    import live_load as LL
    name = target['drill_code'] if target else st['lift']
    import stack_unit
    said = not target and _lift(st, name).get('stack_unit_said')
    if said and not args.get('unit'):
        args = dict(args, unit=said)
    pounds = stack_unit.normalize(args.get('unit')) == 'lb'
    try:
        points = sorted(set(float(p) for p in args.get('points') or []))
        step = args.get('step_kg', args.get('increment'))
        increment = float(step) if step is not None else None
        # refused before any unit arithmetic touches it
        if increment is not None and (not math.isfinite(increment) or increment <= 0):
            raise FlowError('bad_stack', 'positive increment required')
        # A stack already known in pounds is that stack again without a word
        # about it; a bare step restating the current one is the same stack.
        if not args.get('unit') and (points or increment):
            pounds = stack_unit.is_pound_grid(points, increment)
            held = _lift(st, name).get('lattice') or {}
            if not pounds and not points and stack_unit.unit_of(held.get('machine')):
                pins = stack_unit.printed(held.get('points') or [])
                pounds = bool(pins) and all(b - a == increment for a, b in zip(pins, pins[1:]))
        if pounds:                      # printed pound numbers -> stored kg
            points = stack_unit.pins_to_kg(points) if points else points
            if increment is not None and increment > 0:
                increment = stack_unit.step_kg([increment])
    except (TypeError, ValueError):
        raise FlowError('bad_stack', 'positive stack points required')
    if increment is not None:
        # Generate only a rendering window. A stated increment gives no
        # evidence of a maximum pin, so this list is never registered.
        ceiling = max(200, float(_lift(st, name).get('kg') or 0) * 4)
        points = [round(i * increment, 4) for i in range(1, int(ceiling / increment) + 2)]
    if not points or any(not math.isfinite(p) or p <= 0 for p in points):
        raise FlowError('bad_stack', 'positive stack points required')
    db = st['env']['db']
    _keep_named(st, sid, name)
    selected = MC.session_machine(db, sid, name)
    if selected:
        machine = selected[0]
    else:
        _, machine = MC.pick(db, sid, name, new_label=_disp(st, name) if increment is not None else MC.stack_label(db, name, points),
                             machine_kind=args.get('machine_kind'))
    if not args.get('registered'):
        if increment is not None:
            MC.machine_upd(db, machine, ['--lattice', '0', str(increment)])
        else:
            MC.set_plates(db, machine, points)
            LL.set_stack(machine, points)
    # was a stack already read for this lift here, before this reading?
    read_before = bool(((st['facts'].get('stacks') or {}).get(name) or {}).get('state') == 'registered')
    # the stack's identity, and the last set logged before it replaced another
    key = stack_unit.grid_key(None if increment is not None else points, increment)
    prior = {} if target else _lift(st, name).get('lattice') or {}
    before = None if prior.get('observed') or not prior.get('machine') \
        else stack_unit.grid_key(prior.get('points'), prior.get('step'))
    since = ((st['facts'].get('stacks') or {}).get(name) or {}).get('since') or 0
    switched = bool(before and before != key)
    if switched:
        rows = A._input_rows(st, sid)
        since = max([r[0] for r in rows] or [0])
    reread = 0
    if args.get('unit') or pounds:
        _set_stack_unit(st, name, machine, args.get('unit') or 'lb', key)
        if pounds and not target:
            lb = stack_unit.printed([increment] if increment is not None else points)
            reread = _reread_pounds(sid, st, name, machine,
                                    None if increment is not None else lb,
                                    lb[0] if increment is not None else None, since,
                                    switched)
    else:
        stack_unit.release(machine)
        _lift(st, name).pop('weight_unit', None)
    grid = dict(type='stack', base=0, step=increment, machine=machine) if increment is not None else dict(type='points', points=points, machine=machine)
    st['facts']['stacks'][name] = dict(machine=machine, state='registered', addon=args.get('addon'),
                                     **({'since': since} if since else {}),
                                     **({'step': increment} if increment is not None else {'points': points}))
    if target:
        argv = st['prep']['argv']
        if '--machine' in argv:
            argv[argv.index('--machine') + 1] = machine
        else:
            argv.extend(['--machine', machine])
        ask = _t('health.swap.stack_photo', name=_disp(st, name))
        st['prep']['card'] = [line for line in st['prep']['card'] if line != ask]
        # An increment is equipment evidence, never a performed load. Keep
        # the drill's stated/estimated weight and the host plan unchanged.
        return _prep_frame(sid, st)
    ent = _lift(st, name)
    origin = ent.get('swap_origin')
    # A lighter variant keeps the estimate the swap gave: the read only moves
    # it onto the pins, and the card it retires reads the same loads (AHLT-130).
    import start_estimate
    lighter = bool(origin and start_estimate.lowered(name, ent))
    gated = st.get('stack_gate') == name and not _log(st, name) and not st.get('pending')
    st.pop('stack_gate', None)
    if gated:
        ent['stack_answered'] = True        # never ask a second time on this answer
    # A set already done on the estimate keeps its rows: only re-snap them.
    # A set still waiting for its RIR was already done too.
    convert = bool(origin and not _log(st, name) and name not in st['facts']['weights']
                   and not st.get('pending') and not lighter)
    if convert:
        import swap_recommendation
        said = copy.deepcopy(ent)
        # Older paused swaps saved only kg/est. Their closed outgoing plan
        # still has the source reps/RIR; the saved snapshot wins on overlap.
        old_ent = dict(st['plan'].get(origin['old']) or {}, **origin['entry'])
        swap_recommendation.apply(ent, old_ent, origin['old'], name, db, sid,
                                  machine, A._script('rx-calc'), ent, snap_nearest=True)
        # The read can leave the conversion without a basis although the swap
        # already gave a load: that load stays and moves onto the read pins
        # like any pending load (AHLT-130), never an empty 0 kg plan.
        if ent.get('estimate_source') == 'no_basis' and said.get('kg'):
            ent.clear()
            ent.update(said)
            convert = False
        else:
            A.plan_swap_warmups(db, sid, name, ent)
            ent.pop('recommendation_shown', None)
    if not convert:
        ent.update(stack_pending=False, lattice=grid)
        if not origin and not lighter:
            A.machine_record_start(st, name, machine)
        # A declared increment (text or photo) measures the machine: the
        # unmeasured-grid hold that kept every snap at the typed load ends.
        ent.pop('unmeasured_plate_grid', None)
        # Every pending source must refer to a pin on the newly registered grid.
        # Completed observations retain their performed loads.
        if ent.get('kg'):
            ent['kg'] = _snap(st, name, ent['kg'])
        for key, target in (ent.get('targets') or {}).items():
            if target[0] is not None:       # no start load yet: nothing to snap
                ent['targets'][key] = [_snap(st, name, target[0]), target[1]]
        choice = st.get('set_choice') or {}
        if any(choice.get(key) is not None and choice[key] not in points
               for key in ('kg', 'next_kg', 'heavier')):
            st.pop('set_choice', None)
        completed = len(_warm(st, name))
        for row in (ent.get('warmups') or [])[completed:]:
            if row.get('kg') is not None:
                row['kg'] = _snap(st, name, row['kg'])
        if st['facts']['weights'].get(name) is not None:
            st['facts']['weights'][name] = _snap(st, name, st['facts']['weights'][name])
        # A load the owner chose or typed (selected_load, and the pending row built on it) is an
        # observation, never rounded onto a grid; a pending row that is only the card's own load
        # is a grid value and re-snaps with the rest.
        pending = st.get('pending')
        if pending and pending.get('kg') is not None and not st.get('selected_load'):
            pending['kg'] = _snap(st, name, pending['kg'])
        # That set stays on its own load on every later redraw too: it is the
        # selected one, which the refresh before a redraw does not move.
        if pending and pending.get('kg') is not None and pending.get('reps'):
            st['selected_load'] = dict(lift=name, kind=pending['kind'], seq=pending['seq'],
                                       kg=pending['kg'])
        ov = ent.get('projection_override') or {}
        if ov.get('weight_kg') is not None:
            ov = dict(ov, weight_kg=_snap(st, name, ov['weight_kg']))
            A._script('set-arm').write_override(sid, name, ov)
            ent['projection_override'] = ov
            ent['external_weight'] = ov['weight_kg']
        # The re-snaps above only carry the old reading onto the new grid. The
        # card shows the program's own pick there, as a redraw reads it (AHLT-128).
        # A set still waiting for its RIR was already done: its card keeps its load.
        if not st.get('pending'):
            A.refresh_prescriptions(st)
            _cap_warmups(st, name)
        if not gated and (not ent.get('swap_check') or _log(st, name) or st.get('pending')):
            # pounds are reworded with their frame; a swapped-in lift's
            # FIRST read keeps the card it was estimated on
            frame = _current_frame(sid, st)
            if _unit(st, name) != 'lb':
                _reword_issued_card(sid, st, name, pound=False)
            if reread:                      # the table changed: post it again
                frame.update(repost=True, committed=True)
            return frame
    if gated:
        # The stack is known now: plan this lift's warm-ups on it before the
        # first card, not on the next event.
        A.refresh_prescriptions(st)
    frame = _begin_lift(sid, st, name, now)
    # A card issued on a swap's estimate is retired on the new card's loads
    # (AHLT-130). The machine ask is no such card: its lines are other stacks.
    if (read_before or origin) and not gated and _unit(st, name) != 'lb':
        _reword_issued_card(sid, st, name, pound=False)
    return frame


def _on_stack_pick(sid, st, args, now):
    st["facts"]["stacks"][st.get("lift")] = {"id": args.get("id")}
    return _current_frame(sid, st)


def _on_capture_set(sid, st, args, now):
    name = args.get('lift') or st.get('lift')
    if name != st.get('lift') or st['state'] not in (S3, S4, S5):
        _begin_lift(sid, st, name, now)
    nxt = decide(st, name)
    kg = float(args['kg']) if args.get('kg') is not None else nxt['kg']
    seq = int(args['seq'])
    if st.get('rest'):
        st['rest']['spoke'] = True
        st['state'] = S4
    st['pending'] = dict(kg=kg, reps=int(args['reps']), db_seq=seq,
                         kind='working' if seq >= 1 else 'warmup', seq=nxt['seq'])
    return _frame(sid, st, [_t('health.flow.rir_prompt', reps=args['reps'], ask=_rir_ask(sid, st))],
                  _rir_keyboard(sid, st))


def _on_repair(sid, st, args, now):
    """ONE missed-set correction transaction (owner #26).  `rows` were already
    written to the DB by set-add (flow_adapter.repair); this folds them into
    the ledger in place and emits ONE frame: a summary of every repaired row,
    then the current screen.  It touches only the named lift, never arms a
    rest, offers the ordinary choice for a recovered first set, never skips a lift and never closes the
    session (closeout needs the owner's end or the final post completion)."""
    name = args.get('lift')
    if not name or name not in st['plan']:
        raise FlowError('repair_unnamed_lift', str(name))
    rows = args.get('rows') or []
    if not rows:
        raise FlowError('repair_no_rows', str(name))
    log = _log(st, name)
    first_missing = (not _working(st, name) and any(
        int(r['seq']) == 1 and not r.get('was_stored') for r in rows))
    summary = []
    for r in sorted(rows, key=lambda r: int(r['seq'])):
        seq = int(r['seq'])
        kind = 'working' if seq >= 1 else 'warmup'
        row = next((x for x in log if x['kind'] == kind and x.get('seq') == seq), None)
        if row is None:
            row = {'kind': kind, 'seq': seq, 'at': r.get('recorded_at', now), 'repaired': True}
            log.append(row)
        row.update(kg=float(r['kg'] or 0), reps=int(r['reps']),
                   rir=None if r.get('rir') is None else int(str(r['rir']).rstrip('+')),
                   rir_is_lower_bound=int(bool(r.get('rir_is_lower_bound')) or str(r.get('rir')) == '4+'))
        _observe_bar_load(sid, st, name, row['kg'])
        if r.get('row_id') is not None:
            row['row_id'] = r['row_id']
        n = seq if kind == 'working' else (
            sorted([x['seq'] for x in log if x['kind'] == 'warmup'], reverse=True).index(seq) + 1)
        summary.append('> ' + _record_line(st, name, row, n))
    log.sort(key=lambda x: (x['kind'] == 'working',
                           (x.get('seq') or 0) * (1 if x['kind'] == 'working' else -1)))
    working_repair = any(int(r['seq']) >= 1 for r in rows)
    if any(not r.get('was_stored') for r in rows):
        st['last_reported'] = name
    if working_repair and name == st.get('lift'):
        st.pop('set_choice', None)
        st['pending'] = None
    current = st.get('lift')
    done = working_repair and len(_working(st, name)) >= int(_lift(st, name).get('sets') or 0)
    if working_repair and name == current and st['state'] in (S3, S4, S5):
        st['rest'] = None
        st['state'] = S4
    if done and name not in st['closed'] and name != current:
        st['closed'].append(name)
    if name == current and done and name not in st['closed']:
        # The repair completed the current lift: hand over exactly like a
        # logged last set, with the summary as the lead (no closeout).
        return _lift_finished(sid, st, name, now, '\n'.join(summary))
    if first_missing and name == current and not done and len(_working(st, name)) == 1:
        observed = next(r for r in _working(st, name) if r.get('seq') == 1)
        import flow_adapter
        flow_adapter.persist_reserve(st, name, observed, decide(st, name, 1))
        if _build_set_choice(st, name, observed, 1):
            fr = _frame(sid, st, ['\n'.join(summary)], _choice_keyboard(sid, st), table_for=name)
            fr['decision'] = [_choice_ask(st)]
            return fr
    fr = _current_frame(sid, st, lead='\n'.join(summary)) if current else \
        _frame(sid, st, summary, [], table_for=name)
    fr['repost'] = True
    fr['committed'] = True
    return fr


def _on_reps_ask(sid, st, args, now):
    """Sets reported without reps: keep the fact now, ask the counts (AHLT-146)."""
    name = args['lift']
    qid = int(now * 1000)
    entry = dict(kg=None if args.get('kg') is None else float(args['kg']),
                 sets=int(args['sets']), qid=qid, owner_words=args.get('owner_words'),
                 plan=dict(_lift(st, name)), env=dict(st.get('env') or {}))
    st.setdefault('reps_owed', {})[name] = entry
    st['skipped'] = [n for n in st.get('skipped', []) if n != name]
    st.pop('skipped_offer', None)
    if len(_working(st, name)) + entry['sets'] >= int(_lift(st, name).get('sets') or 0):
        if name not in st['closed']:
            st['closed'].append(name)
        if name == st.get('lift') and st['state'] != S7:
            st.update(state=S6, rest=None, pending=None, prep=None)
            st.pop('set_choice', None)
    import reps_owed
    load = reps_owed.load_text(entry)
    question = _t('health.flow.reps_owed.ask', lift=_disp(st, name), load=load,
                  n=entry['sets']).replace('  ', ' ')
    frame = _frame(sid, st, [question], reps_owed.keyboard(sid, st, name, qid))
    entry['screens'] = [st['version']]
    return frame


def take_owed(st, name, rows, now):
    """The owed sets now have the owner's counts: they join the lift's log."""
    log = st['logs'].setdefault(name, [])
    for r in rows:
        log.append(dict(kind='working', seq=r['seq'], kg=float(r['kg'] or 0), reps=r['reps'],
                        rir=None, rir_is_lower_bound=0, row_id=r['row_id'], at=now))
    st.get('reps_owed', {}).pop(name, None)


def _on_reps_filled(sid, st, args, now):
    name, record = args['lift'], args['record']
    take_owed(st, name, args['rows'], now)
    done = len(_working(st, name)) >= int(_lift(st, name).get('sets') or 0)
    if done and name == st.get('lift') and st['state'] != S7:
        if name in st['closed']:
            st['closed'].remove(name)
        return _lift_finished(sid, st, name, now, record)
    if st.get('lift') and st['state'] != S7:
        return _current_frame(sid, st, lead=record)
    return _frame(sid, st, [record], table_for=st.get('lift'))


def _on_correct(sid, st, args, now):
    """Correct the last logged set in place (D3: find first, write once)."""
    name = args.get("lift") or st.get("lift")
    log = _log(st, name)
    if not log:
        raise FlowError("nothing_to_correct", str(name))
    for key in ("kg", "reps", "rir"):
        if args.get(key) is not None:
            log[-1][key] = float(args[key]) if key == "kg" else int(args[key])
    return _current_frame(sid, st)
