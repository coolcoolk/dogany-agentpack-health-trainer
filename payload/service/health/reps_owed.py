"""Sets the owner reported without reps (AHLT-146).

"leg press 40kg, 4 sets" is a fact the ledger keeps at once under
st['reps_owed'] and stored with the session (session_state.owed), where no
ledger expiry reaches them; the engine asks the reps with one button per count of the
lift's target range. workout_sets rows are written only from the owner's own
counts, so no rep is ever invented. Close never waits: the close card says the
reps are missing, and a later answer fills the same rows.
"""
import contextlib
import glob
import os
import re
import sqlite3
import time

import session_flow as F


def load_text(entry):
    return '' if entry.get('kg') is None else '%skg' % F._fmt(entry['kg'])


def summary(entry):
    """The owner-approved close-card line: load, set count, reps missing."""
    key = 'row' if entry.get('kg') is not None else 'row_no_load'
    return F._t('health.flow.reps_owed.' + key, load=load_text(entry), n=entry['sets'])


def _ledger(sid):
    """(state, rebuilt). With the ledger expired, a closed one is rebuilt from
    the session's stored owed sets, good for taking the answer only."""
    import emit
    import session_state
    st = F.load(sid)
    if st is not None:
        return st, False
    entries = session_state.owed(sid)
    if not entries:
        return None, False
    st = F._new_state(sid, dict(
        env=next(iter(entries.values()))['env'],
        lifts=[e['plan'] for e in entries.values()],
        version_floor=max(emit.last_emitted(sid), emit.high_water(sid))), time.time())
    st.update(state=F.S8, reps_owed=entries)
    return st, True


@contextlib.contextmanager
def _open(sid):
    """The session's ledger for one answer; a rebuilt one is removed after."""
    st, rebuilt = _ledger(sid)
    if rebuilt:
        with F._Lock(sid):
            F.save(sid, st)
    try:
        yield st
    finally:
        if rebuilt:
            with F._Lock(sid):
                os.remove(F._path(sid))


def _range(st, name):
    import rep_targets
    lo, hi = (lambda rr: (rr[0], rr[-1]))(rep_targets.band(st['plan'][name]))
    if lo is None or hi is None:
        reps = int((F.decide(st, name) or {}).get('reps') or 10)
        return range(max(reps - 2, 1), reps + 3)
    return range(int(lo), int(hi) + 1)


def keyboard(sid, st, name, qid):
    def button(label, arg):
        return F._btn(label, F._cb(sid, st, 'owed', '%s.%s' % (qid, arg), commit=True))
    counts = [button(str(n), n) for n in _range(st, name)]
    rows = [counts[i:i + 5] for i in range(0, len(counts), 5)]
    return rows + [[button(F._t('health.flow.reps_owed.type'), 'type')]]


def _show(sid, frame):
    """The question / receipt itself: never replaced by an entry or prep card."""
    import emit
    receipt = emit.post(frame, sid)
    print('\n'.join(emit.stdout_lines(receipt, frame)))
    return receipt


_COUNT_WORDS = {1: '한|하나|one', 2: '두|둘|two', 3: '세|셋|three', 4: '네|넷|four', 5: '다섯|five',
                6: '여섯|six', 7: '일곱|seven', 8: '여덟|eight', 9: '아홉|nine', 10: '열|ten'}
_SET_WORD = r'(?:세트|셋트|셋|sets?(?![a-z]))'


def said_set_count(words, sets):
    """True when the owner's own words give this number of sets."""
    number = r'(?<![\d.])%d' % sets
    if sets in _COUNT_WORDS:
        number = r'(?:%s|%s)' % (number, _COUNT_WORDS[sets])
    return bool(re.search(r'%s\s*%s|%s\s*(?<![\d.])%d(?![\d.]|\s*(?:kg|킬로|키로))'
                          % (number, _SET_WORD, _SET_WORD, sets), str(words), re.I))


def _reenter(sid, name):
    """The lift in hand, ended only by sets now gone from it, gets its card back."""
    import flow_adapter as A
    st = F.load(sid)
    if st['state'] == F.S6 and st.get('lift') == name and name not in st['closed']:
        env = st.get('env') or {}
        frame = F.locked_step(sid, 'enter', {'lift': name})
        A.post(sid, frame, env.get('db'), env.get('program'), quiet=False)


def _release(st, name):
    """A lift that no longer holds its planned count owes sets again."""
    if (name in st['closed'] and name in st['order']
            and len(F._working(st, name)) + (st['reps_owed'].get(name) or {}).get('sets', 0)
            < int(F._lift(st, name).get('sets') or 0)):
        st['closed'].remove(name)


def _owed_lift(st, named):
    import flow_adapter as A
    pending = (st or {}).get('reps_owed') or {}
    name = A._resolve_named_lift(st, named) if st else None
    if name not in pending:
        hits = [n for n in F.lift_hits(st, named)[0] if n in pending] if st else []
        name = hits[0] if len(hits) == 1 else None
    if name is None:
        raise F.FlowError('no_reps_owed', str(named))
    return name


