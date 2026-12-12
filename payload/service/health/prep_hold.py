"""One prep hold per start, using the rest dots and an absolute deadline.

Completion records the saved prep argv and releases the next card. Stale
workers cannot record a later drill or restore its keyboard.
"""
import json
import math
import os
import subprocess
import sys
import time
import uuid


def start(sid):
    import session_flow as F
    import emit
    import inplace_delivery as D
    with F._Lock(sid):
        st = F.load(sid)
        p = (st or {}).get('prep')
        if not p or '--hold-sec' not in p['argv']:
            return 0
        if not p.get('timer'):
            seconds = int(p['argv'][p['argv'].index('--hold-sec') + 1])
            if seconds <= 0:
                return 2
            p['timer'] = dict(seconds=seconds, due_at=time.time()+seconds,
                              generation=uuid.uuid4().hex)
            F.save(sid, st)
        timer = p['timer']
        key = D.surface_key('card', sid)
        rec = D.read_record(emit._state_dir(), key)
        if rec:
            # This handler consumes its own start button. Retirement preserves
            # the card body and clears markup without trying to restore the
            # action rail that the in-flight commit fence correctly blocks.
            ok, _, _ = D.retire(key, emit._push_bin(), emit._state_dir())
            if not ok:
                return 2
    rc = tick(sid, timer['generation'])
    if rc:
        return rc
    if not os.environ.get('POST_NO_SPAWN'):
        subprocess.Popen([sys.executable, os.path.abspath(__file__), str(sid), timer['generation']],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
    return 0


def next_name(st, p):
    import flow_adapter as A
    import session_flow as F
    from free_session import effective_path
    env = st.get('env') or {}
    name = p.get('lift') or st.get('lift')
    ent = st['plan'].get(name) or {}
    if env.get('db') and env.get('program') and ent.get('slot'):
        table, rx = A._script('set-table'), A._script('rx-calc')
        drills = table.live_prep_drills(rx,
            effective_path(env['program'], env['db'], int(st['sid'])),
            st.get('split'), ent['slot'], env['db'], st['sid'])
        ordered = table.prep_plan_ordered(drills)
        current = next((i for i,(seq,d) in enumerate(ordered) if seq == p['seq']), None)
        if current is not None and current + 1 < len(ordered):
            return ordered[current+1][1]['display']
    return F._disp(st, name) if name else ''


def tick(sid, generation=None):
    import session_flow as F
    import flow_adapter as A
    import emit
    import inplace_delivery as D
    from rest_surface import dots
    from rest import fmt_sec
    with F._Lock(sid):
        st = F.load(sid)
        p = (st or {}).get('prep') or {}
        timer = p.get('timer') or {}
        if (not timer or st['state'] != F.S2 or
                (generation and generation != timer['generation'])):
            return 0
        left = max(0, math.ceil(timer['due_at'] - time.time()))
        # The drill's own title; no cycle/round counter for a single hold.
        title = (p.get('card') or [''])[0]
        body = '%s %s %s\n%s' % (title, fmt_sec(left), dots(left, timer['seconds']),
            F._t('health.hold.next', name=next_name(st, p)))
        ok, _, _ = D.deliver('prep-hold:%s:%s' % (sid, timer['generation']),
            body, emit._push_bin(), emit._state_dir(), buttons=[])
        if not ok:
            return 2
        completed = left == 0
    if completed:
        # set-add takes the same flow-version gate as the ordinary done tap.
        result = A._run_prep(sid, st, '')
        if result.returncode:
            print('FLOW_REFUSED code=prep_hold_record_failed')
        return result.returncode
    return 0


def worker(sid, generation):
    import session_flow as F
    import fcntl
    path = os.path.join(F.flow_dir(), 'hold-' + generation + '.lock')
    with open(path, 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        while True:
            st = F.load(sid) or {}
            timer = (st.get('prep') or {}).get('timer') or {}
            if st.get('state') != F.S2 or timer.get('generation') != generation:
                return 0
            left = max(0, timer['due_at'] - time.time())
            if left:
                time.sleep(min(5, left))
            rc = tick(sid, generation)
            if rc or not left:
                return rc


if __name__ == '__main__':
    raise SystemExit(worker(*sys.argv[1:]))
