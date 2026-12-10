"""Owner-requested equipment variants of catalog prep, with lift-swap scope UI."""
import copy
import json
from pathlib import Path
import re

import movement_catalog as MC


def display(code, fallback=None):
    import ui_labels
    return MC.MOVEMENTS.get(code, {}).get(ui_labels.lang(), fallback or code)


def equipment_tags():
    rules = json.loads((Path(__file__).parent / 'compose_rank_rules.json').read_text())
    tags = dict(rules['caution_policy']['drill_equipment'])
    from exercise_catalog import _read_cache
    tags.update({code: row['prep_variant']['equipment'] for code, row in _read_cache().items()
                 if row.get('prep_variant')})
    return tags


def movement(code, tags):
    row = MC.MOVEMENTS.get(code, {})
    # Catalog movement keys retain the equipment prefix. Remove only a prefix
    # actually declared by that entry's equipment tag, never a pair allowlist.
    tag = tags.get(code, 'none')
    return row.get('movement') or re.sub(r'^(?:%s)_' % '|'.join(
        re.escape(t) for t in (tag.split('_or_') if tag != 'none' else ['bodyweight'])), '', code)


def variant(code, equipment):
    MC.refresh_custom()
    tags = equipment_tags()
    family = movement(code, tags)
    return next((key for key in MC.MOVEMENTS if key != code
                 and equipment in tags.get(key, 'none').split('_or_')
                 and movement(key, tags) == family), None)


def custom_variant(st, rec, rx):
    """Register an equipment variant through the existing owner catalog lane.

    Identity, muscles and dose come from the source; equipment setup comes
    from data. The stable family/equipment key makes retries and later requests
    reuse the same user exercise, including after a process restart.
    """
    import exercise_catalog as catalog
    import exercise_identity
    import consult_catalog
    import prep_cues
    rules = json.loads(Path(__file__).with_name('prep_variant_rules.json').read_text())
    profile = rules['equipment'][rec['equipment']]
    source = MC.MOVEMENTS[rec['old']]
    family = movement(rec['old'], equipment_tags())
    code = 'owner_prep_' + rec['equipment'] + '_' + family
    cached = catalog.cached_identity(code)
    if cached and cached.get('prep_variant'):
        MC.refresh_custom()
        return code
    db = st['env']['db']
    facts = (catalog.CATALOG.get(rec['old']) or catalog.CLOSE_GAPS.get(rec['old'])
             or catalog.kit_identity(db, rec['old']) or {})
    identity = exercise_identity.resolve(rec['old'])
    muscles = dict(facts.get('muscles') or {})
    if not muscles:
        import sqlite3
        with sqlite3.connect(db) as conn:
            nodes = set(catalog.MUSCLES) | {r[0] for r in conn.execute('SELECT node FROM muscle_node')}
        # Old prep-only entries carry ordered body areas (primary first).
        # Translate those areas using data into the validator's muscle taxonomy.
        for i, area in enumerate(source['areas']):
            node = rules['area_muscles'].get(area, area)
            if node in nodes:
                muscles.setdefault(node, 'primary' if i == 0 else 'secondary')
    source_profile = rules['equipment'].get(equipment_tags().get(rec['old']), {})
    def renamed(text, lang):
        prefix = source_profile.get(lang)
        return profile[lang] + ' ' + (re.sub(r'^' + re.escape(prefix) + r'\s+', '', text,
                                             flags=re.I) if prefix else text)
    ko, en = renamed(source['ko'], 'ko'), renamed(source['en'], 'en')
    cues = {}
    for lang in ('ko', 'en'):
        cue = prep_cues.resolve(dict(code=rec['old'], howto=source['how'] if lang == 'ko' else None), lang)
        def rewrite(value):
            if isinstance(value, list):
                return [rewrite(line) for line in value]
            if not isinstance(value, str):
                return value
            setup = profile.get('anchored_setup', {}).get(lang)
            if setup and re.search(r'밴드를.*걸|Anchor the band|케이블.*높이|Set the cable', value, re.I):
                return setup
            for old in (source_profile.get(lang),):
                if old:
                    if lang == 'ko':
                        value = re.sub(re.escape(old) + r'[을를]', profile['object_ko'], value)
                    value = re.sub(re.escape(old), profile[lang], value, flags=re.I)
            return value
        cues[lang] = {k: rewrite(v) for k, v in cue.items()}
    how = ' '.join(cues['ko'].get('steps') or [source['how']])
    row = dict(source, ko=ko, en=en, drill_ko=ko, drill_en=en, movement=family, how=how)
    amount = int(re.search(r'\d+', source['dose'])[0])
    drill = dict(name=code, display=ko, howto=how, owner_added=True, sets=1,
                 implement=profile['ko'] if rec['equipment'] != 'none' else '',
                 zone='mat' if rec['equipment'] in ('none', 'band') else 'equipment',
                 **{'seconds' if '초' in source['dose'] else 'reps': amount})
    shape = {key: identity.get(key) for key in exercise_identity.ATTRIBUTES
             if key not in ('machine_ref', 'setup_key')}
    shape.update(code=code, ko=ko, en=en, movement=facts.get('movement') or family,
        movement_key=identity.get('movement_key') or family, equipment=profile['equipment'],
        pattern=facts.get('pattern') or source.get('pattern') or 'isolation',
        muscles=muscles, fatigue=facts.get('fatigue') or 'low',
        rep_class=facts.get('rep_class') or 'isolation',
        laterality=identity.get('laterality') or ('unilateral' if '좌우' in source['dose'] else 'bilateral'),
        grip=identity.get('grip') or facts.get('grip') or 'neutral',
        attachment=profile['attachment'], loading_method=profile['loading_method'],
        posture=(profile.get('movement_setup', {}).get(family) or {}).get('posture')
                or identity.get('posture') or 'standing',
        implement_count=identity.get('implement_count') or 1,
        load_form='bodyweight' if rec['equipment'] == 'none' else 'external', load_basis='total',
        equipment_label=ko, owner_variant='prep:' + family + ':' + rec['equipment'],
        custom_exercise=dict(name=ko, equipment=profile['equipment']),
        knowledge_source='owner equipment swap from ' + rec['old'],
        new_confirmed=True, cues=cues,
        prep_variant=dict(source=rec['old'], equipment=rec['equipment'], role='prep_primer',
                          movement=row, drill=drill))
    bad = catalog.validate_shaped(shape, db)
    if bad:
        raise ValueError('unresolved source drill facts: ' + ', '.join(bad))
    # Registration validates reusable identity/dose, before any session placement
    # exists. The actual replace/apply writer validates the complete document,
    # including composed mat difficulty and the retained lift bindings.
    bad = rx.validate_prep(dict(drills={code: drill}, days={}))
    if bad:
        raise ValueError('; '.join(bad))
    code = consult_catalog.register_runtime(db, shape)
    MC.refresh_custom()
    return code


