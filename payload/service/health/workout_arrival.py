"""One recent HealthKit arrival notice, followed by the kit's current card.

Pack-owned delivery using the existing strict sender and meal-card relay.
The ingest lock serializes receipts; a failed delivery remains retryable on
the next callback/pass. Suppressed imports never create a pending notice.
"""
import glob
import importlib.util
import json
import os
import sqlite3
import subprocess
import time

import inplace_delivery
from session_history import has_v2, v2_lifecycle


def quiet(now, window):
    start, end = window.split('-')
    def minutes(value):
        hour, minute = map(int, value.split(':'))
        if not (0 <= hour < 24 and 0 <= minute < 60):
            raise ValueError('invalid quiet window')
        return hour * 60 + minute
    lo, hi = minutes(start), minutes(end)
    at = now.hour * 60 + now.minute
    return lo <= at < hi if lo <= hi else at >= lo or at < hi


def session_open(hk, now):
    conn = hk.ro(hk.kit_db())
    try:
        if has_v2(conn) and conn.execute(
                "SELECT 1 FROM workouts WHERE session_version=2 AND phase!='closed' LIMIT 1").fetchone():
            return True
        def marker(name):
            try:
                with open(os.path.join(hk.state_dir(), name)) as fh:
                    return int(fh.read().strip())
            except (OSError, ValueError):
                return None
        sid = marker('.active-session')
        if sid is not None:
            canonical = v2_lifecycle(conn, sid)
            if canonical is not None:
                return canonical['is_open']
        return (sid is not None and sid != marker('.session-closed')
                and conn.execute('SELECT 1 FROM workouts WHERE id=?', (sid,)).fetchone() is not None)
    finally:
        conn.close()


def meal_hook(hk):
    # Installed shape first; pack shape supports the isolated engine suites.
    path = os.path.join(hk.PROJECT_ROOT, 'routines', 'bundle', 'meal-card-post.py')
    if not os.path.isfile(path):
        path = os.path.join(hk.HERE, '..', '..', 'routines', 'bundle', 'meal-card-post.py')
    spec = importlib.util.spec_from_file_location('hk_meal_card', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def notify(hk, kit, ev, action, fields, now, hold=False):
    if kit.dry or fields is None:
        return
    age = (now - fields['end']).total_seconds()
    config = hk.read_conf(hk.agent_conf_path())
    window = hk.conf().get('HK_ARRIVAL_QUIET') or config.get('RETRO_SLOT_QUIET', '23:00-05:00')
    if not 0 <= age <= 6 * 3600 or quiet(now.astimezone(hk.tz()), window) or session_open(hk, now):
        return
    key = 'hk-arrival:' + hk.payload_hash(str(ev['id']))
    path = os.path.join(hk.state_dir(), '.' + key.replace(':', '-') + '.json')
    try:
        with open(path) as fh:
            receipt = json.load(fh)
    except FileNotFoundError:
        if action not in ('new', 'filled', 'attached', 'merged', 'reclaimed'):
            return  # SAME/CHANGED imports never originate a notice
        name = fields['cat'] if fields['strength'] else fields['sub']
        values = name
        if fields['minutes'] is not None:
            values += ' %d분' % round(fields['minutes'])
        if fields['kcal'] is not None:
            values += ' · %dkcal' % round(fields['kcal'])
        text = ('⌚ 워치에서 %s 받았어요' % values if action in ('new', 'reclaimed')
                else '⌚ 워치 기록이 와서 %s로 맞췄어요' % values)
        receipt = {'text': text, 'day': hk.local_date(now), 'notice': False, 'card': False}
    if receipt['card']:
        return

    def save():
        os.makedirs(hk.state_dir(), exist_ok=True)
        temp = path + '.tmp'
        with open(temp, 'w') as fh:
            json.dump(receipt, fh, ensure_ascii=False)
        os.replace(temp, path)

    save()
    if hold:
        return  # the receipt is owed; a later pass delivers it
    push = os.environ.get('WARG_PUSH') or os.path.join(hk.PROJECT_ROOT, 'routines', 'push.sh')
    if not receipt['notice']:
        # A sender acknowledgment recorded before a process interruption is
        # sufficient evidence; do not send a second copy on the retry.
        record = inplace_delivery.read_record(hk.state_dir(), key)
        ok = record is not None
        detail = 'recorded'
        if not ok:
            ok, detail, _ = inplace_delivery.deliver(key, receipt['text'], push, hk.state_dir())
        if not ok:
            kit.log('NOTE workout arrival pending: ' + detail)
            return
        receipt['notice'] = True
        save()
    card_key = key + ':card'
    ok = inplace_delivery.read_record(hk.state_dir(), card_key) is not None
    detail = 'recorded'
    if not ok:
        ok, detail = meal_hook(hk).external_card(receipt['day'], card_key)
    if ok:
        receipt['card'] = True
        save()
    else:
        kit.log('NOTE workout arrival card pending: ' + detail)


def close_card_waits(hk, wid):
    """A close card is waiting for this session's watch data (AHLT-116): the
    card is edited, so no notice -- from whichever pass brings it in."""
    try:
        path = os.path.join(hk.state_dir(), '.watch-settle-%d.json' % int(wid))
        return time.time() - os.path.getmtime(path) < 3 * 24 * 3600
    except (OSError, ValueError, TypeError):
        return False


def any_close_card_waits(hk):
    return bool(glob.glob(os.path.join(glob.escape(hk.state_dir()), '.watch-settle-*.json')))


def ingest(hk, kit, ev, amap, floor, now, later=None):
    """`later` (a list) collects the notice instead of raising it now."""
    action, wid = hk.ingest_workout(kit, ev, amap, floor)

    def raise_notice(hold=False):
        try:
            notify(hk, kit, ev, action, hk.workout_fields(ev, amap), now, hold)
        except (OSError, ValueError, sqlite3.Error, RuntimeError, subprocess.SubprocessError) as exc:
            kit.log('NOTE workout arrival pending: %s' % exc)

    if wid is not None and not close_card_waits(hk, wid):
        if later is None:
            raise_notice()
        else:
            later.append(raise_notice)
    return action, wid
