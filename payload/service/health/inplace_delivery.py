#!/usr/bin/env python3
"""inplace_delivery.py -- deliver a live-session surface IN PLACE: the first
send is a new message, every later render of the same surface edits that
message instead of stacking another one.

WHY (session UX intent spec 2026-08-20 s.0-2; owner 2026-08-21 "같은 메시지
인플레이스 스왑, 새 메시지 0"). The set table (표2) is re-rendered at every set
boundary. Until now each render was a NEW message (CHANGELOG: "인플레이스가
아니라 새 메시지다") because routines/push.sh had no edit call and returned no
message_id. push.sh --strict now returns {"ok":true,"message_id":N,
"chat_id":C} (DGN-1683 WP3); the edit call is the bridge/template seam built
by the framework as DGN-1803 (see SEAM). This module is the pack half, ready for it:

  * it records (message_id, chat_id) per SURFACE KEY (e.g.
    "set-table:<session>:<exercise>") under STATE_DIR/.inplace/;
  * it edits only when push.sh DECLARES the capability
    (`push.sh --capabilities` prints a line containing the word `edit`);
    a push.sh without it (framework before v2.6.0-dev.68) gets exactly the
    old behavior -- a new message per render;
  * every edit outcome that leaves the owner without the table falls back to
    a new message, EXCEPT "uncertain" (the edit may have landed: a second
    message would be the duplicate the spec forbids -- see UNCERTAIN below;
    the caller says so instead of re-posting the body).

SEAM (framework push.sh, DGN-1803, v2.6.0-dev.68):
  push.sh --capabilities                 -> stdout lists `edit`, rc 0
  push.sh --strict --edit <message_id> --chat <chat_id> --text <body>
          [--buttons-json <rows>]
      rc 0  edited      stdout {"ok":true,"message_id":N,"chat_id":C,"edited":true}
      rc 7  not editable (deleted, too old, not this bot's) -> send new
      rc 8  not modified (same body)                        -> nothing to do
      rc 6  uncertain (transport error)                     -> no new send
      other = not edited (strict rc table)                  -> send new

KEYBOARD (framework 2026-09-30, DGN-1803 review): editMessageText without
reply_markup REMOVES the message's inline keyboard. So the keyboard is part
of the surface, exactly like the body:
  * `buttons` = rows of {"text", "callback_data"} (push.sh --buttons-json);
    None = keep the rows this surface already carries (from the record),
    [] = no keyboard. Every send AND every edit passes the effective rows,
    so an edit never strips a keyboard by omission.
  * the record's hash covers body + rows: a keyboard-only change is an edit,
    not "unchanged". With no rows the hash is the body hash alone, so a
    record written before this change still matches its body.

UNCERTAIN NEVER DUPLICATES. An edit that may have landed (rc 6, a timeout,
or rc 0 whose reply cannot be read) never falls through to a new send and
never drops the record. A fast rc 6 retries the SAME edit once -- an edit is
idempotent (a landed first attempt answers rc 8); a timeout is not retried.
After that the outcome is "edit_uncertain" and the next render edits the
same message.

Never raises. Model-free. stdlib only.
"""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import subprocess
import time

RC_EDIT_OK = 0
RC_UNCERTAIN = 6
RC_NOT_EDITABLE = 7
RC_NOT_MODIFIED = 8

# Telegram lets a bot edit its own message for 48 h; a live session is hours.
# Past this the surface is treated as gone (new message), so a stale record
# from a previous day can never pull an old table back into view.
MAX_EDIT_AGE_SEC = 6 * 3600

# An uncertain edit is retried once, and only after a FAST failure (curl
# connect blips return in well under a second). A slow one is a timeout;
# retrying it would double a live beat's worst case.
EDIT_RETRY_FAST_FAIL_SEC = 5
EDIT_RETRY_TIMEOUT_SEC = 10

# push.sh's own --buttons-json gate (callback_data <= 64 bytes, Telegram).
CALLBACK_DATA_MAX_BYTES = 64

