"""The live session's stored prescription (AHLT-175).

calc_rx answers from the training history with this session excluded, so
inside one live session it gives the same answer on every set tap; it was
recomputed many times per tap (~40k history SELECTs each). `served()` computes
it once per session and per argument set, stores it next to the flow state
(`<flow_dir>/<sid>.rx.pickle`) and returns the stored copy until one of its
inputs changes.

What makes the stored answer stale (checked without any history read):
  * a file calc_rx opened while computing changed (stat stamp): program yaml,
    program-history / plan, prep, preparation-skip and machine-pick sidecars,
    equipment registry, gear, entry setup and the like. The list is what
    calc_rx actually opened, recorded at compute time, so a new input file
    is covered without a list to maintain here. Per-set history files and the
    flow state itself are not stamps (the first is history, the second
    changes on every tap);
  * a config table calc_rx reads changed (CONFIG_TABLES digest): bar
    calibration, machines, stacks, gear bindings, owner settings, session type;
  * this session's own row or the machines its logged sets name changed
    (first set on a different machine changes that lift's history scope);
  * `invalidate()`: owner actions that rewrite this session's rows;
  * the history stamp (`history.stamp` next to the flow state, one small file
    read, no DB query): every product path that writes workout history calls
    `bump_history(session_id)`; a stored entry made under another stamp (other
    sessions' counters; this session's own is ignored, its row is digested
    above) is recomputed once. This is what lets a mid-workout correction of a
    past session (set-reclass, set-undo, set-add on it...) reach the next card.

Only a live session uses it: the flow state for `sid` must exist. Any other
caller (past sessions, briefs, CLI) gets calc_rx directly. calc_rx itself is
unchanged. A SystemExit from calc_rx is stored and re-raised, so a calibration
exit keeps degrading the same way without recomputing on every tap.
"""
import contextvars
import copy
import hashlib
import os
import pickle
import re
import sqlite3
import sys

# Tables calc_rx reads besides the history (workout_sets / workouts), taken
# from a sqlite trace of calc_rx on a real-data copy (AHLT-175 build).
CONFIG_TABLES = (
    "config", "ax_machine", "ax_exercise", "ax_gym_exercise_machine",
    "exercise_movement_grip", "exercise_muscle", "exercise_pattern",
    "exercise_fatigue_cost", "muscle_node", "metric_log", "session_type",
    "routine", "ledger_goal", "timeblock", "block_attr",
)
# Large tables: a row count and rowid stamp instead of a full content hash.
_STAMP_ONLY = frozenset(("timeblock", "block_attr"))

# Opened files that are not stamps: history per set, and the flow's own
# per-tap state files.
_NOT_STAMPS = re.compile(
    r"(/\.execution-identity/(set|pending)-[^/]*\.json$"
    r"|/\.flow/|/\.reps-owed/|/__pycache__/|\.pyc?$)")

VERSION = 2
_recording = contextvars.ContextVar("rx_snapshot_recording", default=None)
_hooked = False


def _audit(event, args):
    rec = _recording.get()
    # Inputs only: a file opened for writing (a log, a cache the compute
    # itself refreshes) is an output, not something the answer depends on.
    if (rec is not None and event == "open" and args and isinstance(args[0], str)
            and not _writes(args[1] if len(args) > 1 else None,
                            args[2] if len(args) > 2 else 0)):
        rec.add(os.path.abspath(args[0]))


def _writes(mode, flags):
    if isinstance(mode, str):
        return any(c in mode for c in "wax+")
    return bool((flags or 0) & (os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT))


def _ensure_hook():
    global _hooked
    if not _hooked:
        sys.addaudithook(_audit)
        _hooked = True


_HERE = os.path.dirname(os.path.abspath(__file__))


def _flow_dir():
    """session_flow.flow_dir(), imported from this directory without leaving
    sys.path changed (set-arm keeps sys.path exactly as found)."""
    mod = sys.modules.get("session_flow")
    if mod is None:
        added = _HERE not in sys.path
        if added:
            sys.path.insert(0, _HERE)
        try:
            import session_flow as mod
        finally:
            if added:
                sys.path.remove(_HERE)
    return mod.flow_dir()


def _safe(sid):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(sid))


