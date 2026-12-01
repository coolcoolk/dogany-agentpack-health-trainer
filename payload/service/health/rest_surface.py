"""Absolute-deadline countdown on its own keyboard-free message."""
import math
import time
import contextlib
import fcntl
import os
import hashlib
import json


@contextlib.contextmanager
def lock(sid, state_dir):
    directory = os.path.join(state_dir, '.inplace')
    os.makedirs(directory, exist_ok=True)
    import inplace_delivery as D
    with open(D._record_path(state_dir, 'rest-lock:%s' % sid) + '.lock', 'a') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def stamp(key, version, cue, state_dir):
    """Keep the cue to fold back to when this transient rest is superseded."""
    import inplace_delivery as D
    rec = D.read_record(state_dir, key)
    if rec:
        return D.write_record(state_dir, key, rec['message_id'], rec.get('chat_id'),
                              rec['body'], now=rec.get('sent_at'), buttons=rec.get('buttons'),
                              rest_version=version, rest_cue=cue,
                              rest_buttons=rec.get('rest_buttons'))
    return False


def complete(sid, text, buttons, push_bin, state_dir, completion_key, version=None):
    """One completion send below the notices; delete the old card first.

    Caller holds the rest-surface lock. Never write completion onto the old
    card: a refused delete can only leave its pre-completion cue. The strict
    send receipt dedupes delivery retries independently of the flow version.
    """
    import inplace_delivery as D
    bar_ok, bar_detail = close_bar(sid, push_bin, state_dir)
    key = D.surface_key('card', sid)
    delivered = D.read_record(state_dir, completion_key)
    if delivered:
        return bar_ok, 'already_sent' if bar_ok else bar_detail, 'no_old_card'
    old = D.read_record(state_dir, key)
    aliases = []
    cleanup = 'no_old_card'
    if old:
        # Receipts may alias the card (e.g. a carried row). None may keep
        # pointing later taps/retirement at the deleted message.
        for name in os.listdir(os.path.join(state_dir, '.inplace')):
            candidate = name[:-5]
            if not name.endswith('.json') or candidate.split(':')[0] not in ('card', 'row-kb', 'rest'):
                continue
            rec = D.read_record(state_dir, candidate) or {}
            if (rec.get('message_id') == old['message_id']
                    and rec.get('chat_id') == old.get('chat_id')):
                aliases.append(candidate)
        archived = 'rest:%s:retire:%s' % (sid, old['message_id'])
        cue = old.get('rest_cue') or old['body']
        D.write_record(state_dir, archived, old['message_id'], old.get('chat_id'),
                       old['body'], buttons=old.get('buttons'), rest_cue=cue)
        cleanup = 'delete_unavailable'
        if D.can_delete(push_bin) and old.get('chat_id') is not None:
            rc, out = D._run([push_bin, '--delete', str(old['message_id']),
                              '--chat', str(old['chat_id'])], 25)
            cleanup = 'deleted' if D.delete_ok(rc, out) else 'delete_rc=%s' % rc
        if cleanup != 'deleted':
            # A cleanup failure must never prevent the completion send.
            ok, detail, _ = D.retire(archived, push_bin, state_dir, replacement_body=cue)
            cleanup = ('folded:' if ok else 'pending:') + cleanup + ':' + detail
            D.record_defect(state_dir, key, cleanup)
            if ok:
                D.drop_record(state_dir, archived)
        else:
            D.drop_record(state_dir, archived)
        D.expire_flow_actions(state_dir, old, buttons)
        D.expire_message_actions(state_dir, old)
        for alias in aliases:
            # Keep the source cue until a strict send succeeds, so a failed
            # send can retry with the same aliases and retirement metadata.
            D.write_record(state_dir, alias, old['message_id'], old.get('chat_id'),
                           cue, buttons=[], rest_cue=cue, rest_version=version)
    ok, detail, mid = D.send_new(push_bin, text, state_dir, key, buttons=buttons)
    if not ok:
        return False, detail, cleanup
    current = D.read_record(state_dir, key)
    # Even the no-ledger fallback has to fold away on the next handoff. Its
    # cue arrives with that frame, so retain a rest tag without inventing copy.
    D.write_record(state_dir, key, mid, current.get('chat_id'), current['body'],
                   now=current['sent_at'], buttons=current.get('buttons'),
                   rest_version=version if version is not None else 0,
                   rest_cue=(old.get('rest_cue') or old['body']) if old else None)
    current = D.read_record(state_dir, key)
    for alias in set(aliases + [completion_key]):
        if alias != key:
            D.write_record(state_dir, alias, mid, current.get('chat_id'), current['body'],
                           now=current['sent_at'], buttons=current.get('buttons'),
                           rest_version=current.get('rest_version'), rest_cue=current.get('rest_cue'))
    if old:
        import row_keyboard
        if not row_keyboard.rebind_message(state_dir, sid, old['message_id'], mid,
                                           current['body'], current.get('buttons') or []):
            cleanup += ':row_rebind_failed'
            D.record_defect(state_dir, key, cleanup)
    if not bar_ok:
        cleanup += ':bar_pending:' + bar_detail
    return True, detail, cleanup


