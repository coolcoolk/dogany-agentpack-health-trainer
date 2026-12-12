#!/usr/bin/env python3
"""emit.py -- the ONLY poster of session surfaces (design R2-R5).

A committed set posts done, table and next card synchronously, then its rest bar.
The card owns the keyboard and any classification question. A separate,
keyboard-free message below it owns the countdown. Selection taps edit marks in place. Posting a card retires the
previous keyboard (keeping the earlier card text), so exactly one keyboard is
live in the session (R5). Dedupe is by (session, frame version), never by
content (R3): a version posts once, a re-run of the same version does nothing.

No other module may call push.sh for a session surface when WARG_FLOW=1; this
module is the single caller. The agent never relays any of this: the receipt it
gets is `FRAME_POSTED v=<n> ... VISIBLE=<new|edited>` plus `SAY_SLOT=<kind>`, or
`FRAME_UNCHANGED ... VISIBLE=none` + `REPLY_OWED` when nothing on screen changed.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

PROJECT_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))


def flow_enabled():
    """On by default: the old posters (per-set table publish, the tap rail's
    followup table, the rest push text) stand down for a session that has a flow
    ledger. WARG_FLOW=0 is the kill switch back to the old posters."""
    return os.environ.get("WARG_FLOW", "1") != "0"


def flow_owns(sid):
    """True when WARG_FLOW=1 AND this session runs on a flow ledger: the old
    posters stand down for it. A session with no ledger keeps the old posters,
    so a migration step can never leave the owner without a screen."""
    if not flow_enabled() or sid in (None, ""):
        return False
    try:
        import session_flow
        return session_flow.load(sid) is not None
    except Exception:  # noqa: BLE001
        return False


def flow_owns_plan(sid):
    """flow_owns for a session whose ledger holds a PLAN (not a free session):
    the ledger knows the lifts' loads, so its card is the only set keyboard and
    the legacy code-posted keyboards / record message stand down. A free session
    (lifts and owner-named weights the ledger never planned) keeps them. An
    ADOPTED ledger (flow_adapter.adopt_session) is free only in its plan: its
    keyboard is the ledger card too (AHLT-141)."""
    if not flow_owns(sid):
        return False
    try:
        import session_flow
        st = session_flow.load(sid) or {}
        return bool(st.get("adopted")) or not st.get("free")
    except Exception:  # noqa: BLE001
        return False


def _state_dir():
    return (os.environ.get("LIFEKIT_HEALTH_STATE_DIR")
            or os.path.join(HERE, "..", "..", "files", "program"))


def _push_bin():
    return os.environ.get("WARG_PUSH") or os.path.join(PROJECT_ROOT, "routines", "push.sh")


def _t(key, **kw):
    try:
        import ui_labels
        return ui_labels.i18n(key, **kw)
    except Exception:  # noqa: BLE001
        return ""


def _emitted_path(sid):
    return os.path.join(_state_dir(), ".flow", "%s.emitted" % re.sub(r"[^A-Za-z0-9_.-]", "_", str(sid)))


def last_emitted(sid):
    from session_state import guard
    if not guard(sid):
        return 0
    try:
        with open(_emitted_path(sid)) as fh:
            return int(fh.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def _high_water_path(sid):
    # Outside every folder session_state.archive() moves: a re-born session id
    # (new DB row, same number) must never repeat a callback version.
    return os.path.join(_state_dir(), ".flow-highwater", "%s" % re.sub(r"[^A-Za-z0-9_.-]", "_", str(sid)))


def high_water(sid):
    try:
        with open(_high_water_path(sid)) as fh:
            return int(fh.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def _mark(sid, version):
    try:
        if int(version) > high_water(sid):
            os.makedirs(os.path.dirname(_high_water_path(sid)), exist_ok=True)
            with open(_high_water_path(sid), "w") as fh:
                fh.write(str(int(version)))
    except (OSError, ValueError):
        pass
    os.makedirs(os.path.dirname(_emitted_path(sid)), exist_ok=True)
    with open(_emitted_path(sid), "w") as fh:
        fh.write(str(int(version)))


# Per-process journal of what each post() changed on the owner's screen:
# 'new' (a message was sent), 'edited' (an existing message visibly changed)
# or 'none' (nothing the owner can see changed). A caller that answers owner
# text clears it first and reads it after, so "the owner saw nothing new"
# is a delivery fact, never a guess.
VISIBILITY = []


def screen_changed(entries):
    """'shown' when any post visibly changed the screen, 'none' when posts ran
    and none did, None when no post ran in this process (unknown)."""
    if not entries:
        return None
    return 'shown' if any(v in ('new', 'edited') for v in entries) else 'none'


def post(frame, sid, push_bin=None, state_dir=None, action_key=None):
    """Post one frame. Returns the receipt:
    {"version", "posted": bool, "table": str, "card": str, "say_slot": kind}.
    action_key lets a carried legacy row retain its canonical delivery receipt.
    Its caller owns the row lock and updates the row registry after posting.
    """
    import rest_surface
    state_dir = state_dir or _state_dir()
    with rest_surface.lock(sid, state_dir):
        receipt = _post(frame, sid, push_bin, state_dir, action_key)
        pending = _remaining(frame, receipt)
        if ((frame.get('done') or frame.get('committed'))
                and receipt.get('card') == 'failed:send_rc=1'
                and not frame.get('inplace') and not frame.get('rest_done')):
            # Retry only a known refusal, preserving acknowledged surfaces.
            result = _post(pending, sid, push_bin, state_dir, action_key)
            for part in ('done', 'table'):
                if receipt.get(part) == 'ok':
                    result[part] = 'ok'
            receipt = result
            pending = _remaining(pending, receipt)
        if (frame.get('card') and not frame.get('inplace')
                and not frame.get('stale_tap')):
            if any(receipt.get(k, '').startswith('failed:')
                   for k in ('done', 'table', 'card', 'rest')):
                _save_pending(sid, pending, state_dir, action_key)
                receipt['recovery'] = 'service/health/flow resend %s' % sid
            elif receipt.get('posted') or receipt.get('card', '').startswith('skipped:'):
                _drop_pending(sid, state_dir, through=frame['version'])
        # Only the in-place path can deliver without a visible change; every
        # other posted path sends a new message at the bottom of the chat.
        receipt.setdefault('visible', 'new' if receipt.get('posted') or 'ok' in (
            receipt.get('done'), receipt.get('table')) else 'none')
        VISIBILITY.append(receipt['visible'])
        return receipt


def _pending_path(sid, state_dir):
    return os.path.join(state_dir, '.flow', '%s.delivery.json' %
                        re.sub(r'[^A-Za-z0-9_.-]', '_', str(sid)))


def _remaining(frame, receipt):
    """Keep the exact card/keyboard and only the surfaces still owed."""
    pending = dict(frame)
    if receipt.get('done') == 'ok':
        pending.pop('done', None)
    if receipt.get('table') == 'ok':
        pending['table'] = None
    return pending


def _save_pending(sid, frame, state_dir, action_key):
    path = _pending_path(sid, state_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.tmp', 'w', encoding='utf-8') as out:
        json.dump(dict(frame=frame, action_key=action_key), out, ensure_ascii=False)
    os.replace(path + '.tmp', path)


def _drop_pending(sid, state_dir, through):
    path = _pending_path(sid, state_dir)
    try:
        with open(path, encoding='utf-8') as src:
            pending = json.load(src)
        if pending['frame']['version'] <= through:
            os.remove(path)
    except FileNotFoundError:
        pass


def resend(sid):
    """Retry durable delivery without a flow event or another set write."""
    import session_flow as F
    import rest_surface
    with F._Lock(sid), rest_surface.lock(sid, _state_dir()):
        return _resend_locked(sid, F.load(sid), _state_dir())


def _resend_locked(sid, st, state_dir):
    """Caller holds flow + rest locks; the rest worker uses this same seam."""
    path = _pending_path(sid, state_dir)
    try:
        with open(path, encoding='utf-8') as src:
            job = json.load(src)
    except FileNotFoundError:
        return None
    frame = job['frame']
    version = frame['version']
    if not st or st['version'] != version or last_emitted(sid) >= version:
        _drop_pending(sid, state_dir, through=version)
        return None
    # The original post already armed the absolute-deadline rest worker.
    # Recovery must not spawn another one on each refused tick.
    retry = dict(frame)
    retry.pop('timer', None)
    receipt = _post(retry, sid, None, state_dir, job.get('action_key'))
    if receipt.get('posted'):
        _drop_pending(sid, state_dir, through=version)
    else:
        _save_pending(sid, _remaining(frame, receipt), state_dir, job.get('action_key'))
        receipt['recovery'] = 'service/health/flow resend %s' % sid
    return receipt


def _post(frame, sid, push_bin, state_dir, action_key):
    import inplace_delivery as D
    import rest_surface
    import session_flow as F
    if frame.get("table") == F.TABLE_SLOT:      # an unrendered slot is never posted
        frame = dict(frame, table=None)
    receipt = {"version": frame["version"], "table": "none", "card": "none",
               "say_slot": (frame.get("say_slot") or {}).get("kind", "none"),
               "posted": False}
    if not (frame.get("table") or frame.get("card") or frame.get("decision")
            or frame.get("done")):
        return receipt      # a decision-only frame still posts (its table slot may be empty)
    if frame.get('stale_tap'):
        # A visible resend of the current generation, without arming a timer,
        # repeating the table, or advancing the ledger for queued selections.
        push_bin = push_bin or _push_bin()
        ok, detail, _ = D.send_new(push_bin, frame['card'][0], state_dir,
                                   'stale-notice:%s' % sid)
        if not ok:
            receipt['card'] = 'failed:%s' % detail
            return receipt
        with D.action_lock(state_dir, sid):
            D.retire_session_actions(sid, push_bin, state_dir,
                                     keep_rows=frame.get('keyboard'))
        ok, detail, _ = D.move_down(D.surface_key('card', sid), '\n'.join(frame['card'][1:]),
                                   push_bin, state_dir, buttons=frame.get('keyboard') or [])
        receipt.update(card='ok' if ok else 'failed:%s' % detail, posted=ok)
        return receipt
    if frame["version"] <= last_emitted(sid):
        receipt["table"] = receipt["card"] = "skipped:version"
        return receipt
    push_bin = push_bin or _push_bin()
    state_dir = state_dir or _state_dir()
    st = F.load(sid) or {}
    if st.get('version', frame['version']) > frame['version']:
        receipt['table'] = receipt['card'] = 'skipped:stale'
        return receipt
    if frame.get('inplace') or frame.get('rest_done'):
        if frame.get('rest_done'):
            body = '\n'.join(list(frame.get('card') or []) + list(frame.get('decision') or []))
            ok, detail, cleanup = rest_surface.complete(
                sid, body, frame.get('keyboard') or [], push_bin, state_dir,
                'rest-complete:%s:%s' % (sid, frame['version']), frame['version'])
            if cleanup != 'deleted' and cleanup != 'no_old_card':
                receipt['cleanup'] = cleanup
            visible = 'new'
        else:
            _keep_rest_bar(frame, sid, st, state_dir)
            ok, detail, visible = _post_inplace(frame, sid, push_bin, state_dir)
        receipt.update(card='ok' if ok else 'failed:%s' % detail, posted=ok)
        if ok:
            # An edit sits above the owner's latest message: only the card he
            # tapped is one he sees change (owner 2026-12-05).
            if visible == 'edited' and not frame.get('tapped'):
                visible = 'none'
            receipt['visible'] = visible
        if ok:
            _mark(sid, frame['version'])
            import rest_alerts
            rest_alerts.flow_delivered(sid, frame)
        return receipt
    done = frame.get('done')
    timer = frame.get('timer')
    if not timer and F.resting(st):
        timer = dict(st['rest'], sec=st['rest']['planned'],
                     due_at=st['rest']['started'] + st['rest']['planned'])
    card = D.read_record(state_dir, action_key or D.surface_key('card', sid)) or {}
    if timer and card.get('rest_version') == frame['version']:
        # The card was delivered but its following bar failed. Retry only the
        # missing message, without retiring or repeating the issued keyboard.
        ok, detail = rest_surface.start(sid, timer, frame['version'], push_bin, state_dir)
        receipt.update(card='ok', rest='ok' if ok else 'failed:%s' % detail, posted=ok)
        if ok:
            _mark(sid, frame['version'])
            import rest_alerts
            rest_alerts.flow_delivered(sid, frame)
        if frame.get('timer'):
            receipt['rest_armed'] = spawn_rest_done(sid, timer)
        return receipt
    ok, detail = rest_surface.fold(sid, push_bin, state_dir, '\n'.join(frame.get('card') or []))
    if not ok:
        # Cleanup of an old timer must never veto the next set's guidance;
        # fold keeps its failed receipt for a later cleanup attempt.
        receipt['cleanup'] = 'defect:%s' % detail
    # Retire actions before the new guidance. A cleanup defect retains the
    # old receipt for retry; the new send establishes its own delivery proof.
    with D.action_lock(state_dir, sid):
        ok, detail = D.retire_session_actions(sid, push_bin, state_dir,
                                             keep_rows=frame.get("keyboard"), across_sessions=True)
    if not ok:
        receipt["cleanup"] = "defect:%s" % detail
    # Set end (owner-confirmed 2026-11-09 08:16): (1) the done block, (2) the
    # table, (3) the next card or decision with its keyboard, then the rest bar.
    if done:
        ok, detail, _ = D.send_new(push_bin, '\n'.join(done), state_dir,
                                   D.surface_key('done', sid))
        receipt['done'] = 'ok' if ok else 'failed:%s' % detail
        if not ok:
            receipt['card'] = receipt['done']
            if frame.get('timer'):
                receipt['rest_armed'] = spawn_rest_done(sid, frame['timer'])
            return receipt
    # (a) the table, at the bottom of the chat
    if frame.get("table"):
        key = D.surface_key("table", sid, frame.get("table_lift") or frame.get("lift"))
        if frame.get('table_edit') and D.read_record(state_dir, key):
            ok, detail, _ = D.deliver(key, frame["table"], push_bin, state_dir, replace=False)
        else:
            ok, detail, _ = D.move_down(key, frame["table"], push_bin, state_dir)
        receipt['table'] = 'ok' if ok else 'failed:%s' % detail
        if not ok:
            if frame.get('timer'):
                receipt['rest_armed'] = spawn_rest_done(sid, frame['timer'])
            return receipt
    # The card owns actions; the following rest message never owns a keyboard.
    cue = '\n'.join(list(frame.get('card') or []) + list(frame.get('decision') or []))
    if cue:
        body = cue
        key = action_key or D.surface_key('card', sid)
        ok, detail, _ = D.move_down(key, body, push_bin, state_dir,
                                   buttons=frame.get('keyboard') or [])
        receipt['card'] = 'ok' if ok else 'failed:%s' % detail
        if not ok:
            if frame.get('timer'):
                receipt['rest_armed'] = spawn_rest_done(sid, timer)
            return receipt
        if timer:
            rest_surface.stamp(key, frame['version'], cue, state_dir)
            ok, detail = rest_surface.start(sid, timer, frame['version'], push_bin, state_dir)
            receipt['rest'] = 'ok' if ok else 'failed:%s' % detail
            if not ok:
                if frame.get('timer'):
                    receipt['rest_armed'] = spawn_rest_done(sid, timer)
                return receipt
    if frame.get('notice'):
        # A question of its own (the stack photo): never merged into the card's
        # keyboard message. A failed send is recorded, never blocks the set.
        ok, detail, _ = D.send_new(push_bin, '\n'.join(frame['notice']), state_dir,
                                   D.surface_key('notice', sid))
        receipt['notice'] = 'ok' if ok else 'failed:%s' % detail
    receipt["posted"] = "failed" not in receipt["table"] + receipt["card"]
    if receipt["posted"]:
        _mark(sid, frame["version"])
        import rest_alerts
        rest_alerts.flow_delivered(sid, frame)
    if frame.get("timer"):
        receipt["rest_armed"] = spawn_rest_done(sid, frame["timer"])
        if not receipt["rest_armed"] and os.environ.get("WARG_FLOW_REST_SPAWN", "1") != "0":
            D.record_defect(state_dir, "rest:%s" % sid, "rest_arm_failed")
    return receipt


def _keep_rest_bar(frame, sid, st, state_dir):
    """An in-place selection moves the frame version but not the rest: the same
    timer message follows it, so its worker keeps counting (AHLT-118). Done
    whether or not the card edit succeeds. Caller holds the rest-surface lock."""
    import inplace_delivery as D
    import rest_surface
    import session_flow as F
    key = D.surface_key('rest', sid)
    bar = D.read_record(state_dir, key) or {}
    if F.resting(st) and bar.get('rest_cue'):
        rest_surface.stamp(key, frame['version'], bar['rest_cue'], state_dir)


def _post_inplace(frame, sid, push_bin, state_dir):
    """Edit the current card's marks (and the posted table); never fall through to a send."""
    import inplace_delivery as D
    key = D.surface_key('card', sid)
    rec = D.read_record(state_dir, key)
    if not rec or not rec.get('buttons'):
        return False, 'live_card_unavailable', 'none'
    body = ('\n'.join(list(frame.get('card') or []) + list(frame.get('decision') or []))
            if frame.get('replace_body') else rec['body'])
    ok, detail, _ = D.deliver(key, body, push_bin, state_dir,
                               buttons=frame.get('keyboard') or [], replace=False)
    tkey = D.surface_key('table', sid, frame.get('table_lift') or frame.get('lift'))
    if ok and frame.get('table') and D.read_record(state_dir, tkey):   # the posted table follows; never blocks
        D.deliver(tkey, frame['table'], push_bin, state_dir, replace=False)
    if ok and rec.get('rest_cue'):
        # Selection keeps the guidance; the next commit folds the countdown away.
        # The cue is the card the rest folds back to: when the selection moved the
        # card text it folds back to the edited card, never the issued one.
        import rest_surface
        rest_surface.stamp(key, frame['version'],
                           body if frame.get('replace_body') else rec['rest_cue'], state_dir)
    visible, after = 'none', (D.read_record(state_dir, key) if ok else None) or {}
    if ok:
        if detail == 'sent' or after.get('message_id') != rec.get('message_id'):
            visible = 'new'
        elif detail != 'unchanged' and _seen(after) != _seen(rec):
            visible = 'edited'
    return ok, detail, visible