# A button's own waiting wording (the bridge shows it while the tap is handled).
# The framework's per-button field is designed but not published (FDGN-928);
# set its name here, with the requires_framework floor, when the contract is.
# None = no button carries it and every keyboard is sent exactly as before.
WAITING_FIELD = None

_KEY_SAFE = re.compile(r"[^A-Za-z0-9_.:-]")
_CAPS = {}


def _record_path(state_dir, key):
    return os.path.join(state_dir, ".inplace",
                        _KEY_SAFE.sub("_", key) + ".json")


def read_record(state_dir, key):
    from session_state import guard
    parts = key.split(':')
    if len(parts) > 1 and parts[1].isdigit() and not guard(int(parts[1]), state_dir):
        return None
    try:
        with open(_record_path(state_dir, key), encoding="utf-8") as fh:
            rec = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or not isinstance(rec.get("message_id"), int):
        return None
    return rec


def write_record(state_dir, key, message_id, chat_id, body, now=None,
                 buttons=None, rest_version=None, rest_cue=None, rest_buttons=None):
    path = _record_path(state_dir, key)
    rec = {"message_id": message_id, "chat_id": chat_id,
           "sha": _sha(body, buttons), "sent_at": now or time.time(),
           "body": body}
    if buttons:
        rec['buttons'] = buttons
    if rest_version is not None:
        rec['rest_version'] = rest_version
    if rest_cue is not None:
        rec['rest_cue'] = rest_cue
    if rest_buttons is not None:
        rec['rest_buttons'] = rest_buttons
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(rec, fh, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def reword_record(state_dir, key, fn):
    """Change the text a later edit of this surface will re-send, without
    editing now. `sha` stays: it names what the message shows today."""
    rec = read_record(state_dir, key)
    if not rec:
        return
    new = dict(rec, **{f: fn(rec[f]) for f in ('body', 'rest_cue') if rec.get(f)})
    if new != rec:
        path = _record_path(state_dir, key)
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(new, fh, ensure_ascii=False)
        os.replace(path + ".tmp", path)


def drop_record(state_dir, key):
    try:
        os.unlink(_record_path(state_dir, key))
    except OSError:
        pass


def _sha(body, buttons=None):
    """Hash of what the surface shows: body, plus the keyboard rows when it
    has any. No rows -> the body hash alone (pre-keyboard records match)."""
    text = body or ""
    if buttons:
        text += "\n\0" + _buttons_json(buttons)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _buttons_json(rows):
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":"))


def valid_buttons(rows):
    """True for [] or rows push.sh --buttons-json accepts: a list of non-empty
    lists of {"text", "callback_data"} (non-empty strings, callback_data at
    most 64 UTF-8 bytes), plus WAITING_FIELD once there is one. Checked here so a bad keyboard is refused before
    any call instead of failing the strict gate after a record decision."""
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, list) or not row:
            return False
        for b in row:
            if not isinstance(b, dict) or \
                    set(b) - {WAITING_FIELD} != {"text", "callback_data"}:
                return False
            if WAITING_FIELD in b and (not isinstance(b[WAITING_FIELD], str)
                                       or not b[WAITING_FIELD].strip()):
                return False
            text, data = b["text"], b["callback_data"]
            if not isinstance(text, str) or not text.strip():
                return False
            if not isinstance(data, str) or not data or \
                    len(data.encode("utf-8")) > CALLBACK_DATA_MAX_BYTES:
                return False
    return True


def _record_buttons(rec):
    rows = (rec or {}).get("buttons")
    return rows if rows and valid_buttons(rows) else []


def _with_buttons(argv, rows):
    if rows:
        argv += ["--buttons-json", _buttons_json(rows)]
    return argv


def _capabilities(push_bin, timeout=5):
    """Probe once per binary/process; share the result across operations."""
    if push_bin in _CAPS:
        return _CAPS[push_bin]
    caps = frozenset()
    try:
        p = subprocess.run([push_bin, "--capabilities"], capture_output=True,
                           text=True, timeout=timeout)
        if p.returncode == 0:
            caps = frozenset(re.findall(r"\b\w+\b", p.stdout or ""))
    except Exception:  # noqa: BLE001 -- no capability, never a crash
        pass
    _CAPS[push_bin] = caps
    return caps