def path_for(sid):
    return os.path.join(_flow_dir(), "%s.rx.pickle" % _safe(sid))


def _flow_state_path(sid):
    return os.path.join(_flow_dir(), "%s.json" % _safe(sid))


def _live_identity(sid):
    """The flow state's session identity, or None when no live flow exists."""
    import json
    try:
        with open(_flow_state_path(sid), encoding="utf-8") as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(st, dict):
        return None
    return repr(st.get("_session_identity") or st.get("sid"))


def _stamp(path):
    try:
        s = os.stat(path)
        return (s.st_mtime_ns, s.st_size)
    except OSError:
        return None


_DIGESTS = {}


def _db_digest(db_path, sid):
    """_db_digest_read, kept per process while the database files keep their
    stat stamp (it is asked several times per tap)."""
    real = os.path.abspath(str(db_path))
    stamp = (_stamp(real), _stamp(real + "-wal"))
    key = (real, str(sid))
    hit = _DIGESTS.get(key)
    if hit is not None and hit[0] == stamp and stamp[0] is not None:
        return hit[1]
    digest = _db_digest_read(db_path, sid)
    _DIGESTS[key] = (stamp, digest)
    return digest


def _db_digest_read(db_path, sid):
    """Digest of the config tables and of this session's own rows. Reads no
    other session's history."""
    h = hashlib.sha256()
    conn = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
    try:
        have = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        for t in CONFIG_TABLES:
            h.update(t.encode())
            if t not in have:
                h.update(b"-")
                continue
            if t in _STAMP_ONLY:
                try:
                    rows = conn.execute(
                        "SELECT count(*), max(rowid) FROM %s" % t).fetchall()
                except sqlite3.OperationalError:   # view / WITHOUT ROWID
                    rows = conn.execute("SELECT count(*) FROM %s" % t).fetchall()
            else:   # order-free: a view or WITHOUT ROWID table has no rowid
                rows = sorted(repr(r) for r in conn.execute("SELECT * FROM %s" % t))
            h.update(repr(rows).encode())
        h.update(repr(conn.execute(
            "SELECT * FROM workouts WHERE id = ?", (int(sid),)).fetchall()).encode())
        h.update(repr(conn.execute(
            "SELECT DISTINCT exercise_name, machine_ref FROM workout_sets "
            "WHERE session_id = ? AND machine_ref IS NOT NULL "
            "ORDER BY exercise_name, machine_ref", (int(sid),)).fetchall()).encode())
    finally:
        conn.close()
    return h.hexdigest()


def _load(sid):
    try:
        with open(path_for(sid), "rb") as fh:
            data = pickle.load(fh)
        if isinstance(data, dict) and data.get("version") == VERSION:
            return data
    except Exception:  # noqa: BLE001 -- unreadable snapshot = none
        pass
    return None


