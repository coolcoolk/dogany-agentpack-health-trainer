#!/usr/bin/env python3
"""post_blocks.py -- the post-lift blocks, run by the tool in program order.

WHY (0.36.0 item 2, live session 1 of 2026-10-08). After the last lift the
agent offered "finisher or cardio?" as an either/or, then wrote the cooldown
as prose (a "do a few stretches and wrap up" line), and the close-out ran with
neither block recorded. The program already says what follows the lifts --
program-plan's session text is "... finisher -> cardio -> cooldown" -- so
the blocks are the PROGRAM's, not a menu:

  source   .program-plan.json beside program.yaml (the consult's state):
             practice_blocks.<code>.finisher | .circuit   (one end block)
             cardio {pick, display, minutes}               (pick != none)
             cooldown.<code> [drill key, ...]
           a cooldown drill's hold comes from prep.yaml days.<code>.cooldown
           (rx-calc cooldown_day_items: hold_sec) else the movement
           catalog's dose ("<per side> 20<sec>").
  order    finisher/circuit -> cardio -> cooldown. One block at a time,
           never offered as a choice.
  state    <state>/.post-blocks/<sid>.json -- per block pending | active |
           done | skipped, per cooldown row the same plus started_at /
           ended_at. NOT a runtime marker: close-out does not sweep it, the
           card reads it, and "let's stretch" after close-out reopens it.
  gate     open_keys() -> every block not done and not explicitly skipped.
           session-closeout refuses while any is open.

Copy lives in the i18n bundles (health.post.*). stdlib only. ASCII only.
"""

import datetime
import copy
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

ORDER = ("power", "finisher", "circuit", "cardio", "cooldown")
# blocks whose status is per row (a stretch / a power set), settled when all rows are
ROW_BLOCKS = ("power", "cooldown")
ST_PENDING, ST_ACTIVE, ST_DONE, ST_SKIPPED = ("pending", "active", "done",
                                              "skipped")
FINAL = (ST_DONE, ST_SKIPPED)
FMT = "%Y-%m-%d %H:%M:%S"
# "per side" / "sec" words of a catalog dose, spelled as escapes (ASCII code)
_PER_SIDE = "\uc88c\uc6b0"
_SEC_RE = re.compile("(\\d+)\\s*\ucd08")
DEFAULT_HOLD_SEC = 30


def state_dir():
    return (os.environ.get("LIFEKIT_HEALTH_STATE_DIR")
            or os.path.join(PROJECT_ROOT, "files", "program"))


def data_dir():
    return (os.environ.get("WARG_DATA_DIR")
            or os.path.join(PROJECT_ROOT, "files", "program"))


def now_local():
    return datetime.datetime.now().strftime(FMT)


def t(key, **kw):
    try:
        import ui_labels
        return ui_labels.i18n(key, **kw)
    except Exception:  # noqa: BLE001 -- copy missing never breaks the run
        return ""


# ---------------------------------------------------------------------------
# the plan
# ---------------------------------------------------------------------------
def plan_state(program_path=None):
    from session_day_trim import source_path
    program_path = source_path(program_path)
    base = (os.path.dirname(os.path.abspath(program_path)) if program_path
            else data_dir())
    try:
        with open(os.path.join(base, ".program-plan.json"),
                  encoding="utf-8") as fh:
            got = json.load(fh)
        if isinstance(got, dict) and isinstance(got.get('tools'), dict):
            import training_gear as gear
            gear.normalize_tools(got['tools'])
        import caution_sites
        import program_start
        if not isinstance(got, dict):
            return {}
        # AHLT-133: a session follows the program in force, not a draft
        got = program_start.in_force(got, os.path.join(base, ".program-plan.json"))
        return caution_sites.normalize_state(got)
    except (OSError, ValueError):
        return {}


