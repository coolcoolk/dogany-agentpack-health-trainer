"""AHLT-114 r2: a damaged compiled copy never fails a tap.

guard(prefix) walks the state dir's compiled copies (~140 files, ~10 ms), drops each
one that is empty, garbage, truncated (even with a valid header), or unreadable, and
returns the count dropped. Python recompiles the dropped modules on the same run.
When a bad copy cannot be removed, the cache is switched off for this run.
Read as plain source by the entry commands (never imported), so a damaged copy of
this file cannot exist. Never raises. It imports nothing new (a stdlib import could hit the damage).
"""
import marshal   # builtin
import os        # already loaded by the caller
import sys


def guard(prefix):
    dropped = 0
    stuck = False
    try:
        # no new imports here: a stdlib import could itself hit a damaged copy
        magic = sys.modules['_frozen_importlib_external'].MAGIC_NUMBER
        for root, _dirs, files in os.walk(prefix):
            for name in files:
                if not name.endswith('.pyc'):
                    continue
                path = os.path.join(root, name)
                try:
                    with open(path, 'rb') as fh:
                        data = fh.read()
                    if len(data) < 16 or data[:4] != magic:
                        raise ValueError('header')
                    marshal.loads(data[16:])
                    continue
                except Exception:  # noqa: BLE001 -- any failure means: discard
                    pass
                try:
                    os.remove(path)
                    dropped += 1
                except OSError:
                    stuck = True
    except Exception:  # noqa: BLE001
        stuck = True
    if stuck:
        sys.pycache_prefix = None
        sys.dont_write_bytecode = True
        os.environ.pop('PYTHONPYCACHEPREFIX', None)
        os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    return dropped
