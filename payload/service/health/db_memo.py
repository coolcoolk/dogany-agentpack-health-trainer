"""Per-process memo for read-only history queries.

The compose search asks the same (db, lift) history question thousands of
times; each answer is a handful of SQL reads. An entry is valid only while
the db file, its WAL and every listed side file/dir keep the same stamp, so
a write (the kit, a receipt, the identity cache) drops it. Values are handed
out as deep copies: callers may mutate them.
"""
import copy
import json
import os

_STORE = {}
_MAX = 4096


def _stamp(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def get(name, db, args, compute, sides=()):
    """compute() once per (name, db, args) while the stamps hold."""
    try:
        path = os.path.abspath(str(db))
        key = (name, path, json.dumps(args, sort_keys=True, default=str))
    except (TypeError, ValueError):
        return compute()
    stamp = (_stamp(path), _stamp(path + '-wal')) + tuple(_stamp(s) for s in sides)
    hit = _STORE.get(key)
    if hit is None or hit[0] != stamp:
        if len(_STORE) >= _MAX:
            _STORE.clear()
        hit = _STORE[key] = (stamp, compute())
    return copy.deepcopy(hit[1])
