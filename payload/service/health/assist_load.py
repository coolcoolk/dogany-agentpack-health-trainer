#!/usr/bin/env python3
"""assist_load.py -- ONE home for the ASSIST-MACHINE load inversion.

WHY THIS FILE EXISTS
--------------------
On an assist machine (chin-up / pull-up assist stack) `workout_sets.weight_kg`
is not the load the owner moved -- it is the COUNTERWEIGHT the machine gave
back. The axis is INVERTED: a BIGGER number is an EASIER set, and progress is
the number going DOWN.

`rx-calc.apply_progression` already reads the slot's `assisted:` flag and flips
the progression direction. Nothing else did. So two families of derived numbers
were wrong for every assisted set ever logged:

  volume    `weight_kg * reps` made a genuine assist REDUCTION look like a
            volume CRASH -- which the strategy-B engine reads as a
            performance drop and answers with a hold or an early deload.
  top set   `MAX(weight_kg)` picked the set with the MOST assistance, i.e.
            the EASIEST set, and handed its rep count to the progression
            arithmetic as if it were the hardest.

Owner's rulings (2026-08-22 volume, 2026-09-01 recompute-history, and the
top-set direction derived from "less assist = progress"):

  volume of an assisted set = (bodyweight_at_the_time - counterweight) * reps
  top set of an assisted exercise = the set with the LOWEST counterweight
  the DISPLAYED number stays the raw stack weight (owner, 2026-08-22)

WHAT IS AN ASSISTED EXERCISE
----------------------------
Two declared sources, unioned. Neither is a hardcoded exercise name:

  1. `ax_machine.loading_method = 'assisted'` reached through
     `ax_exercise.machine_ref`. This is the DB-side truth and it is the only
     source that covers HISTORY -- exercises that have since left program.yaml
     (measured: `pullup`, 10 sets, same assist machine as `chinup`) still
     resolve here. `set-table._is_assist_loaded` already reads exactly this.
  2. program.yaml slots carrying `assisted: true`. This is the truth for the
     PRESCRIPTION side and is what rx-calc already reads.

BODYWEIGHT AT THE TIME
----------------------
`metric_log` rows with `metric = 'weight_kg'` (measured: 12 readings covering
2026-06-30..2026-09-01; every assisted set in the live DB has a reading within
7 days). Resolution is CARRY-FORWARD -- the last reading on or before the set's
session date -- so a past set's volume never moves when a NEW weigh-in lands.
A set that predates every reading falls back to the earliest one.

No bodyweight at all -> the assisted set is UNMEASURABLE, not zero. Python
returns None and the SQL expression yields NULL, so such a set drops out of a
SUM exactly like a NULL weight_kg row already does. Substituting a constant
would be inventing a number about the owner's body.

DEGRADATION
-----------
Every lookup is guarded. Missing `ax_machine` / `ax_exercise` / `metric_log`
(an instance without that history, a fresh DB) -> the assisted set is EMPTY -> every helper
here returns the pre-existing arithmetic byte-for-byte. Non-assisted exercises
never take a different code path.
"""

import os
import sqlite3
from pathlib import Path
from db_pool import connect as _db_connect

__all__ = [
    "context",
    "reset_cache",
    "volume_sql",
    "AssistContext",
    "assisted_names",
    "bodyweight_at",
    "effective_load",
    "set_volume",
    "top_set_key",
    "pick_top_set",
    "effective_load_sql",
    "top_weight_sql",
]

# metric_log key for scale bodyweight. Same string health_metrics.py reads.
BODYWEIGHT_METRIC = "weight_kg"

# ax_machine.loading_method value that marks an assist stack. Same string
# set-table._is_assist_loaded gates on -- one vocabulary, one spelling.
ASSISTED_LOADING_METHOD = "assisted"


# ---------------------------------------------------------------------------
# declared sources
# ---------------------------------------------------------------------------

