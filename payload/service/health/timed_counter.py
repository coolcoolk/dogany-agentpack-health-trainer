"""Timed post blocks on the existing in-place delivery rail, at hold cadence.

One receipt per run (both stretch sides share it). Segment deadlines are
persisted before delivery; recovery selects the current segment directly.
Boundary pushes have separate immutable receipts and never replay old phases.
The worker uses the same command/deadline pattern as the legacy interval rail.
"""
import fcntl
import math
import json
import os
import subprocess
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
CADENCE = 5  # existing session-post CADENCE_HOLD / set-arm hold cadence


def segments(b, row=None):
    import post_blocks as PB
    if row is not None:
        r = b['rows'][row]
        sides = ('right', 'left') if r.get('per_side') else ('hold',)
        return [{'label': r['display'] + (' ' + PB.t('health.post.side.' + side)
                                        if side != 'hold' else ''),
                 'kind': side, 'seconds': int(r.get('sec') or 0)} for side in sides]
    work, rest, rounds = (int(b.get(k) or 0) for k in ('work_sec', 'rest_sec', 'rounds'))
    if b['key'] in ('finisher', 'circuit') and work > 0 and rest >= 0 and rounds > 0:
        return [{'label': PB.t('health.post.phase.' + kind), 'kind': kind, 'seconds': sec}
                for _ in range(rounds) for kind, sec in (('work', work), ('rest', rest)) if sec > 0]
    return [{'label': b['name'], 'kind': 'hold', 'seconds': PB.block_seconds(b)}]


def arm(b, row=None, now=None, cadence=CADENCE):
    target = b['rows'][row] if row is not None else b
    at = time.time() if now is None else now
    timeline = segments(b, row)
    if not timeline or any(s['seconds'] <= 0 for s in timeline):
        raise ValueError('timed block needs positive segment durations')
    target['counter_kind'] = 'hold' if row is not None else 'cycle'
    if row is not None:
        import post_blocks as PB
        target['counter_next'] = (b['rows'][row + 1]['display'] if row + 1 < len(b['rows'])
                                  else PB.t('health.post.next_close'))
    target['counter_generation'] = uuid.uuid4().hex
    target['counter_started_at'] = at
    target['counter_cadence'] = cadence
    for segment in timeline:
        at += segment['seconds']
        segment['deadline_at'] = at
    target['timed_segments'] = timeline
    target['counter_phase'] = -1
    return target


def current(target, now=None):
    at = time.time() if now is None else now
    timeline = target['timed_segments']
    return next((i for i, s in enumerate(timeline) if at < s['deadline_at']), len(timeline))


def key(st, b, row=None):
    target = b['rows'][row] if row is not None else b
    return 'post-counter:%s:%s:%s:%s' % (st['session_id'], b['key'], row,
                                        target['counter_generation'])


def render(target, icon, now=None, stopped=None):
    import post_blocks as PB
    at = time.time() if now is None else now
    timeline = target['timed_segments']
    i = current(target, at)
    finished = i == len(timeline)
    s = timeline[min(i, len(timeline) - 1)]
    if target.get('counter_kind') == 'hold':
        from rest_surface import dots
        seconds = max(0, math.ceil(s['deadline_at'] - at)) if not finished else 0
        label = s['label']
        if stopped:
            label = (PB.t('health.post.btn.done') if stopped == 'done'
                     else PB.t('health.post.counter.' + stopped))
            seconds = 0
        elif finished:
            label = PB.t('health.post.btn.done')
        successor = (timeline[i + 1]['label'] if i + 1 < len(timeline)
                     else target.get('counter_next') or PB.t('health.post.next_close'))
        return '%s %s **%d:%02d**\n%s\n%s' % (icon, label, seconds // 60,
            seconds % 60, dots(seconds, s['seconds']), PB.t('health.hold.next', name=successor))
    if not is_interval(timeline):
        n = min(i + 1, len(timeline))
        seconds = max(0, math.ceil(s['deadline_at'] - at)) if not finished else 0
        label = PB.t('health.post.btn.done') if finished else s['label']
        return '%s %s **%d:%02d**\n%d/%d %s\n%s' % (
            icon, label, seconds // 60, seconds % 60, n, len(timeline),
            '\u25b0' * n + '\u25b1' * (len(timeline) - n),
            PB.t('health.post.counter.end'))
    return interval_card(target, icon, i, at)


def is_interval(timeline):
    """A work/rest interval run (finisher/circuit), not a hold or a cardio."""
    return any(segment.get('kind') in ('work', 'rest') for segment in timeline or ())


