"""Bind the session's file namespace to a workouts row, and archive discards.

The binding covers legacy text/receipt files as well as JSON sidecars. A new
birth always retires the namespace, even if SQLite reuses an id in one second.
No schema changes; the kit owns workouts and its created_at column.
"""
import contextlib
import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import shutil
import sys
import uuid
from db_pool import connect_readonly


def root(sd=None):
    return Path(sd or os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or
                Path(__file__).resolve().parents[2] / 'files/program')


_IDENTITIES = {}


def _db_stamp(db):
    out = []
    for path in (db, db + '-wal'):
        try:
            st = os.stat(path)
            out.append((st.st_mtime_ns, st.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def _identities(db):
    """{id: (created_at, date)} of every workouts row, read in one query and
    kept per process while the database files keep their stat stamp. Delivery
    records of many past sessions are checked on each tap (AHLT-175)."""
    real = os.path.realpath(db)
    stamp = _db_stamp(real)
    hit = _IDENTITIES.get(real)
    if hit is not None and hit[0] == stamp and stamp[0] is not None:
        return hit[1]
    with connect_readonly(db) as cx:
        rows = {r[0]: (r[1], r[2]) for r in cx.execute(
            'SELECT id, created_at, date FROM workouts')}
    _IDENTITIES[real] = (stamp, rows)
    return rows


def identity(db, sid):
    if not db or sid is None:
        return None
    try:
        row = _identities(db).get(int(sid))
        if row:
            return dict(db=os.path.realpath(db), sid=int(sid),
                        created_at=row[0], date=row[1])
    except (sqlite3.Error, TypeError, ValueError):
        # Compute-only flow callers can use named ids without a workouts row.
        pass
    return None


def same_identity(left, right):
    # Date is useful archive context, but correcting it does not create a row.
    return (isinstance(left, dict) and isinstance(right, dict)
            and all(left.get(key) == right.get(key)
                    for key in ('db', 'sid', 'created_at')))


def matches(data, db, sid):
    current = identity(db, sid)
    return (isinstance(data, dict)
            and same_identity(data.get('_session_identity'), current))


def bound(data, db, sid):
    current = identity(db, sid)
    if current is None:
        raise ValueError('session not found')
    data['_session_identity'] = current
    return data


def _keep_version_high_water(base, sid):
    """A re-born session id restarts its ledger; its callbacks (flow|sid|ver|..)
    must not repeat the archived session's, whose taps stay marked consumed.
    Keep the highest version seen in a folder archive() never moves."""
    top = 0
    for name, key in (('.flow/%s.emitted' % sid, None), ('.flow/%s.json' % sid, 'version')):
        try:
            text = (base / name).read_text()
            top = max(top, int(json.loads(text).get(key) or 0) if key else int(text.strip() or 0))
        except (OSError, ValueError, AttributeError):
            pass
    if not top:
        return
    mark = base / '.flow-highwater' / sid
    try:
        old = int(mark.read_text().strip() or 0)
    except (OSError, ValueError):
        old = 0
    if top > old:
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(str(top))


def archive(sid, sd=None, dry_run=False, snapshot=False):
    """Move every known session sidecar intact under the existing .discarded.

    Match whole id tokens, never prefixes (1 must not remove 10). Hashed arm
    files are attributed by their payload. Include locks, claims and temps.
    Fail rather than silently leave a live file when archival is impossible.
    """
    base, sid = root(sd), str(int(sid))
    candidates = []
    by_id = ('.flow', '.session-clock', '.post-blocks', '.fatigue-brief',
             '.set-table-published', '.exercise-entered', '.set-arm-override',
             '.plate-cue', '.arm-gen', '.affordance-ledger', '.session-bindings',
             '.exercise-paused', '.exercise-closed', '.session-estimate',
             '.implement-pick', '.rest-state', '.live-calibration', '.reps-owed',
             '.live-estimate-said', '.addon-pending')
    by_db = ('.preparation-skips', '.free-sessions', '.day-trim', '.machine-pick')
    for sub in by_id + by_db + ('.inplace', '.cue-shown', '.idrill-arm', '.row-keyboards'):
        folder = base / sub
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            if not path.is_file():
                continue
            name = path.name
            if sub == '.fatigue-brief' and name.startswith('fatigue-'):
                hit = re.match(r'^fatigue-%s(?:\.|$)' % sid, name)
            elif sub in by_id:
                hit = re.match(r'^%s(?:\.|$)' % sid, name)
            elif sub in by_db:
                hit = re.match(r'^[a-f0-9]{16}-%s(?:\.|$)' % sid, name)
            elif sub == '.inplace':
                hit = re.match(r'^[A-Za-z0-9_.-]+:%s(?:[:.]|$)' % sid, name)
            elif sub == '.cue-shown':
                hit = re.match(r'^\d{4}-\d{2}-\d{2}\.%s(?:\.|$)' % sid, name)
            else:
                try:
                    hit = str(json.loads(path.read_text()).get('session_id')) == sid
                except (OSError, ValueError, AttributeError):
                    hit = False
            if hit:
                candidates.append(path)
    transition = base / ('.transition-%s.log' % sid)
    if transition.is_file():
        candidates.append(transition)
    rows = base / '.row-kb' / sid
    if rows.is_dir():
        candidates.append(rows)
    if dry_run or not candidates:
        return [str(p) for p in candidates]
    if not snapshot:
        _keep_version_high_water(base, sid)
    dest = base / '.discarded' / ('%s-session-state-%s-%s' % (
        datetime.datetime.now().strftime('%Y%m%d-%H%M%S'), sid, uuid.uuid4().hex[:8]))
    for path in candidates:
        target = dest / path.relative_to(base)
        target.parent.mkdir(parents=True, exist_ok=True)
        if snapshot:
            if path.is_dir():
                shutil.copytree(path, target)
            else:
                shutil.copy2(path, target)
        else:
            os.replace(path, target)
    return [str(p) for p in candidates]


def _sidecar(path):
    """A JSON sidecar as stored; {} when absent. Unreadable raises."""
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def owed(sid, sd=None):
    """Sets reported without reps, as stored with the session (AHLT-146); they
    outlive the flow ledger. None when nothing was ever stored or all is filled."""
    if not guard(sid, sd):
        return None
    try:
        data = _sidecar(root(sd) / '.reps-owed' / ('%s.json' % int(sid)))
    except (OSError, ValueError):
        return None
    entries = data.get('owed')
    if not entries:
        return None
    env = next(iter(entries.values())).get('env') or {}
    current = identity(env.get('db'), sid)
    stored = data.get('_session_identity')
    if stored and current and not same_identity(stored, current):
        return None
    return entries


def write_owed(db, sid, entries, lines, sd=None):
    """Store the owed sets; `lines` mirrors them into the workouts row's note so
    the session's own record says what is still missing."""
    try:
        path = root(sd) / '.reps-owed' / ('%s.json' % int(sid))
    except (TypeError, ValueError):
        return
    try:
        old = _sidecar(path).get('owed') or {}
    except (OSError, ValueError):
        old = {}
    if old == entries:
        return
    if entries:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(dict(owed=entries, _session_identity=identity(db, sid)),
                                  ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, path)
    else:
        path.unlink(missing_ok=True)
    if identity(db, sid) is None:
        return
    try:
        with contextlib.closing(sqlite3.connect(db)) as cx, cx:
            note = cx.execute('SELECT note FROM workouts WHERE id=?', (int(sid),)).fetchone()[0]
            kept = re.sub(r'\s*\u27e8[^\u27e9]*\u27e9', '', note or '').strip()
            marks = ['\u27e8%s\u27e9' % line for line in lines]
            cx.execute('UPDATE workouts SET note=? WHERE id=?',
                       (' '.join([kept] * bool(kept) + marks), int(sid)))
    except (sqlite3.Error, TypeError) as exc:      # the sidecar still holds them
        print('WARN reps owed note: %s' % exc, file=sys.stderr)


def unwritten_work(sid, sd=None):
    """What the owner reported or asked for that has no workout_sets row: sets
    still owing reps, and an interval / hold / cardio block asked or run
    (AHLT-145). Reads the files as stored: session_flow.load drops an old
    ledger, and a check must never destroy what it is checking."""
    base, name = root(sd), '%d.json' % int(sid)
    if _sidecar(base / '.reps-owed' / name).get('owed') \
            or _sidecar(base / '.flow' / name).get('reps_owed'):
        return True
    for block in _sidecar(base / '.post-blocks' / name).get('blocks') or []:
        if block.get('asked') or block.get('runs'):
            return True
        for item in [block] + list(block.get('rows') or []):
            if item.get('status') not in (None, 'pending') or item.get('started_at'):
                return True
    return False


def holds_input(db, sid, sd=None):
    """True when anything the owner did or said is in the session: only a
    session without it is discarded unasked (AHLT-145). Any error -> True."""
    try:
        sid = int(sid)
        with connect_readonly(db) as cx:
            if cx.execute('SELECT 1 FROM workout_sets WHERE session_id=?', (sid,)).fetchone():
                return True
            # watch / measured data on the row, or a cardio record stamped to it
            row = cx.execute('SELECT kcal, note FROM workouts WHERE id=?', (sid,)).fetchone()
            if row and (row[0] is not None or 'hk:' in (row[1] or '')):
                return True
            if cx.execute("SELECT 1 FROM workouts WHERE note || ' ' LIKE ?",
                          ('%%session:%d %%' % sid,)).fetchone():
                return True
        if unwritten_work(sid, sd):
            return True
        base = root(sd)
        ledger = _sidecar(base / '.flow' / ('%d.json' % sid))
        if ledger.get('owner_input') or ledger.get('adds') or ledger.get('swaps') \
                or any((ledger.get('logs') or {}).values()):
            return True
        return any((base / '.preparation-skips').glob('*-%d.json' % sid))
    except Exception:  # noqa: BLE001 -- unknown is never "empty"
        return True


def bind(db, sid, new=False, sd=None):
    """Validate the collective binding before reading ANY session sidecar.

    Missing bindings are pre-fix state, not permission to adopt old files.
    Reopening the same row preserves all state. New births retire it even when
    two created_at timestamps happen to be equal.
    """
    current = identity(db, sid)
    if current is None:
        return False
    path = root(sd) / '.session-bindings' / ('%s.json' % int(sid))
    try:
        prior = json.loads(path.read_text())
    except (OSError, ValueError):
        prior = None
    if new or not same_identity(prior, current):
        archive(sid, sd)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(current) + '\n')
        os.replace(tmp, path)
    return True


def guard(sid, sd=None):
    """Revalidate a bound namespace for readers that have only a bare id.

    Standalone compute callers without a DB binding retain their old behavior;
    session-open and DB-aware prescription readers establish the binding.
    """
    try:
        path = root(sd) / '.session-bindings' / ('%s.json' % int(sid))
        prior = json.loads(path.read_text())
    except (OSError, ValueError, TypeError):
        return True
    if not isinstance(prior, dict):
        return False
    if not same_identity(identity(prior.get('db'), sid), prior):
        archive(sid, sd)
        return False
    return True