def _prep_cooldown(program_path, code, db_path=None):
    """{drill code: prep.yaml cooldown item} for the day, {} on any miss."""
    try:
        import importlib.machinery
        import importlib.util
        path = os.path.join(HERE, "rx-calc")
        loader = importlib.machinery.SourceFileLoader("_post_rx", path)
        spec = importlib.util.spec_from_loader("_post_rx", loader)
        rx = importlib.util.module_from_spec(spec)
        loader.exec_module(rx)
        prep = rx.load_prep(program_path
                            or os.path.join(data_dir(), "program.yaml"))
        if db_path:
            import training_gear as gear
            prep = gear.resolve_prep(prep, db_path,
                gear.place(db_path, program_path=program_path))
        return {d.get("code"): d for d in rx.cooldown_day_items(prep, code)
                if d.get("code")}
    except Exception:  # noqa: BLE001 -- the catalog dose stands
        return {}


def _catalog(key):
    try:
        import movement_catalog as MC
        return MC.MOVEMENTS.get(key) or {}
    except Exception:  # noqa: BLE001
        return {}


def _display(key):
    m = _catalog(key)
    if m.get("ko"):
        return m["ko"]
    try:
        import ui_labels
        return ui_labels.plan_drill_ko(key)
    except Exception:  # noqa: BLE001
        return key


def cooldown_rows(keys, program_path, code, db_path=None):
    prep = _prep_cooldown(program_path, code, db_path)
    rows = []
    for k in keys or ():
        item = prep.get(k) or next((d for d in prep.values()
                                   if d.get('_gear_source_code') == k), {})
        k = item.get('code', k)
        dose = str(_catalog(k).get("dose") or "")
        sec = item.get("hold_sec")
        if not sec:
            m = _SEC_RE.search(dose)
            sec = int(m.group(1)) if m else DEFAULT_HOLD_SEC
        rows.append({"code": k,
                     "display": item.get("display") or _display(k),
                     "sec": int(sec),
                     "per_side": _PER_SIDE in dose
                     or item.get("target_unit") == "per_side",
                     "status": ST_PENDING,
                     **{key: item[key] for key in ("steps", "fault")
                        if item.get(key)}})
    return rows


