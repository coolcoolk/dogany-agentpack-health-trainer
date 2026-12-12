"""The agreed first session, saved in the consult state beside the program."""
import datetime
from contextlib import closing
import importlib.util
import json
import os
import sqlite3
import sys


def _fatigue_model(db):
    """The same installed read model used by fatigue-brief, when available."""
    directory = os.environ.get('KIT_DB_DIR') or os.path.dirname(os.path.abspath(db))
    path = os.path.join(directory, 'muscle_fatigue.py')
    if not os.path.isfile(path):
        return None
    sys.path.insert(0, directory)  # the kit imports its workout_history sibling
    try:
        spec = importlib.util.spec_from_file_location('program_start_fatigue', path)
        model = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(model)
        return model
    finally:
        sys.path.remove(directory)


def _recent_fatigue(conn, db, day, workout_ids):
    """Fresh heatmap load, restricted to the recent actual set-bearing logs.

    Old/backdated imports can have recorded_at outside their workout date.
    Missing sessions or mapping holes make this source incomplete: the caller
    then uses the logged lifts directly instead of treating them as recovered.
    """
    try:
        model = _fatigue_model(db)
        if model is None:
            return None
        at = datetime.datetime.combine(day, datetime.time.max)
        tax = model.Taxonomy(conn)
        lib = model.Library(conn, tax)
        from split_choice import CREDIT_DAYS
        start = datetime.datetime.combine(day - datetime.timedelta(days=CREDIT_DAYS),
                                          datetime.time.min)
        sessions = model.load_sessions(conn, tax, lib, start, at)
        sessions = [s for s in sessions if s.workout_id in workout_ids]
        if ({s.workout_id for s in sessions if s.load} != workout_ids
                or any(s.unmapped for s in sessions)):
            return None
        present = set().union(*(set(s.load) for s in sessions))
        muscles = {tax.muscle_of(node) for node in present}
        muscles |= {node for node in present if tax.kind(node) == 'muscle'}
        # The heatmap's residual/dose, without calculating unused ETAs or copy.
        return {m: model.residual_at(tax, sessions, m, at, present) / tax.dose(m)
                for m in muscles if m and tax.dose(m)}
    except (ImportError, OSError, sqlite3.Error, AttributeError, KeyError, TypeError, ValueError):
        return None  # pre-fatigue kit / incomplete taxonomy: logged-muscle lane


def first_choice(db, program, today, anchor=None):
    """Least recent muscle overlap, ties in rotation order, then saved forever.

    Targets are the actual program lifts' primary/secondary muscles, never
    split names (pressing still loads shoulders when chest is primary).
    The recent window is split_choice's existing calendar-day load window.
    Prefer the heatmap's residual/dose on those muscles; if unavailable or
    incomplete, count overlapping muscles of actual logged lifts.
    No history (or an old DB without muscle mapping) retains rotation[0].
    """
    rotation = program.get('rotation') or []
    if valid(anchor, rotation):
        return dict(index=rotation.index(anchor['session']), source='start_anchor')
    result = dict(index=0, source='no_history')
    if not rotation:
        return result
    from split_choice import CREDIT_DAYS
    from session_history import actual_predicate, working_predicate
    day = datetime.date.fromisoformat(str(today)[:10])
    try:
        with closing(sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True)) as conn:
            muscles = {}
            for name, muscle, role in conn.execute(
                    'SELECT exercise_name, muscle, role FROM exercise_muscle'):
                if role in ('primary', 'secondary'):
                    muscles.setdefault(name, set()).add(muscle)
            targets = []
            for code in rotation:
                exercises = ((program.get('days') or {}).get(code) or {}).get('exercises') or []
                targets.append(set().union(*(muscles.get(ex.get('name'), set())
                                             for ex in exercises)))
            if not all(targets):
                return dict(result, source='missing_targets')
            columns = {r[1] for r in conn.execute('PRAGMA table_info(workout_sets)')}
            performed = ("ws.set_kind IN ('working','hold')" if 'set_kind' in columns
                         else working_predicate(conn, 'ws'))
            rows = conn.execute(
                'SELECT DISTINCT w.id, ws.exercise_name FROM workouts w '
                'JOIN workout_sets ws ON ws.session_id=w.id '
                'WHERE w.date >= ? AND w.date <= ? AND ' + performed + ' AND '
                + actual_predicate(conn, 'ws'),
                ((day - datetime.timedelta(days=CREDIT_DAYS)).isoformat(),
                 day.isoformat())).fetchall()
            if not rows:
                return result
            load = _recent_fatigue(conn, db, day, {r[0] for r in rows})
            source = 'muscle_fatigue'
            if not load:
                trained = set().union(*(muscles.get(name, set()) for _, name in rows))
                load = dict.fromkeys(trained, 1)
                source = 'logged_muscles'
            scores = [sum(load.get(m, 0) for m in sorted(target)) for target in targets]
            return dict(index=min(range(len(rotation)), key=scores.__getitem__),
                        source=source, scores=scores)
    except sqlite3.Error:
        return result