def can_edit(push_bin, timeout=5):
    """True when push.sh declares the edit call. Cached per binary."""
    return 'edit' in _capabilities(push_bin, timeout)


def delete_ok(rc, out):
    """True when push.sh --delete removed the message or it is already gone.

    push.sh prints JSON ({"ok":true,...,"deleted":true} or "gone":true); the
    older text form "DELETE_OK deleted|not_found" is still accepted."""
    if rc != 0:
        return False
    text = (out or "").strip()
    if text in ("DELETE_OK deleted", "DELETE_OK not_found"):
        return True
    try:
        data = json.loads(text.splitlines()[-1]) if text else None
    except (ValueError, IndexError):
        return False
    return bool(isinstance(data, dict) and data.get("ok")
                and (data.get("deleted") or data.get("gone")))


def can_delete(push_bin, timeout=5):
    """True when push.sh declares the DGN-2390 delete call."""
    return 'delete' in _capabilities(push_bin, timeout)


def _strict_json(stdout):
    for line in reversed((stdout or "").strip().splitlines()):
        try:
            res = json.loads(line)
        except ValueError:
            continue
        if isinstance(res, dict) and res.get("ok") is True and \
                isinstance(res.get("message_id"), int) and \
                not isinstance(res.get("message_id"), bool):
            return res
    return None


def _run(argv, timeout):
    try:
        p = subprocess.run(argv, capture_output=True, text=True,
                           timeout=timeout)
        return p.returncode, p.stdout
    except Exception:  # noqa: BLE001
        return None, ""


def action_session(key):
    """Only workout action surfaces share a rail; unrelated menus are untouched."""
    parts = key.split(":", 2)
    return parts[1] if len(parts) > 1 and parts[0] in ("card", "row-kb") else None


@contextlib.contextmanager
def action_lock(state_dir, sid):
    """One rail per chat/state tree, including session handoffs."""
    directory = os.path.join(state_dir, ".inplace")
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, ".actions.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def retire(key, push_bin, state_dir, timeout=25, body=None, replacement_body=None,
           moving_rest=False):
    """Clear a recorded keyboard without a replacement send or a stub.

    The existing strict edit seam clears markup when buttons are omitted.
    Keep the original body, and retain the receipt until retirement is known.
    Old row receipts can supply their body from the row registry. A pre-upgrade
    receipt with no recoverable body is refused instead of erasing guidance.
    replacement_body explicitly folds a transient rest surface into its cue,
    even if that surface has no keyboard. Only confirmed retirement clears its
    rest metadata; the default keyboard-only retirement preserves it.
    moving_rest retains the timer's rows and metadata for a failed/retried move.
    """
    rec = read_record(state_dir, key)
    if not rec or (not _record_buttons(rec) and replacement_body is None):
        return True, "no_keyboard", None
    body = (replacement_body if replacement_body is not None else
            rec.get("body") or body or recover_body(rec, push_bin))
    if body is None or not can_edit(push_bin):
        return False, "retire_unavailable", rec["message_id"]
    argv = [push_bin, "--strict", "--edit", str(rec["message_id"]), "--text", body]
    if rec.get("chat_id") is not None:
        argv[4:4] = ["--chat", str(rec["chat_id"])]
    outcome, retryable = _edit_once(argv, timeout)
    if retryable:
        outcome, _ = _edit_once(argv, min(timeout, EDIT_RETRY_TIMEOUT_SEC))
    # Only an acknowledged edit establishes retirement. A generic failure is
    # not evidence that the old message is gone.
    if outcome not in ("edited", "unchanged"):
        return False, "retire_" + outcome, rec["message_id"]
    keep_rest = replacement_body is None or moving_rest
    if not write_record(state_dir, key, rec["message_id"], rec.get("chat_id"),
                        body, now=rec.get("sent_at"), buttons=[],
                        rest_version=rec.get('rest_version') if keep_rest else None,
                        rest_cue=rec.get('rest_cue') if keep_rest else None,
                        rest_buttons=(rec.get('rest_buttons', _record_buttons(rec))
                                      if moving_rest else None)):
        return False, "retire_record_failed", rec["message_id"]
    return True, outcome, rec["message_id"]


