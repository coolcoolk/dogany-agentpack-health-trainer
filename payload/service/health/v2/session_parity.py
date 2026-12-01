"""Whole-session application adapters. No persistence or transport implementation.

WP5 injects the authenticated WP1 writer/reader, WP3 capability bridge,
publisher and scheduler. Merely importing this module never activates v2 or
falls back to a legacy route. All identity, rotation, prescription, completion
and lifecycle writes remain commands owned by the kit transaction.
"""
import secrets

from .commands import CommandEnvelope, CommitReceipt, COMMAND_ACTORS
from .schema import ValidationError
from .transport import (CallbackCapability, CapabilityChallenge, OutboxIntent,
                        validate_capability_response)


class SessionApplication:
    def __init__(self, *, conn, writer, bridge, publisher, scheduler,
                 read_outbox, read_clock):
        self.conn = conn
        self.writer = writer
        self.bridge = bridge
        self.publisher = publisher
        self.scheduler = scheduler
        self.read_outbox = read_outbox
        self.read_clock = read_clock

    def apply(self, envelope):
        """Commit before any publish/schedule call; retries reuse the receipt.

        A delivery exception must reach the service as delivery-pending. It must
        never cause another command ID, a legacy send, or a rollback claim.
        The publisher recovers the durable outbox; this adapter holds no queue.
        """
        command = CommandEnvelope(dict(envelope))
        receipt = CommitReceipt(dict(self.writer.apply(self.conn, command)))
        self.deliver(receipt)
        return receipt

    def deliver(self, receipt):
        receipt = CommitReceipt(dict(receipt))
        # Read the current clock, not the clock at a deduped receipt's revision.
        # Recovery must never resurrect a canceled epoch/deadline.
        clock = self.read_clock(receipt['session_id'])
        for epoch in clock['canceled_epochs']:
            self.scheduler.cancel(receipt['session_id'], epoch)
        if clock['phase'] != 'closed' and clock['deadline_at'] is not None:
            self.scheduler.schedule(receipt['session_id'], clock['rest_epoch'],
                                    clock['deadline_at'], clock['kind'])
        if receipt['outbox_id'] is None:
            return None
        intent = OutboxIntent(dict(self.read_outbox(receipt['outbox_id'])))
        if intent['id'] != receipt['outbox_id'] or intent['view_digest'] != receipt['view_digest']:
            raise ValidationError('outbox does not match commit receipt')
        if intent['session_epoch'] != clock['session_epoch'] or intent['id']['revision'] != clock['revision']:
            return None  # A stale retry is a receipt read, never stale delivery.
        if intent['state'] in ('ready', 'publishing'):
            return self.publisher.publish(intent)
        # waiting_trainer: WP2 preparation owns release; uncertain: reconcile.
        return None

    def start(self, *, session_id, command_id, member_id, chat_id, mode,
              policy_bundle_id, catalog_version, capability, split_id=None):
        config = CallbackCapability(dict(capability))
        challenge = CapabilityChallenge({'schema': 2,
            'kind': 'session_flow_v2.challenge', 'nonce': secrets.token_hex(16),
            'no_mutation': True, 'required': config['required']})
        receipt = validate_capability_response(challenge, self.bridge.challenge(challenge))
        args = {'member_id': member_id, 'mode': mode,
                'policy_bundle_id': policy_bundle_id, 'catalog_version': catalog_version,
                'capability_receipt_id': receipt['receipt_id']}
        if split_id is not None:
            args['split_id'] = split_id
        return self.apply(command(session_id, command_id, 0, 'start', args,
            {'kind': 'text', 'ref': command_id, 'member_id': member_id, 'chat_id': chat_id}))

    def select_identity(self, *, session_id, command_id, revision, source,
                        event, args):
        """Frozen selection/substitution verbs through this authenticated app.

        The kit enforces performed-work substitution and returns its normal
        durable receipt. A choice never rewrites an old lift or snapshot here.
        """
        if event not in ('choose_implement', 'choose_machine', 'substitute'):
            raise ValidationError('identity selection verb required')
        return self.apply(command(session_id, command_id, revision, event, args, source))


def command(session_id, command_id, revision, event, args, source, token=None):
    """Explicit commands, including start/post/claim/measurement, one schema.

    The caller must be authenticated by the service; selecting the schema's
    actor is not authorization. Text interpretation is outside this adapter.
    """
    value = {'schema': 2, 'session_id': session_id, 'command_id': command_id,
             'expected_revision': revision, 'actor': COMMAND_ACTORS[event],
             'event_type': event, 'args': args, 'source_ref': source}
    if token is not None:
        value['action_token'] = token
    return CommandEnvelope(value)


def confirm_dose(row, *, actual_count, actual_load_g, completed_at, rir=None):
    """Translate an explicit Done selection, never an inferred performed dose.

    Counted units retain their unit; a hold is seconds, never reps. Passing the
    chosen count/load is mandatory even when the member confirms the target.
    Working reps/RIR drilldown uses select_reps/select_rir instead.
    """
    if row['row_status'] != 'planned':
        raise ValidationError('only a planned row accepts completion')
    actuals = {'load_g': actual_load_g, 'unit': row['target_unit'], 'count': actual_count}
    if rir is not None:
        actuals.update(rir=rir['value'], rir_is_lower_bound=rir['is_lower_bound'])
    args = {'row_id': row['id'], 'actuals': actuals, 'completed_at': completed_at,
            'actual_source': 'tap_confirmed'}
    # Validate with the frozen schema before the caller builds its envelope.
    from .commands import COMMAND_ARGS
    from .schema import validate
    validate(COMMAND_ARGS['set_logged'], args)
    return args


def rest_due(session_id, command_id, revision, epoch, deadline):
    """A scheduler emits an event, never independent trainer prose."""
    return command(session_id, command_id, revision, 'rest_end',
        {'session_id': session_id, 'rest_epoch': epoch, 'deadline': deadline},
        {'kind': 'scheduler', 'ref': command_id})
