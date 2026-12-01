#!/usr/bin/env python3
"""consult_post.py -- the engine posts a consultation move card itself.

WHY. The consult card (readback + say, choices as buttons) used to reach the
owner only if the model copied it into its reply. Measured: the model sometimes
echoed the engine instruction instead of the card, sometimes did not relay the
move at all. The card is now posted BY CODE through push.sh --strict, the same
way the set card, the rest countdown and the session-start card are; the model
ends NO_PUSH. Same text as the model relayed (readback lines, then `say`, one
message) and the same choices as buttons (`opt:` rail: a tap reaches the agent
as the button's own words).

Never raises. A failed send leaves the move untouched, so the model relays it
the old way. No new wording: every character posted is the move's own.
"""
import hashlib
import json
import os
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CALLBACK_MAX = 64
DUPLICATE_WINDOW_SEC = 90   # the same card twice in a row is one card; a later restart posts again
NOT_SPEAKING = ('compose', 'needs_data', 'error', 'paused')
NO_PUSH_INSTRUCTION = 'NO_PUSH'   # the whole reply; the card is already on the owner's screen
POSTED_NOTE = ('The owner already has this card (posted by the engine, buttons included). '
               'Reply with the single word NO_PUSH: no status line, no summary of what you saved, '
               'no narration before, between or after tool calls.')


def _push_bin():
    return os.environ.get('WARG_PUSH') or os.path.join(HERE, '..', '..', 'routines', 'push.sh')


def _state_dir():
    return (os.environ.get('LIFEKIT_HEALTH_STATE_DIR')
            or os.path.join(HERE, '..', '..', 'files', 'program'))


def card_text(mv):
    """Readback lines then `say`, as the one message the model used to relay."""
    parts = [str(p) for p in (mv.get('readback') or []) if str(p).strip()]
    say = mv.get('say')
    if isinstance(say, str) and say.strip():
        parts.append(say)
    return '\n\n'.join(parts)


def button_rows(choices):
    """One numbered button per choice: text `N. label`, callback `opt:N. label`
    (push.sh --buttons-json grammar; over-long falls back to `opt:N`)."""
    rows = []
    for i, c in enumerate(choices or (), 1):
        label = str((c or {}).get('label') or '').strip()
        if not label:
            continue
        text = '%d. %s' % (i, label)
        cb = 'opt:%s' % text
        if len(cb.encode('utf-8')) > CALLBACK_MAX:
            cb = 'opt:%d' % i
        rows.append([{'text': text, 'callback_data': cb}])
    return rows


def _speaking(mv):
    return (isinstance(mv, dict) and mv.get('kind') not in NOT_SPEAKING
            and isinstance(mv.get('say'), str) and mv['say'].strip()
            and not mv.get('aside') and not mv.get('caution_ack'))


def _inbound_key():
    """The owner message this turn answers: every move the model walks through
    while handling ONE message lands on the same card, edited in place."""
    root = os.environ.get('LIFEKIT_INSTANCE_ROOT') or os.path.dirname(os.path.dirname(os.path.abspath(HERE)))
    try:
        with open(os.path.join(root, '.telegram_bot', 'inbound-context.json'), encoding='utf-8') as fh:
            incoming = json.load(fh)
        if incoming.get('source') == 'message' and not incoming.get('forwarded'):
            return '%s:%s' % (incoming['chat_id'], int(incoming['message_id']))
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def _record_path():
    return os.path.join(_state_dir(), '.consult-post.json')


def _read_record():
    try:
        with open(_record_path(), encoding='utf-8') as fh:
            rec = json.load(fh)
        return rec if isinstance(rec, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_record(rec):
    try:
        os.makedirs(os.path.dirname(_record_path()), exist_ok=True)
        with open(_record_path(), 'w', encoding='utf-8') as fh:
            json.dump(rec, fh)
    except OSError:
        pass


def _run(argv):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=25)
    except Exception:  # noqa: BLE001 -- a miss leaves the model relay in place
        return None, ''
    return p.returncode, p.stdout or ''


