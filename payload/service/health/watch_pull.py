#!/usr/bin/env python3
"""watch_pull.py -- the close tap's bounded watch pull (AHLT-116).

A close tap answers within 3 s, so the pull it waits for is
  * workouts only (`hk-ingest pass --workouts-only`): all the close card reads;
  * started as early as the tap knows it closes, beside the tap's own work;
  * waited for at most WAIT_S from its START, then killed. A killed or failed
    pull never blocks the answer: the card is built from what has landed.
After the answer, `after()` runs the full pass detached. It imports everything
else and re-applies a workout the bound cut off, onto the closed session.

The pull holds an flock on its marker for as long as it lives (the child
inherits the descriptor), so "still running" needs no pid probing.
"""

import fcntl
import glob
import os
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WAIT_S = 1.6
STALE_S = 60


def _exe():
    path = os.environ.get("WARG_HK_INGEST") or os.path.join(HERE, "hk-ingest")
    return path if os.access(path, os.X_OK) else None


def _wait_s():
    try:
        return float(os.environ.get("WARG_WATCH_WAIT_S", WAIT_S))
    except ValueError:
        return WAIT_S


def _marker(state_dir, sid):
    return os.path.join(state_dir, ".watch-pull-%d" % int(sid))


def _locked(fh):
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError:
        return True


def _spawn(args, state_dir, log, **kw):
    with open(os.path.join(state_dir, log), "w") as out:
        return subprocess.Popen([_exe()] + args, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True, **kw)


def start(state_dir, sid):
    """Start this session's pull unless one is already on record."""
    if not _exe():
        return False
    try:
        os.makedirs(state_dir, exist_ok=True)
        path = _marker(state_dir, sid)
        with open(path, "a+") as fh:
            if _locked(fh):
                return True
            fh.seek(0)
            rec = fh.read().split()
            if len(rec) == 2 and time.time() - float(rec[1]) < STALE_S:
                return True       # finished already; the close has not read it
            proc = _spawn(["pass", "--workouts-only"], state_dir,
                          ".watch-pull.log", pass_fds=(fh.fileno(),))
            fh.truncate(0)
            fh.write("%d %f" % (proc.pid, time.time()))
        return True
    except (OSError, ValueError):
        return False


def wait(state_dir, sid):
    """Consume this session's pull: None = none on record, "done", or
    "timeout" (killed at the bound)."""
    path = _marker(state_dir, sid)
    try:
        with open(path, "r+") as fh:
            rec = fh.read().split()
            if len(rec) != 2:
                return None
            pid, started = int(rec[0]), float(rec[1])
            if time.time() - started >= STALE_S and not _locked(fh):
                return None
            deadline = time.monotonic() + max(0.0, started + _wait_s() - time.time())
            result = "done"
            while _locked(fh):
                if time.monotonic() >= deadline:
                    result = "timeout"
                    try:
                        os.killpg(pid, signal.SIGKILL)
                    except OSError:
                        pass
                    # the group's death frees the lock; never wait on it long
                    end = time.monotonic() + 0.2
                    while _locked(fh) and time.monotonic() < end:
                        time.sleep(0.01)
                    break
                time.sleep(0.02)
        os.unlink(path)
        return result
    except (OSError, ValueError):
        return None


def after(state_dir):
    """The full pass, detached, once the close has answered."""
    if not _exe():
        return False
    try:
        os.makedirs(state_dir, exist_ok=True)
        _spawn(["pass"], state_dir, ".watch-pass.log")
        return True
    except OSError:
        return False


# -- the pending card's settle job ------------------------------------------
# <state>/.watch-settle-<sid>.json exists while that card says it is receiving.
# Whoever owes the edit (the close, then its detached settle) holds an flock on
# it; a job nobody holds was cut off (restart, kill) and the next watch pass
# takes it over.

def hold(path):
    """The job's lock as an open fd; None when held elsewhere or gone."""
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.fstat(fd).st_nlink:
            return fd
    except OSError:
        pass
    os.close(fd)
    return None


def spawn_settle(job_path, fd):
    """Detached settle; it inherits the job's lock and this process drops it."""
    try:
        with open(os.path.join(os.path.dirname(job_path),
                               ".watch-settle.log"), "a") as out:
            subprocess.Popen(
                [sys.executable, os.path.join(HERE, "session-closeout"),
                 "--settle-watch", job_path, "--settle-fd", str(fd)],
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                pass_fds=(fd,), start_new_session=True,
                env=dict(os.environ,
                         LIFEKIT_HEALTH_STATE_DIR=os.path.dirname(job_path)))
    finally:
        os.close(fd)


def recover(state_dir):
    """Take over every settle job nobody holds."""
    taken = []
    for path in glob.glob(os.path.join(glob.escape(state_dir),
                                       ".watch-settle-*.json")):
        fd = hold(path)
        if fd is not None:
            spawn_settle(path, fd)
            taken.append(path)
    return taken
