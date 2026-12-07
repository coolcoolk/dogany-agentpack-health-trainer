"""Scoped owner decisions shared by compose, publication and daily serving.

Policy facts are data, never owner copy. Unknown or aggregate failures are
hard unless their cause is independently checked at the originating seam.
"""
import copy

POLICY = {
    'E-REGION-COVERAGE': 'region_coverage', 'E-SESSION-BUDGET': 'session_duration',
    'E-CORE-CAP': 'core_work', 'E-CORE-PRACTICE': 'core_work',
    'E-UNILATERAL': 'unilateral_floor', 'E-MAIN-SLOT': 'main_lift_scope',
    'E-MAIN-SPINAL': 'main_order', 'E-ORDER': 'exercise_order',
    'E-ORDER-REGION': 'region_order', 'E-ORDER-BACK-AND-FORTH': 'region_order',
    'E-COMPLEXITY': 'technical_work', 'E-GOAL-COVERAGE': 'goal_coverage',
    'E-CALVES-CAP': 'calf_frequency', 'E-AB-VARIETY': 'repeated_lift',
    'E-AB-GRIP': 'repeated_grip', 'E-CAUTION-FIT': 'caution_exposure',
    'E-FATIGUE-STACK': 'load_overlap', 'E-SHOULDER-PULL': 'pull_coverage',
    'E-PLANE-REPEAT': 'plane_coverage', 'E-COVERAGE': 'movement_coverage',
    'E-COVERAGE-PAIR': 'movement_variety', 'E-REGION-LONE': 'region_frequency',
    'E-ISOLATION-REPEAT': 'isolation_overlap', 'E-PREP-BUDGET': 'preparation_duration',
    'E-PREP-KINDS': 'preparation_scope', 'E-FOCUS': 'focus_change',
    'E-SWAP-TABLE': 'exercise_substitution',
}


HARD_CONSTRAINTS = frozenset({"E-SESSION-BUDGET", "E-PREP-BUDGET", "E-CAUTION-FIT", "E-FATIGUE-STACK"})
for _code in HARD_CONSTRAINTS:
    POLICY.pop(_code, None)


def decisions(state):
    return state.get('owner_choices') or {}


def days(state):
    return set(decisions(state)) | set(state.get('owner_session_picks') or {})


def partition(errors, state, facts):
    """Only known policy causes on the recorded scope become facts.

    E-SHORTLIST and infeasible aggregates deliberately stay hard: neither
    establishes that an exercise is safe or has a resolved catalog identity.
    """
    scoped = days(state)
    hard = []
    for error in errors:
        code, _, path = error.partition('\t')
        path = path.split('\t', 1)[0]
        day = next((d for d in scoped if path == d or path.startswith(d + '.')
                    or path == 'days.' + d or path.startswith('days.' + d + '.')
                    or path.startswith('days.' + d + '[')
                    or path == 'prep.' + d), None)
        if code in POLICY and (day or scoped and path == 'days'):
            fact = {'kind': POLICY[code], 'day': day, 'scope': 'session' if day else 'cycle'}
            if fact not in facts:
                facts.append(fact)
        else:
            hard.append(error)
    return hard


def record(state, baseline, requested, words=None, explicit=None):
    """The full desired day is a constraint; provenance names only changes.

    A caller can name unchanged repeats explicitly via owner_intent. Without
    that metadata, derive additions, omissions and a changed relative order.
    """
    if explicit is not None and not isinstance(explicit, dict):
        raise ValueError('owner_intent must be a day map')
    choices = copy.deepcopy(decisions(state))
    picks = copy.deepcopy(state.get('owner_session_picks') or {})
    omitted = set(state.get('core_omitted_days') or [])
    for day, items in requested.items():
        old = [e['name'] for e in baseline.get(day, [])]
        new = [e['name'] for e in items]
        intent = (explicit or {}).get(day) or {}
        if not isinstance(intent, dict) or not isinstance(intent.get('dose', {}), dict):
            raise ValueError('invalid owner intent fields')
        named = intent.get('names', [n for n in new if n not in old])
        if not isinstance(named, list) or any(not isinstance(n, str) or n not in new for n in named):
            raise ValueError('named identities must belong to the requested session')
        if intent.get('owner_words', words) is not None and not isinstance(intent.get('owner_words', words), str):
            raise ValueError('owner words must be text')
        previous = choices.get(day) or {}
        prescribed = {n: v for n, v in previous.get('dose', {}).items() if n in new}
        prescribed.update(intent.get('dose', {}))
        validate_doses(prescribed, new)
        picks[day] = list(dict.fromkeys((picks.get(day) or []) + named))
        picks[day] = [n for n in picks[day] if n in new]
        choices[day] = dict(scope='session', source='owner', owner_words=intent.get('owner_words', words),
            names=picks[day], omitted=[n for n in dict.fromkeys(previous.get('omitted', []) + old) if n not in new],
            order=new, dose=copy.deepcopy(prescribed))
    state['owner_choices'], state['owner_session_picks'] = choices, picks


def check(state, errors):
    facts = state.get('choice_facts', [])
    hard = partition(errors, state, facts)
    if facts:
        state['choice_facts'] = facts
    return hard


def dose(state, day, name):
    return ((decisions(state).get(day) or {}).get('dose') or {}).get(name) or {}


