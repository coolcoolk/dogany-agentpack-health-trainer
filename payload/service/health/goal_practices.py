"""Set-share practices: measured work, reviewable changes, no owner copy.

The defaults are proposal judgements, not clinical thresholds or owner goals.
The erosion floor in program-rebalance serves a different purpose.
"""
import copy
import hashlib
import json
import math
import os
import sqlite3

DEFAULT_SHARES = {'unilateral_share_sets': 0.30,
                  'controlled_tempo_share_sets': 0.30}
RATIO_CONSULT_CANDIDATE = dict(key='goal.practice.set_share', status='CANDIDATE',
    copy_status='candidate_required', wording=None, unit='share_sets',
    metrics=sorted(DEFAULT_SHARES), response_field='targets')
# Compatibility projection for rank callers; relationships and identity
# validation live in the catalog, not a second execution allowlist.
from exercise_catalog import EXECUTION_VARIANTS, execution_variant
UNILATERAL_VARIANTS = frozenset(EXECUTION_VARIANTS)


def laterality(slot):
    """The shared movement fact, independent of an old generated marker."""
    from movement_semantics import get
    return get(slot.get('name')).get('laterality')


def is_diagonal(slot):
    """Cross-body work is its own type, never one-sided execution."""
    return laterality(slot) == 'diagonal'


def unilateral_fields(slot):
    relation = execution_variant(slot['name'], 'unilateral')
    if relation is None:
        return None
    return dict(name=relation['name'], laterality='unilateral',
                unilateral={'mode':'both_one_record', 'weak_side_first':True})


def reviewed_generated_slot(slot):
    """Retire unsupported unilateral markers from older generated drafts.

    The old quota allowlist included bilateral rows/reverse flies without
    changing their catalog identity. A saved machine draft is not a new source
    fact. Explicit owner execution choices continue to override defaults.
    """
    result = copy.deepcopy(slot)
    if (laterality(slot) == 'bilateral'
            and (slot.get('unilateral') or slot.get('laterality') == 'unilateral')
            and unilateral_fields(slot) is None
            and not any(slot.get(k) for k in ('owner_variant', 'execution_identity',
                                             'setup_evidence', 'custom_exercise'))
            and slot.get('source') != 'owner'):
        result.pop('unilateral', None)
        result['laterality'] = 'bilateral'
    return result


def number_metadata(row):
    source = row.get('target_source', row.get('source'))
    return dict(number_kind='recommendation' if source != 'owner'
                or row.get('basis_accepted') is False else 'owner_goal',
                basis='owner_numeric_answer' if source == 'owner'
                else 'linked_program_practice_default')


def describe_numbers(value):
    """Decorate old saved facts as well as newly computed shares at rendering."""
    if isinstance(value, dict):
        if ('target_share_sets' in value or 'share_sets' in value) and (
                'source' in value or 'target_source' in value):
            value.update(number_metadata(value))
        for child in value.values():
            describe_numbers(child)
    elif isinstance(value, list):
        for child in value:
            describe_numbers(child)


def linked_metrics(db, query=None):
    sql = ("SELECT s.metric_token FROM goal_metric_source s JOIN metric_axis a "
           "ON a.axis_key=s.axis_key WHERE a.origin='user' AND a.role='picture' "
           "AND a.domain='health' AND s.source_table='program'")
    if query is not None:
        return {m for (m,) in query(db, sql)}
    try:
        conn = sqlite3.connect('file:'+os.path.abspath(db)+'?mode=ro',uri=True)
        try:
            return {m for (m,) in conn.execute(sql)}
        finally:
            conn.close()
    except sqlite3.Error:
        return set()  # the kit's optional goal tables are absent on old DBs