def assisted_names(db_path=None, program=None):
    """frozenset of exercise names whose load axis is INVERTED.

    Union of the two declared sources (see module docstring). Any read failure
    contributes nothing rather than raising -- a gate miss must never break a
    card, and an empty set restores the exact pre-fix behaviour."""
    names = set()
    if db_path:
        try:
            conn = _db_connect(db_path)
            try:
                names.update(r[0] for r in conn.execute(
                    "SELECT e.exercise_name FROM ax_exercise e "
                    "JOIN ax_machine m ON m.ulid = e.machine_ref "
                    "WHERE e.status = 'active' AND m.loading_method = ?",
                    (ASSISTED_LOADING_METHOD,)) if r[0])
            finally:
                conn.close()
        except Exception:      # noqa: BLE001 -- degrade to the other source
            pass
    if db_path:
        # Third source (2026-10-12, chin-up): the taxonomy CLASS fact. A lift
        # whose equipment is bodyweight_assist is assisted whether or not its
        # assist stack was ever registered as an ax_machine, and whether or
        # not the program slot carries a hand-written `assisted: true`.
        try:
            conn = _db_connect(db_path)
            try:
                names.update(r[0] for r in conn.execute(
                    "SELECT exercise_name FROM exercise_movement_grip "
                    "WHERE equipment = 'bodyweight_assist'") if r[0])
            finally:
                conn.close()
        except Exception:      # noqa: BLE001 -- table absent: no contribution
            pass
    if isinstance(program, dict):
        for day_plan in (program.get("days") or {}).values():
            for ex in ((day_plan or {}).get("exercises") or []):
                if isinstance(ex, dict) and ex.get("assisted") and ex.get("name"):
                    names.add(ex["name"])
    return frozenset(names)


def bodyweight_series(db_path):
    """[(date, kg)] ascending by date, or [] when unavailable."""
    try:
        conn = _db_connect(db_path)
        try:
            return [(r[0], float(r[1])) for r in conn.execute(
                "SELECT date, value FROM metric_log WHERE metric = ? "
                "AND value IS NOT NULL ORDER BY date ASC",
                (BODYWEIGHT_METRIC,)) if r[0] is not None]
        finally:
            conn.close()
    except Exception:          # noqa: BLE001 -- no series -> unmeasurable
        return []


def bodyweight_at(series, date):
    """Carry-forward bodyweight for `date`: the last reading on or before it,
    else the earliest reading. None when there is no reading at all."""
    if not series:
        return None
    if not date:
        return series[-1][1]
    prior = [kg for d, kg in series if d <= date]
    return prior[-1] if prior else series[0][1]


# ---------------------------------------------------------------------------
# context -- resolve the declared sources ONCE per run, not per set
# ---------------------------------------------------------------------------

class AssistContext(object):
    """Cached assisted-name set + bodyweight series + session-date lookup.

    Build one per command run and hand it down; every helper below accepts
    None and then behaves like "nothing is assisted", which is the pre-fix
    arithmetic."""

    def __init__(self, db_path=None, program=None):
        self.db_path = db_path
        self.names = assisted_names(db_path, program)
        self.series = bodyweight_series(db_path)
        self._session_date = {}

    def is_assisted(self, exercise_name):
        return exercise_name in self.names

    def session_date(self, session_id):
        """`workouts.date` for a session id, cached. None on any miss."""
        if session_id in self._session_date:
            return self._session_date[session_id]
        date = None
        if self.db_path is not None and session_id is not None:
            try:
                conn = _db_connect(self.db_path)
                try:
                    row = conn.execute(
                        "SELECT date FROM workouts WHERE id = ?",
                        (session_id,)).fetchone()
                finally:
                    conn.close()
                date = row[0] if row else None
            except Exception:  # noqa: BLE001
                date = None
        self._session_date[session_id] = date
        return date

    def bodyweight(self, date):
        return bodyweight_at(self.series, date)


# ---------------------------------------------------------------------------
# the arithmetic
# ---------------------------------------------------------------------------

def execution_for_record(ctx, exercise_name, record):
    """Resolve a portable set stream only against its matching recorded row."""
    if ctx is None or not ctx.db_path:
        return None
    sid, seq = getattr(record,'session_id',None), getattr(record,'set_seq',None)
    if sid is None or seq is None:
        return None
    import execution_identity as E
    try:
        with _db_connect(ctx.db_path) as conn:
            row = E._row(conn,sid,exercise_name,seq)
        if row and all(row.get(k) == getattr(record,k,None) for k in ('weight_kg','reps')):
            return E.resolve_row(row)
    except sqlite3.Error:
        pass
    return None


