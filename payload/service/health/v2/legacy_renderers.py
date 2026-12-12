"""Approved legacy screen builders projected from committed v2 values.

No legacy step/decide/writer/poster is used. The caller supplies pinned source
slots/drills and authoritative read models; all doses/statuses come from the
receipt-bound snapshot. Unsupported screens refuse instead of inventing copy.
This module does not activate a route or register callback authority.
"""
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache

from .schema import ValidationError
from .session_readers import validate_snapshot


@lru_cache(maxsize=None)
def reader(name):
    import v1_bridge
    return v1_bridge.reader(name)


@dataclass(frozen=True)
class LegacyProjection:
    session_id: int
    revision: int
    receipt_id: str
    view_digest: str
    table: str
    trainer_text: str
    pin_text: str
    # Display evidence only. Authority must bind a supported command before a
    # publisher can attach these labels. Never fabricate callback handles.
    waiting_labels: tuple = ()


def _count(row, actual=False):
    if actual:
        return row['actual_hold_sec'] if row['actual_unit'] == 'seconds' else row['reps']
    return row['target_reps'] if row['target_unit'] == 'reps' else row['target_count']


def drill_value(row, source):
    """A source cue/identity with today's committed dose and drill-local load."""
    drill = deepcopy(source)
    if row['drill_code'] != drill['code']:
        raise ValidationError('source drill differs from canonical row')
    if row['target_unit'] == 'seconds':
        drill.update(hold_sec=_count(row), target_reps=1, target_unit='hold_sets')
    else:
        drill['target_reps'] = _count(row)
        # Per-side is source identity, not a different canonical count unit.
        if drill.get('target_unit') != 'per_side':
            drill['target_unit'] = row['target_unit']
        drill.pop('hold_sec', None)
    drill['load_kg'] = (None if row['target_load_g'] is None else row['target_load_g']/1000)
    return drill


def prep_screen(state, drills):
    """Approved grouping, checklist, navigation and exactly one current cue."""
    import prep_cues
    w = state['workout']
    active = next(r for r in state['sets'] if r['id'] == w['active_set_id'])
    if active['set_kind']=='post' and drills[active['id']].get('table_kind')!='cooldown':
        raise ValidationError('non-cooldown post activity needs its own approved renderer')
    if active['set_kind'] not in ('prep', 'post') or active['row_status'] != 'planned':
        raise ValidationError('prep screen requires an active unperformed block row')
    # Scope is pinned by the producer; station rows cannot enter a mat table.
    scope = drills[active['id']]['scope']
    rows = [r for r in state['sets'] if r['id'] in drills and
            drills[r['id']]['scope'] == scope and r['row_status'] != 'void']
    entries = []
    for row in rows:
        status = (True if row['row_status'] == 'logged' else
                  'skipped_by_user' if row['row_status'] == 'omitted' else False)
        entries.append((drill_value(row, drills[row['id']]), status))
    enter, table = reader('exercise-enter'), reader('set-table')
    kind = 'cooldown' if active['set_kind'] == 'post' else drills[active['id']]['table_kind']
    grouped = enter._group_prep_rows(table, entries)
    block = enter.prep_table_block(kind, grouped,
        drills[active['id']].get('exercise_display'), nav=drills[active['id']].get('nav'))
    body = '\n'.join(block[1:])
    drill = drill_value(active, drills[active['id']])
    if kind == 'cooldown':
        import post_blocks
        drill.update(sec=_count(active))
        card = post_blocks.row_card(drill)
    else:
        card = prep_cues.card_lines(drill, table.prep_target_spec(drill))
    return body, '\n'.join(card)


