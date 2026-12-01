#!/usr/bin/env python3
"""PostToolUse: post the kit's own meal card after a meal or workout write, by code.

The card is the kit's `MEAL_CARD_BEGIN..MEAL_CARD_END` block, delivered verbatim
inside the code fence required by MEAL_CARD_RELAY, just like the life agent. The framework
push sanitizer owns the Telegram HTML rendering (never re-rendered here).
meal-add carries it on stdout; meal-upd,
meal-planned-confirm, meal-planned-drop and workout-add do not, so for them
the hook asks `kit_life.sh meal-card
<date>` for the same block. Each verb is keyed on the date of the row it wrote.
Session-scoped writes queue until Stop, which fetches the final card once.
A durable receipt under health state deduplicates hook retries. Delivery failure
requests a retry and never marks the card posted. The framework's older render
order is superseded by the CARD_POSTED context on success.
"""
import sys
sys.dont_write_bytecode = True
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
import uuid

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.join(ROOT, 'service', 'health'))

VERBS = ('meal-add', 'meal-upd', 'meal-planned-confirm', 'meal-planned-drop', 'workout-add')
DONE = ' -- do NOT render, relay or send another card. Keep the remaining SATIETY_ASK / ASK_OPTIONS question and buttons; otherwise one short confirmation only.'


def kit_block(text):
    """The card lines between MEAL_CARD_BEGIN and MEAL_CARD_END, or None."""
    m = re.search(r'^MEAL_CARD_BEGIN\n(.*?)\n?^MEAL_CARD_END\s*$', text or '', re.M | re.S)
    return m.group(1) if m and m.group(1).strip() else None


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
            # Preserve a failed prior delivery (dates or unread rows) so a new prompt cannot erase it.
            if not turn['days'] and not turn.get('pending'):
                save_turn(path, {'id': uuid.uuid4().hex, 'days': [], 'done': [], 'writes': []})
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
                if day and day not in turn['days']:
                    turn['days'].append(day)
                save_turn(path, turn)
        for day in list(turn['days']):
            card = fetch_block(day)
            if not card:
                return 'Meal card unavailable; retry at Stop.'
            key = 'meal-card:turn:%s:%s' % (turn['id'], day)
            push = os.environ.get('WARG_PUSH') or os.path.join(ROOT, 'routines', 'push.sh')
            ok, detail, _ = inplace_delivery.deliver(key, relay_card(card), push, state_dir())
            if not ok:
                return 'Meal card delivery failed (%s); retry at Stop.' % detail
            turn['days'].remove(day)
            turn['done'].append(day)
            save_turn(path, turn)
    return None


def queue_card(data, day, pending=None):
    """Queue a date, or (day None) a pending row Stop resolves to its date."""
    path = turn_path(data)
    if path is None:
        return False  # standalone legacy event: retain its receipt contract
    with open(path + '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        turn = read_turn(path)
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
        elif day not in turn['days']:
            turn['days'].append(day)
        save_turn(path, turn)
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
    found = re.search(r'(?:^|\s)(%s)(?:\s|$)' % '|'.join(VERBS), command)
    if not found:
        return None
    verb = found.group(1)
    response = data.get('tool_response') or {}
    stdout = response.get('stdout') or ''
    stderr = response.get('stderr') or ''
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
    import inplace_delivery
    db = os.path.join(ROOT, 'database', 'kit_life.db')
    try:
        day = read_row_date(db, table, mid, command, verb)
    except sqlite3.OperationalError:
        # The read failed even after retries: still owe the card. Stop re-reads the row.
        if queue_card(data, None, {'table': table, 'mid': mid, 'command': command, 'verb': verb}):
            return ('CARD_QUEUED by=code date=pending -- the Stop hook will deliver ONE final kit card after all writes. '
                    'Do NOT render, relay or send a card.')
        raise
    if not day:
        if verb == 'meal-planned-drop':
            return 'CARD_POSTED by=none reason=no-date -- the dropped row\'s date was not seen; run kit_life.sh meal-card <date> for that day and relay its card.'
        return None
    if queue_card(data, day):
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
    state = state_dir()
    receipt = os.path.join(state, '.meal-card-' + hashlib.sha256(key.encode()).hexdigest() + '.json')
    with open(receipt + '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if os.path.isfile(receipt):
            return 'CARD_POSTED by=code key=%s detail=already-posted%s' % (key, DONE)
        push = os.environ.get('WARG_PUSH') or os.path.join(ROOT, 'routines', 'push.sh')
        ok, detail, mid_sent = inplace_delivery.deliver(key, relay_card(card), push, state)
        if ok:
            with open(receipt, 'w') as fh:
                json.dump({'key': key, 'message_id': mid_sent}, fh)
            return 'CARD_POSTED by=code key=%s detail=%s%s' % (key, detail, DONE)
        return 'CARD_POSTED by=none reason=%s -- retry meal-card-post.py with the original tool event; no card was confirmed delivered.' % detail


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