def effective_load(ctx, exercise_name, weight_kg, date=None, *, row=None, execution=None):
    """The load the owner ACTUALLY moved, in kg.

    Non-assisted -> `weight_kg` unchanged (identity; this is the regression
    guarantee). Assisted -> bodyweight_at(date) - counterweight, floored at 0.
    None when the value is unmeasurable (no weight logged, or an assisted set
    with no bodyweight reading anywhere) -- callers treat None the way they
    already treat a NULL weight_kg: skip the set, never substitute 0."""
    identity = execution
    if row is not None:
        from execution_identity import resolve_row
        identity = identity or resolve_row(row)
    form = (identity or {}).get('load_form')
    if form is None:
        form = 'assist' if ctx is not None and ctx.is_assisted(exercise_name) else 'external'
    # A load form alone does not establish the moved fraction of body mass.
    # Preserve the established full-body assistance axis only for that family.
    body_axis = form == 'assist' or (ctx is not None and ctx.is_assisted(exercise_name))
    if not body_axis or form == 'external':
        return None if weight_kg is None else float(weight_kg)
    if form == 'assist' and weight_kg is None:
        return None
    bw = ctx.bodyweight(date) if ctx is not None else None
    if bw is None:
        return None
    if form == 'assist':
        return max(float(bw) - float(weight_kg), 0.0)
    return float(bw) + float(weight_kg or 0)


def set_volume(ctx, exercise_name, weight_kg, reps, date=None, *, row=None, execution=None):
    """Volume load of ONE set. None = unmeasurable (see effective_load)."""
    load = effective_load(ctx, exercise_name, weight_kg, date, row=row, execution=execution)
    if load is None or reps is None:
        return None
    return load * float(reps)


def top_set_key(ctx, exercise_name):
    """Order full recorded rows by moved load; receipts beat name defaults.

    Two-argument callers retain their legacy lane. Mixed executions supply
    the row (or a verified stream execution) so the raw stack is never ranked
    as added load. The winning row retains its own raw amount and reps.
    """
    def key(weight, reps, *, row=None, execution=None, date=None):
        if row is not None:
            row = dict(row)
            date = date or (ctx.session_date(row.get('session_id')) if ctx else None)
        load = effective_load(ctx, exercise_name, weight, date, row=row, execution=execution)
        if load is None and row is None and execution is None:
            load = -float(weight) if weight is not None and ctx and ctx.is_assisted(exercise_name) else weight
        return (float('-inf') if load is None else float(load), reps or 0)
    return key


def pick_top_set(ctx, exercise_name, rows, weight_of, reps_of, *, row_of=None, execution_of=None):
    """The hardest set, retaining the entire winning row."""
    rows = list(rows)
    if not rows:
        return None
    key = top_set_key(ctx, exercise_name)
    def rank(r):
        row = row_of(r) if row_of else (r if isinstance(r, (dict, sqlite3.Row)) else None)
        execution = execution_of(r) if execution_of else None
        return key(weight_of(r), reps_of(r), row=row, execution=execution)
    return max(rows, key=rank)


# ---------------------------------------------------------------------------
# SQL -- for the consumers that aggregate inside the DB
# ---------------------------------------------------------------------------
# Built as expression STRINGS so a caller can drop them into an existing
# SELECT without restructuring the query. They are self-contained: they need
# only the workout_sets alias, and they resolve the session date themselves
# (not every caller joins `workouts`).

_ASSISTED_PRED = (
    "EXISTS (SELECT 1 FROM ax_exercise _ae "
    "        JOIN ax_machine _am ON _am.ulid = _ae.machine_ref "
    "        WHERE _ae.exercise_name = {a}.exercise_name "
    "          AND _ae.status = 'active' "
    "          AND _am.loading_method = '%s')" % ASSISTED_LOADING_METHOD
)