def request(st, raw, rx):
    """Equipment-only messages bind to the pending drill; named ones to that day."""
    text = str(raw).strip()
    if not re.search(r'바꿔|변경|교체|할게|할래|하고\s*싶|해도|해줘|사용|쓸게|swap|switch|use', text, re.I):
        return None
    aliases = dict(cable='케이블|cable', band='밴드|band', dumbbell='덤벨|dumbbell',
                   barbell='바벨|barbell', machine='머신|machine', none='맨몸|bodyweight',
                   kettlebell='케틀벨|kettlebell')
    hits = [(m.start(), key) for key, pattern in aliases.items()
            for m in re.finditer(pattern, text, re.I)]
    if not hits and not re.search(r'바꿔|변경|교체|기구|equipment|swap|switch|로\s*(?:할게|할래|해줘)', text, re.I):
        return None
    from free_session import effective_path
    env = st['env']
    program = effective_path(env['program'], env['db'], int(st['sid']))
    original = rx.load_prep(program)
    import training_gear as gear
    prep = gear.resolve_prep(original, env['db'],
        gear.place(env['db'], st['sid'], program_path=program))
    items = rx.prep_day_items(prep, st['split'])
    named = [(len(name), d, name) for d in items for name in
             (d['code'], MC.MOVEMENTS.get(d['code'], {}).get('ko', ''),
              MC.MOVEMENTS.get(d['code'], {}).get('en', ''), d.get('display', ''))
             if name and name.lower() in text.lower()]
    if named:
        _, drill, source_name = max(named, key=lambda pair: pair[0])
        target_text = re.sub(re.escape(source_name), '', text, flags=re.I)
        hits = [(m.start(), key) for key, pattern in aliases.items()
                for m in re.finditer(pattern, target_text, re.I)]
        if not hits and not re.search(r'바꿔|변경|교체|기구|equipment|swap|switch|로\s*(?:할게|할래|해줘)', target_text, re.I):
            return None
    else:
        active = st.get('prep') or {}
        if not active.get('argv') or '--drill-code' not in active['argv']:
            return None
        code = active['argv'][active['argv'].index('--drill-code') + 1]
        # For a multi-drill primer its next action, rather than the card's
        # original argv, identifies the drill currently awaiting completion.
        actions = []
        if active.get('primer'):
            import flow_adapter as _adapter
            _env = st.get('env') or {}
            actions = ((_adapter.lift_primer_snapshot(st.get('sid'), active['lift'], _env.get('db'),
                                                      _env.get('program'), state=st) or {}).get('actions') or [])
        if actions:
            argv = actions[0]['argv']
            code = argv[argv.index('--drill-code') + 1]
        drill = next((d for d in items if d['code'] == code
                      and (d.get('live_slot') is None or
                           d.get('live_slot') == st['plan'][active['lift']]['slot'])), None)
        if drill is None:
            return None
    if not hits:
        return dict(ask_equipment=True)
    equipment = max(hits)[1]
    if equipment in equipment_tags().get(drill['code'], 'none').split('_or_'):
        return None
    raw_block = original['days'][st['split']]
    raw_rows = raw_block if isinstance(raw_block, list) else raw_block['prep']
    binding = dict(old=drill['code'], live_slot=drill.get('live_slot'), card_slot=drill.get('card_slot'))
    source = drill.get('_gear_source_code') or next((d['code'] for d in raw_rows if matches(d, binding)
                   or (((d.get('gear_variant') or {}).get('with_tool') or {}).get('code') == drill['code']
                       and matches(dict(d, code=drill['code']), binding))), drill['code'])
    return dict(old=drill['code'], source_code=source, new=variant(drill['code'], equipment),
                equipment=equipment, old_display=drill.get('display') or display(drill['code']),
                day=st['split'], live_slot=drill.get('live_slot'),
                card_slot=drill.get('card_slot'))