def plan(program_path, code, db_path=None):
    """The session's post-lift blocks in program order: [{key, ...}]."""
    st = plan_state(program_path)
    try:
        from free_session import CODE as FREE_CODE, SUPPLEMENT
    except Exception:  # noqa: BLE001
        FREE_CODE = SUPPLEMENT = None
    # the recover session (makeup tag, own prescription file) closes like a
    # free one; an ordinary makeup session is unchanged
    recover = (code == SUPPLEMENT and program_path and os.path.basename(
        os.path.dirname(str(program_path))) == '.free-sessions')
    # a session outside the program's rotation (a one-off) has no post-lift
    # blocks: the program's cardio / cooldown are its days'
    rot = (st.get("structure") or {}).get("rotation")
    if rot and code not in rot and code != FREE_CODE and not recover:
        return []
    if code == FREE_CODE or recover:
        # owner 2026-10-10: a free session gets the cooldown stretch a planned
        # session gets -- the free day's composed cooldown (free_session
        # prep_day, read through rx-calc load_prep like any prep.yaml day).
        # No finisher / cardio: those are the program's.
        rows = cooldown_rows(list(_prep_cooldown(program_path, code, db_path)),
                             program_path, code, db_path)
        return ([{"key": "cooldown", "name": t("health.post.cooldown_name")
                  or "cooldown", "rows": rows, "status": ST_PENDING}]
                if rows else [])
    pb = ((st.get("practice_blocks") or {}).get(code) or {})
    out = []
    power = pb.get("power") or {}
    if power.get("key") and power.get("sets"):
        # D6: the program's power block is served -- one row per prescribed set
        out.append({"key": "power", "name": power.get("display")
                    or _display(power["key"]), "pick": power["key"],
                    "sets": int(power["sets"]),
                    "rep_range": list(power.get("rep_range") or ()),
                    "rest_sec": power.get("rest_sec"),
                    "minutes": power.get("minutes"),
                    "rows": [{"code": power["key"], "status": ST_PENDING}
                             for _ in range(int(power["sets"]))]})
    fin = pb.get("finisher") or {}
    if fin.get("key") and fin.get("minutes"):
        out.append({"key": "finisher", "name": fin.get("display")
                    or _display(fin["key"]), "minutes": fin["minutes"],
                    "pick": fin["key"],
                    "work_sec": fin.get("work_sec"),
                    "rest_sec": fin.get("rest_sec"),
                    "rounds": fin.get("rounds")})
    circ = pb.get("circuit") or {}
    if circ.get("keys") and circ.get("minutes"):
        out.append({"key": "circuit", "name": " -> ".join(
            circ.get("display") or circ["keys"]),
            "minutes": circ["minutes"], "work_sec": circ.get("work_sec"),
            "rest_sec": circ.get("rest_sec") or 0,
            "rounds": circ.get("rounds")})
    from per_split_plan import cardio_for_split
    cardio = cardio_for_split(st, code)
    if cardio.get("pick") and cardio.get("pick") != "none" \
            and (cardio.get("minutes") or 0) > 0:
        out.append({"key": "cardio", "name": cardio.get("display")
                    or cardio["pick"], "pick": cardio["pick"],
                    "minutes": cardio["minutes"]})
    if st.get("session_order") == "cardio_first":
        out.sort(key=lambda b: b["key"] != "cardio")
    keys = (st.get("cooldown") or {}).get(code) or []
    rows = cooldown_rows(keys, program_path, code, db_path)
    if rows:
        out.append({"key": "cooldown", "name": t("health.post.cooldown_name")
                    or "cooldown", "rows": rows})
    for b in out:
        b["status"] = ST_PENDING
    return out


# ---------------------------------------------------------------------------
# state
# ---------------------------------------------------------------------------
def _path(session_id, sd=None):
    return os.path.join(sd or state_dir(), ".post-blocks",
                        "%d.json" % int(session_id))


def read(session_id, sd=None):
    from session_state import guard
    if not guard(session_id, sd):
        return None
    try:
        with open(_path(session_id, sd), encoding="utf-8") as fh:
            got = json.load(fh)
        return got if isinstance(got, dict) else None
    except (OSError, ValueError):
        return None


def write(state, sd=None):
    path = _path(state["session_id"], sd)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def ensure(session_id, code, program_path, sd=None, db_path=None):
    """The session's post-block state, created from the plan on first use."""
    st = read(session_id, sd)
    if st is not None:
        return st
    st = {"session_id": int(session_id), "code": code,
          "created_at": now_local(), "blocks": plan(program_path, code, db_path)}
    if st["blocks"]:
        write(st, sd)
    return st


def block(st, key):
    return next((b for b in (st or {}).get("blocks") or ()
                 if b.get("key") == key), None)


def open_keys(st):
    return [b["key"] for b in (st or {}).get("blocks") or ()
            if b.get("status") not in FINAL]


def current(st):
    """(block, row index or None) of the next thing to run, or (None, None)."""
    for b in (st or {}).get("blocks") or ():
        if b.get("status") in FINAL:
            continue
        if b["key"] in ROW_BLOCKS:
            for i, r in enumerate(b.get("rows") or ()):
                if r.get("status") not in FINAL:
                    return b, i
            return b, None
        return b, None
    return None, None


def ended_stamps(st):
    """Every ended_at of the session's post-block work (session_clock)."""
    out = []
    for b in (st or {}).get("blocks") or ():
        if b.get("ended_at"):
            out.append(b["ended_at"])
        for r in b.get("rows") or ():
            if r.get("ended_at"):
                out.append(r["ended_at"])
    return out


