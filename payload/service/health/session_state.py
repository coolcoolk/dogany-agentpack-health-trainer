"""Bind the session's file namespace to a workouts row, and archive discards.

The binding covers legacy text/receipt files as well as JSON sidecars. A new
birth always retires the namespace, even if SQLite reuses an id in one second.
No schema changes; the kit owns workouts and its created_at column.
"""
import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import shutil
import uuid
from db_pool import connect_readonly


def root(sd=None):
    return Path(sd or os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or
                Path(__file__).resolve().parents[2] / 'files/program')


def identity(db, sid):
    if not db or sid is None:
        return None
    try:
        with connect_readonly(db) as cx:
            row = cx.execute('SELECT created_at, date FROM workouts WHERE id=?',
                             (int(sid),)).fetchone()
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
             '.implement-pick', '.rest-state', '.live-calibration',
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
