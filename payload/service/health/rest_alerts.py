"""Durable set-time rest fallback, independent of flow and program rows.

Every actual working-set write establishes an alert before screen delivery.
A flow receipt settles that alert; the fallback worker covers missing ledgers
and failed posts. The newest actual set cancels the older rest.
"""
import contextlib
import datetime
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def path(sid):
    import emit
    return os.path.join(emit._state_dir(), '.rest-alerts', '%s.json' % int(sid))


@contextlib.contextmanager
def lock(sid):
    p = path(sid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + '.lock', 'a') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def read(sid):
    try:
        with open(path(sid)) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def write(sid, rec):
    p = path(sid)
    with open(p + '.tmp', 'w') as fh:
        json.dump(rec, fh, ensure_ascii=False)
    os.replace(p + '.tmp', p)


def arm(db, program, sid, name, seq):
    import flow_adapter as A
    import emit
    import session_flow as F
    if int(seq) < 1:
        return None
    with sqlite3.connect(db) as conn:
        row = conn.execute('SELECT recorded_at, set_kind, reps, weight_kg FROM workout_sets '
            'WHERE session_id=? AND exercise_name=? AND set_seq=?', (sid, name, seq)).fetchone()
    if not row or row[1] != 'working' or not row[0]:
        return None
    started = datetime.datetime.fromisoformat(row[0].replace('Z', '+00:00')).timestamp()
    identity = [name, int(seq), row[0]]
    with lock(sid):
        rec = read(sid)
        if not rec or rec['identity'] != identity:
            ent, ex = {}, {}
            try:
                rx = A._script('rx-calc')
                prog = rx.load_yaml(program)
                ex = next((ex for day in prog.get('days', {}).values()
                           for ex in day.get('exercises', []) if ex.get('name') == name), {})
                ent = A.lift_entry(db, program, dict(ex, name=name), rx=rx, sid=sid)
            except Exception:
                pass
            from rest import prescribed_seconds
            rest = prescribed_seconds(sid, name, ent.get('rest_sec') or F.DEFAULT_REST_SEC)
            rec = dict(identity=identity, db=db, program=program, sid=int(sid), name=name,
                seq=int(seq), started=started, due_at=started+rest, rest_sec=rest,
                reps=int(ent.get('reps') if ex else row[2]), kg=row[3], status='pending', armed=False)
            write(sid, rec)
        if rec['status'] != 'pending' or rec.get('armed'):
            return rec
        if os.environ.get('WARG_FLOW_REST_SPAWN', '1') == '0':
            return rec
        cmd = [sys.executable, os.path.abspath(__file__), str(sid)]
        try:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            rec['armed'] = True
        except OSError as exc:
            import inplace_delivery as D
            D.record_defect(emit._state_dir(), 'rest:%s' % sid, 'rest_arm_failed:%s' % exc)
        write(sid, rec)
        return rec


def flow_delivered(sid, frame):
    """A confirmed rest-end flow frame settles the same universal alert."""
    import session_flow as F
    st = F.load(sid)
    if (not st or not (st.get('rest') or {}).get('spoke') or frame.get('timer')
            or not frame.get('card') or st.get('state') != F.S4):
        return
    with lock(sid):
        rec = read(sid)
        if (rec and rec.get('name') == st.get('lift')
                and abs(rec['started'] - st['rest']['started']) < 1):
            rec['status'] = 'delivered'
            write(sid, rec)


def fire(sid, now=None):
    import emit
    import inplace_delivery as D
    import session_flow as F
    import rest
    now = time.time() if now is None else now
    with lock(sid):
        rec = read(sid)
        if not rec or rec['status'] != 'pending' or now < rec['due_at']:
            return False
        with sqlite3.connect(rec['db']) as conn:
            latest = conn.execute("SELECT exercise_name,set_seq,recorded_at FROM workout_sets "
                "WHERE session_id=? AND set_kind='working' AND set_seq>=1 "
                "ORDER BY recorded_at DESC,id DESC LIMIT 1", (sid,)).fetchone()
        if list(latest or []) != rec['identity']:
            rec['status'] = 'cancelled'; write(sid, rec); return False
        try:
            with open(os.path.join(emit._state_dir(), '.session-closed')) as fh:
                closed = fh.read().strip() == str(sid)
        except OSError:
            closed = False
        if closed:
            rec['status'] = 'cancelled'; write(sid, rec); return False
        st = F.load(sid)
        if st and (st.get('lift') != rec['name'] or rec['name'] in st['closed']
                   or st['state'] in (F.S6, F.S7, F.S8)):
            rec['status'] = 'cancelled'; write(sid, rec); return False
        if st:
            # Cache the frame for delivery retry: fire() marks the ledger rest
            # spoken, while the delivery receipt remains independently pending.
            frame = rec.get('frame')
            if frame is None:
                frame = F.locked_step(sid, 'rest_done', {}, now=now)
                rec['frame'] = frame
                write(sid, rec)
            if not frame.get('card'):
                return False
            body, buttons = '\n'.join(frame['card']), frame['keyboard']
        else:
            from rep_targets import button_window
            body = rest.done_text(now-rec['started'], rec['rest_sec'])
            buttons = [[dict(text=('● ' if n == rec['reps'] else '')
                            + F._t('health.flow.btn.reps', n=n), callback_data='opt:%d' % n)
                        for n in button_window(rec['reps'])]]
            key = 'card:%s:rest-alert:%s:%s:%s' % (sid, rec['name'], rec['seq'], rec['identity'][2])
            import rest_surface
            with rest_surface.lock(sid, emit._state_dir()):
                ok, detail, _cleanup = rest_surface.complete(
                    sid, body, buttons, emit._push_bin(), emit._state_dir(), key)
            if ok:
                rec['status'] = 'delivered'
            else:
                D.record_defect(emit._state_dir(), key, detail)
            write(sid, rec)
            return ok
    # Flow completion uses the same poster as every other frame, including rest
    # retirement. Release the alert lock first: emit settles it through
    # flow_delivered, which takes this lock itself.
    key = 'card:%s:rest-alert:%s:%s:%s' % (sid, rec['name'], rec['seq'], rec['identity'][2])
    receipt = emit.post(frame, sid)
    ok, detail = receipt['posted'], receipt.get('card', 'failed')
    with lock(sid):
        current = read(sid)
        if not current or current['identity'] != rec['identity']:
            return False
        if ok:
            current['status'] = 'delivered'
        else:
            D.record_defect(emit._state_dir(), key, detail)
        write(sid, current)
        return ok


def worker(sid):
    while True:
        rec = read(sid)
        if not rec or rec['status'] != 'pending':
            return 0
        delay = rec['due_at'] - time.time()
        if delay > 0:
            import rest_surface
            rest_surface.tick(sid)
            time.sleep(min(delay, 5))
            continue
        for _ in range(3):
            if fire(sid):
                return 0
            rec = read(sid)
            if not rec or rec['status'] != 'pending':
                return 0
            time.sleep(1)
        rec['armed'] = False
        with lock(sid):
            current = read(sid)
            if current and current['identity'] == rec['identity']:
                current['armed'] = False
                write(sid, current)
        return 2


if __name__ == '__main__':
    from legacy_retirement import refuse_retired
    refuse_retired(__file__)
    raise SystemExit(worker(int(sys.argv[1])))