def _settle_block(b):
    """A cooldown whose rows are all final is final itself (done if any row
    was done, else skipped)."""
    rows = b.get("rows") or []
    if b["key"] in ROW_BLOCKS and rows and all(
            r.get("status") in FINAL for r in rows):
        b["status"] = (ST_DONE if any(r.get("status") == ST_DONE
                                      for r in rows) else ST_SKIPPED)
        b["ended_at"] = b.get("ended_at") or now_local()


def mark(st, key, status, row=None, now=None):
    """Move block `key` (or its cooldown row) to `status`. Returns the moved
    object, or None when it does not exist."""
    b = block(st, key)
    if b is None:
        return None
    now = now or now_local()
    target = b
    if row is not None:
        rows = b.get("rows") or []
        if not 0 <= row < len(rows):
            return None
        target = rows[row]
    target["status"] = status
    if status == ST_ACTIVE:
        target["started_at"] = now
        if target is not b:
            b["status"] = ST_ACTIVE
            b.setdefault("started_at", now)
    elif status in FINAL:
        target["ended_at"] = now
        if target is not b:
            _settle_block(b)
    return target


def reopen_cooldown(st, now=None):
    """'let's stretch' after close-out: the session's cooldown block runs
    again (its rows back to pending; the earlier run kept under `runs`)."""
    return reopen(st, 'cooldown', now=now)


def reopen(st, key, minutes=None, now=None):
    """Resume a skipped block in this session; retain the earlier attempt."""
    b = block(st, key)
    if b is None:
        return None
    if minutes is not None and (float(minutes) <= 0 or key == 'cooldown'):
        raise ValueError('positive minutes required for a timed block')
    if b.get('status') not in FINAL:
        return b
    completed = b.get('status') == ST_DONE
    b.setdefault('runs', []).append(copy.deepcopy({k: v for k, v in b.items() if k != 'runs'}))
    for target in [b] + list(b.get('rows') or []):
        if target is not b and target.get('status') == ST_DONE and not completed:
            continue
        for k in list(target):
            if (k in ('ready_at', 'shown_at', 'started_at', 'ended_at', 'side', 'left_at',
                      'side_started_at', 'held_completed_sec', 'held_sec', 'waiting_side',
                      'timed_segments', 'phase_index', 'cardio_recorded', 'stopped_at', 'workout_id')
                    or k.startswith(('counter_', 'recorded_'))):
                target.pop(k, None)
        if target is b or completed or target.get('status') != ST_DONE:
            target['status'] = ST_PENDING
    if minutes is not None:
        b['minutes'] = float(minutes)
        # A new continuous dose replaces the old interval prescription.
        for k in ('work_sec', 'rest_sec', 'rounds'):
            b.pop(k, None)
    b["status"] = ST_PENDING
    b["reopened_at"] = now or now_local()
    st.pop('closeout_complete', None)
    st.pop('stopped_at', None)
    return b


def stop(st, at=None):
    """Atomically settle everything owed, keeping the active attempt's dose.

    Workers validate status and generation before every push. Final statuses
    invalidate both old interval workers and current counter workers.
    """
    import time
    at = time.time() if at is None else at
    stamp = datetime.datetime.fromtimestamp(at).strftime(FMT)
    for b in st.get('blocks') or []:
        if b.get('status') in FINAL:
            continue
        for target in list(b.get('rows') or []) or [b]:
            if target.get('status') in FINAL:
                continue
            if target.get('status') == ST_ACTIVE and target.get('started_at'):
                start = target.get('counter_started_at')
                if start is None:
                    start = datetime.datetime.strptime(target['started_at'], FMT).timestamp()
                elapsed = max(0, int(at - start))
                if b.get('rows'):
                    target['held_sec'] = min(row_seconds(target), held_seconds(target, stamp))
                else:
                    target['recorded_seconds'] = min(block_seconds(b), elapsed)
                    target['recorded_minutes'] = target['recorded_seconds'] / 60.0
                    if target.get('timed_segments'):
                        passed, work = 0, 0
                        for segment in target['timed_segments']:
                            if segment.get('kind') == 'work':
                                work += min(segment['seconds'], max(0, elapsed - passed))
                            passed += segment['seconds']
                        target['recorded_work_seconds'] = work
                target['stopped_at'] = stamp
            target.update(status=ST_SKIPPED, ended_at=stamp)
        b.update(status=ST_SKIPPED, ended_at=stamp)
    st.pop('before_lifts', None)
    st['stopped_at'] = stamp
    return st


