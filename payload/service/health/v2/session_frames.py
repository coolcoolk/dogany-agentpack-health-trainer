"""Receipt-bound whole-session frames, ready for the WP3 publisher seam.

The image renderer is injected and must return persisted, hashed image media.
End cards have stable per-session keys so publisher recovery edits existing
cards after a correction and resumes only missing acknowledgements.
"""
from .presentation_copy import copy_text

from .schema import ValidationError
from .session_readers import actual_summary, progress, table, validate_snapshot
from .transport import EndCard, Frame, SingleCardFrame, validate_frame
from .trainer_runtime import compile_speech


def end_cards(state, receipt, render_image, *, labels=None):
    r = validate_snapshot(state, receipt)
    w = state['workout']
    if w['phase'] != 'closed':
        raise ValidationError('end cards require committed CLOSED')
    if w['kcal_status'] == 'pending':
        raise ValidationError('closed command must resolve missing kcal to unmeasured')
    facts = {'session_id': w['id'], 'revision': w['revision'],
             'summary': actual_summary(state), 'progress': progress(state,labels=labels),
             'evidence': [e for e in state['evidence'] if e['scope'] == 'session'],
             'closed_at': w['closed_at']}
    cards = []
    for kind in ('end_workout', 'end_fatigue', 'end_calories'):
        body = copy_text(kind)
        media = None
        if kind == 'end_calories':
            if w['kcal_status'] == 'measured':
                if w.get('kcal') is None:
                    raise ValidationError('measured calories need a canonical measurement')
                body += ': ' + str(w['kcal']) + ' kcal'
            else:
                body += copy_text('unmeasured_suffix')
        else:
            media = render_image(kind, facts, r)
            if media is None:
                raise ValidationError('end image unavailable; retain pending delivery')
        cards.append(EndCard({'surface_kind': kind, 'body': body,
            'delivery_key': f"session:{w['id']}:{kind}", 'media': media}).to_dict())
    return cards


def compose(state, receipt, *, approval=None, prepared=None, templates=None,
            keyboard=None, timer=None, surface_ids=None, render_image=None, labels=None, controls=None,
            legacy=None):
    r = validate_snapshot(state, receipt)
    w = state['workout']
    closed = w['phase'] == 'closed'
    if legacy is not None:
        from .legacy_renderers import LegacyProjection
        if not isinstance(legacy, LegacyProjection) or (legacy.session_id, legacy.revision,
                legacy.receipt_id, legacy.view_digest) != (w['id'], w['revision'],
                r['receipt_id'], r['view_digest']):
            raise ValidationError('legacy projection differs from committed receipt')
    if controls is not None:
        from .owner_controls import NumericControls
        if not isinstance(controls, NumericControls) or (controls.session_id, controls.revision,
                controls.receipt_id, controls.view_digest) != (w['id'], w['revision'],
                r['receipt_id'], r['view_digest']):
            raise ValidationError('numeric controls differ from committed receipt')
        if keyboard is not None:
            raise ValidationError('provide one keyboard producer')
        keyboard = controls.keyboard
    if closed and (keyboard is not None or timer is not None):
        raise ValidationError('closed composition cannot retain controls')
    if closed and legacy is not None and not legacy.trainer_text:
        value = {'schema': 'session_single_card_frame/1', 'session_id': w['id'],
            'revision': w['revision'], 'receipt_id': r['receipt_id'],
            'view_digest': r['view_digest'], 'session_epoch': w['session_epoch'],
            'sender': 'publisher', 'frame_kind': 'closeout', 'phase': 'closed',
            'card': {'surface_kind': 'table', 'body': legacy.table,
                     'delivery_key': f"session:{w['id']}:close_card"},
            'surface_ids': surface_ids or {},
            'delivery_key': f"session:{w['id']}:revision:{w['revision']}",
            'pin_text': legacy.pin_text}
        if w['kcal_status'] == 'pending':
            raise ValidationError('closed command must resolve missing kcal to unmeasured')
        return validate_frame(SingleCardFrame(value), r, current_revision=w['revision'],
                              session_epoch=w['session_epoch'])
    if closed:
        if render_image is None:
            raise ValidationError('closeout image renderer required')
        text = copy_text('closed')
    else:
        if approval is None or prepared is None or templates is None:
            raise ValidationError('trainer preparation required before active frame')
        if prepared['phase'] != w['phase'] or prepared['dependencies']['session_epoch'] != w['session_epoch']:
            raise ValidationError('prepared lifecycle differs from canonical state')
        nxt = prepared['next']
        if (nxt['row_id'] if nxt else None) != w['active_set_id']:
            raise ValidationError('prepared pointer differs from canonical state')
        if nxt:
            row = next((r for r in state['sets'] if r['id'] == nxt['row_id']), None)
            if row is None or row['row_status'] != 'planned':
                raise ValidationError('prepared row is not an unperformed canonical row')
            for key, field in (('load_g', 'target_load_g'), ('target_reps', 'target_reps'),
                    ('target_unit', 'target_unit'), ('target_count', 'target_count'),
                    ('target_rest_ms', 'target_rest_ms'), ('set_kind', 'set_kind')):
                if nxt[key] != row[field]:
                    raise ValidationError('prepared prescription differs from canonical '+field)
        text = compile_speech(approval, r, prepared, templates, labels=labels).text
    if legacy is not None:
        text = legacy.trainer_text
    value = {'schema': 2, 'session_id': w['id'], 'revision': w['revision'],
        'receipt_id': r['receipt_id'], 'view_digest': r['view_digest'],
        'session_epoch': w['session_epoch'], 'rest_epoch': w['rest_epoch'],
        'sender': 'publisher', 'frame_kind': 'closeout' if closed else 'step',
        'trainer_approval_id': None if closed else approval['id'],
        'table': legacy.table if legacy is not None else table(state,labels=labels), 'trainer_text': text, 'keyboard': keyboard,
        'timer_projection': timer, 'surface_ids': surface_ids or {},
        'delivery_key': f"session:{w['id']}:revision:{w['revision']}", 'phase': w['phase'],
        'pin_text': legacy.pin_text if legacy is not None else '\n'.join(l['name'] + ': ' + str(l['logged']) + '/' + str(l['planned'])
                              for l in progress(state,labels=labels)['lifts'])}
    if closed:
        value['end_cards'] = end_cards(state, r, render_image, labels=labels)
    return validate_frame(Frame(value), r, current_revision=w['revision'],
                          session_epoch=w['session_epoch'])


def preference_contract(plan_state):
    """Cutover seam: owner policy values imported from legacy plan preferences.

    The session planner must schedule these phases before committing sets;
    frames reflect canonical order, never visually reorder a committed session.
    No-watch resolves missing kcal as unmeasured before close, with no question.
    """
    early = plan_state.get("session_order") == "cardio_first"
    return {"phases": (["prep", "cardio", "lifts", "cooldown"] if early else
                       ["prep", "lifts", "cardio", "cooldown"]),
            "missing_kcal": ("unmeasured" if plan_state.get("watch_usage") == "no_watch"
                             else "ask_or_import"),
            "policy": {"session.order": "cardio_first" if early else "lifts_first",
                       "session.watch_usage": plan_state.get("watch_usage", "watch")}}