def recover_body(rec, push_bin):
    """Recover the latest transmitted body by chat AND message id.

    Resolve the ledger beside the configured sender, so an isolated sender
    reads only its own fixture ledger. Malformed lines are independent misses.
    """
    if not push_bin:
        return None
    path = os.path.join(os.path.dirname(os.path.abspath(push_bin)), "..",
                        ".telegram_bot", "outbound-ledger.jsonl")
    body = None
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(row, dict) and rec.get("chat_id") is not None
                        and str(row.get("chat_id")) == str(rec["chat_id"])
                        and str(row.get("message_id")) == str(rec["message_id"])
                        and isinstance(row.get("body"), str) and row["body"]):
                    body = row["body"]
    except OSError:
        pass
    return body


def record_defect(state_dir, key, detail):
    """Keep a retryable cleanup defect separate from the new send's receipt."""
    path = os.path.join(state_dir, ".inplace", "delivery-defects.jsonl")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": time.time(), "key": key, "detail": detail}) + "\n")
    except OSError:
        import sys
        print("DELIVERY_DEFECT key=%s detail=%s" % (key, detail), file=sys.stderr)


def expired_flow_action(state_dir, callback):
    digest = hashlib.sha256(callback.encode("utf-8")).hexdigest()
    return os.path.exists(os.path.join(state_dir, ".inplace", "expired-actions", digest))


def _tap_path(state_dir, callback):
    if (callback.startswith('flow|') and len(callback.split('|')) == 6
            and callback.endswith(('|c', '|p'))):
        callback = callback[:-2]
    return os.path.join(state_dir, '.inplace', 'commit-taps',
                        hashlib.sha256(callback.encode('utf-8')).hexdigest())


def _tap_status(path):
    try:
        with open(path) as fh:
            return fh.read() or 'pending'
    except FileNotFoundError:
        return None


@contextlib.contextmanager
def committing(state_dir, callback):
    """Expose the pack command's in-flight interval to all surface editors.

    The bridge owns its inert flowwait row; pending edits must leave it alone.
    This receipt is independent of (and does not change) callback deduplication.
    """
    paths = {_tap_path(state_dir, callback)}
    sid = callback.split('|')[1]
    for _, rec in session_actions(state_dir, sid):
        if any(_tap_path(state_dir, b.get('callback_data', '')) in paths
               for row in _record_buttons(rec) for b in row):
            paths.update(_tap_path(state_dir, b['callback_data'])
                         for row in _record_buttons(rec) for b in row)
    os.makedirs(os.path.dirname(_tap_path(state_dir, callback)), exist_ok=True)
    for path in paths:
        with open(path, 'w') as fh:
            fh.write('pending')
    def finish(success):
        for path in paths:
            if success:
                with open(path, 'w') as fh:
                    fh.write('consumed')
            else:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
    try:
        yield finish
    except BaseException:
        finish(False)
        raise


def keyboard_edit_state(state_dir, rec, buttons=None):
    """One rule for every editor that could restore a recorded action rail."""
    consumed = False
    # New-generation state changes may replace the old rail on its own card.
    # Consult the requested rows, including aliases with no recorded markup.
    for row in buttons or _record_buttons(rec):
        for button in row:
            cb = button.get('callback_data', '')
            status = _tap_status(_tap_path(state_dir, cb))
            if status == 'pending':
                return 'pending'
            consumed |= status == 'consumed' or expired_flow_action(state_dir, cb)
    return 'consumed' if consumed else 'live'