def drop(sid, named):
    """The owner takes back sets reported without reps: (lift, set count)."""
    with _open(sid) as st:
        name = _owed_lift(st, named)
        with F._Lock(sid):
            saved = F.load(sid)
            entry = saved['reps_owed'].pop(name)
            _release(saved, name)
            F.save(sid, saved)
        _reenter(sid, name)
    return name, entry['sets']


def move(sid, named, to, display=None):
    """The owner says the owed sets were another lift: they move there with
    their load and count, and the reps question is asked for that lift."""
    import flow_adapter as A
    with _open(sid) as st:
        old = _owed_lift(st, named)
        env = st.get('env') or {}
        new = A._resolve_named_lift(st, to)
        if new is None:
            new, display = A.resolve_catalog(to, env.get('db'), None, display, sid=sid)
        if new == old:
            raise F.FlowError('same_lift', old)
        if new not in st['plan']:
            F.add_lifts(sid, [A._added_entry(sid, st, new, display, st['reps_owed'][old]['sets'],
                                             env.get('db'), env.get('program'))])
        with F._Lock(sid):
            saved = F.load(sid)
            owed = saved['reps_owed']
            entry, there = owed[old], owed.get(new)
            if there and there['kg'] != entry['kg']:
                raise F.FlowError('reps_owed_other_load', new)
            del owed[old]
            qid = int(time.time() * 1000)
            entry = dict(entry, qid=qid, sets=entry['sets'] + (there or {}).get('sets', 0),
                         plan=dict(F._lift(saved, new)))
            owed[new] = entry
            _release(saved, old)
            if (len(F._working(saved, new)) + entry['sets'] >= int(F._lift(saved, new).get('sets') or 0)
                    and new not in saved['closed'] and new != saved.get('lift')):
                saved['closed'].append(new)
            F.save(sid, saved)
        _reenter(sid, old)
        with F._Lock(sid):
            saved = F.load(sid)
            question = F._t('health.flow.reps_owed.ask', lift=F._disp(saved, new),
                            load=load_text(saved['reps_owed'][new]),
                            n=entry['sets']).replace('  ', ' ')
            frame = F._frame(sid, saved, [question], keyboard(sid, saved, new, qid))
            saved['reps_owed'][new]['screens'] = [saved['version']]
            F.save(sid, saved)
        _show(sid, frame)
    return old, new


def ask(sid, named, sets, kg=None, display=None, owner_words=None):
    import flow_adapter as A
    import ui_labels
    st = F.load(sid)
    if st is None:
        raise F.FlowError('no_session', str(sid))
    if st['state'] not in F.ACTIVE:
        raise F.FlowError('session_closed', str(sid))
    if not 1 <= int(sets) <= 20:
        raise F.FlowError('sets_out_of_range', str(sets))
    if owner_words is not None and not said_set_count(owner_words, int(sets)):
        raise F.FlowError('sets_not_said', "the owner's words give no count of %d sets, so nothing "
                          'was recorded. A change of exercise is flow swap (--kg for a weight said '
                          'with it); otherwise ask how many sets.' % int(sets))
    env = st.get('env') or {}
    name = A._resolve_named_lift(st, named)
    if name is None:
        name, display = A.resolve_catalog(named, env.get('db'), None, display, sid=sid)
        if name not in st['plan']:
            entry = A._added_entry(sid, st, name, display, sets, env.get('db'), env.get('program'))
            F.add_lifts(sid, [entry])
    if ui_labels.prescription_is_hold(F.load(sid)['plan'][name]):
        raise F.FlowError('hold_lift', 'a timed lift has no rep count: %s' % name)
    frame = F.locked_step(sid, 'reps_ask', dict(lift=name, sets=int(sets), kg=kg,
                                                owner_words=owner_words))
    return name, _show(sid, frame)


def _write(sid, st, name, entry, reps):
    """All rows in ONE transaction through set-add (no timer, no inferred value)."""
    import execution_identity
    import flow_adapter as A
    import request_cache
    env = st.get('env') or {}
    conn = sqlite3.connect(env['db'])
    conn.row_factory = sqlite3.Row
    receipts, rows, token = [], [], 'reps-owed-%s' % entry['qid']
    try:
        with F._Lock(sid):
            saved = F.load(sid)
            saved['repair'] = {'lift': name, 'token': token}
            F.save(sid, saved)
        conn.execute('BEGIN IMMEDIATE')
        top = conn.execute('SELECT MAX(set_seq) FROM workout_sets WHERE session_id=? AND '
                           'exercise_name=? AND set_seq>=1', (sid, name)).fetchone()[0] or 0
        for seq, count in enumerate(reps, top + 1):
            row = dict(seq=seq, kg=entry.get('kg'), reps=count, rir=None)
            p = A._run_repair_write(sid, st, name, row, token, False, conn, receipts)
            got = conn.execute('SELECT id,reps FROM workout_sets WHERE session_id=? AND '
                               'exercise_name=? AND set_seq=?', (sid, name, seq)).fetchone()
            if p.returncode != 0 or not got or got['reps'] != count:
                raise F.FlowError('set_add_failed', (p.stderr or p.stdout)[-200:].strip())
            rows.append(dict(row, row_id=got['id']))
        conn.commit()
        request_cache.clear()
        for receipt in receipts:
            execution_identity.finish(conn, receipt)
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
        with F._Lock(sid):
            saved = F.load(sid)
            saved.pop('repair', None)
            F.save(sid, saved)
    return rows