# ---------------------------------------------------------------------------
# words
# ---------------------------------------------------------------------------
def row_dose(r):
    key = "health.post.dose_side" if r.get("per_side") else "health.post.dose"
    return t(key, sec=r.get("sec"))


def row_seconds(r):
    return int(r.get("sec") or 0) * (2 if r.get("per_side") else 1)


SIDES = ("right", "left")


def row_side(r):
    """The side a per-side stretch is on now (owner 2026-10-19 R15: one card
    and one countdown per side, right then left), or None for a both-sides
    -at-once / unilateral-free stretch."""
    if not r.get("per_side"):
        return None
    return r.get("side") if r.get("side") in SIDES else SIDES[0]


def card_seconds(r):
    """The countdown of the card on screen: one side's hold, or the whole row."""
    return int(r.get("sec") or 0) if r.get("per_side") else row_seconds(r)


def held_seconds(r, at):
    """Sum completed timer segments and the current segment, capped at its end.

    Waiting before start or after a timer ends contributes zero hold time.
    Each unilateral side contributes only the seconds its own timer ran.
    """
    start = r.get("side_started_at") or r.get("started_at")
    elapsed = 0
    if start:
        elapsed = max(0, int((datetime.datetime.strptime(at, FMT)
                             - datetime.datetime.strptime(start, FMT)).total_seconds()))
    return int(r.get("held_completed_sec") or 0) + min(elapsed, card_seconds(r))


def block_seconds(b):
    if b["key"] in ("finisher", "circuit"):
        rounds = int(b.get("rounds") or 0)
        per = int(b.get("work_sec") or 0) + int(b.get("rest_sec") or 0)
        if rounds and per:
            return rounds * per
    return int(b.get("minutes") or 0) * 60


def block_say(b):
    if b["key"] in ("finisher", "circuit"):
        return t("health.post.say.%s" % b["key"], name=b["name"],
                 work=b.get("work_sec"), rest=b.get("rest_sec"),
                 rounds=b.get("rounds"), minutes=b.get("minutes"))
    if b["key"] == "cardio":
        return t("health.post.say.cardio", name=b["name"],
                 minutes=b.get("minutes"))
    if b["key"] == "power":
        import step_engine as E
        return t("health.post.say.power", name=b["name"], sets=b.get("sets"),
                 dose=E.power_steps(b)["sets"][0]["dose"])
    rows = b.get("rows") or []
    return t("health.post.say.cooldown", n=len(rows),
             names=", ".join(r["display"] for r in rows))


def row_say(b, i):
    r = b["rows"][i]
    return t("health.post.say.row", i=i + 1, n=len(b["rows"]),
             name=r["display"], dose=row_dose(r))


def _area_name(node, lang=None):
    # Never expose an internal area identifier when copy is missing.
    return t("health.post.area.%s" % node, code=lang) or t("health.post.area.unknown", code=lang)


def row_muscles(r, lang=None):
    """'<b>prime</b>, other, ...' from the movement catalog's areas (the first
    area is the prime muscle); '' when the catalog names none."""
    areas = [a for a in _catalog(r.get("code")).get("areas") or () if a]
    if not areas:
        return ""
    return ", ".join(["<b>%s</b>" % _area_name(areas[0], lang)]
                     + [_area_name(a, lang) for a in areas[1:]])


