"""In-process ingress for explicit owner actions and unambiguous numeric text.

The authenticated caller supplies read/apply/render. Prose interpretation stays
with the model: an expletive or equipment question never becomes a skip/stop by
keyword. Kit refusals propagate unchanged; this adapter owns no workout state.
"""
from decimal import Decimal
import re

from .commands import COMMAND_ARGS
from .schema import ValidationError, validate
from .session_parity import command
from .session_readers import validate_snapshot


def program_command(session_id, command_id, revision, event, args, source):
    """The kit's additive /2 block ABI; never widen the frozen /1 schema.

    These commands are chat-only. The writer still checks active-block scope,
    actual completion, authentication and the committed plan.
    """
    from .schema import obj, STR
    if event not in ('skip_block', 'complete_block'):
        raise ValidationError('pack program command adapter unavailable: '+event)
    validate(obj({'block_id': STR, 'reason': STR}), args)
    if source['kind'] != 'text':
        raise ValidationError('block commands require authenticated text')
    # Validate the rest of the envelope with the unchanged /1 source/identity
    # contract, then carry the kit's explicitly separate /2 event.
    envelope = command(session_id, command_id, revision, 'skip_post',
                       {'reason': args['reason']}, source).to_dict()
    envelope.update(event_type=event, args=dict(args))
    return envelope


def numeric_action(state, raw, completed_at):
    w = state['workout']
    row = next((r for r in state['sets'] if r['id'] == w['active_set_id']), None)
    if not row or row['row_status'] != 'planned' or w['phase'] not in ('prep', 'ready'):
        return None
    load = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(?:kg|킬로그램|키로그램|킬로|키로)(?:로\s*할게(?:요)?)?\s*[.!]?\s*', raw, re.I)
    if load:
        grams = Decimal(load[1])*1000
        if grams != grams.to_integral_value():
            raise ValidationError('load must be integral grams')
        # Select only the active drill/set, never a whole-lift load override.
        return dict(event_type='select_load', args=dict(row_id=row['id'], load_g=int(grams)))
    triple = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*-\s*([1-9]\d*)\s*-\s*([0-4]\+?)\s*', raw)
    if triple and row['target_unit'] == 'reps':
        if triple[3].endswith('+') and triple[3] != '4+':
            raise ValidationError('only RIR 4 supports a lower bound')
        grams = Decimal(triple[1])*1000
        if grams != grams.to_integral_value():
            raise ValidationError('load must be integral grams')
        return dict(event_type='set_logged', args=dict(row_id=row['id'],
            actuals=dict(load_g=int(grams),unit='reps',count=int(triple[2]),
                         rir=int(triple[3].rstrip('+')),rir_is_lower_bound=triple[3].endswith('+')),
            completed_at=completed_at, actual_source='typed'))
    return None


class OwnerInput:
    def __init__(self, *, read, apply, render):
        self.read, self.apply, self.render = read, apply, render

    def text(self, raw, *, source, command_id, completed_at, action=None):
        """Return the current screen for a read action, or a real writer receipt.

        action is the model's explicit {event_type,args} interpretation. The
        same command ID/source must be retained on retry by the caller.
        """
        state, receipt = self.read()
        validate_snapshot(state, receipt)
        if source['kind'] != 'text' or source.get('member_id') != state['workout']['member_id']:
            raise ValidationError('authenticated member text context required')
        selected = action if action is not None else numeric_action(state,raw,completed_at)
        if selected is None:
            return dict(status='needs_interpretation', state=state, receipt=receipt)
        if selected['event_type'] == 'show_table':
            if selected.get('args') != {}:
                raise ValidationError('show_table takes no mutation arguments')
            return dict(status='rendered', frame=self.render(state,receipt))
        event, args = selected['event_type'], selected['args']
        if event in ('skip_block', 'complete_block'):
            return self.apply(program_command(state['workout']['id'], command_id,
                state['workout']['revision'], event, args, source))
        if event not in COMMAND_ARGS:
            raise ValidationError('pack command adapter unavailable: '+event)
        validate(COMMAND_ARGS[event],args)
        envelope = command(state['workout']['id'],command_id,state['workout']['revision'],
                           event,args,source)
        return self.apply(envelope)

    def callback(self, controls, selector, *, source, command_id):
        """Use only a registry-resolved template bound to the current receipt.

        The caller authenticates native callback membership and resolves its
        token/selector. This method is not selector registration or authority.
        """
        state, receipt = self.read()
        r = validate_snapshot(state,receipt)
        w = state['workout']
        if (controls.session_id,controls.revision,controls.receipt_id,controls.view_digest) != (
                w['id'],w['revision'],r['receipt_id'],r['view_digest']):
            raise ValidationError('stale callback projection')
        if source['kind'] != 'callback' or source.get('member_id') != w['member_id']:
            raise ValidationError('authenticated member callback context required')
        template = controls.templates[selector]
        return self.apply(command(w['id'],command_id,w['revision'],template['event_type'],
            template['args'],source,token=controls.keyboard['action_token']))