def matches(item, rec, code=None):
    live = item.get('live_slot')
    if live is None and item.get('phase') == 'immediate_primer':
        live = item.get('card_slot')
    return (item.get('code') == (code or rec['old'])
            and live == rec.get('live_slot') and item.get('card_slot') == rec.get('card_slot'))


def replace(prep, rec):
    """Keep binding and set count, take all dose/setup fields from the variant."""
    doc = copy.deepcopy(prep)
    block = doc['days'][rec['day']]
    rows = block if isinstance(block, list) else block['prep']
    MC.refresh_custom()
    row = MC.MOVEMENTS[rec['new']]
    amount = int(re.search(r'\d+', row['dose'])[0])
    dose = (dict(target_reps=1, target_unit='hold_sets', hold_sec=amount)
            if '초' in row['dose'] else dict(target_reps=amount,
                target_unit='per_side' if '좌우' in row['dose'] else 'reps'))
    replaced = set()
    for i, item in enumerate(rows):
        if not matches(item, rec):
            continue
        keep = {k: v for k, v in item.items() if k in (
            'sets', 'phase', 'live_slot', 'card_slot', 'owner_added', '_session_seqs')}
        rows[i] = dict(keep, code=rec['new'], gear_override=True, **dose)
        replaced.add(i)
    if not replaced:
        raise ValueError('prep swap source is no longer in this day')
    from prep_sequence import is_general_prep
    rows[:] = [item for i, item in enumerate(rows) if i in replaced or not (
        is_general_prep(item) and MC.drill_identity(item['code']) == MC.drill_identity(rec['new']))]
    from exercise_catalog import cached_identity
    custom = (cached_identity(rec['new']) or {}).get('prep_variant')
    doc.setdefault('drills', {})[rec['new']] = (dict(custom['drill'], sets=next(
        rows[i].get('sets', 1) for i in replaced)) if custom else dict(name=rec['new'], display=row['ko'], howto=row['how'],
        zone='mat' if rec['equipment'] in ('none', 'band') else 'equipment'))
    if isinstance(block, dict) and block.get('mobility_flow'):
        flow = block['mobility_flow']
        flow['drills'] = list(dict.fromkeys(rec['new'] if k == rec['old'] else k
                                          for k in flow['drills']))
    # The existing read-side dedupe gives a lift-bound primer precedence over
    # the opening block, including the same identity under a different name.
    return doc