def expired_message_action(state_dir, chat_id, message_id):
    token = "%s:%s" % (chat_id, message_id)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return os.path.isfile(os.path.join(state_dir, ".inplace", "expired-messages", digest))


def expire_message_actions(state_dir, rec):
    """Publish message-scoped opt expiry for the shared callback gate."""
    callbacks = [b["callback_data"] for row in rec.get("buttons") or [] for b in row
                 if b.get("callback_data", "").startswith("opt:")]
    if not callbacks or rec.get("chat_id") is None or rec.get("message_id") is None:
        return
    token = "%s:%s" % (rec["chat_id"], rec["message_id"])
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    directory = os.path.join(state_dir, ".inplace", "expired-messages")
    try:
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, digest), "w") as fh:
            json.dump(dict(chat_id=rec["chat_id"], message_id=rec["message_id"],
                           callbacks=callbacks, expired_at=time.time()), fh)
    except OSError:
        record_defect(state_dir, "action", "message_expiry_failed")


def expire_flow_actions(state_dir, rec, keep_rows):
    """A visible action whose cleanup failed still becomes locally inert."""
    keep = {b["callback_data"] for row in keep_rows or [] for b in row}
    directory = os.path.join(state_dir, ".inplace", "expired-actions")
    for row in rec.get("buttons") or []:
        for button in row:
            cb = button["callback_data"]
            if cb.startswith("flow|") and cb not in keep:
                digest = hashlib.sha256(cb.encode("utf-8")).hexdigest()
                try:
                    os.makedirs(directory, exist_ok=True)
                    with open(os.path.join(directory, digest), "a"):
                        pass
                except OSError:
                    record_defect(state_dir, "action", "flow_expiry_failed")


def session_actions(state_dir, sid=None):
    directory = os.path.join(state_dir, ".inplace")
    try:
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return
    for name in names:
        key = name[:-5]
        if (name.endswith(".json") and action_session(key) is not None
                and (sid is None or action_session(key) == str(sid))):
            rec = read_record(state_dir, key)
            if rec and _record_buttons(rec):
                yield key, rec


def retire_session_actions(sid, push_bin, state_dir, timeout=25, keep_rows=None, across_sessions=False):
    """Retire tracked flow AND row keyboards before the next action is sent.

    Caller holds action_lock. across_sessions is for a new action taking over
    the chat; closeout of an older session stays scoped to that session. IDRILL arms are consumed for superseded rows so
    delayed callbacks take the bridge's existing expired-arm path.
    """
    keep = {b["callback_data"].split(":")[1] for row in keep_rows or [] for b in row
            if b["callback_data"].startswith("idrill:")}
    defects = []
    for key, rec in session_actions(state_dir, None if across_sessions else sid):
        for row in rec["buttons"]:
            for button in row:
                cb = button["callback_data"]
                if cb.startswith("idrill:"):
                    arm = cb.split(":")[1]
                    if arm not in keep and re.fullmatch(r"[0-9a-f]{8}", arm):
                        try:
                            os.unlink(os.path.join(state_dir, ".idrill-arm", arm))
                        except FileNotFoundError:
                            pass
                        except OSError:
                            defects.append((key, "retire_arm_failed"))
        ok, detail, _ = retire(key, push_bin, state_dir, timeout)
        if not ok:
            defects.append((key, detail))
    for key, detail in defects:
        record_defect(state_dir, key, detail)
        rec = read_record(state_dir, key)
        if rec:
            expire_flow_actions(state_dir, rec, keep_rows)
            expire_message_actions(state_dir, rec)
            # A subsequent send may reuse this surface key. Preserve the old
            # receipt under its own action key for the next cleanup attempt.
            archived = "%s:retire:%s" % (key, rec["message_id"])
            if ":retire:" not in key:
                try:
                    os.replace(_record_path(state_dir, key), _record_path(state_dir, archived))
                except OSError:
                    record_defect(state_dir, key, "retire_archive_failed")
    if defects:
        return False, defects[0][1]
    return True, "retired"