def lift_values(state, lift_id, source):
    """Disposable render values. Never ask legacy decide() to prescribe rows."""
    import session_flow as flow
    import implement
    w = state['workout']
    lift = next(l for l in state['lifts'] if l['id'] == lift_id)
    if lift['exercise_id'] != source['name']:
        raise ValidationError('source slot differs from canonical lift')
    rows = [r for r in state['sets'] if r['lift_id'] == lift_id and
            r['set_kind'] in ('ramp', 'working', 'hold') and r['row_status'] not in ('void', 'omitted')]
    ramps = [r for r in rows if r['set_kind'] == 'ramp']
    work = [r for r in rows if r['set_kind'] != 'ramp']
    if not work:
        raise ValidationError('lift has no working projection')
    ent = deepcopy(source)
    current = next((r for r in rows if r['id'] == w['active_set_id']), None)
    target = current if current and current['set_kind'] != 'ramp' else next(
        (r for r in work if r['row_status'] == 'planned'), work[-1])
    ent.update(sets=len(work), reps=_count(target), kg=target['target_load_g']/1000
        if target['target_load_g'] is not None else None,
        target_rir=[target['target_rir_min'], target['target_rir_max']])
    ent['weight_kg'] = ent['kg']
    ent['rest_sec'] = target['target_rest_ms']/1000
    if target['target_unit'] == 'seconds':
        ent['rep_unit'] = 'seconds'
    if ent['target_rir'] == [None, None]:
        ent['target_rir'] = None
    checks = source.get('ramp_checks', [False]*len(ramps))
    if len(checks) != len(ramps):
        raise ValidationError('source ramp check bindings differ from canonical rows')
    ent['warmups'] = [dict(kg=r['target_load_g']/1000 if r['target_load_g'] is not None else None,
        reps=_count(r), check=checks[i]) for i, r in enumerate(ramps)]
    st = flow._new_state(w['id'], dict(lifts=[ent]), 0)
    st.update(lift=ent['name'], state=flow.S5 if w['phase'] == 'rest' else flow.S4)
    st['logs'][ent['name']] = []
    def value(r):
        is_ramp = r['set_kind'] == 'ramp'
        seq = ramps.index(r)+1 if is_ramp else work.index(r)+1
        kg = r['weight_kg'] if r['row_status'] == 'logged' else (
            r['target_load_g']/1000 if r['target_load_g'] is not None else None)
        return dict(kind='warmup' if is_ramp else 'working', kg=kg,
            reps=_count(r, r['row_status'] == 'logged'), seq=seq,
            rir=r['rir'], rir_is_lower_bound=bool(r['rir_is_lower_bound']),
            display=implement.display(ent['kind'], kg, exercise=ent['name'],
                bar_kg=ent.get('bar_kg'), loading_method=ent.get('loading_method')),
            rep_range=[_count(r), _count(r)] if is_ramp else list(ent.get('rep_range') or [_count(r)]*2))
    for row in rows:
        if row['row_status'] == 'logged':
            st['logs'][ent['name']].append(value(row))
    nxt = value(current) if current else None
    return ent, st, rows, ramps, work, nxt


def lift_screen(state, lift_id, source):
    import session_flow as flow
    ent, st, rows, ramps, work, nxt = lift_values(state, lift_id, source)
    table = reader('set-table')
    ramp_labels = source.get('ramp_labels', ['r'+str(i+1) for i in range(len(ramps))])
    if len(ramp_labels) != len(ramps) or len(set(ramp_labels)) != len(ramps) or any(
            label != 'bw' and not (label.startswith('r') and label[1:].isdigit()) for label in ramp_labels):
        raise ValidationError('source ramp labels differ from canonical rows')
    def logged(values, ramp=False):
        return [dict(set_seq=(0 if ramp_labels[values.index(r)]=='bw' else -int(
            ramp_labels[values.index(r)][1:])) if ramp else values.index(r)+1,
            weight_kg=r['weight_kg'], reps=_count(r, True), rir=r['rir'],
            rir_is_lower_bound=bool(r['rir_is_lower_bound'])) for r in values if r['row_status'] == 'logged']
    planned = [dict(label=ramp_labels[i], weight_kg=r['target_load_g']/1000
        if r['target_load_g'] is not None else None, reps=_count(r),check=ent['warmups'][i]['check'],
        rir_cell=flow._target_rir_text(st,ent['name']) if ent['warmups'][i]['check'] else None)
        for i, r in enumerate(ramps)]
    targets = {str(i+1):dict(kg=r['target_load_g']/1000 if r['target_load_g'] is not None else None,
                            reps=_count(r)) for i, r in enumerate(work)}
    grid = table.build_grid(ent, logged(ramps, True), logged(work), rx_weight=ent['kg'],
        rx_target_rir=ent['target_rir'], rx_sets=len(work), planned_ramp=planned,
        rx_target_reps=ent['reps'], working_targets=targets,
        wt_class=ent['kind'] if ent['kind'] in ('bodyweight','assisted') else None,
        exercise_open=state['workout']['phase'] == 'ready')
    body = flow._t('health.flow.table_head', lift=ent.get('display') or ent['name'], grid='\n'.join(grid))
    if not nxt:
        raise ValidationError('no approved lift-end projection bound')
    if nxt['kg'] is None and ent['kind'] != 'bodyweight':
        raise ValidationError('unresolved load cannot be served')
    previous = (st['logs'][ent['name']] or [None])[-1]
    if previous:
        card = flow._logged_working_card(st['sid'], st, ent['name'], previous, previous['seq'], nxt, {})
    else:
        card = '\n'.join(flow._set_card(st, ent['name'], nxt))
    return body, card