def apply_today(sid, st, rec, rx, table):
    from free_session import effective_path, save, is_local
    import session_day_trim as DT
    from session_state import bound
    env = st['env']
    path = effective_path(env['program'], env['db'], int(sid))
    data = copy.deepcopy(rx.load_yaml(path))
    import training_gear as gear
    prep = gear.resolve_prep(rx.load_prep(path), env['db'],
        gear.place(env['db'], sid, program_path=path))
    block = prep['days'][rec['day']]
    rows = block if isinstance(block, list) else block['prep']
    # Preserve prep set identities even if moving a general drill to another
    # equipment zone or deduping the opening block changes emission order.
    for lift in data['days'][rec['day']]['exercises']:
        slot = lift.get('slot')
        for seq, drill in table.prep_plan_ordered(table.live_prep_drills(
                rx, path, rec['day'], slot, db_path=env['db'], session_id=sid)):
            for item in rows:
                if matches(item, dict(old=drill['code'], live_slot=drill.get('live_slot'),
                                      card_slot=drill.get('card_slot'))):
                    seqs = item.setdefault('_session_seqs', {}).setdefault(str(slot), {})
                    seqs[str(drill.get('set_index', 1))] = seq
    data['_session_prep'] = replace(prep, rec)
    free = is_local(env['db'], sid)
    target = path if free else DT.path_for(env['db'], sid)
    if not free:
        data.setdefault('_day_trim', dict(source=str(Path(DT.source_path(env['program'])).resolve()),
                                         day=rec['day'], removed=[], budget=None))
    save(target, bound(data, env['db'], sid))


def apply_program(st, rec, rx):
    import prep_regeneration as PR
    import session_day_trim as DT
    path = Path(DT.source_path(st['env']['program'])).parent / 'prep.yaml'
    before = path.read_text()
    doc = rx.load_yaml(str(path))
    source = dict(rec, old=rec.get('source_code') or rec['old'])
    block = doc['days'][rec['day']]
    rows = block if isinstance(block, list) else block['prep']
    if not any(matches(item, source) for item in rows):
        for prior in reversed(st.get('prep_swaps') or []):
            if (prior['day'] == source['day'] and prior['new'] == source['old']
                    and all(prior.get(k) == source.get(k) for k in ('live_slot', 'card_slot'))):
                source['old'] = prior.get('source_code') or prior['old']
                if any(matches(item, source) for item in rows):
                    break
    if not any(matches(item, source) for item in rows) and any(
            matches(item, source, rec['new']) for item in rows):
        return  # a retried scope answer is already saved
    text = PR.dump_prep(replace(doc, source))
    def before_write():
        if path.read_text() != before:
            raise ValueError('prep changed; retry with current data')
        backup = path.with_name(path.name + '.bak-' + PR.digest(before))
        if not backup.exists():
            backup.write_text(before)
        elif backup.read_text() != before:
            raise ValueError('prep backup differs')

    PR.validated_write(path, text,
        lambda value: rx.validate_prep(rx._parse_yaml_lines(value.splitlines(True))),
        before_write)


def refresh(sid, st, adapter):
    p, env = st.get('prep'), st['env']
    if not p:
        return
    if p.get('primer'):
        view = adapter.lift_primer_snapshot(sid, p['lift'], env['db'], env['program'], state=st)
        if view and not view['complete']:
            # table, card, button and step are the engine's; the ordinary completion and the
            # primer batch must both use the new argv.
            p.update(table=view['table'], card=view['card'], button=view['button'], step=view['step'])
            if view['actions']:
                p.update(view['actions'][0])
        return
    from free_session import effective_path
    import prep_cues
    rx, table, arm = (adapter._script(k) for k in ('rx-calc', 'set-table', 'set-arm'))
    program = effective_path(env['program'], env['db'], int(sid))
    slot = st['plan'][p['lift']]['slot']
    plan = table.prep_plan_ordered(table.live_prep_drills(
        rx, program, st['split'], slot, db_path=env['db'], session_id=sid))
    drill = next((d for seq, d in plan if seq == p['seq']), None)
    if drill is None:
        # A bound primer already owns this movement. The scope answer resumes
        # the usual entry gate, which will present that primer exactly once.
        st['prep'], st['state'] = None, adapter.F.S3
        return
    argv = table.prep_set_argv(sid, p['lift'], slot, p['seq'], drill)
    p.update(argv=argv[1:], card=prep_cues.card_lines(drill, table.prep_target_spec(drill)),
             table='\n'.join(arm.prep_card_table(sid, p['lift'], drill, argv, env['db'], program)))


def frame(sid, st, lead=None):
    import session_flow as F
    rec = st.get('prep_swap')
    fr = (F._prep_frame(sid, st) if st.get('prep') else
          F._frame(sid, st, [], []) if rec else F._current_frame(sid, st))
    if rec:
        new = display(rec['new'])
        old = display(rec['old'])
        question = [F._t('health.flow.swap_ask' if F._ends_open(new) else
                         'health.flow.swap_ask_euro', new=new)]
        question += F._quote([rec['day'], '• %s → %s' % (old, new)])
        fr['decision' if st.get('prep') else 'card'] = question
        fr['lift'] = None  # keep the entry-prep gate behind the scope decision
        fr['keyboard'] = [[F._btn(F._t('health.flow.btn.' + key),
            F._cb(sid, st, key, frame_version=fr['version']))]
            for key in ('swap_program', 'swap_today')]
    elif lead:
        fr['decision'] = [lead]
    if st.get('prep') and not st['prep'].get('primer'):
        # a primer's checklist and card are two messages (candidate B): both are re-sent so the
        # table row names the new drill too; any other prep card is edited in place
        fr.update(inplace=True, replace_body=True)
    return fr