def fill(sid, reps, lift=None):
    """The owner's counts: one number for every set, or one number per set."""
    with _open(sid) as st:
        return _fill(sid, st, reps, lift)


def _fill(sid, st, reps, lift):
    import flow_adapter as A
    pending = (st or {}).get('reps_owed') or {}
    if lift:
        name = A._resolve_named_lift(st, lift) if st else None
    else:
        name = max(pending, key=lambda n: pending[n]['qid']) if pending else None
    if name not in pending:
        raise F.FlowError('no_reps_owed', str(lift or sid))
    entry = pending[name]
    reps = [int(r) for r in reps]
    if len(reps) == 1:
        reps = reps * entry['sets']
    if len(reps) != entry['sets'] or min(reps) < 1:
        raise F.FlowError('reps_count', 'expected 1 or %d counts' % entry['sets'])
    rows = _write(sid, st, name, entry, reps)
    shown = reps[:1] if len(set(reps)) == 1 else reps
    counts = F._t('health.flow.reps_owed.counts', n='/'.join(map(str, shown)))
    record = F._t('health.flow.reps_owed.filled', lift=F._disp(st, name),
                  load=load_text(entry), n=entry['sets'], reps=counts).replace('  ', ' ')
    args = dict(lift=name, rows=rows, record=record)
    if F.load(sid)['state'] in F.ACTIVE:
        frame = F.locked_step(sid, 'reps_filled', args)
        if frame.get('lift') != name:
            env = st.get('env') or {}
            receipt = A.post(sid, frame, env.get('db'), env.get('program'), quiet=False)
        else:
            receipt = _show(sid, frame)
        if frame.get('state') == F.S7:
            A.start_post_blocks(sid)
    else:
        # A closed session takes the rows and one receipt; nothing reopens.
        with F._Lock(sid):
            saved = F.load(sid)
            F.take_owed(saved, name, rows, time.time())
            frame = F._frame(sid, saved, [record])
            F.save(sid, saved)
        receipt = _show(sid, frame)
    print('FLOW_REPS_SAVED sid=%s lift=%s sets=%d' % (sid, name, len(rows)))
    return receipt


def latest_session(lift=None):
    """The most recently asked session that still owes reps (for `lift`)."""
    import flow_adapter as A
    import session_state
    found = []
    for path in glob.glob(str(session_state.root() / '.reps-owed' / '*.json')):
        sid = os.path.basename(path)[:-5]
        if sid.isdigit():
            pending = session_state.owed(sid)
            if pending:
                found.append((max(e['qid'] for e in pending.values()), sid))
    for _qid, sid in sorted(found, reverse=True):
        if not lift:
            return sid
        st = _ledger(sid)[0]
        if A._resolve_named_lift(st, lift) in (st.get('reps_owed') or {}):
            return sid
    raise F.FlowError('no_reps_owed', str(lift or 'any session'))


def typed_answer(st, raw):
    """(lift, counts) when a bare count answers the question on screen: the
    question is the latest frame, or the session is already closed."""
    match = F.typed_match('reps_owed_answer', raw)
    pending = (st or {}).get('reps_owed') or {}
    if not match or not pending:
        return None
    name = max(pending, key=lambda n: pending[n]['qid'])
    counts = [int(n) for n in re.findall(r'\d+', match[1])]
    if len(counts) not in (1, pending[name]['sets']):
        return None
    # The question stays answerable until answered. Once other screens followed
    # it, only words that are plainly its own count: per-set ("씩") or one count
    # for each of three or more sets. A lone "12회" is then the open card's.
    if (st['state'] in F.ACTIVE and st['version'] not in pending[name]['screens']
            and '씩' not in str(raw) and not len(counts) >= 3):
        return None
    return name, counts


def tap(cb):
    """A reps button. Bound to its question, not to the card version: it stays
    good until that question is answered."""
    with _open(cb['sid']) as st:
        return _tap(cb, st)


def _tap(cb, st):
    sid = cb['sid']
    qid, _, value = cb['arg'].partition('.')
    name = next((n for n, e in ((st or {}).get('reps_owed') or {}).items()
                 if str(e['qid']) == qid), None)
    if name is None:
        print('FLOW_TAP_REPLAY')
        return 0
    if value == 'type':
        with F._Lock(sid):
            saved = F.load(sid)
            frame = F._frame(sid, saved, [F._t('health.flow.reps_owed.type_ask')])
            saved['reps_owed'][name]['screens'].append(saved['version'])
            F.save(sid, saved)
        _show(sid, frame)
        return 0
    fill(sid, [int(value)], lift=name)
    return 0


def typed_fill(sid, raw):
    """True when `raw` answered the owed question, expired ledger or not."""
    st = _ledger(sid)[0]
    answer = st and typed_answer(st, raw)
    if not answer:
        return False
    fill(sid, answer[1], lift=answer[0])
    return True