# Carry-forward bodyweight for the set's session date, else the earliest
# reading. NULL when metric_log holds no bodyweight at all -- and NULL then
# propagates through the subtraction so SUM() skips the set, which is exactly
# the Python side's None.
_BODYWEIGHT_AT = (
    "COALESCE("
    " (SELECT _ml.value FROM metric_log _ml "
    "   WHERE _ml.metric = '%(m)s' AND _ml.value IS NOT NULL "
    "     AND _ml.date <= (SELECT _w.date FROM workouts _w "
    "                       WHERE _w.id = {a}.session_id) "
    "   ORDER BY _ml.date DESC LIMIT 1),"
    " (SELECT _ml.value FROM metric_log _ml "
    "   WHERE _ml.metric = '%(m)s' AND _ml.value IS NOT NULL "
    "   ORDER BY _ml.date ASC LIMIT 1))" % {"m": BODYWEIGHT_METRIC}
)


def _tables_present(db_path, tables):
    """True iff every named table exists. A missing table means this DB cannot
    express the inversion, so the caller must keep the plain formula."""
    try:
        conn = _db_connect(db_path)
        try:
            have = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        finally:
            conn.close()
    except Exception:          # noqa: BLE001
        return False
    return all(t in have for t in tables)


def _assisted_predicate(db_path, alias):
    import re
    if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', alias):
        raise ValueError('invalid SQL alias')
    names = assisted_names(db_path)
    if not names:
        return '0'
    literals = ','.join("'" + name.replace("'", "''") + "'" for name in sorted(names))
    return alias + '.exercise_name IN (' + literals + ')'


_FORMS_CACHE = {}
_IN_CHUNK = 500


