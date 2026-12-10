"""Stated exercise preferences in the kit's per-user ledger_preference.

Taxonomy tags describe exercises, not taste. Training policy bundles are
versioned prescription policy. The existing preference topic/detail store is
the home for owner statements, independent of program restarts and slot IDs.
Writes use the kit's preference_add API; no pack-owned schema or mirror.
"""
import contextlib
import datetime
import json
import os
import re
import sqlite3

TOPIC = 'exercise'
DISLIKE_REASONS = {'dislike', 'owner_dislike'}
TEMPORARY_REASONS = {'occupied', 'busy', 'equipment_busy', 'equipment-busy'}


def excluded(db):
    """Active exclusions keyed by catalog ID. Pre-074 stores contain none."""
    if db is None:
        return {}
    import db_memo
    return db_memo.get('excluded', db, [], lambda: _excluded(db))


def _excluded(db):
    with contextlib.closing(sqlite3.connect(
            'file:%s?mode=ro' % os.path.abspath(db), uri=True)) as conn:
        columns = {r[1] for r in conn.execute('PRAGMA table_info(ledger_preference)')}
        if not {'topic', 'detail'} <= columns:
            return {}
        rows = conn.execute("SELECT item, detail FROM ledger_preference "
                            "WHERE topic=? AND status='active'", (TOPIC,)).fetchall()
    result = {}
    for exercise, raw in rows:
        try:
            detail = json.loads(raw or '{}')
        except (TypeError, ValueError):
            continue
        if (isinstance(detail, dict) and detail.get('verdict') == 'exclude'
                and detail.get('exercise_id') == exercise):
            result[exercise] = detail
    return result


def record_exclusion(db, exercise, owner_words, date=None):
    """Persist a stated rejection through the kit's idempotent product API."""
    if not db:
        raise ValueError('exclusion requires the user database')
    if not isinstance(owner_words, str) or not owner_words.strip():
        raise ValueError('exclusion requires the owner words')
    if not isinstance(exercise, str) or not re.fullmatch(r'[a-z][a-z0-9_]*', exercise):
        raise ValueError('exclusion requires a catalog exercise ID')
    day = str(datetime.date.fromisoformat(str(date)) if date else datetime.date.today())
    detail = dict(exercise_id=exercise, verdict='exclude',
                  owner_words=owner_words, date=day)
    import ax_engine
    kit = ax_engine._lk()
    if not callable(getattr(kit, '_anchor_mod', None)):
        raise RuntimeError('kit preference-add API (migration 074) is required')
    with contextlib.closing(sqlite3.connect(
            'file:%s?mode=rw' % os.path.abspath(db), uri=True)) as conn:
        kit._apply_pragmas(conn)
        if not conn.execute('SELECT 1 FROM exercise_pattern WHERE exercise_name=?',
                            (exercise,)).fetchone():
            raise ValueError('unknown catalog exercise: ' + exercise)
        with conn:
            return kit._anchor_mod().preference_add(
                kit, conn, TOPIC, exercise, polarity='inviolable',
                note=owner_words, detail=detail, source='owner')


def note_swap(db, exercise, reason, owner_words=None, now=None):
    """Only an explicit dislike is durable; availability and generic swaps aren't."""
    if not isinstance(reason, str):
        return None
    code = reason.strip().lower()
    if code in TEMPORARY_REASONS:
        return None
    if code not in DISLIKE_REASONS:
        return None
    words = owner_words
    day = datetime.datetime.fromtimestamp(now).date() if now is not None else None
    return record_exclusion(db, exercise, words, day)


def summary(names):
    if not names:
        return ''
    from ui_labels import exercise_ko, i18n
    return i18n('health.preference.exercises_skipped',
                names=', '.join(exercise_ko(n) for n in sorted(set(names))))


def restore(db, exercise):
    """Retire active exclusion rows through the kit; preserve their history."""
    if not isinstance(exercise, str) or not re.fullmatch(r'[a-z][a-z0-9_]*', exercise):
        raise ValueError('restore requires a catalog exercise ID')
    import ax_engine
    kit = ax_engine._lk()
    with contextlib.closing(sqlite3.connect(
            'file:%s?mode=rw' % os.path.abspath(db), uri=True)) as conn:
        kit._apply_pragmas(conn)
        rows = conn.execute("SELECT id, detail FROM ledger_preference WHERE "
            "topic=? AND item=? AND status='active'", (TOPIC, exercise)).fetchall()
        ids = []
        for pid, raw in rows:
            try:
                detail = json.loads(raw or '{}')
            except ValueError:
                continue
            if detail.get('verdict') == 'exclude' and detail.get('exercise_id') == exercise:
                ids.append(pid)
        with conn:
            retired = [kit._anchor_mod().preference_retire(conn, pid) for pid in ids]
    return dict(exercise=exercise, status='restored', retired=retired)