def row_card(r, lang=None):
    """One cooldown stretch card: the ONE cue renderer (prep_cues.card_lines),
    with this side's dose ("right 20 s"), at most two numbered steps."""
    import prep_cues
    side = row_side(r)
    if side:
        dose = t("health.post.card.dose_one_side", sec=r.get("sec"),
                 side=t("health.post.side.%s" % side))
    else:
        dose = t("health.post.card.dose", sec=r.get("sec"))
    drill = dict(r, code=r.get("code"), display=r["display"])
    return prep_cues.card_lines(drill, dict(value=r.get("sec"), unit="sec"), lang,
                                dose=dose, max_steps=2)


def card_rows(st, marks):
    """[(marker, name, value)] for the close-out card, one per block.
    marks = (done, current, pending) -- the card's own [v] / [\u25ba] / [ ]."""
    done_m, cur_m, pend_m = marks
    out = []
    for b in (st or {}).get("blocks") or ():
        # A skipped plan is not evidence that it was offered to the owner.
        if not b.get("shown_at") and not b.get('started_at') and b.get("status") == ST_PENDING:
            continue
        name = (t("health.post.card.%s" % b["key"], name=b.get("name"))
                or b.get("name"))
        rows = b.get("rows") or []
        if b["key"] == "cooldown" and rows:
            n = sum(1 for r in rows if r.get("status") == ST_DONE)
            value = t("health.post.card.rows", n=n, total=len(rows))
            if b.get("status") == ST_DONE and n >= len(rows):
                out.append((done_m, name, value))
            elif n:
                final = b.get("status") in FINAL
                out.append((pend_m if final else cur_m, name,
                            value + (" / " + t("health.post.card.skipped") if final else "")))
            else:
                out.append((pend_m, name, t("health.post.card.skipped")
                            if b.get("status") == ST_SKIPPED else ""))
            continue
        if b.get("status") == ST_DONE:
            minutes = b.get("recorded_minutes", b.get("minutes")) if b["key"] != "cardio" else b.get("recorded_minutes")
            if minutes is None:
                value = t("health.post.card.record_missing")
            else:
                value = t("health.post.card.minutes", minutes=minutes)
                if b.get("recorded_kcal") is not None:
                    value += " \u00b7 %skcal" % b["recorded_kcal"]
            out.append((done_m, name, value))
        elif b.get("status") == ST_SKIPPED:
            value = (t('health.post.card.stopped', seconds=b['recorded_seconds'])
                     if b.get('recorded_seconds') else t('health.post.card.skipped'))
            out.append((pend_m, name, value))
        elif b.get("status") == ST_ACTIVE:
            out.append((cur_m, name, ""))
        else:
            out.append((pend_m, name, ""))
    return out


def _elapsed_minutes(b):
    """Elapsed time of a started block, frozen at completion (one decimal)."""
    try:
        start = datetime.datetime.strptime(b["started_at"], FMT)
        end = b.get("ended_at") or now_local()
        sec = (datetime.datetime.strptime(end, FMT) - start).total_seconds()
        return max(0.0, round(sec / 60.0, 1))
    except Exception:  # noqa: BLE001
        return 0.0