def _strict_result(out):
    for line in reversed(out.strip().splitlines()):
        try:
            res = json.loads(line)
        except ValueError:
            continue
        if isinstance(res, dict) and res.get('ok') is True and isinstance(res.get('message_id'), int):
            return res
    return None


def _post_one(mv, slot=0):
    """Send the card, or edit the one this owner message already got (the model
    answers a care question from facts the owner already gave and walks on: one
    card on screen, never a trail of questions nobody asked)."""
    body = card_text(mv)
    if not body:
        return None
    rows = button_rows(mv.get('choices'))
    sha = hashlib.sha256(json.dumps([body, rows], ensure_ascii=False).encode()).hexdigest()
    key = _inbound_key()
    rec = _read_record()
    slots = rec.get('slots') if key and rec.get('key') == key else {}
    if key and rec.get('key') != key:
        rec = {}
    prev = (slots or {}).get(str(slot)) or {}
    fresh = time.time() - float(prev.get('at') or rec.get('at') or 0) < DUPLICATE_WINDOW_SEC
    if key is None:
        if rec.get('sha') == sha and fresh:
            return {'duplicate': True}
    elif prev.get('sha') == sha:
        return {'duplicate': True}
    send = [_push_bin(), '--strict']
    tail = ['--text', body] + (['--buttons-json', json.dumps(rows, ensure_ascii=False, separators=(',', ':'))]
                               if rows else [])
    res = None
    if key and prev.get('id'):
        edit = send + ['--edit', str(prev['id'])] + (['--chat', str(prev['chat'])] if prev.get('chat') else []) + tail
        rc, out = _run(edit)
        if rc == 8:
            return {'duplicate': True}
        res = _strict_result(out) if rc == 0 else None
        if res is not None:
            res.setdefault('chat_id', prev.get('chat'))
            res['message_id'] = prev['id']
    if res is None:
        rc, out = _run(send + tail)
        res = _strict_result(out) if rc == 0 else None
    if res is None:
        return None
    if key:
        slots = dict(slots or {})
        slots[str(slot)] = dict(sha=sha, id=res['message_id'], chat=res.get('chat_id'), at=time.time())
        _write_record(dict(key=key, slots=slots, at=time.time()))
    else:
        _write_record(dict(sha=sha, at=time.time()))
    return {'message_id': res['message_id']}


def post(mv, live=True):
    """Post the move card (and its approved `then` move as a second message).
    Returns mv with `posted` set and the relay instruction replaced; unchanged
    when nothing was posted. `live=False` (--no-side-effects) never posts."""
    try:
        if not live or os.environ.get('CONSULT_POST') == '0' or not _speaking(mv):
            return mv
        first = _post_one(mv)
        if first is None:
            return mv
        then = mv.get('then')
        if isinstance(then, dict) and _speaking(then):
            if _post_one(then, 1) is None:
                return mv
        out = dict(mv)
        # Nothing left to relay: readback/say are empty, so the skill's "speak say"
        # has nothing to copy. What the owner was asked stays readable as context
        # (`posted.owner_saw`) so the next reply is understood.
        out['readback'] = []
        out['say'] = None
        if isinstance(out.get('then'), dict):
            out['then'] = dict(out['then'], readback=[], say=None)
        out['relay'] = dict(instruction=POSTED_NOTE, intermediate_messages=False)
        # The card is out and the owner's message was consumed to get here: the
        # capture block ("before replying ...") only invites a reply the card
        # already is. The next move carries it again.
        out.pop('owner_input', None)
        # The verdict leads the JSON: it is the first thing the model reads.
        seen = dict(by='engine', note=POSTED_NOTE, owner_saw=card_text(mv))
        if isinstance(mv.get('then'), dict) and _speaking(mv['then']):
            seen['owner_saw_second'] = card_text(mv['then'])
        out = dict([('reply', NO_PUSH_INSTRUCTION), ('posted', seen)]
                   + [(k, v) for k, v in out.items() if k not in ('reply', 'posted')])
        return out
    except Exception:  # noqa: BLE001
        return mv