def send_new(push_bin, body, state_dir, key, timeout=25, now=None,
             buttons=None):
    """(ok, detail, message_id): one strict send; records the id."""
    from ui_labels import keyboard_rows
    rows = keyboard_rows(buttons or [])
    sid = action_session(key)
    if sid is not None and rows:
        with action_lock(state_dir, sid):
            ok, detail = retire_session_actions(sid, push_bin, state_dir, timeout,
                                                keep_rows=rows, across_sessions=True)
            if not ok:
                # The retained old receipt remains retryable. New guidance
                # still has its own strict send and independently proven id.
                record_defect(state_dir, key, detail)
            return _send_new(push_bin, body, state_dir, key, timeout, now, rows)
    return _send_new(push_bin, body, state_dir, key, timeout, now, rows)


def _send_new(push_bin, body, state_dir, key, timeout, now, rows):
    rc, out = _run(_with_buttons([push_bin, "--strict", "--text", body],
                                 rows), timeout)
    res = _strict_json(out) if rc == 0 else None
    if res is None:
        return False, "send_rc=%s" % rc, None
    write_record(state_dir, key, res["message_id"], res.get("chat_id"), body,
                 now=now, buttons=rows)
    return True, "sent", res["message_id"]


def _edit_once(argv, timeout):
    """One edit call -> (outcome, retryable): outcome is "edited" |
    "unchanged" | "uncertain" | "gone". rc 0 with an unreadable reply is
    uncertain: Telegram took the edit, so a new send would be the duplicate.
    Only push.sh's own fast rc 6 is retryable -- never a timeout."""
    t0 = time.time()
    rc, out = _run(argv, timeout)
    elapsed = time.time() - t0
    if rc == RC_EDIT_OK:
        return ("edited" if _strict_json(out) is not None
                else "uncertain"), False
    if rc == RC_NOT_MODIFIED:
        return "unchanged", False
    if rc == RC_UNCERTAIN:
        return "uncertain", elapsed < EDIT_RETRY_FAST_FAIL_SEC
    if rc is None:
        return "uncertain", False
    return "gone", False


def deliver(key, body, push_bin, state_dir, timeout=25, now=None,
            buttons=None, replace=True):
    """Deliver `body` (+ keyboard) for surface `key`. Returns
    (ok, detail, message_id):

        (True,  "edited",    mid)  the recorded message now shows `body`
        (True,  "unchanged", mid)  it already did (same body+rows / rc 8)
        (True,  "sent",      mid)  a new message (first render, no edit
                                   capability, or the old one is gone)
        (False, "edit_uncertain", mid)  edit may have landed; NO new send,
                                   record kept -- the caller must not
                                   re-post the body either
        (False, "<reason>",  None)  nothing delivered -- caller falls back

    `buttons`: None = keep this surface's recorded rows, [] = no keyboard,
    rows = that keyboard (see KEYBOARD above).
    replace=False keeps a refused edit's receipt for caller-owned retirement
    before a replacement send (the rest surface must not orphan a keyboard).
    """
    body = (body or "").strip()
    if not body:
        return False, "empty", None
    if buttons is not None and not valid_buttons(buttons):
        return False, "bad_buttons", None
    if not push_bin or not os.path.exists(push_bin):
        return False, "no_push_binary", None
    now = now or time.time()
    rec = read_record(state_dir, key)
    edit_state = keyboard_edit_state(state_dir, rec, buttons)
    if edit_state == 'pending':
        return False, 'tap_pending', (rec or {}).get('message_id')
    if replace and rec and now - float(rec.get("sent_at") or 0) > MAX_EDIT_AGE_SEC:
        drop_record(state_dir, key)
        rec = None
    from ui_labels import keyboard_rows
    rows = keyboard_rows(_record_buttons(rec) if buttons is None else buttons)
    if edit_state == 'consumed':
        rows = []
    if rec and rows and action_session(key) and not _record_buttons(rec):
        # A retired action must return at the bottom, never regain buttons on
        # its old message above a newly posted table/card.
        if not replace:
            return False, "edit_refused", rec["message_id"]
        return send_new(push_bin, body, state_dir, key, timeout, now, buttons=rows)
    if rec and can_edit(push_bin):
        mid = rec["message_id"]
        if rec.get("sha") == _sha(body, rows):
            return True, "unchanged", mid
        argv = [push_bin, "--strict", "--edit", str(mid), "--text", body]
        if rec.get("chat_id") is not None:
            argv[4:4] = ["--chat", str(rec["chat_id"])]
        argv = _with_buttons(argv, rows)
        outcome, retryable = _edit_once(argv, timeout)
        if retryable:
            outcome, _ = _edit_once(argv, min(timeout,
                                              EDIT_RETRY_TIMEOUT_SEC))
        if outcome in ("edited", "unchanged"):
            write_record(state_dir, key, mid, rec.get("chat_id"), body,
                         now=rec.get("sent_at"), buttons=rows)
            return True, outcome, mid
        if outcome == "uncertain":
            return False, "edit_uncertain", mid
        if not replace:
            return False, "edit_refused", mid
        drop_record(state_dir, key)          # rc 7 / any other: gone
    if rec and not replace:
        return False, "edit_refused", rec["message_id"]
    return send_new(push_bin, body, state_dir, key, timeout, now,
                    buttons=rows)


