#!/usr/bin/env python3
"""step_engine.py -- ONE step engine for every step of a workout session.

WHY (owner 2026-11-20 06:5x, picked "B: working-set layout for every kind"
07:41). Mat drills, prep sets before a lift, power finisher, cardio and
cool-down each had their own state, renderer and write path; the lower-B day of
2026-11-19 showed seven defects (docs/reports/2026-11-20-health-step-unify,
INVENTORY D1-D7) that all come from "a second path forgot a rule". This module
is the one place the rules live.

  Step    {kind, block, code, name, host, muscles, cue, sets[Set]}
  Set     {seq, dose, load{kg,tool}|None, status, actual{kg,reps,rir}|None}
  state   {v, cued[codes], loads{code: kg}, actual{seq: {kg,reps,rir}}}
          -- the only thing the engine persists (in `.flow/<sid>.json` key
          `step`); done / pending come from the DB rows, never from here.

Kind differences are DATA (POLICY), never branches. Rules every kind shares
(code, not policy):
  1. a logged load carries to the step's remaining sets (D1/D2);
  2. the how-to is on the first set card of a movement only (D3);
  3. one button per row (D7);
  4. the stack-photo ask is main-lift-only, before set 1 (D4; AHLT-7) -- no
     prep / power / post kind can carry it, because POLICY.stack is False and
     `card()` never reads a stack line for them.
`log()` is the ONE write path: a tap is log() with the prescription, typed
"kg x reps" is log() with the owner's numbers.

Rendering is candidate B (RENDER.md): the "done" quote, the block's checklist
table re-sent, a short set card. Pure functions on plain dicts; stdlib only.
"""
import copy
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

VERSION = 1
DONE, SKIPPED, PENDING = 'done', 'skipped', 'pending'

# ---------------------------------------------------------------------------
# POLICY: one row per step kind. The four DB kinds (prep/ramp/working/hold)
# mirror set-table SET_KIND_DERIVATION (tests assert the agreement); `power`
# and the timed kinds are post-lift rows. set_kind 'post' is the token the kit
# schema already accepts for them; they are not written as workout_sets rows in
# this build (see RISK.md / the open items).
# ---------------------------------------------------------------------------
POLICY = {
    'mat':      dict(set_kind='prep', load='none', effort=None, input='tap', volume=False, table='check', stack=False, timer=False, mark_current=True),
    'primer':   dict(set_kind='prep', load='light', effort=None, input='tap', volume=False, table='check', stack=False, timer=False, mark_current=True),
    'setup':    dict(set_kind='ramp', load='ladder', effort=None, input='tap', volume=False, table='grid', stack=False, timer=False, mark_current=True),
    'ramp':     dict(set_kind='ramp', load='ladder', effort=None, input='tap', volume=False, table='grid', stack=False, timer=False, mark_current=True),
    'work':     dict(set_kind='working', load='progressed', effort='rir', input='reps_rir', volume=True, table='grid', stack=True, timer=False, mark_current=True),
    'hold':     dict(set_kind='hold', load='progressed', effort='rir', input='timer', volume=True, table='grid', stack=False, timer=True, mark_current=True),
    'power':    dict(set_kind='post', load='light', effort=None, input='tap', volume=False, table='check', stack=False, timer=False, mark_current=True),
    'interval': dict(set_kind=None, load='none', effort=None, input='timer', volume=False, table=None, stack=False, timer=True, mark_current=False),
    'circuit':  dict(set_kind=None, load='none', effort=None, input='timer', volume=False, table=None, stack=False, timer=True, mark_current=False),
    'cardio':   dict(set_kind=None, load='none', effort=None, input='timer', volume=False, table=None, stack=False, timer=True, mark_current=False),
    'cooldown': dict(set_kind=None, load='none', effort=None, input='timer', volume=False, table='check', stack=False, timer=True, mark_current=True),
}

# Post-lift block order is data (D6: `power` was a plan key nobody served).
POST_ORDER = ('power', 'finisher', 'circuit', 'cardio', 'cooldown')

# kind -> the post-block key it is served by
KIND_OF_BLOCK = {'power': 'power', 'finisher': 'interval', 'circuit': 'circuit',
                 'cardio': 'cardio', 'cooldown': 'cooldown'}


def policy(kind):
    return POLICY[kind]


def stack_ask_allowed(step, set_index):
    """AHLT-7: the stack-photo ask belongs to a main lift before its set 1."""
    return bool(POLICY[step['kind']]['stack']) and set_index == 0


# ---------------------------------------------------------------------------
# copy (i18n bundles; ko is the owner's language)
# ---------------------------------------------------------------------------
def _t(key, **kw):
    try:
        import ui_labels
        text = ui_labels.i18n(key, **kw)
        if text:
            return text
    except Exception:  # noqa: BLE001 -- copy missing never breaks the run
        pass
    return ''


