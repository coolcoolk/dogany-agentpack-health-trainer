#!/usr/bin/env python3
"""PostToolUse: post the kit's own meal card after a meal or workout write, by code.

The card is the kit's block under `MEAL_CARD_BEGIN`, in either envelope (bare
lines closed by `MEAL_CARD_END`, or its own code block), delivered verbatim
inside the code fence required by MEAL_CARD_RELAY, just like the life agent. The framework
push sanitizer owns the Telegram HTML rendering (never re-rendered here).
meal-add carries it on stdout; meal-upd,
meal-planned-confirm, meal-planned-drop and workout-add do not, so for them
the hook asks `kit_life.sh meal-card
<date>` for the same block. Each verb is keyed on the date of the row it wrote.
Session-scoped writes queue until Stop, which fetches the final card once.
The meal-time answer (`meal-time`, `ask-answer MEAL_TIME_ASK`) is never
queued: when the kit could not send it itself (it prints the card and asks the
model to relay it), the hook posts the card at once with the printed fullness
question or target offer and their buttons; when the kit did send it, the hook
only drops that day's queued card.
While the meal time is still unanswered (meal-add prints no card) the day's
card stays owed but is held back from Stop. It stays held through turns that
still work on that day (the time re-ask, a fullness answer kept for later,
another write of the day); the answer settles it, and the first later turn
that does none of these abandons the question, so Stop delivers the card. A
time answer after that edits the delivered card instead of adding one. A card
that fails to send on the answer stays queued for Stop.
A durable receipt under health state deduplicates hook retries. Delivery failure
requests a retry and never marks the card posted. The framework's older render
order is superseded by the CARD_POSTED context on success.
"""
import sys
sys.dont_write_bytecode = True
import base64
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
import uuid
from contextlib import contextmanager

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.join(ROOT, 'service', 'health'))

VERBS = ('meal-add', 'meal-upd', 'meal-planned-confirm', 'meal-planned-drop', 'workout-add')
DONE = ' -- do NOT render, relay or send another card. Keep the remaining SATIETY_ASK / ASK_OPTIONS question and buttons; otherwise one short confirmation only.'


# The kit's two envelopes: the card as its own code block (tried first, so the
# kit's fence is never taken as card text), or bare lines closed by a tag.
ENVELOPES = (r'^MEAL_CARD_BEGIN\n```\n(.*?)\n^```[ \t]*$',
             r'^MEAL_CARD_BEGIN\n(.*?)\n?^MEAL_CARD_END\s*$')


def kit_block(text):
    """The card lines under MEAL_CARD_BEGIN, without envelope tags or fence, or None."""
    for envelope in ENVELOPES:
        m = re.search(envelope, text or '', re.M | re.S)
        if m:
            return m.group(1) if m.group(1).strip() else None
    return None


TIME_ANSWER = r'(?:^|\s)(?:meal-time\s+|ask-answer\s+MEAL_TIME_ASK\s+)([A-Za-z0-9_=-]+)'
TIME_DONE = (' -- the card, with any fullness question or target offer and its buttons, is already '
             'on screen. Do NOT render, relay or send the card, question, offer or options again. '
             'Say only a printed SATIETY_REPLY if there is one; otherwise reply exactly NO_PUSH.')


def time_event(found):
    """Meal event id of a time answer: the `meal-time` argument, or the ask context's ref."""
    token = found.group(1)
    try:
        if token.isdigit():
            return int(token)
        return int(json.loads(base64.urlsafe_b64decode(token).decode())['ref'])
    except (ValueError, KeyError, TypeError):
        return None


def clock_states():
    """{event id: kit meal-clock state}; empty when the kit DB cannot be read."""
    db = os.path.join(ROOT, 'database', 'kit_life.db')

    def attempt():
        conn = sqlite3.connect('file:%s?mode=ro' % db, uri=True, timeout=2.0)
        try:
            return conn.execute("SELECT key,value FROM config WHERE key LIKE 'meal_time.%'").fetchall()
        finally:
            conn.close()
    try:
        return {int(k.split('.', 1)[1]): json.loads(v) for k, v in with_db_retry(attempt)}
    except (sqlite3.Error, ValueError):
        return {}