def ratio(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError('set share must be a finite number in [0,1]')
    return float(value)


def targets(db, metrics, state, query):
    """Read linked program practices concurrently, independently of phase.

    Numeric commitments in ledger_goal take precedence over a proposal basis.
    A typed owner answer is retained with the program consultation, never
    manufactured from an axis label or a practice-selection keyword.
    """
    out = {}
    for metric in sorted(set(metrics) & DEFAULT_SHARES.keys()):
        rows = query(db, "SELECT target_value FROM ledger_goal WHERE domain='health' "
                        "AND status='active' AND metric=? AND target_value IS NOT NULL "
                        "ORDER BY id DESC", (metric,))
        owner = state.get('goal_practice_targets', {}).get(metric)
        value = owner if owner is not None else rows[0][0] if rows else None
        source = 'owner' if value is not None else 'proposal_default'
        share = ratio(value if value is not None else DEFAULT_SHARES[metric])
        out[metric] = dict(share_sets=share, source=source,
                          basis_accepted=source == 'owner' or
                          state.get('goal_practice_basis', {}).get(metric) == share)
        out[metric].update(number_metadata(out[metric]))
    return out


def coverage(program, targets_, checks):
    result = {}
    total = sum(e['sets'] for day in program['days'].values() for e in day['exercises'])
    for metric, target in targets_.items():
        per_day = {code: sum(e['sets'] for e in day['exercises'] if checks[metric](e))
                   for code, day in program['days'].items()}
        count = sum(per_day.values())
        required = math.ceil(total * target['share_sets'] - 1e-9)
        result[metric] = dict(covered=bool(total) and count >= required,
            sets=count, total_sets=total, required_sets=required,
            missing_sets=max(0, required-count), share_sets=count/total if total else 0,
            target_share_sets=target['share_sets'], target_source=target['source'],
            basis_accepted=target['basis_accepted'], per_day=per_day,
            **number_metadata(target))
        if metric == 'unilateral_share_sets':
            # The legacy token backs the owner's one-side OR X-pattern goal.
            # Keep its components explicit; pure unilateral censuses still use
            # the execution classifier and never count alternating diagonals.
            diagonal = sum(e['sets'] for day in program['days'].values()
                           for e in day['exercises']
                           if checks[metric](e) and is_diagonal(e))
            result[metric]['eligible_lateralities'] = ['unilateral', 'diagonal']
            result[metric]['sets_by_laterality'] = dict(
                unilateral=count-diagonal, diagonal=diagonal)
    return result


def review_basis(targets_):
    # Acceptance is a decision, not a change to the measured basis.
    return {m: {k: t[k] for k in ('share_sets', 'source')}
            for m, t in targets_.items()}


def review_key(program, targets_):
    """Fingerprint the derived prescriptions, independent of review metadata."""
    prescription = {k: program.get(k) for k in
                    ('rotation', 'weekly_frequency', 'days', 'care',
                     'time_plan', 'focus_areas')}
    return hashlib.sha256(json.dumps([prescription, review_basis(targets_)],
        sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def tempo_eligible(slot):
    """Machine-added slow tempo must not change a strength working load.

    Main lifts and any rep range ending at six or below are strength work:
    3030 cannot use their ordinary working load. Unknown reps are not a safe
    allocation either. Existing tempo is an explicit prescription and stays.
    """
    reps = slot.get('rep_range') or []
    return slot.get('role') != 'main' and bool(reps) and reps[-1] > 6


def tempo_preference(slot, checks):
    # Moderate/high-rep accessories first. Within those, use two-sided work
    # before doubled unilateral execution time, preserving duration capacity.
    reps = slot.get('rep_range') or [0]
    return (slot.get('role') != 'accessory', reps[0] < 8,
            not is_diagonal(slot) and checks['unilateral_share_sets'](slot), reps[-1])


def propose(program, targets_, checks, safe, feasible, additions=()):
    """Try current lifts first, then named safe additions, then slow tempo.

    Every probe is a detached document; the caller's program is never edited.
    Feasibility uses the production caution and weekly volume policies.
    """
    before = coverage(program, targets_, checks)
    proposed = copy.deepcopy(program)
    changes = []

    def unmet(metric):
        return metric in targets_ and not coverage(proposed, targets_, checks)[metric]['covered']

    def attempt(day, original, fields, op='variant'):
        trial = copy.deepcopy(proposed)
        slots = trial['days'][day]['exercises']
        if op == 'add':
            slots.append(copy.deepcopy(fields))
        else:
            slot = next(e for e in slots if e['name'] == original['name'])
            slot.update(copy.deepcopy(fields))
        if not feasible(trial):
            return False
        proposed.clear(); proposed.update(trial)
        changes.append(dict(day=day, op=op, target=original['name'] if original else None,
                            exercise=copy.deepcopy(fields)))
        return True

    uni = 'unilateral_share_sets'
    # Visit the least-covered day first; retain the original exercise order.
    days = sorted(proposed['days'], key=lambda d: before.get(uni, {}).get('per_day', {}).get(d, 0))
    def interleaved(prefer):
        pools = {day:sorted(proposed['days'][day]['exercises'],key=prefer) for day in days}
        while any(pools.values()):
            for day in days:
                if pools[day]:
                    yield day,pools[day].pop(0)

    for day, slot in interleaved(lambda e:e['name'] not in UNILATERAL_VARIANTS):
        if not unmet(uni):
            break
        fields = unilateral_fields(slot)
        if fields and safe(dict(slot, **fields)) and not checks[uni](slot):
            attempt(day, slot, fields)
    for day, slot in additions:
        if not unmet(uni):
            break
        if safe(slot) and checks[uni](slot):
            attempt(day, None, slot, 'add')

    tempo = 'controlled_tempo_share_sets'
    # The same strength exclusion applies after edits; explicit tempo stays.
    for day, slot in interleaved(lambda e:tempo_preference(e, checks)):
        if not unmet(tempo):
            break
        if tempo_eligible(slot) and safe(slot) and not slot.get('tempo') and not checks[tempo](slot):
            candidate = dict(slot, tempo='3030')
            if checks[tempo](candidate):  # holds never qualify
                attempt(day, slot, {'tempo': '3030'})
    after = coverage(proposed, targets_, checks)
    payload = dict(before=before, after=after, changes=changes,
                   feasible=all(row['covered'] for row in after.values()))
    # Approval is tied to exactly the measured prescriptions, targets and
    # proposed edits. Recompute before applying; stale approval cannot mutate.
    payload['proposal_id'] = hashlib.sha256(json.dumps(
        [{k:v for k,v in program.items() if k != 'goal_practice_context'}, targets_, payload], sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    return payload


def compose(program, targets_, checks, safe, feasible=lambda doc: True):
    """Allocate execution variants inside composition, at the fitted set dose.

    There is no proposal or approval here. The machine's first draft must
    satisfy the linked unilateral basis. Names, order and muscle credit stay
    fixed; a tempo shortfall is measured rather than assigned to strength
    lifts. Explicit owner edits are handled by the warning boundary.
    """
    result = copy.deepcopy(program)
    slots = [(day, e) for day, record in result['days'].items() for e in record['exercises']]
    def missing(metric):
        return metric in targets_ and not coverage(result, targets_, checks)[metric]['covered']
    uni = 'unilateral_share_sets'
    for day, e in slots:
        if not missing(uni):
            break
        fields = unilateral_fields(e)
        if fields and safe(dict(e, **fields)) and not checks[uni](e):
            old = copy.deepcopy(e)
            e.update(fields)
            if not feasible(result):
                e.clear(); e.update(old)
    tempo = 'controlled_tempo_share_sets'
    slots.sort(key=lambda pair: tempo_preference(pair[1], checks))
    for day, e in slots:
        if not missing(tempo):
            break
        if tempo_eligible(e) and safe(e) and not e.get('tempo') and not checks[tempo](e):
            candidate = dict(e, tempo='3030')
            if checks[tempo](candidate):
                e['tempo'] = '3030'
                if not feasible(result):
                    e.pop('tempo')
    measured = coverage(result, targets_, checks)
    if any(not row['covered'] for metric, row in measured.items() if metric != tempo):
        raise ValueError('safe execution capacity below linked set-share basis')
    return result


def tempo_minutes(slot, rest_sec=None, class_minutes=0):
    """Work and prescribed rest exceeding the class's rest-inclusive budget.

    Work includes both sides when one set records both. Rest comes from
    rx-calc; no assumed ordinary rep speed is subtracted.
    """
    import re
    raw = str(slot.get('tempo') or '').replace('-', '').replace(' ', '')
    if not re.fullmatch(r'[0-9Xx]{4}', raw):
        return 0.0
    seconds = sum(int(c) if c.isdigit() else 0 for c in raw)
    reps = (slot.get('rep_range') or [0])[-1]
    sides = 2 if (slot.get('unilateral') or {}).get('mode') == 'both_one_record' else 1
    work = seconds * reps * slot.get('sets', 3) * sides / 60.0
    if rest_sec is None:
        return work
    return max(0.0, work + rest_sec * slot.get('sets', 3) / 60.0 - class_minutes)