def _seen(rec):
    """What the owner can actually see of one recorded surface: its text and
    its button labels. Callback data (versions, args) is invisible, so an edit
    that only re-versions buttons changes nothing on screen."""
    labels = [[b.get('text') for b in row] for row in (rec.get('buttons') or [])
              if isinstance(row, list)]
    return ((rec.get('body') or '').strip(), labels)


def spawn_rest_done(sid, timer):
    """The ONE rest-done speaker: after the rest, a detached `flow step <sid>
    --event rest_done` carrying the LEDGER's own rest number (never set-arm's DB
    set_seq, whose count differs whenever a warm-up rung precedes the working
    sets). The rest worker edits the existing absolute-deadline surface and
    announces completion once; it stays silent after input for the next set
    begins. The flow owns the visible timer as well as completion ordering.
    WARG_FLOW_REST_SPAWN=0 disables it (suites fire the event themselves)."""
    import rest_alerts
    fallback = rest_alerts.read(sid)
    if fallback and fallback.get("status") == "pending":
        return bool(fallback.get("armed"))
    if os.environ.get("WARG_FLOW_REST_SPAWN", "1") == "0":
        return False
    import json
    import subprocess
    import math
    import time
    delay = max(0, math.ceil(timer["due_at"] - time.time())) if timer.get("due_at") else int(timer["sec"])
    cmd = [sys.executable, '-c',
           'import sys,json; sys.path.insert(0,sys.argv[1]); '
           'import rest_surface; rest_surface.worker(sys.argv[2],json.loads(sys.argv[3]))',
           HERE, str(sid), json.dumps(timer)]
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def stdout_lines(receipt, frame):
    """What the agent sees: a receipt and a slot, never frame content."""
    kind = (frame.get("say_slot") or {}).get("kind", "none")
    # FRAME_POSTED only when the owner can see something new: an in-place
    # edit that left the text and button labels as they were is not a post
    # (incident 2026-11-16 06:58: a re-versioned identical card read as posted
    # and the turn ended silent).
    unseen = bool(receipt.get("posted")) and receipt.get("visible") == "none"
    status = ("FRAME_UNCHANGED" if unseen else
              "FRAME_POSTED" if receipt.get("posted") else
              "FRAME_DELIVERY_DEFECT" if any(receipt.get(k, "").startswith("failed:")
                                              for k in ("table", "card", "rest")) else "FRAME_SKIPPED")
    seen = (" VISIBLE=%s" % receipt["visible"]) if receipt.get("visible") else ""
    out = ["INTERNAL_RECEIPT owner_echo=forbidden", status
           + " v=%s table=%s card=%s" % (receipt["version"], receipt["table"], receipt["card"])
           + seen,
           "SAY_SLOT=%s" % (kind if kind != "none" else "NONE")]
    if unseen:
        out.append("REPLY_OWED reason=no_visible_change -- the owner's screen did not change; "
                   "the final reply is one short owner sentence, never NO_PUSH")
    # Slot metadata is control data. Never serialize free-text hints here:
    # a question or an English instruction can be mistaken for reply copy.
    if receipt.get('recovery'):
        out.append('FLOW_DELIVERY_DEFECT -- normal flow card still owed; retry the saved frame with '
                   + receipt['recovery'] + '; rest ticks also retry. Do NOT replay a set write.')
    if receipt.get("cleanup"):
        out.append("DELIVERY_DEFECT cleanup=" + receipt["cleanup"])
    for f in frame.get("facts") or []:
        out.append("FLOW_FACT %s" % f)
    if receipt.get("posted") and not unseen and frame.get("keyboard"):
        # The posted message already asks with its own buttons (incident
        # 2026-11-16 07:47: a swap's program question was asked again by the
        # model with a second [[OPTIONS]] menu).
        out.append("QUESTION_POSTED by=code buttons=%d REPLY=none -- the code already asked "
                   "this with its own buttons; never re-ask it, never add [[OPTIONS]] for it"
                   % sum(len(row) for row in frame["keyboard"] if isinstance(row, list)))
    if receipt.get("posted") and kind == "none" and not unseen:
        out.extend(["REPLY_TEXT_BEGIN", "", "REPLY_TEXT_END",
                    "REPLY_TEXT source=posted_card mode=empty"])
    return out