def question_part(stdout):
    """(text under the card, button rows) as the kit printed them.

    A SATIETY_ASK carries the kit's own fullness-tap callbacks (the ones its
    direct send uses); the one-time TARGET_OFFER carries its two labels."""
    def button(label, data=None):
        return [{'text': label, 'callback_data': data or 'opt:' + label}]

    offer = re.search(r'^TARGET_OFFER\t(.+)$', stdout, re.M)
    if offer:
        return offer.group(1), [button(x) for x in re.findall(r'^TARGET_BUTTON\t(.+)$', stdout, re.M)]
    asks = re.findall(r'^SATIETY_ASK\t[^\t\n]*\t[^\t\n]*\t[^\t\n]*\t([^\t\n]+)\tchoices=(.+)$', stdout, re.M)
    if not asks:
        return None, []
    question, field = asks[-1]  # a later ask replaces an earlier one
    eid = occasion = None
    contexts = re.findall(r'ask-answer SATIETY_ASK (\S+)', stdout)
    if contexts:
        try:
            occasion = json.loads(base64.urlsafe_b64decode(contexts[-1]).decode()).get('occasion')
        except ValueError:
            pass
    if occasion:
        states = clock_states()
        eid = next((k for k in sorted(states) if states[k].get('occasion') == occasion
                    and not states[k].get('join')), None)
    rows = []
    for choice in field.split('|'):
        token, _, label = choice.partition('=')
        rows.append(button(label, 'opt:meal-fullness:%s:%s' % (eid, token) if eid is not None else None))
    return question, rows


HELD = ('CARD_HELD by=code reason=meal-time-unanswered -- no card until the meal time is answered. '
        'Do NOT render, relay or send a card; relay only the other lines the kit asks you to relay.')


def time_unanswered(stdout):
    """True when meal-add printed no card. The kit prints one with every meal
    whose time it knows; without it the time is still being asked (the question,
    or nothing more for a later food while that question is open). Kits differ
    in how they tag the confirmation sentence, so the card block is the test."""
    return not re.search(r'^MEAL_CARD_BEGIN', stdout, re.M)