def _save(sid, data):
    path = path_for(sid)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        with open(tmp, "wb") as fh:
            pickle.dump(data, fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001 -- a store failure only costs a recompute
        try:
            os.remove(tmp)
        except OSError:
            pass


def _history_path():
    return os.path.join(_flow_dir(), "history.stamp")


def bump_history(session_id, refresh=True):
    """Mark session_id's workout history as changed. Called by every writer of
    workout_sets / workouts after its commit; never raises (a stamp failure
    must not fail the write). Each bump is a fresh nanosecond value, so a
    deleted file cannot replay an old stamp.

    refresh: when the writing process ends (after every write it makes, e.g.
    a close-out's later timeblock rows), the store of every OTHER live session
    is refilled once (refresh_live), so the change is computed on the
    correction and the next set tap is served from the store instead of
    recomputing. A caller that has not committed yet passes False."""
    import json
    import time
    try:
        path = _history_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        import fcntl
        with open(path + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            cur = _history_read_all()
            cur[str(session_id)] = max(time.time_ns(), int(cur.get(str(session_id), 0)) + 1)
            tmp = "%s.%d.tmp" % (path, os.getpid())
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(cur, fh)
            os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        pass
    if refresh:
        _refresh_at_exit(session_id)


_BUMPED = set()


def _refresh_at_exit(session_id):
    if not _BUMPED:
        import atexit
        atexit.register(_exit_refresh)
    _BUMPED.add(str(session_id))


def _exit_refresh():
    bumped, _ = set(_BUMPED), _BUMPED.clear()
    if bumped:
        refresh_live(exclude=bumped)


def refresh_live(exclude=None, now=None):
    """Refill, in this process and before returning, the store of every live
    session not in `exclude` (a session id or a set of them: those written,
    whose own taps keep their own rows in the digest).
    A valid entry costs a stat and a pickle read; a stale one is recomputed
    here, off the tap path. Never raises; returns the refreshed session ids.
    WARG_RX_REFRESH=0 turns it off: the `flow` entry (every owner act in a
    live session, and the writers it runs) sets it, so a set tap never pays
    for another session."""
    if os.environ.get("WARG_RX_REFRESH", "1") == "0":
        return []
    done = []
    try:
        sids = _live_sids(now)
    except Exception:  # noqa: BLE001
        return done
    if exclude is None:
        exclude = set()
    elif isinstance(exclude, (set, frozenset, list, tuple)):
        exclude = {str(x) for x in exclude}
    else:
        exclude = {str(exclude)}
    for sid in sids:
        if str(sid) in exclude:
            continue
        try:
            prefill(sid)
            done.append(sid)
        except BaseException:  # noqa: BLE001 -- a refresh never fails the writer
            continue
    return done


def _history_read_all():
    import json
    try:
        with open(_history_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _history_stamp(sid):
    """The stamp of every session but `sid`'s own (its taps write it)."""
    cur = _history_read_all()
    cur.pop(str(sid), None)
    return repr(sorted(cur.items()))


def invalidate(sid):
    """Drop the stored prescription; the next read recomputes."""
    try:
        os.remove(path_for(sid))
    except OSError:
        pass


def memo(sid, db_path, name, args, compute):
    """compute() for a live session, stored next to its prescription and
    served until the same inputs that invalidate the prescription change
    (config tables, this session's own row and machines). For values read
    from OTHER sessions' history only -- a value that depends on this
    session's sets must be computed live. Any other caller computes."""
    if sid is None or not db_path:
        return compute()
    identity = _live_identity(sid)
    if identity is None:
        return compute()
    try:
        digest = _db_digest(db_path, sid)
    except Exception:  # noqa: BLE001 -- cannot check validity: compute
        return compute()
    key = repr(("memo", name, args))
    hist = _history_stamp(sid)
    data = _load(sid)
    ent = (data or {}).get("entries", {}).get(key) if data and data.get("identity") == identity else None
    if ent and ent.get("digest") == digest and ent.get("hist") == hist:
        return copy.deepcopy(ent["result"])
    result = compute()
    latest = _load(sid)
    if not latest or latest.get("identity") != identity:
        latest = {"version": VERSION, "identity": identity, "entries": {}}
    latest["entries"][key] = {"result": copy.deepcopy(result), "digest": digest, "hist": hist, "stamps": {}}
    _save(sid, latest)
    return result


def served(rx, program_path, today, db_path, sid, **kwargs):
    """calc_rx(program_path, today, db_path, exclude_session_id=sid, **kwargs)
    from the session's store while it is valid; computed and stored otherwise.
    Returns a private copy; re-raises a stored SystemExit."""
    if sid is None or not db_path:
        return rx.calc_rx(program_path, today, db_path,
                          exclude_session_id=sid, **kwargs)
    identity = _live_identity(sid)
    if identity is None:
        return rx.calc_rx(program_path, today, db_path,
                          exclude_session_id=sid, **kwargs)
    key = repr((os.path.abspath(str(program_path)), str(today),
                os.path.abspath(str(db_path)), sorted(kwargs.items())))
    try:
        digest = _db_digest(db_path, sid)
    except Exception:  # noqa: BLE001 -- cannot check validity: compute
        return rx.calc_rx(program_path, today, db_path,
                          exclude_session_id=sid, **kwargs)
    hist = _history_stamp(sid)
    data = _load(sid)
    if not data or data.get("identity") != identity:
        data = {"version": VERSION, "identity": identity, "entries": {}}
    def _valid(ent):
        return (ent and ent["digest"] == digest and ent.get("hist") == hist
                and all(_stamp(p) == s for p, s in ent["stamps"].items()))

    def _serve(ent):
        if "exit" in ent:
            raise SystemExit(ent["exit"])
        return copy.deepcopy(ent["result"])
    ent = data["entries"].get(key)
    if _valid(ent):
        return _serve(ent)
    # One computer per entry at a time: a tap that misses while a prefill or
    # a writer's refresh is computing this entry waits for it and is served
    # its result instead of computing it a second time beside it.
    lock = _lock(sid, key)
    try:
        latest = _load(sid)
        if latest and latest.get("identity") == identity:
            data = latest
            ent = data["entries"].get(key)
            if _valid(ent):
                return _serve(ent)
        return _compute_store(rx, program_path, today, db_path, sid, kwargs,
                              identity, key, digest, hist, data)
    finally:
        _unlock(lock)


_LOCK_WAIT_SEC = 30.0


def _lock(sid, key):
    """Exclusive compute lock of one entry (<sid>.rx.<key hash>.lock; other
    entries compute side by side as before); None when it cannot be taken (no
    flow dir, or held past _LOCK_WAIT_SEC: compute anyway)."""
    import fcntl
    import time
    try:
        fh = open(os.path.join(_flow_dir(), "%s.rx.%s.lock" % (
            _safe(sid), hashlib.sha256(key.encode()).hexdigest()[:12])), "a")
    except OSError:
        return None
    deadline = time.monotonic() + _LOCK_WAIT_SEC
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except OSError:
            if time.monotonic() > deadline:
                fh.close()
                return None
            time.sleep(0.01)


def _unlock(fh):
    if fh is not None:
        try:
            fh.close()
        except OSError:
            pass


def _compute_store(rx, program_path, today, db_path, sid, kwargs, identity, key,
                   digest, hist, data):
    _ensure_hook()
    opened = set()
    token = _recording.set(opened)
    try:
        try:
            result = rx.calc_rx(program_path, today, db_path,
                                exclude_session_id=sid, **kwargs)
            outcome = {"result": copy.deepcopy(result)}
        except SystemExit as e:
            result = None
            outcome = {"exit": e.code}
    finally:
        _recording.reset(token)
    opened.add(os.path.abspath(str(program_path)))
    stamps = {p: _stamp(p) for p in sorted(opened) if not _NOT_STAMPS.search(p)}
    # Merge into what is stored now: the flow and its set-arm subprocess both
    # write here, and one must not drop the other's entries.
    latest = _load(sid)
    if latest and latest.get("identity") == identity:
        data = latest
    data["entries"][key] = dict(outcome, digest=digest, hist=hist, stamps=stamps)
    _save(sid, data)
    if "exit" in outcome:
        raise SystemExit(outcome["exit"])
    return result


def _rx_module():
    import importlib.machinery
    import importlib.util
    name = "rx_snapshot_rx_calc"
    mod = sys.modules.get(name)
    if mod is None:
        loader = importlib.machinery.SourceFileLoader(name, os.path.join(_HERE, "rx-calc"))
        spec = importlib.util.spec_from_loader(name, loader)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        loader.exec_module(mod)
    return mod


def prefill(sid, rx=None):
    """Fill the store for a live session ahead of its set taps.

    Computes the argument set the set taps ask for (the session's program,
    its own date, the day the flow is training) when it is missing or stale,
    so the first set tap of a session -- also the first after an install --
    is served from the store. Run off the tap path (session start, an open
    session's first entry). A day the tap resolves differently simply misses
    and computes as before. Returns True when an entry was (re)computed.
    """
    import json
    try:
        with open(_flow_state_path(sid), encoding="utf-8") as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        return False
    env = (st.get("env") or {}) if isinstance(st, dict) else {}
    ident = st.get("_session_identity") or {}
    db, program, day = env.get("db"), env.get("program"), st.get("split")
    if not (db and program and day and os.path.isfile(db) and os.path.isfile(program)):
        return False
    today = ident.get("date")
    if not today:
        conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
        try:
            row = conn.execute("SELECT date FROM workouts WHERE id = ?", (int(sid),)).fetchone()
        finally:
            conn.close()
        today = row and row[0]
    if not today:
        return False
    rx = rx or _rx_module()
    computed = []
    real = rx.calc_rx

    def counting(*a, **k):
        computed.append(1)
        return real(*a, **k)
    shim = type("rx", (), {"calc_rx": staticmethod(counting)})
    try:
        served(shim, program, str(today), db, int(sid), rotation_day_override=day)
    except SystemExit:
        pass
    _prefill_tables(st, sid, db, program, rx)
    return bool(computed)


def _prefill_tables(st, sid, db, program, rx):
    """Render each open lift's table once, output discarded: its reads of
    other sessions (trend, prep drill loads, calibration) go through memo()
    and are stored for the taps. A render failure only leaves them to the
    first tap. The render writes nothing else (checked on a real-data copy)."""
    import importlib.machinery
    import importlib.util
    try:
        if _HERE not in sys.path:
            sys.path.insert(0, _HERE)
        name = "rx_snapshot_set_table"
        table = sys.modules.get(name)
        if table is None:
            loader = importlib.machinery.SourceFileLoader(name, os.path.join(_HERE, "set-table"))
            table = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
            sys.modules[name] = table
            loader.exec_module(table)
        from free_session import effective_path
        effective = effective_path(program, db, int(sid))
        prog = rx.load_yaml(effective)
    except Exception:  # noqa: BLE001
        return
    closed = set(st.get("closed") or [])
    for lift in st.get("order") or []:
        if lift in closed:
            continue
        try:
            table.render(prog, db, int(sid), lift, rx, program_path=effective)
        except BaseException:  # noqa: BLE001 -- SystemExit included: a prefill never fails
            continue


def spawn_prefill(sid):
    """Start prefill(sid) in a detached process; never blocks the caller.
    WARG_RX_PREFILL_SPAWN=0 (tests, replays) turns it off."""
    if os.environ.get("WARG_RX_PREFILL_SPAWN", "1") == "0":
        return False
    import subprocess
    try:
        subprocess.Popen(
            [sys.executable, "-B", os.path.join(_HERE, "rx_snapshot.py"), "prefill", str(sid)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
        return True
    except OSError:
        return False


def _live_sids(now=None):
    """Session ids with a live flow (touched inside session_flow's abandon
    window and carrying a db)."""
    import json
    import time
    now = time.time() if now is None else now
    _flow_dir()
    abandon_sec = sys.modules["session_flow"].ABANDON_SEC
    out = []
    try:
        names = sorted(os.listdir(_flow_dir()))
    except OSError:
        return out
    for name in names:
        m = re.match(r"^([A-Za-z0-9_-]+)\.json$", name)
        if not m:
            continue
        try:
            with open(os.path.join(_flow_dir(), name), encoding="utf-8") as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict) or not (st.get("env") or {}).get("db"):
            continue
        if now - float(st.get("touched") or 0) > abandon_sec:
            continue
        out.append(m.group(1))
    return out


def prefill_open(now=None, wait=False):
    """Prefill every open live session (one touched in session_flow's abandon
    window). Run after an install, so the first set tap of a session that
    stayed open across it is served from the store. wait=True (the install's
    reconcile step) returns only once each prefill has finished, so no tap
    after the install lands in a window with no store; otherwise detached.
    Returns the session ids it started."""
    started = []
    for sid in _live_sids(now):
        if wait:
            if os.environ.get("WARG_RX_PREFILL_SPAWN", "1") == "0":
                continue
            import subprocess
            try:
                subprocess.run(
                    [sys.executable, "-B", os.path.join(_HERE, "rx_snapshot.py"), "prefill", str(sid)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, timeout=120)
                started.append(sid)
            except (OSError, subprocess.SubprocessError):
                continue
        elif spawn_prefill(sid):
            started.append(sid)
    return started


if __name__ == "__main__":
    sys.path.insert(0, _HERE)
    if len(sys.argv) == 3 and sys.argv[1] == "prefill":
        prefill(sys.argv[2])
    elif len(sys.argv) in (2, 3) and sys.argv[1] == "prefill-open":
        print("RX_PREFILL\t%s" % (",".join(prefill_open(wait=sys.argv[2:] == ["--wait"])) or "-"))
    else:
        print("usage: rx_snapshot.py prefill <sid> | prefill-open [--wait]", file=sys.stderr)
        sys.exit(2)