def valid(anchor, rotation):
    if not isinstance(anchor, dict) or anchor.get('session') not in rotation:
        return False
    try:
        datetime.date.fromisoformat(anchor['date'])
    except (KeyError, TypeError, ValueError):
        return False
    checkpoint = anchor.get('after_set_id')
    return type(checkpoint) is int and checkpoint >= 0


def before_start(day, rotation, anchor):
    """A valid accepted program has no planned slots before its first date.

    Recorded sessions still count through rotation_offset; this boundary only
    gates planned cells and prescriptions, never rewrites performed history.
    Missing or invalid anchors retain the existing calendar/queue behaviour.
    """
    return (valid(anchor, rotation)
            and datetime.date.fromisoformat(str(day or datetime.date.today())[:10])
            < datetime.date.fromisoformat(anchor['date']))


def checkpoint(db):
    """Use log order, including backdated entries and existing open sessions."""
    conn = sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True)
    try:
        return conn.execute('SELECT COALESCE(MAX(id), 0) FROM workout_sets').fetchone()[0]
    finally:
        conn.close()


def attach(program, path):
    """Read ancillary state without changing the owner's program file."""
    from session_day_trim import source_path
    path = os.path.join(os.path.dirname(os.path.abspath(source_path(path))),
                        '.program-plan.json')
    try:
        with open(path, encoding='utf-8') as fh:
            anchor = in_force(json.load(fh), path).get('start_anchor')
    except (OSError, ValueError, AttributeError):
        anchor = None
    if valid(anchor, program.get('rotation') or []):
        program['_start_anchor'] = anchor
    else:
        program.pop('_start_anchor', None)
    return program


def rotation_offset(conn, rotation, before=None, anchor=None, exclude_session_id=None):
    """Next split index, bounded by the accepted program's log checkpoint.

    Without an anchor, retain the pin's historical workout-row behaviour.
    With one, only performed sets logged after acceptance advance the cycle;
    a backdated log or an already-open session is ordered by its workout date.
    A missing connection is a fresh program, starting at rotation[0].
    """
    if not rotation or conn is None:
        return 0
    clauses, args = [], []
    anchored = valid(anchor, rotation)
    if before is not None:
        clauses.append('w.date < ?')
        args.append(str(before))
    if exclude_session_id is not None:
        clauses.append('w.id != ?')
        args.append(exclude_session_id)
    if anchored:
        from session_history import actual_predicate
        clauses.append('EXISTS (SELECT 1 FROM workout_sets ws '
                       'WHERE ws.session_id=w.id AND ws.id > ? '
                       "AND ws.set_kind IN ('working', 'hold') AND "
                       + actual_predicate(conn, 'ws') + ')')
        args.append(anchor['after_set_id'])
    sql = ('SELECT s.code FROM workouts w JOIN session_type s '
           'ON s.id=w.session_type_id')
    if clauses:
        sql += ' WHERE ' + ' AND '.join(clauses)
    sql += ' ORDER BY w.date,' + ('w.created_at,' if anchored else '') + 'w.id'
    cursor = rotation.index(anchor['session']) if anchored else 0
    try:
        history = conn.execute(sql, args).fetchall()
    except sqlite3.Error:
        if anchored:
            raise  # an accepted program must never silently reuse old history
        return cursor
    for (code,) in history:
        if code in rotation:
            cursor = (rotation.index(code) + 1) % len(rotation)
    return cursor


def apply(result, program, conn, today=None, exclude_session_id=None):
    """Keep the queue inside the accepted program's rotation boundary.

    The session being served is excluded so reopening it keeps its lineup.
    Unanchored programs retain the kit's existing rotation result.
    """
    rotation = (program or {}).get('rotation') or []
    anchor = (program or {}).get('_start_anchor')
    if not valid(anchor, rotation):
        return result
    day = str(today or datetime.date.today())[:10]
    if day < anchor['date']:
        return result
    index = rotation_offset(conn, rotation, anchor=anchor,
                            exclude_session_id=exclude_session_id)
    return dict(result, next_split=rotation[index], deferred=[],
                pass_remaining=rotation[index:] + rotation[:index])


