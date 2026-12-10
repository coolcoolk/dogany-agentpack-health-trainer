"""Explicit owner additions: local prep catalog entries, never auto candidates."""
import hashlib
import math
from pathlib import Path

import prep_regeneration as PR

SEEDS = {
    'dead_hang': dict(name='매달리기', sets=2, seconds=25, equipment='풀업 바', zone='equipment',
                     cue='어깨너비로 바를 잡고 천천히 매달려요.'),
}


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('%s must be a non-empty string' % field)
    return value.strip()


def _positive(value, field):
    if type(value) is not int or value <= 0:
        raise ValueError('%s must be a positive integer' % field)
    return value


def add_days(path, program, payload, rx):
    """One owner addition on every named day ("상하체 매일" -> each day of the
    program when `sessions` is "all"); validate and commit all days together."""
    if not isinstance(payload, dict):
        raise ValueError('prep-add requires an object')
    days = payload.get('sessions')
    if days == 'all':
        days = list((rx.load_yaml(str(program)).get('days') or {}))
    if not isinstance(days, list) or not days:
        raise ValueError('sessions must be a non-empty list or "all"')
    body = {k: v for k, v in payload.items() if k not in ('sessions', 'difficulty_by_session')}
    judgments = payload.get('difficulty_by_session') or {}
    return _add_many(path, program, [dict(body, session=day, **judgments.get(day, {})) for day in days], rx)


def add(path, program, payload, rx):
    """Insert/update one owner drill without an automatic count or time cap."""
    return _add_many(path, program, [payload], rx)[0]


def _add_many(path, program, payloads, rx):
    path = Path(path)
    before = path.read_text()
    doc = rx._parse_yaml_lines(before.splitlines(True))
    program_doc = rx.load_yaml(str(program))
    additions = [_addition(doc, program_doc, payload) for payload in payloads]
    text = PR.dump_prep(doc)

    def before_write():
        if path.read_text() != before:
            raise ValueError('prep changed; retry with current data')
        backup = path.with_name(path.name + '.bak-' + PR.digest(before))
        if not backup.exists():
            with backup.open('x') as fh:
                fh.write(before)
        elif backup.read_text() != before:
            raise ValueError('prep backup differs')

    PR.validated_write(path, text,
        lambda value: rx.validate_prep(rx._parse_yaml_lines(value.splitlines(True))),
        before_write, dry_run=text == before)
    import prep_cues
    for result, cue in additions:
        if cue:
            prep_cues.set_cue(result['code'], {'steps': [cue]}, base=str(path.parent))
        result['status'] = 'added' if text != before else 'no_op'
    return [result for result, _ in additions]


def _addition(doc, program, payload):
    """Prepare one addition in memory; the combined document owns the gate.

    A new drill supplies name, sets, reps OR seconds, equipment and cue.
    Reuse can omit cached fields. The catalog and prescription commit in one
    atomic prep.yaml write; no pack code, taxonomy or live service is changed.
    """
    if not isinstance(payload, dict):
        raise ValueError('prep-add requires an object')
    day = _text(payload.get('session'), 'session')
    if day not in (program.get('days') or {}):
        raise ValueError('session is not in this program')
    catalog = doc.get('drills')
    days = doc.get('days')
    if not isinstance(catalog, dict) or not isinstance(days, dict):
        raise ValueError('prep catalog or days is missing')
    name = _text(payload.get('name'), 'name')
    code = next((k for k, row in catalog.items()
                 if name in (k, row.get('name'), row.get('display'))), None)
    seed_code = next((k for k, row in SEEDS.items()
                      if name in (k, row['name'])), None)
    cached = catalog.get(code) or {}
    defaults = dict(SEEDS.get(seed_code) or {})
    if cached:
        defaults.update(name=cached.get('display') or cached.get('name'),
                        equipment=cached.get('implement', ''), cue=cached.get('howto'))
        # Owner catalog doses are reusable on another day without an active row.
        defaults.update({k: cached[k] for k in ('sets', 'reps', 'seconds') if k in cached})
    code = code or seed_code or 'owner_' + hashlib.sha256(name.encode()).hexdigest()[:16]
    fields = dict(defaults, **payload)
    if 'reps' in payload:
        fields.pop('seconds', None)
    if 'seconds' in payload:
        fields.pop('reps', None)
    if ('reps' in payload and 'seconds' in payload) or (('reps' in fields) == ('seconds' in fields)):
        raise ValueError('supply exactly one of reps or seconds')
    sets = _positive(fields.get('sets'), 'sets')
    if sets > 5:
        raise ValueError('sets must be 1..5')
    unit = 'seconds' if 'seconds' in fields else 'reps'
    amount = _positive(fields[unit], unit)
    import prep_cues
    known = bool(prep_cues.overlay_cue(code) or prep_cues.pack_cue(code))
    supplied = 'cue' in payload
    if supplied:
        # An explicitly supplied cue is never the same thing as omitting one:
        # validate even an empty value instead of silently falling back.
        fields['cue'] = _text(payload.get('cue'), 'cue')
    if prep_cues._retired(fields.get('cue')):
        fields.pop('cue')  # stale seed text from a cached row is not a cue
    if not fields.get('cue') and known:
        # no cue supplied: the overlay / pack cue is the cue; howto only needs a line
        first = (prep_cues.resolve(dict(code=code)).get('steps') or [''])[0]
        fields['cue'] = first
    if not fields.get('cue'):
        raise ValueError('cue_required: no cue known for this drill; run '
                         'program-plan prep-cue set first')
    cue = _text(fields.get('cue'), 'cue')
    if supplied and not known:
        problems = prep_cues.validate_cue({'steps': [cue]}, 'ko')
        if problems:
            raise ValueError('; '.join(problems))
    equipment = fields.get('equipment')
    if not isinstance(equipment, str):
        raise ValueError('equipment must be a string (empty for bodyweight)')
    row = dict(cached, name=code, display=defaults.get('name', name),
               zone=cached.get('zone', defaults.get('zone', 'mat')),
               howto=cue, implement=equipment.strip(), owner_added=True, sets=sets)
    if prep_cues._retired(row.get('steps')) or not supplied or known:
        row.pop('steps', None)  # the overlay / pack cue (numbered steps) owns it
    row.pop('cue', None)  # This call supplied the instruction, not a prose-source citation.
    row.pop('reps' if unit == 'seconds' else 'seconds', None)
    row[unit] = amount
    catalog[code] = row
    from prep_sequence import station_fields
    item = dict(code=code, **station_fields(code, row['zone'], program, day),
                sets=sets, owner_added=True,
                target_reps=1 if unit == 'seconds' else amount,
                target_unit='hold_sets' if unit == 'seconds' else 'reps')
    if unit == 'seconds':
        item['hold_sec'] = amount
    from prep_sequence import ranked_mat_item, assigned_difficulty
    if ranked_mat_item(item, catalog):
        item.update({k: payload[k] for k in ('difficulty', 'difficulty_basis') if k in payload})
        if not assigned_difficulty(item):
            raise ValueError('PREP-MAT-DIFFICULTY: agent must assign difficulty and one-line difficulty_basis at add time')
    blocks = days.setdefault(day, {})
    if isinstance(blocks, list):
        blocks = days[day] = dict(prep=blocks)
    existing = blocks.get('prep') or []
    if not isinstance(existing, list):
        raise ValueError('session prep must be a list')
    # Insert only the new ranked row; unrelated invalid order must still fail
    # the final-document gate rather than being silently repaired here.
    from prep_sequence import insert_mat_item
    remaining = [x for x in existing if x.get('code') != code]
    blocks['prep'] = insert_mat_item(remaining, item, catalog)
    return (dict(session=day, code=code, item=item),
            cue if supplied and not known else None)


