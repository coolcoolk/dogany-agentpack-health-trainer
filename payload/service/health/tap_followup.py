"""Durable, ordered derived work after a tap releases the bridge session lock.

Only the pin and its estimate are derived here. Set rows, execution receipts,
load decisions, flow state, table and live keyboard still commit in the tap.
Rendering holds no flow lock. Publication compares the whole committed state
and session birth under that lock, so a newer tap/undo/reused id wins.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

_jobs = ContextVar('tap_followup_jobs', default=None)


@contextmanager
def collect():
    jobs = []
    token = _jobs.set(jobs)
    try:
        yield jobs
    finally:
        _jobs.reset(token)


def active():
    return _jobs.get() is not None


def defer_pin(lift):
    jobs = _jobs.get()
    if jobs is None:
        return False
    if lift not in jobs:
        jobs.append(lift)
    return True


def _digest(state):
    # Input receipts do not change the pin projection. Text appends its
    # outcome after the committing tap has queued the derived work.
    projection_state = {k: v for k, v in state.items() if k != 'owner_inputs'}
    return hashlib.sha256(json.dumps(projection_state, sort_keys=True).encode()).hexdigest()


def _base(sid):
    import session_flow as F
    return Path(F._path(sid)).with_suffix('')


@contextmanager
def _queue_lock(sid):
    path = str(_base(sid)) + '.followup-queue.lock'
    with open(path, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _write(path, data):
    tmp = Path(str(path) + '.tmp-' + uuid.uuid4().hex)
    with tmp.open('w') as out:
        json.dump(data, out, ensure_ascii=False)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def enqueue(sid, lifts, spawn=True):
    import session_flow as F
    # Capture AFTER commit/delivery bookkeeping; enqueue before handler exit.
    with F._Lock(sid):
        state = F.load(sid)
        if not state or state.get('state') == F.S8:
            return
        with _queue_lock(sid):
            pending = []
            wanted = list(lifts)
            base = _base(sid)
            for held in base.parent.glob(base.name + '.followup-*.json'):
                prior = json.loads(held.read_text())
                if prior.get('identity') == state.get('_session_identity'):
                    wanted.extend(prior['lifts'])
                    pending.append(prior)
            if not wanted:
                return
            # One lineup pin covers all lifts. Publish its latest active lift
            # once, rather than replaying old highlight choices or holding the
            # flow lock for a backlog of lease calls.
            wanted = [state.get('lift') or wanted[-1]]
            job = dict(sid=str(sid), version=state['version'], digest=_digest(state),
                       identity=state.get('_session_identity'), lifts=wanted,
                       env=state.get('env') or {})
            if not any(row['digest'] == job['digest'] and row['lifts'] == wanted
                       for row in pending):
                path = Path(str(base) + '.followup-%012d-%s.json' %
                            (state['version'], uuid.uuid4().hex))
                _write(path, job)
            if spawn and os.environ.get('WARG_TAP_FOLLOWUP_SPAWN', '1') != '0':
                # No inherited pipes: the bridge can observe parent exit.
                try:
                    subprocess.Popen([sys.executable, '-B', os.path.abspath(__file__), str(sid)],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
                except OSError:
                    print('FLOW_FOLLOWUP_PENDING spawn_failed', file=sys.stderr)


def _current(job):
    import session_flow as F
    state = F.load(job['sid'])
    return (state and state['version'] == job['version']
            and state.get('_session_identity') == job['identity']
            and _digest(state) == job['digest'])


def apply(job):
    """Compute without a lock; reject stale work both before and at publish."""
    import flow_adapter as A
    import session_flow as F
    import request_cache
    if not _current(job):
        return 'superseded'
    env = job['env']
    module = A._script('exercise-enter')
    import pin_order
    import post_blocks
    pin_dir = post_blocks.state_dir()
    token = pin_order.begin(pin_dir)    # AHLT-114: the render that starts last publishes last
    writes = {}
    cards = []
    # A worker can process several versions, but reads never cross a job.
    @request_cache.scoped
    def render():
        from free_session import effective_path
        program = effective_path(env['program'], env['db'], int(job['sid']))
        for lift in job['lifts']:
            cards.append(module.render_refresh_card(env['db'], program, int(job['sid']),
                                                     lift, deferred_writes=writes))
    render()
    with F._Lock(job['sid']):
        if not _current(job):
            return 'superseded'
        # This is the existing local pin-lease CLI, not Telegram transport.
        # Keep publication and its version check together. No ledger is saved.
        prior_timeout = module.PIN_CALL_TIMEOUT
        try:
            module.PIN_CALL_TIMEOUT = 0.2
            for lines in cards:
                if pin_order.publish(pin_dir, token, lambda: module.write_dashboard_card(
                        lines, session_id=int(job['sid']))) == pin_order.FAILED:
                    raise RuntimeError('pin publication failed')
        finally:
            module.PIN_CALL_TIMEOUT = prior_timeout
        for name, body in writes.items():
            path = Path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = Path(str(path) + '.tmp-' + uuid.uuid4().hex)
            temp.write_text(body)
            os.replace(temp, path)
    return 'applied'


def drain(sid):
    """Single flight, version order, with enqueue/exit handoff under one lock."""
    base = _base(sid)
    with open(str(base) + '.followup-run.lock', 'a') as flight:
        try:
            fcntl.flock(flight, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        retries = {}
        try:
            while True:
                with _queue_lock(sid):
                    pending = sorted(base.parent.glob(base.name + '.followup-*.json'))
                    if not pending:
                        # Unlock before an enqueuer can launch our replacement.
                        fcntl.flock(flight, fcntl.LOCK_UN)
                        return 0
                    path = pending[0]
                    job = json.loads(path.read_text())
                started = time.monotonic()
                try:
                    outcome = apply(job)
                    if outcome == 'superseded':
                        import session_flow as F
                        fresh = F.load(sid)
                        if fresh and fresh.get('_session_identity') == job['identity']:
                            enqueue(sid, job['lifts'], spawn=False)
                except Exception as exc:
                    # Retry outside the flow lock; a busy local lease store
                    # must not turn a pin refresh into a long tap-lock wait.
                    retries[str(path)] = retries.get(str(path), 0) + 1
                    if retries[str(path)] < 3:
                        time.sleep(0.1 * retries[str(path)])
                        continue
                    # Leave durable work for the next tap/explicit drain retry.
                    print('FLOW_FOLLOWUP_FAILED version=%s error=%s' %
                          (job['version'], type(exc).__name__), file=sys.stderr)
                    return 1
                with _queue_lock(sid):
                    path.unlink(missing_ok=True)
                print('FLOW_FOLLOWUP version=%s outcome=%s elapsed_ms=%.3f' %
                      (job['version'], outcome, (time.monotonic() - started) * 1000))
        finally:
            fcntl.flock(flight, fcntl.LOCK_UN)


if __name__ == '__main__':
    from legacy_retirement import refuse_retired
    refuse_retired(__file__)
    sys.exit(drain(sys.argv[1]))