def before_first_line(program, today):
    """The accepted program's first session is still ahead: the existing
    "first session" line (date + day, health.plan.lead_first), else None.
    A plain "start a workout" before that date opens nothing (E5, owner
    2026-11-16); an explicit split or an off-plan session is a different ask."""
    rotation = (program or {}).get('rotation') or []
    anchor = (program or {}).get('_start_anchor')
    if not valid(anchor, rotation):
        return None
    day = str(today)[:10]
    if day >= anchor['date']:
        return None
    import ui_labels as UL
    d = datetime.date.fromisoformat(anchor['date'])
    when = UL.i18n('health.plan.day_when', month=d.month, day=d.day,
                   weekday=UL.weekday_full(UL.WEEKDAY_ORDER[d.weekday()]))
    start = anchor.get('time')
    if start:
        try:
            h, m = (int(x) for x in str(start).split(':', 1))
            part = next(p for top, p in ((6, 'dawn'), (12, 'morning'), (18, 'day'),
                                         (21, 'evening'), (24, 'night')) if h < top)
            h12 = h % 12 or 12
            said = (UL.i18n('health.plan.clock_hour', h=h12) if m == 0 else
                    UL.i18n('health.plan.clock_half', h=h12) if m == 30 else
                    UL.i18n('health.plan.clock_hm', h=h12, m=m))
            when += ' ' + UL.i18n('health.plan.clock_part_' + part) + ' ' + said
        except (ValueError, TypeError, StopIteration):
            pass
    first = anchor['session']
    return UL.i18n('health.plan.lead_first', when=when, first=first,
                   ieyo=UL.josa(first, '이에요', '예요')[len(first):])


# AHLT-133: 'written' means "the current draft is accepted" and an amendment
# drops it. 'published' holds what the last written program says about its
# days and sessions, so every reader of the program in force (pin, prep, flow,
# post-lift blocks, length) does not follow the draft. Preferences and safety
# facts are not here: they apply as soon as they are said.
PUBLISHED_KEYS = ('days', 'daytime', 'structure', 'start_anchor', 'trainer_fit',
                  'prep', 'cooldown', 'practice_blocks', 'cardio', 'cardio_by_split',
                  'time_receipt', 'time_plan', 'prep_difficulty',
                  'prep_difficulty_context', 'written_on')
# set only by the write step: proof of a write in states saved before
# 'published' ('calendar' / 'prep_file' since the first program write step)
_WRITE_MARKS = ('written', 'tail', 'tail_brief')
_WRITE_KEYS = ('calendar', 'prep_file')


def published_snapshot(state):
    kept = {k: state[k] for k in PUBLISHED_KEYS if k in state}
    if state.get('written'):
        kept['written_on'] = state['written']
    return json.loads(json.dumps(kept))


def ever_written(state):
    return (any(state.get(k) for k in _WRITE_MARKS)
            or any(k in state for k in _WRITE_KEYS))


def draft_pending(state):
    """The state's program fields are not the program in force: an amendment
    dropped 'written', or a cardio rerun is open on a written program."""
    return bool(not state.get('written') or state.get('cardio_redo'))


def in_force(state, state_path=None):
    """published_view for readers that served the state before any write too."""
    view = published_view(state, state_path)
    return state if view is None else view


def published_view(state, state_path=None):
    """The state as of the program in force, or None before the first write.
    `state_path` also finds a restart that predates 'published' (its archive)."""
    if draft_pending(state):
        kept = state.get('published')
        if kept is not None:
            rest = {k: v for k, v in state.items() if k not in PUBLISHED_KEYS}
            return dict(rest, **kept)
    if ever_written(state):
        return state
    if state_path is None:
        return None
    root = os.path.dirname(os.path.dirname(os.path.abspath(state_path)))
    try:
        names = os.listdir(os.path.join(root, '_archive'))
    except OSError:
        return None
    for name in sorted((n for n in names if n.startswith('restart-')), reverse=True):
        try:
            with open(os.path.join(root, '_archive', name, os.path.basename(state_path)),
                      encoding='utf-8') as fh:
                old = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(old, dict):
            view = published_view(old)
            if view is not None:
                return view
    return None