def card_values(rx, prep, day, minutes, flow=None):
    """Use saved SoT for a written plan; retain the existing line grammar."""
    items = rx.prep_day_items(prep, day)
    bound = {d['code'] for d in items if d.get('phase') == 'immediate_primer'
             and (d.get('live_slot') is not None or d.get('card_slot') is not None)}
    if bound:
        items = [d for d in items if d.get('phase') != 'immediate_primer']
        if not flow:
            from compose_rank import load_rules
            budget = load_rules()['budget']
            minutes = max(0, math.ceil(minutes - len(bound) * budget['prep_minutes'] / budget['max_prep']))
    if flow:
        from prep_sequence import merge_flow_items, is_general_prep
        items = [d for d in merge_flow_items(items, flow) if is_general_prep(d)]
    items = rx._collapse_set_repeats(items)
    names = []
    extra_seconds = 0
    import prep_cues
    import movement_catalog as MC
    import ui_labels as UL
    flow_ids = {MC.drill_identity(k) for k in (flow or {}).get('drills', [])}
    remaining = 0
    for item in items:
        name = str(item['display'])
        if flow and UL.lang() == 'en' and not item.get('owner_added'):
            name = MC.MOVEMENTS.get(item['code'], {}).get('en', name)
        shared = MC.drill_identity(item['code']) in flow_ids
        if item.get('owner_added') is True:
            hold = item.get('hold_sec')
            reps = item.get('target_reps', 1)
            dose = prep_cues.dose_text(dict(value=reps, unit=item.get('target_unit'), hold_sec=hold),
                                      code=item['code'])
            if dose:
                name += ' · ' + dose
            if not flow or not shared:
                extra_seconds += (hold if hold is not None else reps * 3) * item.get('set_total', 1)
        elif flow and not shared:
            remaining += 1
        names.append(name)
    if flow:
        from compose_rank import load_rules
        budget = load_rules()['budget']
        # The existing planning cost is prep_minutes / max_prep per drill.
        minutes = flow['minutes']
        extra_seconds += remaining * budget['prep_minutes'] / budget['max_prep'] * 60
    return ', '.join(names), minutes + math.ceil(extra_seconds / 60)


def code_for(path, name):
    """The drill code a name resolves to (same rule as `add`)."""
    name = _text(name, 'name')
    try:
        doc = _pr_load(path)
    except (OSError, ValueError):
        doc = {}
    catalog = doc.get('drills') or {}
    code = next((k for k, row in catalog.items()
                 if name in (k, row.get('name'), row.get('display'))), None)
    seed = next((k for k, row in SEEDS.items() if name in (k, row['name'])), None)
    return code or seed or 'owner_' + hashlib.sha256(name.encode()).hexdigest()[:16]


def _pr_load(path):
    import importlib.machinery
    here = Path(__file__).resolve().parent
    rx = importlib.machinery.SourceFileLoader('rx_calc_cue', str(here / 'rx-calc')).load_module()
    return rx._parse_yaml_lines(Path(path).read_text().splitlines(True))


def set_cue(path, payload):
    """`prep-cue set`: payload {name|code, ko:{...}, en?:{...}} -> overlay write."""
    import prep_cues
    if not isinstance(payload, dict) or payload.get('action', 'set') != 'set':
        raise ValueError('cue_shape:action must be set')
    code = payload.get('code') or code_for(path, payload.get('name'))
    entry = prep_cues.set_cue(code, payload.get('ko'), payload.get('en'),
                              base=str(Path(path).parent))
    return dict(status='set', code=code, cue=entry)