def live_pin_rows(session_id, code, program_path, marks, sd=None):
    """Rows for the LIVE pin in the lift-row grammar and card_rows copy.

    Returns (before_lifts, after_lifts): rows sit where each block runs in the
    session order (owner 2026-11-01 12:22). A cardio-first day puts cardio
    above the lifts; finisher / circuit / cardio follow the lifts; the
    cooldown is last. The session's own post state when it exists, else the
    day's plan (this split's own cardio, 24b) as owed rows with their planned
    minutes. A block that has not started is `[ ]` + planned minutes, never
    `[v]` with 0.0."""
    done_m, cur_m, pend_m = marks
    st = read(session_id, sd) if session_id is not None else None
    blocks = (st or {}).get("blocks") or plan(program_path, code)
    first = plan_state(program_path).get("session_order") == "cardio_first"
    before, after = [], []
    for b in blocks:
        name = (t("health.post.card.%s" % b["key"], name=b.get("name"))
                or b.get("name"))
        status = b.get("status") or ST_PENDING
        rows = b.get("rows") or []
        planned = (t("health.post.card.minutes", minutes=b["minutes"])
                   if b.get("minutes") else "")
        if b["key"] == "cooldown":
            n = sum(1 for r in rows if r.get("status") == ST_DONE)
            if status == ST_DONE and not n:
                status = ST_PENDING
            value = ((t("health.plan.sm_cv_skill", n=len(rows))
                      if status == ST_PENDING else
                      t("health.post.card.rows", n=n, total=len(rows)))
                     if rows else "")
        elif status == ST_DONE and (b.get("recorded_minutes") or _elapsed_minutes(b)) > 0:
            value = t("health.post.card.minutes",
                      minutes=b.get("recorded_minutes") or _elapsed_minutes(b))
        elif status == ST_ACTIVE:
            value = t("health.post.card.minutes", minutes=_elapsed_minutes(b))
        elif status == ST_SKIPPED:
            value = t("health.post.card.skipped")
        else:
            status, value = ST_PENDING, planned
        mark = (done_m if status == ST_DONE else cur_m if status == ST_ACTIVE
                else pend_m)
        (before if first and b["key"] == "cardio" else after).append(
            (mark, name, value))
    return before, after


def settle_remaining(st, sd=None):
    """One owner-confirmed bulk close; no intermediate cards or timers."""
    for b in st.get("blocks") or ():
        if b.get("key") == "cooldown":
            for i, row in enumerate(b.get("rows") or ()):
                if row.get("status") not in FINAL:
                    mark(st, b["key"], ST_SKIPPED, row=i)
        elif b.get("status") not in FINAL:
            mark(st, b["key"], ST_SKIPPED)
    write(st, sd)


def ask_close(st, db_path, program_path=None, sd=None):
    """A durable strict receipt prevents repeat close attempts flashing asks."""
    import inplace_delivery as D
    key = D.surface_key("card", st["session_id"], "close-confirm")
    prior = D.read_record(sd or state_dir(), key)
    names = ", ".join(b["name"] for b in st["blocks"] if b["key"] in open_keys(st))
    text = t('health.close.confirm', names=names)
    if prior and prior.get('body') == text and not prior.get('buttons'):
        return True
    push = os.environ.get("WARG_PUSH") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", "routines", "push.sh")
    with D.action_lock(sd or state_dir(), st["session_id"]):
        ok, _ = D.retire_session_actions(st["session_id"], push, sd or state_dir())
    if not ok:
        return False
    rows = []
    ok, _, mid = D.send_new(push, text, sd or state_dir(), key, buttons=rows)
    return bool(ok and mid)


def recorded_cardio(st, conn, day):
    """Hydrate the close card from the recorded workout, never its plan."""
    for b in (st or {}).get("blocks") or ():
        if b["key"] != "cardio" or b.get("status") != ST_DONE:
            continue
        cols = {r[1] for r in conn.execute("PRAGMA table_info(workouts)")}
        if not {"id", "date", "minutes", "kcal", "note"} <= cols:
            continue
        pick = b.get("pick") or ""
        # A receipt id wins; old records use the modality stamp on the same day.
        row = conn.execute(
            "SELECT id,minutes,kcal FROM workouts WHERE date=? AND "
            "(id=? OR note LIKE ? OR note LIKE ?) ORDER BY (id=?) DESC,id DESC LIMIT 1",
            (day, b.get("workout_id", -1), "%cardio-estimate:" + pick + "%",
             "%cardio-watch:" + pick + "%", b.get("workout_id", -1))).fetchone()
        if row:
            b.update(workout_id=row[0], recorded_minutes=row[1], recorded_kcal=row[2])