def validate_doses(value, names):
    import math
    if not isinstance(value, dict) or set(value) - set(names):
        raise ValueError('dose identities must belong to the chosen session')
    for name, fields in value.items():
        if not isinstance(fields, dict) or set(fields) - {'sets', 'rep_range', 'weight_kg', 'rir_floor', 'rir_target', 'rest_sec', 'rep_unit'}:
            raise ValueError('invalid prescription fields: ' + name)
        for key in ('sets', 'rest_sec'):
            if key in fields and (type(fields[key]) is not int or fields[key] <= 0):
                raise ValueError('positive integer required: ' + key)
        for key in ('weight_kg', 'rir_floor'):
            if key in fields and fields[key] is not None and (type(fields[key]) not in (int, float) or not math.isfinite(fields[key]) or fields[key] < 0):
                raise ValueError('finite nonnegative quantity required: ' + key)
        for key in ('rep_range', 'rir_target'):
            if key in fields:
                pair = fields[key]
                if (not isinstance(pair, list) or len(pair) != 2 or
                        any(type(x) is not int for x in pair) or
                        pair[0] < (1 if key == 'rep_range' else 0) or pair[1] < pair[0]):
                    raise ValueError('invalid range: ' + key)
        if 'rep_unit' in fields and fields['rep_unit'] not in ('reps', 'sec'):
            raise ValueError('unresolved repetition unit')


def validate_document(doc):
    value = doc.get('owner_choices', {})
    if not isinstance(value, dict):
        raise ValueError('owner_choices must be a day map')
    for day, decision in value.items():
        if day not in doc.get('rotation', []) or not isinstance(decision, dict):
            raise ValueError('unresolved owner choice day')
        names = [ex.get('name') for ex in (doc.get('days', {}).get(day) or {}).get('exercises', [])]
        if decision.get('order') != names:
            raise ValueError('owner choice order differs from the published session')
        if decision.get('source') != 'owner' or decision.get('scope') != 'session':
            raise ValueError('unresolved owner choice provenance')
        if not isinstance(decision.get('names'), list) or set(decision['names']) - set(names):
            raise ValueError('named choices must belong to the published session')
        validate_doses(decision.get('dose', {}), names)
        actual = {ex['name']: ex for ex in doc['days'][day]['exercises']}
        for name, fields in decision.get('dose', {}).items():
            if any(actual[name].get(key) != value for key, value in fields.items()):
                raise ValueError('owner dose differs from the published prescription')


NAMES_VERBATIM = (' Name every muscle exactly as `muscle_labels` gives it and every lift exactly as its '
                  '`display`/name in this payload (the engine\'s own Korean labels); never paraphrase, '
                  'translate or coin another word for them.')


def attach_muscle_labels(out, db):
    """The Korean engine label of every muscle code the agent sees in this
    payload, so it never has to name a muscle from a code alone."""
    if not db or not isinstance(out, dict):
        return out
    import json, re, sqlite3
    from contextlib import closing
    try:
        with closing(sqlite3.connect('file:%s?mode=ro' % db, uri=True)) as conn:
            labels = dict(conn.execute("SELECT node, text FROM muscle_label WHERE lang='ko' "
                                       "AND form='long'").fetchall())
    except sqlite3.Error:
        return out
    text = json.dumps({k: v for k, v in out.items() if k != 'muscle_labels'}, ensure_ascii=False)
    found = {c: labels[c] for c in set(re.findall(r'"([a-z][a-z0-9_]*)"', text)) if c in labels}
    if found:
        out['muscle_labels'] = dict(sorted(found.items()))
        out['for_model'] = (out.get('for_model', '') + NAMES_VERBATIM).strip()
    return out


def model_payload(move, diagnostics=False, db=None):
    """The CLI boundary: proposal identities and facts, optional diagnostics."""
    out = attach_muscle_labels(copy.deepcopy(move), db)
    if 'kind' in out and 'stage' in out:
        import consult_contract
        out = consult_contract.attach(out)
    import goal_practices
    goal_practices.describe_numbers(out)
    if any(key in out for key in ('goal_practice_targets', 'goal_metric_coverage')) or any(
            f.get('kind') == 'goal_practice' for f in out.get('facts', [])):
        out['for_model'] = (out.get('for_model', '') +
            ' Numeric shares with target_source/source=proposal_default OR basis_accepted=false'
            ' are recommendations, never owner goals (목표). Preserve number_kind and basis.'
            ' New recommendation/basis wording requires approved copy; do not invent it.').strip()
    warnings = [dict(key='consult.warning.' + fact['kind'], copy_status='candidate_required', facts=copy.deepcopy(fact))
                for fact in out.get('facts', [])
                if fact.get('kind') not in ('session_work',)]
    # Owner-approved Korean copy (2026-11-10 18:12); other warnings still need review.
    import ui_labels
    for warning in warnings:
        if warning['key'] == 'consult.warning.goal_preference' and ui_labels.lang() == 'ko':
            warning.update(copy_status='approved', say=ui_labels.i18n(warning['key']))
    if warnings:
        out['warnings'] = warnings
    if out.get('stage') != 'compose':
        return out
    raw = {k: out.pop(k) for k in ('shortlists', 'constraints', 'shortlist_errors', 'excluded_exercises') if k in out}
    compact = raw.get('shortlists') or {}
    entries = compact.get('entries') or []
    out['options'] = {day: {slot: [dict(name=entries[i][0], display=entries[i][1]) for i in refs]
                            for slot, refs in slots.items()}
                      for day, slots in (compact.get('sessions') or {}).items()}
    if raw.get('shortlist_errors'):
        out.setdefault('facts', []).append(dict(kind='proposal_unavailable',
            needs=['catalog_identity', 'equipment_facts', 'caution_assessment']))
    if diagnostics:
        out['diagnostics'] = raw
    return out
