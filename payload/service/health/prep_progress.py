"""Reconcile prep by the performed drill, retaining durable write sequences.

Sequence numbers locate SQLite rows; they are not drill identities. A changed
consult/order must neither finish a different drill nor overwrite an old one.
Equipment/custom variants retain their own codes (no movement-family folding).
"""
import sqlite3
from collections import defaultdict


def replaced_by(sid, exercise):
    """`exercise` and every lift it replaced by a swap this session: prep done
    for the lift that left counts for its replacement (AHLT-82)."""
    names = {exercise}
    try:
        import session_flow as F
        swaps = (F.load(sid) or {}).get('swaps') or []
    except Exception:  # noqa: BLE001 -- no ledger: only the lift itself
        return names
    for r in reversed(swaps):
        if r.get('new') in names:
            names.add(r.get('old'))
    return names


def bind(drills, db, sid, exercise=None):
    """Copy a live ordered plan with stable _prep_seq and proven _prep_done.

    Each recorded row can satisfy one prescribed set only. Unknown/null codes
    prove nothing. Session rows follow the session across its hosting lifts;
    legacy slot-scoped mat rows may match on the current hosting lift too.
    Skips reserve their original sequence, but never become performed rows.
    """
    out = [dict(d, _prep_seq=d.get('_prep_seq', -100-i), _prep_done=False)
           for i, d in enumerate(drills)]
    if not db or sid is None:
        return out
    try:
        with sqlite3.connect('file:%s?mode=ro' % db, uri=True) as c:
            cols = {r[1] for r in c.execute('PRAGMA table_info(workout_sets)')}
            code = 'drill_code' if 'drill_code' in cols else 'NULL'
            kind = 'set_kind' if 'set_kind' in cols else "'prep'"
            rows = c.execute('SELECT set_seq, ' + code + ', slot_num, exercise_name, ' + kind +
                ' FROM workout_sets WHERE session_id=? AND set_seq<=-100'
                ' ORDER BY set_seq DESC, rowid', (sid,)).fetchall()
    except sqlite3.Error:
        rows = []
    import preparation_skip as PS
    skips = PS.records(db, sid)
    names = replaced_by(sid, exercise)
    has_session = any(d.get('prep_scope') == 'session' for d in out)
    reserved = {r[0] for r in rows if r[3] in names or
                (has_session and r[2] in (None, 0))}
    buckets = defaultdict(list)
    for seq, code, slot, name, kind in rows:
        if not code or kind != 'prep':
            continue
        for scope in ('session', 'slot'):
            if ((scope == 'session' and (slot in (None, 0) or name in names))
                    or (scope == 'slot' and slot not in (None, 0) and name in names)):
                buckets[(scope, code)].append((seq, True))
    for r in skips:
        if r['kind'] != 'prep_drill' or not r.get('code'):
            continue
        scope = 'session' if r.get('session_prep') else 'slot'
        if scope == 'slot' and r.get('exercise') not in names:
            continue
        seq = r['seq']
        reserved.add(seq)
        bucket = buckets[(scope, r['code'])]
        if not any(s == seq for s, _ in bucket):
            bucket.append((seq, False))
        bucket.sort(reverse=True)
    used = set()
    for i, d in enumerate(out):
        scope = d.get('prep_scope', 'slot')
        bucket = buckets[(scope, d.get('code'))]
        hit = next(((s, done) for s, done in bucket if s not in used), None)
        d['_prep_done'] = bool(hit and hit[1])
        if hit:
            seq = hit[0]
        else:
            seq = d.get('_prep_seq', -100-i)
            while seq in reserved or seq in used:
                seq -= 1
        d['_prep_seq'] = seq
        used.add(seq)
    return out


def completed(drills):
    return {d['_prep_seq'] for d in drills if d.get('_prep_done')}
