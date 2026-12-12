"""Second-resolution interval deadlines using the cooking timer's push rail.

One worker follows absolute phase boundaries. session-post serializes each due
operation with owner taps. A late wake sends the current phase, never a burst
of expired instructions. Every phase has its own confirmed delivery key.
"""
import datetime
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def phases(b):
    work, rest, rounds = (int(b.get(k) or 0) for k in ('work_sec', 'rest_sec', 'rounds'))
    if work <= 0 or rest < 0 or rounds <= 0:
        return []
    import post_blocks as PB
    result, offset = [], 0
    total = rounds * (2 if rest else 1)
    for n in range(1, rounds + 1):
        result.append((offset, '%s %d/%d' % (PB.t('health.post.phase.work'), len(result) + 1, total)))
        offset += work
        if rest:
            result.append((offset, '%s %d/%d' % (PB.t('health.post.phase.rest'), len(result) + 1, total)))
            offset += rest
    result.append((offset, None))
    return result


def epoch(stamp):
    return datetime.datetime.fromisoformat(stamp).timestamp()


def due(b, now):
    timeline = phases(b)
    if not timeline or not b.get('started_at'):
        return None
    elapsed = now - epoch(b['started_at'])
    eligible = [i for i, (at, _) in enumerate(timeline) if at <= elapsed]
    return max(eligible) if eligible else None


def push(st, b, index):
    import inplace_delivery as D
    import post_blocks as PB
    timeline = phases(b)
    body = timeline[index][1] or (PB.t('health.post.btn.done') + ' ' + b['name'])
    key = 'interval:%s:%s:%s:%s' % (st['session_id'], b['key'], b['started_at'], index)
    sender = os.environ.get('WARG_PUSH') or os.path.join(HERE, '..', '..', 'routines', 'push.sh')
    # A unique immutable phase key makes re-fired due events idempotent.
    ok, detail, _mid = D.deliver(key, body, sender, PB.state_dir(), buttons=[])
    if not ok:
        D.record_defect(PB.state_dir(), key, detail)
    return ok


def schedule(st, b, a, out):
    if not phases(b):
        return
    if a.dry_run or os.environ.get('POST_NO_SPAWN'):
        out.append('POST_PHASE_AUTO armed=dry cadence=%ds' % int(b['work_sec']))
        return
    argv = [sys.executable, os.path.abspath(__file__), str(st['session_id']), b['key'],
            b['started_at'], '--db', a.db, '--program', a.program]
    if a.code:
        argv += ['--code', a.code]
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        out.append('POST_PHASE_AUTO armed=yes')
    except OSError as exc:
        import inplace_delivery as D
        import post_blocks as PB
        D.record_defect(PB.state_dir(), 'interval:%s' % st['session_id'], str(exc))
        out.append('POST_PHASE_AUTO armed=no defect=scheduler')


def worker(argv):
    import post_blocks as PB
    sid, key, generation = int(argv[0]), argv[1], argv[2]
    failures = 0
    while True:
        st = PB.read(sid)
        b = PB.block(st, key) if st else None
        if not b or b.get('status') != PB.ST_ACTIVE or b.get('started_at') != generation:
            return 0
        if b.get('timed_segments'):
            return 0
        timeline = phases(b)
        nxt = int(b.get('phase_index', -1)) + 1
        if nxt >= len(timeline):
            return 0
        delay = epoch(generation) + timeline[nxt][0] - time.time()
        if delay > 0:
            time.sleep(min(delay, 30))
            continue
        cmd = [sys.executable, os.path.join(HERE, 'session-post'), 'phase', str(sid), key,
               '--generation', generation] + argv[3:]
        p = subprocess.run(cmd, capture_output=True, timeout=60)
        if p.returncode:
            failures += 1
            if failures >= 3:
                return p.returncode
            time.sleep(1)
        else:
            failures = 0


if __name__ == '__main__':
    raise SystemExit(worker(sys.argv[1:]))
