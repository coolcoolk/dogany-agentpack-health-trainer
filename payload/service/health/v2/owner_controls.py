"""Receipt-bound numeric controls with the approved legacy labels and grouping.

Only the pure legacy keyboard functions are called. No flow state, callbacks,
writer, clock or delivery receipts are created here. The real publisher must
register the returned unsigned templates before attaching this keyboard.
"""
from copy import deepcopy
from dataclasses import dataclass

from .schema import ValidationError, validate, TOKEN
from .session_readers import validate_snapshot
from .transport import KEYBOARD


@dataclass(frozen=True)
class NumericControls:
    session_id: int
    revision: int
    receipt_id: str
    view_digest: str
    keyboard: dict
    templates: dict


def prep_controls(state, receipt, *, action_token, completed_at):
    """One approved Done button for a counted prep row, never a timer bypass."""
    r = validate_snapshot(state, receipt)
    validate(TOKEN, action_token)
    w = state['workout']
    row = next((x for x in state['sets'] if x['id'] == w['active_set_id']), None)
    if w['phase'] != 'prep' or not row or row['set_kind'] != 'prep' or row['row_status'] != 'planned':
        raise ValidationError('prep controls require an active unperformed prep row')
    if row['target_unit'] == 'seconds':
        raise ValidationError('timed prep requires an activity-start/timer binding')
    from .session_parity import confirm_dose
    from .legacy_renderers import reader
    args = confirm_dose(row, actual_count=row['target_reps'] if row['target_unit']=='reps'
        else row['target_count'], actual_load_g=row['target_load_g'], completed_at=completed_at)
    template = dict(schema=2,session_id=w['id'],expected_revision=w['revision'],
                    event_type='set_logged',args=args)
    keyboard = dict(action_token=action_token,input_stage='done',rows=[[dict(
        label=reader('set-arm').RUNG_DONE_LABEL,callback_data=f'flow2|{action_token}|done')]])
    validate(KEYBOARD,keyboard)
    return NumericControls(w['id'],w['revision'],r['receipt_id'],r['view_digest'],keyboard,dict(done=template))


def numeric_controls(state, receipt, *, slot, available_loads_g, action_token,
                     completed_at, selected_reps=None, calibration=False):
    """Project the active canonical row, without recalculating its prescription.

    slot is the preserved program's display/identity and source rep band. The
    equipment reader supplies feasible neighboring loads; its values are not
    inferred from a generic kg step. A stated off-grid target remains selected.
    """
    import session_flow as legacy
    r = validate_snapshot(state, receipt)
    validate(TOKEN, action_token)
    w = state['workout']
    if w['phase'] not in ('ready',):
        raise ValidationError('numeric controls require an active ready phase')
    row = next((x for x in state['sets'] if x['id'] == w['active_set_id']), None)
    lift = next((x for x in state['lifts'] if row and x['id'] == row['lift_id']), None)
    if not row or row['row_status'] != 'planned' or not lift or row['set_kind'] not in ('working', 'ramp'):
        raise ValidationError('numeric controls require an unperformed rep row')
    if row['target_unit'] != 'reps' or row['target_load_g'] is None or row['target_reps'] is None:
        raise ValidationError('numeric controls require a known load and reps')
    if slot['name'] != lift['exercise_id']:
        raise ValidationError('slot identity differs from active lift')
    if not available_loads_g or any(type(g) is not int or g < 0 for g in available_loads_g):
        raise ValidationError('explicit feasible equipment loads required')
    if type(completed_at) is not int or completed_at < 0:
        raise ValidationError('explicit completion time required')
    if selected_reps is not None and (type(selected_reps) is not int or selected_reps < 1):
        raise ValidationError('selected reps must be positive')
    pending = row.get('reps') if w.get('input_stage') == 'rir' else None
    if selected_reps is not None and selected_reps != pending:
        raise ValidationError('selected reps differ from canonical pending input')
    selected_reps = pending
    # Build a disposable render value. In particular never run legacy decide(),
    # which could replace the committed load or selected target.
    ent = deepcopy(slot)
    ent.update(kg=row['target_load_g']/1000, reps=row['target_reps'],
               lattice=dict(type='points', points=sorted(set(g/1000 for g in available_loads_g))))
    name = ent['name']
    warmup = row['set_kind'] == 'ramp'
    ent['warmups'] = [dict(check=calibration)] if warmup else []
    st = legacy._new_state(w['id'], dict(lifts=[ent]), 0)
    st.update(lift=name, version=w['revision']-1)
    if selected_reps is not None:
        st['pending'] = dict(reps=selected_reps)
    nxt = dict(kind='warmup' if warmup else 'working', kg=ent['kg'],
               reps=ent['reps'], seq=1, rep_range=[ent['reps'], ent['reps']] if warmup
               else list(ent.get('rep_range') or [ent['reps'], ent['reps']]))
    rendered = legacy._set_keyboard(w['id'], st, name, nxt)
    reps_row = legacy._reps_keyboard(w['id'], st, nxt)[0]
    if sum(button['text'].startswith('● ') for button in reps_row) != 1:
        raise ValidationError('source rep band does not contain the selected canonical target')
    templates, rows = {}, []
    for buttons in rendered:
        converted = []
        for button in buttons:
            _rail, _sid, _rev, event, value, *_flags = button['callback_data'].split('|')
            selector = 'n' + str(len(templates))
            if event == 'weight':
                from decimal import Decimal
                verb = 'select_load'
                args = dict(row_id=row['id'], load_g=int(Decimal(value)*1000))
            elif event == 'reps' and warmup and not calibration:
                verb = 'set_logged'
                args = dict(row_id=row['id'], actuals=dict(load_g=row['target_load_g'],
                    unit='reps', count=int(value), rir=4, rir_is_lower_bound=True),
                    completed_at=completed_at, actual_source='tap_confirmed')
            elif event == 'reps':
                verb = 'select_reps'
                args = dict(row_id=row['id'], actual_reps=int(value), load_g=row['target_load_g'],
                            completed_at=completed_at, confirm_selected=True)
            elif event == 'rir':
                verb = 'select_rir'
                args = dict(row_id=row['id'], rir=int(value.rstrip('+')), rir_is_lower_bound=value.endswith('+'))
            else:
                raise ValidationError('unexpected legacy numeric action')
            from .commands import COMMAND_ARGS
            validate(COMMAND_ARGS[verb], args)
            templates[selector] = dict(schema=2, session_id=w['id'], expected_revision=w['revision'],
                                       event_type=verb, args=args)
            converted.append(dict(label=button['text'], callback_data=f'flow2|{action_token}|{selector}'))
        rows.append(converted)
    keyboard = dict(action_token=action_token, input_stage='rir' if selected_reps else 'reps', rows=rows)
    validate(KEYBOARD, keyboard)
    return NumericControls(w['id'], w['revision'], r['receipt_id'], r['view_digest'], keyboard, templates)