@contextmanager
def locked_turn(data):
    """This session's turn record under its lock, saved on exit; None without a session."""
    path = turn_path(data)
    if path is None:
        yield None
        return
    with open(path + '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        turn = read_turn(path)
        yield turn
        save_turn(path, turn)


def mark(turn, key, day):
    if day not in turn.setdefault(key, []):
        turn[key].append(day)


def unmark(turn, key, day):
    turn[key] = [d for d in turn.get(key, []) if d != day]


def owe(turn, day, hold=False):
    """`day` is owed a card and this turn works on it; hold = the time is being asked."""
    mark(turn, 'days', day)
    mark(turn, 'live', day)
    if hold:
        mark(turn, 'held', day)
        turn.get('released', {}).pop(day, None)  # a new question, a new card


def settle(data, day):
    """The answer's card is on screen: nothing more is owed for `day`."""
    with locked_turn(data) as turn:
        if turn is None or not day:
            return
        for key in ('days', 'held'):
            unmark(turn, key, day)
        for key in ('retry', 'released'):
            turn.get(key, {}).pop(day, None)


def still_asking(data, day):
    """This turn is still about the open question (re-ask, refused or kept answer)."""
    with locked_turn(data) as turn:
        for held in (turn or {}).get('held', []):
            if not day or held == day:
                mark(turn, 'live', held)


def event_day(eid):
    return str((clock_states().get(eid) or {}).get('occasion') or '')[:10]


def time_answer(data, eid, stdout):
    day = event_day(eid)
    if re.search(r'^MEAL_TIME_CARD_SENT\b', stdout, re.M):
        settle(data, day)
        return 'CARD_POSTED by=kit' + TIME_DONE
    card = kit_block(stdout)
    question, rows = question_part(stdout)
    with locked_turn(data) as turn:
        # a card already delivered for an abandoned question is edited, not repeated
        surface = (turn or {}).get('released', {}).get(day)
    if card:
        body = with_question(card, question)
        key = 'meal-card:time:%s:%s' % (eid, hashlib.sha256(body.encode()).hexdigest()[:8])
        result = send_once(key, body, rows or None, surface)
        if result.startswith('CARD_POSTED by=code'):
            settle(data, day)
            return result.split(' -- ')[0] + TIME_DONE
    else:
        key = 'meal-card:time:%s:no-card' % eid
        result = 'CARD_POSTED by=none reason=no-kit-card -- no card was confirmed delivered.'
    with locked_turn(data) as turn:
        if turn is None or not day:
            return result
        owe(turn, day)
        unmark(turn, 'held', day)
        turn.setdefault('retry', {})[day] = {'key': key, 'question': question,
                                             'buttons': rows or None, 'surface': surface}
    return ('CARD_QUEUED by=code date=%s -- not delivered yet; the Stop hook will send the card with any '
            'question and buttons. Do NOT render, relay or send the card, question, offer or options.') % day


def with_question(card, question):
    return relay_card(card) + ('\n\n' + question if question else '')


def send_once(key, body, buttons=None, surface=None):
    """Deliver `body` once per key, with a durable receipt; `surface` names an
    already delivered message to edit."""
    import inplace_delivery
    state = state_dir()
    receipt = os.path.join(state, '.meal-card-' + hashlib.sha256(key.encode()).hexdigest() + '.json')
    with open(receipt + '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if os.path.isfile(receipt):
            return 'CARD_POSTED by=code key=%s detail=already-posted%s' % (key, DONE)
        push = os.environ.get('WARG_PUSH') or os.path.join(ROOT, 'routines', 'push.sh')
        ok, detail, mid_sent = inplace_delivery.deliver(surface or key, body, push, state, buttons=buttons)
        if ok:
            with open(receipt, 'w') as fh:
                json.dump({'key': key, 'message_id': mid_sent}, fh)
            return 'CARD_POSTED by=code key=%s detail=%s%s' % (key, detail, DONE)
        return 'CARD_POSTED by=none reason=%s -- retry meal-card-post.py with the original tool event; no card was confirmed delivered.' % detail


def relay_card(card):
    """The life agent's MEAL_CARD_RELAY envelope; push.sh uses bridge.formatting to render it.

    The shared code_segment_html path preserves the kit's alignment and escapes
    food names as literal text. Do not feed the bare card to the prose renderer.
    """
    return '```\n' + card.rstrip('\n') + '\n```'


def state_dir():
    path = os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or os.path.join(ROOT, 'files', 'program')
    os.makedirs(path, exist_ok=True)
    return path


def drop_memo(state, mid):
    return os.path.join(state, '.meal-drop-date-%d.json' % mid)


def remember_drop_date(stdout):
    """meal-planned-drop only names the row's date in its census refusal (the
    row is gone after the delete), so keep it for the confirmed call."""
    m = re.search(r'^PLANNED_DROP_REFUSED\t(\d+)\s*$', stdout, re.M)
    d = re.search(r'^\s+date\t(\d{4}-\d{2}-\d{2})\s*$', stdout, re.M)
    if m and d:
        with open(drop_memo(state_dir(), int(m.group(1))), 'w') as fh:
            json.dump({'date': d.group(1)}, fh)


def verb_row(verb, command, stdout):
    """(row id, table) the verb wrote, or (None, None). Table None = date known elsewhere."""
    if verb == 'meal-add':
        ids = re.findall(r'^(\d+)\t[^\n]+\t[\d.]', stdout, re.M)
        return (int(ids[-1]), 'meal') if ids else (None, None)
    if verb == 'meal-upd':
        m = re.match(r'(\d+)\t', stdout)
        return (int(m.group(1)), 'meal') if m else (None, None)
    if verb == 'meal-planned-confirm':
        m = re.search(r'^(?:confirmed meal |PLANNED_CONFIRMED\t)(\d+)\t', stdout, re.M)
        return (int(m.group(1)), 'meal') if m else (None, None)
    if verb == 'meal-planned-drop':
        m = re.search(r'^(?:dropped planned meal |PLANNED_DROPPED\t)(\d+)\t', stdout, re.M)
        return (int(m.group(1)), 'drop') if m else (None, None)
    m = re.match(r'(\d+)\t', stdout)
    return (int(m.group(1)), 'workout') if m else (None, None)


OPEN_DELAYS = (0.05, 0.1, 0.15)  # bounded: ~300 ms total between 4 attempts


def with_db_retry(fn):
    """Run fn(); a transient sqlite OperationalError (e.g. `unable to open
    database file` while the WAL writer rotates -wal/-shm, which the busy
    timeout does not cover) is retried briefly, then re-raised."""
    for delay in OPEN_DELAYS + (None,):
        try:
            return fn()
        except sqlite3.OperationalError:
            if delay is None:
                raise
            time.sleep(delay)


def read_row_date(db, table, mid, command, verb):
    """Open the kit DB read-only (with retry) and return the row's date."""
    import brief_lib as BL

    def attempt():
        conn = sqlite3.connect('file:%s?mode=ro' % db, uri=True, timeout=2.0)
        try:
            life = BL.kit_life()
            life.DB_PATH = db
            return row_date(conn, life, table, mid, command, verb)
        finally:
            conn.close()
    return with_db_retry(attempt)


def row_date(conn, life, table, mid, command, verb):
    if table == 'meal':
        row = conn.execute('SELECT date FROM ' + life.MEALS_V32 + ' WHERE id=?', (mid,)).fetchone()
    elif table == 'workout':
        row = conn.execute('SELECT date FROM workouts WHERE id=?', (mid,)).fetchone()
        if not row:
            m = re.search(r'workout-add\s+(\d{4}-\d{2}-\d{2})\b', command)
            row = (m.group(1),) if m else None
    else:
        try:
            with open(drop_memo(state_dir(), mid)) as fh:
                row = (json.load(fh)['date'],)
        except (OSError, ValueError, KeyError):
            row = None
    return str(row[0])[:10] if row and row[0] else None


def fetch_block(day):
    """`kit_life.sh meal-card <day>` for a verb whose stdout has no block."""
    sh = os.environ.get('KIT_LIFE_SH') or os.path.join(ROOT, 'database', 'kit_life.sh')
    if not os.path.exists(sh):
        return None
    proc = subprocess.run(['bash', sh, 'meal-card', day], capture_output=True, text=True,
                          timeout=25, cwd=ROOT)
    return kit_block(proc.stdout) if proc.returncode == 0 else None


def turn_path(data):
    identity = data.get('session_id') or data.get('transcript_path')
    if not identity:
        return None
    return os.path.join(state_dir(), '.meal-turn-' +
                        hashlib.sha256(str(identity).encode()).hexdigest() + '.json')


def read_turn(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {'id': uuid.uuid4().hex, 'days': [], 'done': [], 'writes': []}


def save_turn(path, turn):
    temp = path + '.tmp'
    with open(temp, 'w') as fh:
        json.dump(turn, fh)
    os.replace(temp, path)


def turn_event(data):
    """Queue writes; at Stop fetch the final kit state once per date/turn.

    No timer or detached process: Stop is the actual owner-turn boundary.
    Failed deliveries retain the pending dates for the next Stop retry.
    """
    path = turn_path(data)
    if path is None:
        return None
    with open(path + '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        turn = read_turn(path)
        if data.get('hook_event_name') == 'UserPromptSubmit':
            turn['live'] = []
            # Preserve a failed prior delivery (dates or unread rows) so a new
            # prompt cannot erase it. Held days stay owed under a fresh turn id.
            if not set(turn['days']) - set(turn.get('held', [])) and not turn.get('pending'):
                turn.update(id=uuid.uuid4().hex, done=[], writes=[])
            save_turn(path, turn)
            return None
        import inplace_delivery
        if turn.get('pending'):
            db = os.path.join(ROOT, 'database', 'kit_life.db')
            for item in list(turn['pending']):
                try:
                    day = read_row_date(db, item['table'], item['mid'], item['command'], item['verb'])
                except sqlite3.OperationalError:
                    return 'Meal card unavailable; retry at Stop.'
                turn['pending'].remove(item)
                if day:
                    owe(turn, day, item.get('asking'))
                save_turn(path, turn)
        for day in list(turn['days']):
            abandoned = day in turn.get('held', [])
            if abandoned and day in turn.get('live', []):
                continue
            card = fetch_block(day)
            if not card:
                return 'Meal card unavailable; retry at Stop.'
            key = 'meal-card:turn:%s:%s' % (turn['id'], day)
            retry = turn.get('retry', {}).get(day)
            if retry:
                result = send_once(retry['key'], with_question(card, retry['question']),
                                   retry['buttons'], retry['surface'])
                ok, detail = result.startswith('CARD_POSTED by=code'), result.split(' -- ')[0]
            else:
                push = os.environ.get('WARG_PUSH') or os.path.join(ROOT, 'routines', 'push.sh')
                ok, detail, _ = inplace_delivery.deliver(key, relay_card(card), push, state_dir())
            if not ok:
                return 'Meal card delivery failed (%s); retry at Stop.' % detail
            if abandoned:
                unmark(turn, 'held', day)
                turn.setdefault('released', {})[day] = key
            turn.get('retry', {}).pop(day, None)
            turn['days'].remove(day)
            turn['done'].append(day)
            save_turn(path, turn)
    return None


def queue_card(data, day, pending=None, hold=False):
    """Queue a date, or (day None) a pending row Stop resolves to its date."""
    with locked_turn(data) as turn:
        if turn is None:
            return False  # standalone legacy event: retain its receipt contract
        # Hook retries remain no-ops even after Stop, including senders that
        # cannot edit. New writes in a resumed turn still refresh its card.
        token = data.get('tool_use_id') or hashlib.sha256(json.dumps(
            [data.get('tool_input'), data.get('tool_response')],
            sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if token in turn.get('writes', []):
            return True
        turn.setdefault('writes', []).append(token)
        if day is None:
            turn.setdefault('pending', []).append(pending)
            return True
        owe(turn, day, hold)
        if day in turn.get('held', []):
            return 'held'
    return True


def external_card(day, key):
    """An ingest arrival uses the same final-card queue/relay as tool writes.

    If an owner turn already owes this day's card, Stop will fetch the updated
    state. Otherwise deliver the kit block now through the usual relay.
    The caller owns the durable per-arrival delivery receipt.
    """
    state = state_dir()
    for name in sorted(os.listdir(state)):
        if not (name.startswith('.meal-turn-') and name.endswith('.json')):
            continue
        path = os.path.join(state, name)
        with open(path + '.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if day in read_turn(path)['days']:
                return True, 'queued'
    card = fetch_block(day)
    if not card:
        return False, 'no-kit-card'
    import inplace_delivery
    push = os.environ.get('WARG_PUSH') or os.path.join(ROOT, 'routines', 'push.sh')
    ok, detail, _ = inplace_delivery.deliver(key, relay_card(card), push, state)
    return ok, detail


def post(data):
    if data.get('hook_event_name') in ('Stop', 'UserPromptSubmit'):
        return turn_event(data)
    if data.get('hook_event_name') not in (None, 'PostToolUse') or data.get('tool_name') != 'Bash':
        return None
    command = (data.get('tool_input') or {}).get('command', '')
    if not re.search(r'(?:kit_life|lifekit)\.(?:sh|py)\b', command):
        return None
    answered = re.search(TIME_ANSWER, command)
    found = re.search(r'(?:^|\s)(%s)(?:\s|$)' % '|'.join(VERBS), command)
    kept = re.search(r'^MEAL_FULLNESS_HELD\t(\d+)\t', (data.get('tool_response') or {}).get('stdout') or '', re.M)
    if kept:
        still_asking(data, event_day(int(kept.group(1))))
        return None
    if not (answered or found):
        return None
    verb = found.group(1) if found else None
    response = data.get('tool_response') or {}
    stdout = response.get('stdout') or ''
    stderr = response.get('stderr') or ''
    if answered and re.search(r'^MEAL_TIME_CARD_(?:SENT|RELAY)\b', stdout, re.M):
        if response.get('interrupted') or response.get('exit_code', 0) != 0:
            return None
        return time_answer(data, time_event(answered), stdout)
    if answered:
        still_asking(data, event_day(time_event(answered)))
    if verb is None:
        return None
    if verb == 'meal-planned-drop':
        remember_drop_date(stdout)
    if response.get('interrupted') or response.get('exit_code', 0) != 0:
        return None
    if re.search(r'^(?:EXISTS|ERROR|REFUSED|SATIETY_ASK|NOT_PLANNED|REFERENCED|PLANNED_DROP_REFUSED)\b', stdout, re.M) \
            and 'MEAL_CARD_BEGIN' not in stdout:
        return None
    if any(mark in stderr for mark in ('Traceback', 'Error', 'error:', 'usage:')):
        return None
    mid, table = verb_row(verb, command, stdout)
    if mid is None:
        return None
    db = os.path.join(ROOT, 'database', 'kit_life.db')
    asking = verb == 'meal-add' and time_unanswered(stdout)
    try:
        day = read_row_date(db, table, mid, command, verb)
    except sqlite3.OperationalError:
        # The read failed even after retries: still owe the card. Stop re-reads the row.
        if queue_card(data, None, {'table': table, 'mid': mid, 'command': command, 'verb': verb,
                                   'asking': asking}):
            return HELD if asking else ('CARD_QUEUED by=code date=pending -- the Stop hook will deliver ONE final kit card after all writes. '
                    'Do NOT render, relay or send a card.')
        if asking:
            return HELD
        raise
    if not day:
        if verb == 'meal-planned-drop':
            return 'CARD_POSTED by=none reason=no-date -- the dropped row\'s date was not seen; run kit_life.sh meal-card <date> for that day and relay its card.'
        return None
    if asking:
        queue_card(data, day, hold=True)
        return HELD
    queued = queue_card(data, day)
    if queued == 'held':
        return HELD
    if queued:
        return ('CARD_QUEUED by=code date=%s -- the Stop hook will deliver ONE final kit card after all writes. '
                'Do NOT render, relay or send a card. Never ask satiety for a supplement or zero-kcal write; '
                'keep one pending SATIETY_ASK for the real meal after its last food item.') % day
    card = kit_block(stdout) if verb == 'meal-add' else None
    if not card:
        card = fetch_block(day)
    if not card:
        return 'CARD_POSTED by=none reason=no-kit-card -- retry meal-card-post.py with the original tool event after restoring the required kit meal-card command; no card was confirmed delivered.'
    if verb == 'meal-add':
        key = 'meal-card:%s:%s' % (day, mid)
    else:
        key = 'meal-card:%s:%s:%s:%s' % (
            verb, day, mid, hashlib.sha256(card.encode()).hexdigest()[:8])
    return send_once(key, relay_card(card))


def main():
    event = 'PostToolUse'
    try:
        data = json.load(sys.stdin)
        event = data.get('hook_event_name', event)
        context = post(data)
    except Exception as exc:
        context = 'MEAL_CARD_POST_FAILED %s: %s -- retry delivery; do not claim a card was sent.' % (type(exc).__name__, exc)
    if context:
        if event == 'Stop':
            print(json.dumps({'decision': 'block', 'reason': context}, ensure_ascii=False))
        else:
            print(json.dumps({'hookSpecificOutput': {'hookEventName': event,
                                                    'additionalContext': context}}, ensure_ascii=False))


if __name__ == '__main__':
    main()