def fmt(v):
    return ('%g' % v) if isinstance(v, float) else str(v)


# ---------------------------------------------------------------------------
# state
# ---------------------------------------------------------------------------
def new_state():
    return dict(v=VERSION, cued=[], loads={}, actual={})


def ensure_state(st):
    """The engine's slice of a flow state, created on first use."""
    cur = st.get('step')
    if not isinstance(cur, dict) or cur.get('v') != VERSION:
        cur = st['step'] = new_state()
    cur.setdefault('cued', [])
    cur.setdefault('loads', {})
    cur.setdefault('actual', {})
    return cur


def migrate_flow_state(st):
    """`.flow` state saved by dev.16 (22aa87b1) -> the step slice (RISK.md).

    `facts.prep_loads` {code: kg} becomes `step.loads`; the prep primer
    snapshot (`prep.primer`: lines/card/actions text) is dropped -- it is
    re-derived from the live prescription on the next frame, so nothing the
    owner sees depends on the stale text; a prep card's cursor is its DB rows.
    Idempotent. Returns True when something moved."""
    moved = False
    step = st.get('step')
    fresh = not (isinstance(step, dict) and step.get('v') == VERSION)
    step = ensure_state(st)
    facts = st.get('facts') or {}
    old = facts.get('prep_loads')
    if isinstance(old, dict):
        for code, kg in old.items():
            step['loads'].setdefault(code, kg)
        facts.pop('prep_loads', None)
        moved = True
    prep = st.get('prep')
    if isinstance(prep, dict) and isinstance(prep.get('primer'), dict):
        # keep that a primer is on screen (the flag); the card the owner sees
        # stays as it was drawn (a re-render of this frame shows it), every
        # later card is built by the engine from the DB rows + `step.loads`
        old_primer = prep['primer']
        lines = old_primer.get('lines') or []
        if lines and not prep.get('table'):
            prep['table'] = '\n'.join([lines[0], '```'] + lines[1:] + ['```'])
        if old_primer.get('card'):
            prep['card'] = list(old_primer['card'])
        if old_primer.get('button'):
            prep['button'] = old_primer['button']
        prep['primer'] = True
        moved = True
    return moved or fresh


# ---------------------------------------------------------------------------
# steps
# ---------------------------------------------------------------------------
def make_set(seq, dose='', kg=None, tool=None, status=PENDING, actual=None,
             rest_sec=None):
    s = dict(seq=seq, dose=dose, load=None, status=status, actual=actual)
    if kg is not None:
        s['load'] = dict(kg=kg, tool=tool)
    if rest_sec:
        s['rest_sec'] = rest_sec
    return s


def make_step(kind, code, name, sets, block=None, host='', muscles='',
              cue=(), note=''):
    if kind not in POLICY:
        raise KeyError('no POLICY row for step kind %r' % (kind,))
    return dict(kind=kind, code=code, name=name, sets=list(sets),
                block=block or kind, host=host, muscles=muscles,
                cue=list(cue), note=note)


def apply_state(steps, state):
    """Carry (rule 1): a stated load replaces the load of every set of that
    movement that is not done; a done set shows what was performed."""
    steps = copy.deepcopy(steps)
    for st in steps:
        for s in st['sets']:
            got = (state.get('actual') or {}).get(str(s['seq'])) if s['status'] == DONE else None
            if got and s.get('load') is not None and got.get('kg') is not None:
                s['load'] = dict(s['load'], kg=got['kg'])
            elif (s['status'] != DONE and s.get('load') is not None
                  and st['code'] in (state.get('loads') or {})):
                s['load'] = dict(s['load'], kg=state['loads'][st['code']])
    return steps


def cursor(steps):
    """(step index, set index) of the first set not done/skipped, or None."""
    for i, st in enumerate(steps):
        for k, s in enumerate(st['sets']):
            if s['status'] not in (DONE, SKIPPED):
                return i, k
    return None


# ---------------------------------------------------------------------------
# THE write path
# ---------------------------------------------------------------------------
def log(state, step, k, kg=None, reps=None, rir=None):
    """Log set `k` of `step`. A tap passes nothing (the prescription is the
    result); typed text passes the owner's numbers. Returns what the row
    records: dict(seq, kg, reps, rir). Mutates `state` (carry, cued, actual) --
    the only write the engine makes, so a rule cannot be forgotten on one
    path: there is no other path."""
    s = step['sets'][k]
    out = dict(seq=s['seq'], kg=None, reps=reps, rir=rir)
    if s.get('load') is not None:
        out['kg'] = kg if kg is not None else s['load']['kg']
        # rule 1: every later set of this movement takes the stated load
        if kg is not None and kg != s['load']['kg']:
            state.setdefault('loads', {})[step['code']] = kg
        elif kg is not None:
            state.setdefault('loads', {}).setdefault(step['code'], kg)
    state.setdefault('actual', {})[str(s['seq'])] = {
        key: val for key, val in out.items() if key != 'seq' and val is not None}
    cued = state.setdefault('cued', [])
    if step['code'] not in cued:
        cued.append(step['code'])
    return out