def _clock(seconds):
    return '%d:%02d' % (seconds // 60, seconds % 60)


def interval_card(target, icon, i, at):
    """Owner-approved interval quote card (LOCK3, owner 2026-11-01 approval):

        > <icon> <total word> m:ss / m:ss  10 dots (filled U+25CF = elapsed)
        > <fast label> <cells> U+25C4
        > <slow label> <cells>

    One row per segment kind, one cell per segment of that kind: done U+2588,
    current U+2593, left U+2592; the current kind's row ends with U+25C4.
    Both rows use the same glyph rule. No next-line.
    """
    import post_blocks as PB
    timeline = target['timed_segments']
    finished = i >= len(timeline)
    total = sum(segment['seconds'] for segment in timeline)
    elapsed = total if finished else max(0, min(total, int(at - target['counter_started_at'])))
    filled = min(10, int(math.ceil(10.0 * elapsed / total))) if elapsed else 0
    rows = []
    for kind in ('work', 'rest'):
        positions = [n for n, segment in enumerate(timeline) if segment['kind'] == kind]
        if not positions:
            continue
        cells = ''.join('\u2588' if n < i else '\u2593' if n == i else '\u2592'
                        for n in positions)
        marker = ' \u25c4' if i in positions else ''
        rows.append('> %s %s%s' % (timeline[positions[0]]['label'], cells, marker))
    head = '> %s %s %s / %s %s' % (icon, PB.t('health.post.interval.total'),
                                   _clock(elapsed), _clock(total),
                                   '\u25cf' * filled + '\u25cb' * (10 - filled))
    return '\n'.join([head] + rows)


def segment_render(target, index, now=None, complete=False):
    """The separate per-segment dot timer, edited in place at hold cadence.

    Running it is the owner-locked rest bar (rest_surface.dots, DGN-780) with
    the segment label in place of the rest word; finished it reads
    health.post.interval.segment_done (e.g. the fast label, 20 sec, done).
    """
    import post_blocks as PB
    from rest_surface import dots
    segment = target['timed_segments'][index]
    if complete:
        return PB.t('health.post.interval.segment_done', label=segment['label'],
                    sec=segment['seconds'])
    at = time.time() if now is None else now
    seconds = max(0, math.ceil(segment['deadline_at'] - at))
    return PB.t('health.post.interval.segment_running', label=segment['label'],
                remaining=_clock(seconds), dots=dots(seconds, segment['seconds']))


def segment_key(index):
    return 'segment:%d' % index


def sender():
    return os.environ.get('WARG_PUSH') or os.path.join(HERE, '..', '..', 'routines', 'push.sh')


def record_defect(surface, detail):
    import post_blocks as PB
    path = os.path.join(PB.state_dir(), '.post-blocks', 'counter-defects.jsonl')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'a', encoding='utf-8') as fh:
        fh.write(json.dumps(dict(at=time.time(), surface=surface, detail=detail)) + '\n')


def deliver(st, b, row, body, suffix=None):
    import inplace_delivery as D
    import post_blocks as PB
    surface = key(st, b, row) + (':' + suffix if suffix else '')
    # The counter cannot fall back to a new send on every tick on old bridges.
    if suffix is None and not D.can_edit(sender()):
        record_defect(surface, 'no_edit_capability')
        return False, 'no_edit_capability'
    # LOCK3 per-segment timers are edited in place too. Without edit support a
    # segment is announced once (its first send); later ticks and its done edit
    # must not stack a new message per tick.
    if (suffix and suffix.startswith('segment:')
            and D.read_record(PB.state_dir(), surface) and not D.can_edit(sender())):
        record_defect(surface, 'no_edit_capability')
        return True, 'no_edit_capability'
    ok, detail, _ = D.deliver(surface, body, sender(), PB.state_dir(), buttons=[])
    if not ok:
        record_defect(surface, detail)
    return ok, detail


def schedule(st, b, row, a, out):
    target = b['rows'][row] if row is not None else b
    cadence = target.get('counter_cadence', CADENCE)
    if a.dry_run or os.environ.get('POST_NO_SPAWN'):
        out.append('POST_COUNTER_AUTO armed=dry cadence=%ds' % cadence)
        return
    argv = [sys.executable, os.path.abspath(__file__), str(st['session_id']),
            b['key'], target['counter_generation'], '--db', a.db]
    if row is not None:
        argv += ['--row', str(row)]
    if a.code:
        argv += ['--code', a.code]
    if a.program:
        argv += ['--program', a.program]
    if a.kit:
        argv += ['--kit', a.kit]
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        out.append('POST_COUNTER_AUTO armed=yes cadence=%ds' % cadence)
    except OSError as exc:
        record_defect(key(st, b, row), 'scheduler: ' + str(exc))
        out.append('POST_COUNTER_AUTO armed=no defect=%s' % exc)


def worker(argv):
    import post_blocks as PB
    sid, block, generation = int(argv[0]), argv[1], argv[2]
    row = int(argv[argv.index('--row') + 1]) if '--row' in argv else None
    directory = os.path.join(PB.state_dir(), '.post-blocks')
    os.makedirs(directory, exist_ok=True)
    # Recovery/start retries may request the same worker. Only one follows a run.
    with open(os.path.join(directory, generation + '.worker.lock'), 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        failures = 0
        while True:
            st = PB.read(sid)
            b = PB.block(st, block) if st else None
            if b is None or b.get('status') in PB.FINAL:
                return 0
            target = b['rows'][row] if row is not None else b
            if (target.get('status') != PB.ST_ACTIVE
                    or target.get('counter_generation') != generation
                    or target.get('waiting_side')):
                return 0
            cadence = target.get('counter_cadence', CADENCE)
            at = time.time()
            i = current(target, at)
            end = target['timed_segments'][min(i, len(target['timed_segments']) - 1)]['deadline_at']
            # Re-anchor to the absolute deadline after each delivery, so slow
            # edits do not add latency to every subsequent segment.
            remaining = end - at
            delay = max(0, remaining - max(0, (math.ceil(remaining / cadence - 1e-9) - 1) * cadence))
            if delay:
                time.sleep(min(delay, cadence))
            cmd = [sys.executable, os.path.join(HERE, 'session-post'), 'tick', str(sid),
                   block, '--generation', generation] + argv[3:]
            try:
                result = subprocess.run(cmd, capture_output=True, timeout=180)
                rc = result.returncode
                tail = (result.stdout or b'')[-400:].decode('utf-8', 'replace')
            except (OSError, subprocess.TimeoutExpired):
                rc, tail = 2, 'tick did not run'
            if rc:
                failures += 1
                if failures >= 3:
                    record_defect(key(st, b, row), 'worker stopped after three failed ticks rc=%s: %s' % (rc, tail))
                    return rc
                time.sleep(CADENCE)
            else:
                failures = 0


if __name__ == '__main__':
    raise SystemExit(worker(sys.argv[1:]))