def _file_stamp(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _receipt_forms(db_path):
    """[(set_id, form)] of fingerprint-verified receipts, sorted by set_id.

    The rows are read in one batched query, not one SELECT per receipt
    (AHLT-175: ~460 receipts x ~200 calls per tap). The answer is kept per
    process while every receipt file and the database files keep their stat
    stamp, so an edit, undo or new receipt still rebuilds it.
    """
    import execution_identity as E
    root = E._root()
    try:
        entries = sorted((e.name, e.path) for e in os.scandir(root)
                         if e.name.startswith('set-') and e.name.endswith('.json'))
    except OSError:
        entries = []
    if not entries:
        return []
    db = os.path.abspath(str(db_path))
    key = (db, str(root),
           tuple((name, _file_stamp(path)) for name, path in entries),
           _file_stamp(db), _file_stamp(db + '-wal'))
    hit = _FORMS_CACHE.get(db)
    if hit is not None and hit[0] == key:
        return hit[1]
    receipts = {}
    for name, path in entries:
        receipt = E._read(Path(path)) or {}
        sid = receipt.get('set_id')
        if type(sid) is int:
            receipts[sid] = receipt
    cases = []
    try:
        with _db_connect(db_path) as conn:
            ids = sorted(receipts)
            for i in range(0, len(ids), _IN_CHUNK):
                chunk = ids[i:i + _IN_CHUNK]
                cur = conn.execute('SELECT * FROM workout_sets WHERE id IN (%s)'
                                   % ','.join('?' * len(chunk)), chunk)
                cols = [c[0] for c in cur.description]
                for raw in cur.fetchall():
                    row = dict(zip(cols, raw))
                    identity = E.bound(row)
                    if identity is None:
                        continue
                    form = identity.get('load_form')
                    # The only emitted strings are fixed enum literals.
                    if form in ('external', 'assist', 'bodyweight', 'bodyweight_plus'):
                        cases.append((row['id'], form))
    except sqlite3.Error:
        return None
    cases.sort()
    _FORMS_CACHE[db] = (key, cases)
    return cases


def _receipt_forms_sql(db_path, alias):
    """Fingerprint-verified per-row overrides, in a schema-free SQL CASE.

    Readers use ordinary SQLite connections, so a UDF would silently disappear
    at the next CLI boundary. Bind row IDs only after validating the full row.
    The expression is rebuilt per query from `_receipt_forms`, whose stamp key
    means edits/undo cannot leave a stale form.
    """
    cases = _receipt_forms(db_path)
    if not cases:
        return None
    return 'CASE ' + alias + '.id ' + ' '.join(
        "WHEN %d THEN '%s'" % pair for pair in cases) + ' ELSE NULL END'


def load_form_sql(db_path, alias="ws"):
    """SQL scalar of one row's load form ('assist', 'external', 'bodyweight', ...):
    its receipt's form, else the legacy assisted-lift reading."""
    predicate = _assisted_predicate(db_path, alias)
    overrides = _receipt_forms_sql(db_path, alias)
    legacy = "CASE WHEN " + predicate + " THEN 'assist' ELSE 'external' END"
    return 'COALESCE((' + overrides + '), (' + legacy + '))' if overrides else legacy


def effective_load_sql(db_path, alias="ws"):
    """Receipt form before legacy assistance; unknown loads remain NULL."""
    predicate = _assisted_predicate(db_path, alias)
    if not _tables_present(db_path, ('metric_log', 'workouts')):
        return alias + '.weight_kg'
    form = load_form_sql(db_path, alias)
    bw = _BODYWEIGHT_AT.format(a=alias)
    amount = alias + '.weight_kg'
    return ("CASE WHEN (" + form + ")='assist' THEN MAX(" + bw + ' - ' + amount + ', 0) '
            "WHEN (" + form + ") IN ('bodyweight','bodyweight_plus') AND " + predicate +
            ' THEN ' + bw + ' + COALESCE(' + amount + ',0) ELSE ' + amount + ' END')


def volume_sql(db_path, alias="ws"):
    """SQL scalar expression for one row's volume load (effective x reps)."""
    return "(%s) * %s.reps" % (effective_load_sql(db_path, alias), alias)


def top_weight_sql(db_path, alias="ws", assisted=None):
    """Aggregate expression picking the HARDEST set's RAW STACK weight.

    The value stays the raw stack number (owner: display keeps stack weight);
    only WHICH set wins changes. `assisted` may be passed when the caller has
    already resolved it (query grouped on one exercise); otherwise the
    per-group predicate decides.

    No COALESCE: MIN/MAX both skip NULLs and both return NULL when every row
    is NULL, which is the calibration signal callers already branch on. Adding
    a 0 default here would turn "no weight logged" into "0 kg"."""
    overrides = _receipt_forms_sql(db_path, alias)
    if overrides:
        # The key has fixed-width nonnegative moved kg and reps. The suffix
        # is the original SQLite amount, including NULL for bodyweight. Thus
        # the raw amount and reps come from the same winning execution.
        effective = effective_load_sql(db_path, alias)
        ranked = ("MAX(CASE WHEN (" + effective + ") IS NOT NULL THEN "
                  "printf('%030.9f|%010d|', (" + effective + "), " + alias + ".reps) || "
                  "COALESCE(CAST(" + alias + ".weight_kg AS TEXT),'NULL') END)")
        return "CAST(NULLIF(SUBSTR(" + ranked + ",43),'NULL') AS REAL)"
    if assisted is True:
        return "MIN({a}.weight_kg)".format(a=alias)
    if assisted is False:
        return "MAX({a}.weight_kg)".format(a=alias)
    return ("CASE WHEN " + _assisted_predicate(db_path, alias) + " "
            "THEN MIN({a}.weight_kg) "
            "ELSE MAX({a}.weight_kg) END").format(a=alias)


# ---------------------------------------------------------------------------
# per-run cache -- the declared sources are read once, not once per set
# ---------------------------------------------------------------------------

_CTX_CACHE = {}


def context(db_path=None, program=None):
    """Cached AssistContext for `db_path`.

    Callers that also hold the parsed program.yaml may pass it; its
    `assisted: true` slots are merged into the cached name set. Every consumer
    in this tree runs as a short-lived command, so a process-lifetime cache is
    the whole lifetime of one answer."""
    ctx = _CTX_CACHE.get(db_path)
    if ctx is None:
        ctx = AssistContext(db_path, program)
        _CTX_CACHE[db_path] = ctx
        return ctx
    if program is not None:
        extra = assisted_names(None, program) - ctx.names
        if extra:
            ctx.names = frozenset(ctx.names | extra)
            if not ctx.series:
                ctx.series = bodyweight_series(db_path)
    return ctx


def reset_cache():
    """Drop the cache. Tests that rebuild a DB between cases need this."""
    _CTX_CACHE.clear()
    _FORMS_CACHE.clear()