def lineup_values(state, slots, *, read_model=None):
    """Approved live/closed lineup; canonical counts override supplied metadata."""
    ordered = [l for l in state['lifts'] if l['id'] in slots]
    sources = [deepcopy(slots[l['id']]) for l in ordered]
    cs = deepcopy(read_model or {})
    cs.update(states={}, progress={}, closed=state['workout']['phase'] == 'closed')
    for i, lift in enumerate(ordered):
        rows = [r for r in state['sets'] if r['lift_id'] == lift['id'] and
                r['set_kind'] in ('working', 'hold') and r['row_status'] != 'void']
        done = [r for r in rows if r['row_status'] == 'logged']
        cs['states'][i] = ('done' if rows and len(done) == len(rows) else
            'skipped_by_user' if lift['status'] == 'skipped' else
            'passed' if lift['status'] == 'closed' and done else
            'current' if lift['id'] == state['workout']['active_lift_id'] and not cs['closed'] else 'upcoming')
        pending=next((r for r in rows if r['row_status']=='planned'),None)
        cs['progress'][i] = dict(done=len(done), total=len(rows),
            weight=max((r['weight_kg'] for r in done if r['weight_kg'] is not None), default=None) if done else (pending['target_load_g']/1000
                if pending and pending['target_load_g'] is not None else None), kind=sources[i].get('kind'),
            weight_min=min((r['weight_kg'] for r in done if r['weight_kg'] is not None), default=None),
            volume=sum((r['weight_kg'] or 0)*(r['reps'] or 0) for r in done if r['actual_unit']=='reps'))
    return sources, cs


def lineup(state, slots, split, *, read_model=None):
    sources, cs = lineup_values(state, slots, read_model=read_model)
    enter=reader('exercise-enter')
    return enter.pin_card_body(enter.render_lineup_card(split, sources, card_state=cs) or [])


def start_screen(state, split, model):
    """Approved fatigue blocks and condition copy, from kit read models only."""
    if not model or not all(k in model for k in ('db', 'program', 'at')):
        raise ValidationError('start requires kit fatigue DB, program and observation time')
    lines = reader('fatigue-brief').start_lines(model['db'], model['program'], split, at=model['at'])
    import session_flow as flow
    st = flow._new_state(state['workout']['id'], dict(lifts=[]), 0)
    labels = tuple(tuple(b['text'] for b in row) for row in flow._condition_keyboard(state['workout']['id'], st))
    return '', '\n'.join(lines), labels


def produce_start(state, receipt, *, installed_root, split, observed_at):
    """Read the installed kit's fatigue model for a committed condition stage.

    The admitted caller supplies its root and observation time. This producer
    neither creates an entry cursor nor turns display labels into executable
    controls. A kit that starts directly in prep cannot use this producer to
    insert a condition screen ahead of its already committed row.
    """
    from pathlib import Path
    r = validate_snapshot(state, receipt)
    w = state['workout']
    if w['phase'] not in ('entry', 'plan') or w['active_set_id'] is not None:
        raise ValidationError('start producer requires a committed condition stage before prep')
    if observed_at is None:
        raise ValidationError('start producer requires an explicit observation time')
    root = Path(installed_root).resolve()
    body, text, labels = start_screen(state, split, dict(
        db=str(root/'database/kit_life.db'),
        program=str(root/'files/program/program.yaml'), at=observed_at))
    return LegacyProjection(w['id'], w['revision'], r['receipt_id'], r['view_digest'],
                            body, text, '', labels)