def move_down(key, body, push_bin, state_dir, stub=None, timeout=25,
              now=None, buttons=None):
    """Deliver `body` as a NEW message at the bottom of the chat and retire the
    surface's previous message (owner 2026-10-12: no set table after each set --
    the per-set render EDITED the entry-beat message, far above the owner's
    scroll position). Same return contract as deliver(). The old message is
    edited to `stub` (best-effort, a failure leaves it as it was); an
    uncertain/failed new send never touches the old message."""
    old = read_record(state_dir, key)
    ok, detail, mid = deliver(key, body, push_bin, state_dir, timeout=timeout,
                              now=now, buttons=buttons) if old is None else \
        _send_fresh(key, body, push_bin, state_dir, timeout, now, buttons)
    if ok and old is not None and stub and mid != old["message_id"]:
        argv = [push_bin, "--strict", "--edit", str(old["message_id"]),
                "--text", stub]
        if old.get("chat_id") is not None:
            argv[4:4] = ["--chat", str(old["chat_id"])]
        argv = _with_buttons(argv, [])
        try:
            _edit_once(argv, min(timeout, EDIT_RETRY_TIMEOUT_SEC))
        except Exception:  # noqa: BLE001 -- the stub is cosmetic
            pass
    return ok, detail, mid


def _send_fresh(key, body, push_bin, state_dir, timeout, now, buttons):
    body = (body or "").strip()
    if not body:
        return False, "empty", None
    if buttons is not None and not valid_buttons(buttons):
        return False, "bad_buttons", None
    if not push_bin or not os.path.exists(push_bin):
        return False, "no_push_binary", None
    return send_new(push_bin, body, state_dir, key, timeout, now,
                    buttons=buttons or [])


def shows(state_dir, key, body, buttons=None, now=None):
    """Does the recorded message for `key` show exactly `body` (+ rows)?
    True / False, or None when there is no live record (nothing in place).
    For content ledgers that predate in-place: a table delivered once may
    since have been edited away (undo, re-log), so "delivered before" is no
    longer "on the screen now"."""
    rec = read_record(state_dir, key)
    if rec is None or \
            (now or time.time()) - float(rec.get("sent_at") or 0) > \
            MAX_EDIT_AGE_SEC:
        return None
    from ui_labels import keyboard_rows
    rows = keyboard_rows(_record_buttons(rec) if buttons is None else buttons)
    return rec.get("sha") == _sha((body or "").strip(), rows)


def surface_key(kind, session_id, exercise_name=None):
    """Canonical key: one in-place surface per (kind, session[, exercise])."""
    parts = [kind, str(session_id)]
    if exercise_name:
        parts.append(exercise_name)
    return ":".join(parts)