def weight(state, step, kg):
    """A bare typed load ("47 kg"): the same carry, no set logged."""
    state.setdefault('loads', {})[step['code']] = kg
    return kg


# ---------------------------------------------------------------------------
# candidate B rendering
# ---------------------------------------------------------------------------
def _bits(*parts):
    return ' \u00d7 '.join(p for p in parts if p)


def _load_text(s):
    ld = s.get('load')
    return ('%skg' % fmt(ld['kg'])) if ld else ''


def row_label(step, s, n):
    """A checklist row's text (no marker): single-set steps read name + dose;
    multi-set steps lead with the set number."""
    tail = _bits(_load_text(s), s.get('dose'))
    head = step['name'] if len(step['sets']) == 1 else '%s \u00b7 %s' % (
        _t('health.step.set_n', n=n), step['name'])
    return '%s \u00b7 %s' % (head, tail) if tail else head


def table(steps, block, current=None, title=None, foot=None, kind=None):
    """The block's checklist (fenced). `current` = (step index, set index) of
    the current row. ONE builder (card_lib.render_prep_table) for mat / prep /
    power / cooldown; only the header and footer differ, by kind."""
    import card_lib
    rows, cur_row, n_done, total = [], None, 0, 0
    members = [(i, st) for i, st in enumerate(steps) if st['block'] == block]
    for i, st in members:
        for k, s in enumerate(st['sets']):
            done = s['status'] == DONE
            n_done += done
            if current == (i, k):
                cur_row = total
            total += 1
            rows.append((row_label(st, s, k + 1),
                         'skipped_by_user' if s['status'] == SKIPPED else done,
                         '', st.get('zone')))
    if not members:
        return []
    first = members[0][1]
    kind = kind or first.get('table_kind') or first['kind']
    count = None
    host = first.get('host') or ''
    if kind in ('primer', 'power'):
        count = _t('health.step.count_drills' if first.get('multi') else 'health.step.count_sets',
                   done=n_done, total=total)
    if title is None and kind == 'primer':
        title = _t('health.step.title_primer', host=host)
    if title is None and kind == 'power':
        title = _t('health.step.title_power', name=first['name'])
    if foot is None:
        if first.get('nav'):
            foot = first['nav']
        elif kind in ('mat', 'primer') and host:
            foot = _t('health.step.next_lift', host=host)
        elif kind == 'power':
            foot = _t('health.step.power_foot', sec=(first['sets'][0].get('rest_sec') or ''))
    lines = card_lib.render_prep_table(kind, rows, first.get('exercise_ko'), current=cur_row,
                                       title=title, count=count, foot=foot)
    return ['```'] + lines + ['```'] if lines else []


def done_quote(step, k, actual=None):
    """The done quote for the set just logged -- what it recorded (a typed
    result shows its own numbers; a tap shows the prescription)."""
    s = dict(step['sets'][k])
    actual = actual or {}
    if actual.get('kg') is not None and s.get('load') is not None:
        s['load'] = dict(s['load'], kg=actual['kg'])
    if actual.get('reps') is not None and s.get('dose'):
        s['dose'] = re.sub(r'\d+(?:-\d+)?(?=\D*$)', str(actual['reps']), s['dose'], count=1)
    if len(step['sets']) == 1 and not s.get('load'):
        label = '%s \u00b7 %s' % (step['name'], s['dose']) if s.get('dose') else step['name']
    else:
        label = '%s %s \u00b7 %s' % (step['name'], _t('health.step.set_n', n=k + 1),
                                _bits(_load_text(s), s.get('dose')))
    return _t('health.step.done_quote', label=label)


def now_line(step, k, how_shown):
    """The set card's one line. Omitted under a how-to of a single-set step
    that carries no load (the how-to title already says it)."""
    s = step['sets'][k]
    if how_shown and len(step['sets']) == 1 and not s.get('load'):
        return None
    which = (_t('health.step.which', n=k + 1, total=len(step['sets']))
             if len(step['sets']) > 1 else '')
    bits = ' \u00b7 '.join(x for x in (_load_text(s), s.get('dose')) if x)
    return _t('health.step.now', which=which, name=step['name'], bits=bits)