# --- AHLT-87: dropping an implement from prep / cooldown -------------------
_TOOLS = dict(band='밴드|bands?', kettlebell='케틀벨|kettlebells?', dumbbell='덤벨|dumbbells?',
              barbell='바벨|barbells?', cable='케이블|cables?')


def dropped_implement(raw):
    """The implement the owner no longer wants to use, or None. A named
    replacement ("밴드 말고 케이블") is an equipment swap, not a drop."""
    text = str(raw).strip()
    for tag, words in _TOOLS.items():
        if (re.search(r'(?:%s)\s*(?:은|는|을|를)?\s*(?:안\s*(?:쓸|써|쓰|할)|빼고|빼\s*줘|없이)' % words, text, re.I)
                or re.search(r"\b(?:no|without(?: the| a)?|drop the|(?:don'?t|do not) (?:want to )?use(?: the| a)?)"
                             r"\s+(?:%s)\b" % words, text, re.I)):
            return tag
    return None


def _needs(code, tool, tags):
    options = tags.get(code, 'none').split('_or_')
    return tool in options and 'none' not in options


def free_drill(code, taken, tags):
    """A drill hitting the same target with no implement, or None."""
    same = variant(code, 'none')
    if same and same not in taken:
        return same
    source = MC.MOVEMENTS.get(code) or {}
    areas = list(source.get('areas') or ())
    if not areas:
        return None
    found = [(row.get('category') != source.get('category'), areas[0] not in row.get('areas', ())[:1],
              -len(set(areas) & set(row.get('areas') or ())), n, key)
             for n, (key, row) in enumerate(MC.MOVEMENTS.items())
             if key != code and key not in taken and tags.get(key, 'none') == 'none'
             and row.get('category') in ('stretch', 'mobility', 'activation')
             and areas[0] in (row.get('areas') or ())]
    return min(found)[-1] if found else None


def drop_prep(sid, st, tool, rx, table):
    """Replace every prep drill that needs `tool`, today only. [(old, new)]."""
    from free_session import effective_path
    import training_gear as gear
    env, tags = st['env'], equipment_tags()
    MC.refresh_custom()
    path = effective_path(env['program'], env['db'], int(sid))
    prep = gear.resolve_prep(rx.load_prep(path), env['db'],
        gear.place(env['db'], sid, program_path=path))
    if st.get('split') not in (prep.get('days') or {}):
        return []
    items = rx.prep_day_items(prep, st['split'])
    taken = {d['code'] for d in items}
    done, seen = [], set()
    for drill in items:
        key = (drill['code'], drill.get('live_slot'), drill.get('card_slot'))
        if key in seen or not _needs(drill['code'], tool, tags):
            continue
        seen.add(key)
        new = free_drill(drill['code'], taken, tags)
        if not new:
            continue
        apply_today(sid, st, dict(old=key[0], new=new, equipment='none', day=st['split'],
                                  live_slot=key[1], card_slot=key[2]), rx, table)
        taken.add(new)
        done.append((key[0], new))
    return done


def drop_cooldown(sid, st, tool):
    """Replace every unfinished cooldown row that needs `tool`. [(old, new)]."""
    import post_blocks as PB
    env, tags = st.get('env') or {}, equipment_tags()
    if not (env.get('db') and env.get('program') and st.get('split')):
        return []
    state = PB.ensure(sid, st['split'], env['program'], db_path=env['db'])
    block = PB.block(state, 'cooldown')
    rows = (block or {}).get('rows') or []
    taken = {row['code'] for row in rows}
    done = []
    for i, row in enumerate(rows):
        if row.get('status') in PB.FINAL or not _needs(row['code'], tool, tags):
            continue
        new = free_drill(row['code'], taken, tags)
        if not new:
            continue
        # Read without the DB: the venue's gear mapping would put the tool
        # variant straight back.
        rows[i] = dict(PB.cooldown_rows([new], env['program'], st['split'])[0],
                       status=PB.ST_PENDING)
        taken.add(new)
        done.append((row['code'], new))
    if done:
        PB.write(state)
    return done