def close_screen(state, slots, split, model):
    """Approved closing card with actual progress and explicit external reads."""
    if not model or 'row' not in model or not all(k in model for k in
            ('volume', 'fatigue_line', 'diet_text', 'day_burn', 'improved', 'post_state')):
        raise ValidationError('closeout requires duration/watch, volume, fatigue, diet and post read models')
    w = state['workout']
    if w['phase'] != 'closed' or w['kcal_status']=='pending':
        raise ValidationError('closeout requires committed resolved CLOSED')
    row = model['row']
    if row[2] != (w.get('kcal') if w['kcal_status']=='measured' else None):
        raise ValidationError('closeout watch value differs from canonical measurement')
    sources, cs = lineup_values(state, slots, read_model=dict(model.get('card_state') or {}, volume=model['volume']))
    co = reader('session-closeout')
    if w['kcal_status']=='unmeasured' and not co.is_unmeasured_declared(row[4]):
        row = (*row[:4], ((row[4] or '')+' '+co.UNMEASURED_STAMP).strip())
    body = co.render_close_table(split, row, sources, cs, day_burn=model['day_burn'],
        improved=model['improved'], fatigue_line=model['fatigue_line'], post_state=model['post_state'])
    if model['diet_text']:
        body += '\n\n'+model['diet_text']
    blocks = [co.block(co.SLOT_TABLE, co.TARGET_NEW_BUBBLE, body)]
    if co.is_unmeasured_declared(row[4]):
        blocks.append(co.block(co.SLOT_PROSE, co.TARGET_NEW_BUBBLE, co._t('health.close.unmeasured_note')))
    # The closeout is one bottom card, not a copy in both table and trainer.
    return co.render_card(co.publish_card(blocks)), ''


def week_pin(state, slots, split, model, close_model=None):
    """Retain the approved week-first composer, replacing only today's reads."""
    if not model or not all(k in model for k in ('db', 'state', 'today', 'program')):
        raise ValidationError('week pin requires kit DB and preserved weekly program reads')
    import workbench
    sources, cs = lineup_values(state, slots, read_model=model.get('card_state'))
    if state['workout']['phase']=='closed':
        if not close_model:
            raise ValidationError('closed week pin requires closeout measurements')
        session = workbench.closed_lines(reader('session-closeout'), reader('exercise-enter'),
            sources, cs, split, close_model['row'][1])
    else:
        enter = reader('exercise-enter')
        lines = [line for line in (enter.render_lineup_card(split, sources, card_state=cs) or [])
                 if str(line).strip() not in enter._CARD_MACHINE_MARKERS]
        if not lines:
            raise ValidationError('canonical today lineup unavailable')
        session = (lines[0], lines[1:])
    return workbench.render_pin(model['db'], model['state'], today=model['today'],
        program=model['program'], previous=model.get('previous'), diet=model.get('diet'), session=session)[1]


def project(state, receipt, *, slots, drills, split, read_model=None):
    r = validate_snapshot(state, receipt)
    w = state['workout']
    model = read_model or {}
    labels = ()
    active = next((row for row in state['sets'] if row['id'] == w['active_set_id']), None)
    if w['phase'] == 'closed':
        body, text = close_screen(state, slots, split, model.get('close'))
    elif w['phase'] in ('plan', 'entry') and active is None:
        body, text, labels = start_screen(state, split, model.get('start'))
    elif active is None:
        raise ValidationError('no approved lift-end projection bound')
    elif active['set_kind'] in ('prep', 'post'):
        body, text = prep_screen(state, drills)
        if active['set_kind']=='post':
            import post_blocks
            labels = ((post_blocks.t('health.post.btn.start'),),)
    else:
        body, text = lift_screen(state, active['lift_id'], slots[active['lift_id']])
    pin = (week_pin(state, slots, split, model['week'], model.get('close')) if 'week' in model
           else lineup(state, slots, split, read_model=model.get('lineup', read_model)))
    return LegacyProjection(w['id'], w['revision'], r['receipt_id'], r['view_digest'], body, text, pin, labels)