def start(sid, timer, version, push_bin, state_dir):
    import inplace_delivery as D
    key = D.surface_key('rest', sid)
    rec = D.read_record(state_dir, key) or {}
    if rec.get('rest_version') == version and not rec.get('buttons'):
        return True, 'already_sent'
    text = body(timer)
    ok, detail, _ = D.send_new(push_bin, text, state_dir, key, buttons=[])
    if ok:
        stamp(key, version, text, state_dir)
    return ok, detail


def close_bar(sid, push_bin, state_dir):
    """Delete the bar when supported, otherwise keep the existing zero state.

    A failed cleanup retains its receipt for retry, even after completion sent.
    """
    import inplace_delivery as D
    key = D.surface_key('rest', sid)
    rec = D.read_record(state_dir, key)
    if not rec:
        return True, 'no_bar'
    # Older receipts can alias a card: its existing retirement path owns those.
    card = D.read_record(state_dir, D.surface_key('card', sid)) or {}
    if rec['message_id'] == card.get('message_id'):
        return True, 'card_alias'
    if D.can_delete(push_bin) and rec.get('chat_id') is not None:
        rc, out = D._run([push_bin, '--delete', str(rec['message_id']),
                          '--chat', str(rec['chat_id'])], 25)
        if D.delete_ok(rc, out):
            D.drop_record(state_dir, key)
            return True, 'deleted'
    ok, detail, _ = D.deliver(key, body({'due_at': 0, 'planned': 1}), push_bin, state_dir,
                              buttons=[], replace=False)
    if ok:
        D.drop_record(state_dir, key)
        return ok, detail
    # A bar that can no longer be edited (refused/gone) is history, not a gate:
    # keep the defect line, drop the receipt, and let the next card go out
    # (owner 2026-11-23 07:18: a stuck rest bar must never block the next card).
    D.record_defect(state_dir, key, 'bar_cleanup:' + detail)
    if detail == 'edit_uncertain':
        return False, detail
    D.drop_record(state_dir, key)
    return True, 'abandoned:' + detail


def fold(sid, push_bin, state_dir, fallback_cue=None):
    """Retire timer/completion text into its associated cue using the edit seam.

    Timer history becomes ordinary cue history, without a stale countdown or
    completion above the next table. Failed edits keep their receipts for retry.
    Caller holds the rest-surface lock.
    """
    import inplace_delivery as D
    ok, detail = close_bar(sid, push_bin, state_dir)
    if not ok:
        return False, detail
    cue = (D.read_record(state_dir, D.surface_key('cue', sid)) or {}).get('body')
    for name in sorted(os.listdir(os.path.join(state_dir, '.inplace'))):
        if not name.endswith('.json'):
            continue
        key = name[:-5]
        parts = key.split(':', 2)
        if len(parts) < 2 or parts[0] not in ('card', 'rest') or parts[1] != str(sid):
            continue
        rec = D.read_record(state_dir, key) or {}
        # Include receipts from before the rest-cue field existed.
        if ('rest_cue' not in rec and 'rest_version' not in rec
                and ':rest-alert:' not in key):
            continue
        replacement = rec.get('rest_cue') or cue or fallback_cue
        if not replacement:
            return False, 'rest_cue_unavailable'
        ok, detail, _ = D.retire(key, push_bin, state_dir, replacement_body=replacement)
        if not ok:
            D.record_defect(state_dir, key, detail)
            if detail in ('edit_uncertain', 'retire_uncertain'):
                return False, detail
            # An old cue that refuses its fold stays as it is on screen; it must
            # not hold back the next card.
            D.drop_record(state_dir, key)
    return True, 'folded'


def body(timer, now=None):
    from ui_labels import i18n
    from rest import fmt_sec
    deadline = timer.get('due_at', timer.get('started', 0) + timer.get('planned', 0))
    remaining = max(0, math.ceil(deadline - (time.time() if now is None else now)))
    # The frame timer carries `sec`; the stored rest record carries `planned`.
    planned = (timer.get('planned') or timer.get('sec')
               or max(0, deadline - timer.get('started', deadline)))
    return i18n('health.flow.rest_running', remaining=fmt_sec(remaining),
                dots=dots(remaining, planned)).rstrip()


def dots(remaining, planned, total=10):
    """Owner-locked rest bar (DGN-780): filled = time left, hollow = time gone."""
    if not planned or planned <= 0:
        return ''
    filled = min(total, max(0, math.ceil(total * remaining / float(planned))))
    return '\u25cf' * filled + '\u25cb' * (total - filled)