def how_to(step, state):
    """The step's how-to lines, on the first set card of a movement only."""
    # a movement with a done set has been cued, whatever the saved state says
    # (the DB rows are the cursor, so a migrated or lost state cannot repeat it)
    if (step['code'] in (state.get('cued') or [])
            or any(s['status'] == DONE for s in step['sets'])):
        return []
    return list(step.get('cue') or [])


def keyboard(step, k):
    """One button per row (rule 3). Taps carry no number: the prescription is
    the result (typed text is the other input)."""
    pol = POLICY[step['kind']]
    s = step['sets'][k]
    if pol['input'] == 'timer':
        return [[dict(text=_t('health.post.btn.start'), kind='start')]]
    # a done-tap means the top of a rep range (5-8 reps -> 8 reps)
    dose = re.sub(r'\d+-(\d+)', r'\1', s.get('dose') or '')
    what = _bits(_load_text(s), dose) if (len(step['sets']) > 1 or s.get('load')) else ''
    text = _t('health.step.btn_done', what=what) if what else _t('health.step.btn_done_bare')
    return [[dict(text=text, kind='done')]]


def card(step, k, state):
    """The short set card: how-to (first set of a movement), the now line,
    then nothing else -- never a stack ask for a non-lift kind (rule 4)."""
    how = how_to(step, state)
    now = now_line(step, k, bool(how))
    return how + ([now] if now else [])


def frame_parts(steps, state, last_done=None, foot=None, title=None):
    """The B message sequence for the cursor's set: dict(done, table, card,
    keyboard, step, set). `last_done` = (step index, set index) just logged."""
    steps = apply_state(steps, state)
    cur = cursor(steps)
    done = [done_quote(steps[last_done[0]], last_done[1])] if last_done else []
    if cur is None:
        return dict(done=done, table=None, card=[], keyboard=[], step=None, set=None)
    i, k = cur
    st = steps[i]
    return dict(done=done,
                table=table(steps, st['block'], cur, title=title, foot=foot),
                card=card(st, k, state), keyboard=keyboard(st, k), step=i, set=k)


def steps_from_rows(rows, host='', table_kind='mat', nav=None, cue=(), cue_for=None):
    """Checklist rows [(display, done, dose[, zone])] (exercise-enter
    prep_table_data) -> one Step per row, one set each. `cue_for(i)` -> the
    how-to lines of the row that is the cursor; `nav` is the footer line."""
    out = []
    for i, r in enumerate(rows):
        st = make_step('mat', r[0], r[0],
                       [make_set(-1 - i, r[2] if len(r) > 2 else '',
                                 status=(DONE if r[1] is True else SKIPPED if r[1] == 'skipped_by_user'
                                         else PENDING))],
                       block='mat', host=host)
        st['table_kind'] = table_kind
        if len(r) > 3 and r[3]:
            st['zone'] = r[3]
        if nav:
            st['nav'] = nav
        out.append(st)
    cur = cursor(out)
    if cur and cue_for:
        out[cur[0]]['cue'] = list(cue_for(cur[0]))
    return out


def cooldown_steps(block, dose_of):
    """The cooldown block's rows as Steps (one set each); `dose_of(row)` is the
    row's dose words. Status maps from the post-block row status."""
    out = []
    for i, r in enumerate(block.get('rows') or ()):
        status = r.get('status')
        out.append(make_step('cooldown', r.get('code') or str(i), r.get('display') or '',
                             [make_set(i, dose_of(r),
                                       status=DONE if status == 'done' else SKIPPED if status == 'skipped' else PENDING)],
                             block='cooldown'))
    return out


# ---------------------------------------------------------------------------
# post-lift blocks as steps (D6)
# ---------------------------------------------------------------------------
def power_steps(block, cue=(), muscles='', name=None, host=''):
    """The `power` post block ({key:'power', pick, name, sets, rep_range,
    rest_sec}) as one Step whose sets are the prescribed sets."""
    lo_hi = block.get('rep_range') or []
    dose = ('%d-%d%s' % (lo_hi[0], lo_hi[1], _t('health.step.reps'))
            if len(lo_hi) == 2 and lo_hi[0] != lo_hi[1]
            else '%d%s' % (lo_hi[0], _t('health.step.reps')) if lo_hi else '')
    sets = []
    rows = block.get('rows') or []
    for n in range(int(block.get('sets') or 0)):
        status = (rows[n].get('status') if n < len(rows) else None) or PENDING
        sets.append(make_set(n + 1, dose=dose,
                             status=DONE if status == 'done' else SKIPPED if status == 'skipped' else PENDING,
                             rest_sec=block.get('rest_sec')))
    return make_step('power', block.get('pick') or 'power', name or block.get('name') or '',
                     sets, block='power', host=host, muscles=muscles, cue=cue)