def tick(sid, now=None):
    import emit
    import session_flow as F
    now = time.time() if now is None else now
    # Serialize deadline/generation checks with the card's state transitions.
    with F._Lock(sid), lock(sid, emit._state_dir()):
        st = F.load(sid, now)
        recovered = emit._resend_locked(sid, st, emit._state_dir())
        ticked = _tick_locked(sid, st, now)
        return ticked or bool(recovered and recovered.get('posted'))


def _tick_locked(sid, st, now):
    """Edit only the keyboard-free timer, never the associated action card.

    Notices stay below the timer. A failed/refused edit retains its receipt.
    Caller holds both session and rest-surface locks.
    """
    import emit
    import session_flow as F
    import inplace_delivery as D
    if not st or st['state'] != F.S5 or not st.get('rest') or st['rest'].get('spoke'):
        return False
    state_dir, push_bin = emit._state_dir(), emit._push_bin()
    version = st['version']
    key = D.surface_key('rest', sid)
    rec = D.read_record(state_dir, key) or {}
    card = D.read_record(state_dir, D.surface_key('card', sid)) or {}
    # A missing timer must never be re-created above/below a newer frame.
    if (rec.get('rest_version') != version or not rec.get('rest_cue')
            or rec.get('message_id') == card.get('message_id')):
        return False
    text = body(st['rest'], now)
    ok, _, _ = D.deliver(key, text, push_bin, state_dir,
                         buttons=[], replace=False)
    if ok:
        stamp(key, version, rec['rest_cue'], state_dir)
    return ok


def marker(sid, text, now=None):
    """Boolean compatibility entry point for rest-notice callers."""
    return marker_outcome(sid, text, now) != 'FAILED'


def marker_outcome(sid, text, now=None):
    """Send one notifying 60s/30s marker without changing the timer body.

    The receipt key is scoped to the rest generation and milestone.  A retry
    therefore observes the first strict send instead of producing a duplicate.
    Returns SENT or FAILED. Timer edit failures never replace the timer or
    prevent a separate notifying marker from being sent.
    """
    return 'SENT' if marker_delivery(sid, text, now)[0] else 'FAILED'


def marker_delivery(sid, text, now=None):
    """(delivered, reason), with a receipt belonging to this exact rest.

    The working-set count restarts at every lift and can repeat after a set
    correction. Neither that count nor the changing UI frame version is a
    rest identity: use lift + count + the rest's immutable start time. Legacy
    count-only receipts cannot prove delivery for a current rest.
    """
    import emit
    import session_flow as F
    import inplace_delivery as D
    import quote_blocks
    state_dir = emit._state_dir()
    tick(sid, now=now)
    with F._Lock(sid), lock(sid, state_dir):
        st = F.load(sid, now)
        import re
        match = re.match(r'\s*(\u23f1\s*(\d+)\ucd08 \uc804)(?:\s*\u2014\s*(.*))?\s*$',
                         text or '')
        if (not st or st['state'] != F.S5 or not st.get('rest')
                or st['rest'].get('spoke') or st.get('pending') or not match):
            return False, 'inactive_rest_or_invalid_marker'
        if not st.get('lift') or st['rest'].get('started') is None:
            return False, 'missing_rest_identity'
        identity = json.dumps([st['lift'], st['rest'].get('n'), st['rest']['started']],
                              separators=(',', ':')).encode('utf-8')
        key = 'rest-marker:%s:%s:%s' % (sid, hashlib.sha256(identity).hexdigest(),
                                       match.group(2))
        if D.read_record(emit._state_dir(), key):
            return True, 'already_sent'
        tip = F.take_tip(st, text)
        lines = [quote_blocks.quote([match.group(1)])]
        if match.group(3):
            lines.append(match.group(3))
        if tip:
            lines.append(tip)
        sent, detail, _ = D.send_new(emit._push_bin(), '\n'.join(lines),
                                    emit._state_dir(), key, now=now)
        if sent and tip:
            st['rest']['tip']['sent'] = True
            F.save(sid, st, now)
        # The notifying marker has its own confirmed receipt. A failed cosmetic
        # timer refresh must not turn a delivered notice into a bare FAILED.
        if not sent and detail == 'send_rc=0':
            detail += '_missing_receipt'
        return sent, detail


def finish(sid):
    """Countdown and queued set-arm completions share the flow poster."""
    import emit
    if emit.flow_owns(sid):
        import session_flow as F
        import flow_adapter as A
        st = F.load(sid) or {}
        timer = st.get('rest') or {}
        if time.time() < timer.get('started', 0) + timer.get('planned', 0):
            return False
        return A._step_and_post(sid, 'rest_done', {'n': timer.get('n')})
    import rest_alerts
    return rest_alerts.fire(sid)


def worker(sid, timer):
    while time.time() < timer['due_at']:
        tick(sid)
        time.sleep(min(5, max(0, timer['due_at'] - time.time())))
    # Keep the generation check: an older worker cannot finish a newer rest.
    import flow_adapter as A
    A._step_and_post(sid, 'rest_done', {'n': timer['n']})
