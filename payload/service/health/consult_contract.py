"""Model-only action and relay contract for native consultation moves.

Owner prose is interpreted by the agent. This metadata exposes the existing
writers at the point of use; it never supplies or changes visible copy.
"""
import copy


CAPTURE = (
    'Consume every owner message in this turn, including facts accompanying a '
    'pick or side question, before replying. Persist stated measurement days '
    'and practice placement/alternation now with program-plan interpret; do '
    'not just acknowledge them. Use already-stated facts without confirmation '
    'or a re-ask. Read prior conversation for facts not yet persisted.'
)

RELAY = (
    'Send readback then say verbatim as one message, choices as its buttons. '
    'No preface, progress/process narration, extra menu or intermediate message. '
    'Complete silent work and goal-to-program handoff in this same turn. '
    'A side question may have a brief evidence-based answer, then continue '
    'the native move without asking again for facts supplied with it.'
)

ARRANGEMENT = (
    'Placement/alternation corrections use the supported native interpret '
    'goal_attributes action, then program-plan next resumes day review. '
    'Use the actual goal item key; power and finisher are section IDs. '
    'Never claim a capability is unavailable without attempting its engine '
    'action and receiving a refusal. A source search is not a refusal. '
    'Never replace the native review with an invented limitation menu.'
)

REQUESTS = (
    'An off-slot addition such as tendon strengthening is an owner_request, '
    'not an axis-direction rewrite. Persist it now with program-plan interpret '
    '--json {owner_requests:[{text:<exact owner words>,anchor:<shown goal label>}]} '
    'before the kit pick. Keep the request on the goal wrap and use the existing '
    'request_placement approval path after split; carry approved items into sessions.'
)


EDIT_COMMAND = "service/health/program-plan answer --stage sessions --json '<payload>'"
EDIT_OPS = ("replace/variant: target + exercise object; add: after (optional) + exercise "
            "object; remove: target only. A safety caution is returned as a refusal "
            "and nothing changes; the identical call again is the owner's 'do it anyway'.")


def edit_shape(day, target):
    """The sessions-edit payload, worked: `exercise` is an OBJECT, never a string."""
    return {"pick": "change", "day": day,
            "owner_words": "<the owner's message, verbatim>",
            "owner_edit_days": [day],
            "edits": {day: [{"op": "replace", "target": target,
                             "exercise": {"name": "<catalog code or name>"}}]}}


SILENT = (
    'Nothing here is for the owner: answer it with on_answer through the kit command and '
    'continue with program-plan next. Write no text; the owner sees the next card, posted '
    'by the engine, and your reply is the single word NO_PUSH.')


def _silent_step(mv):
    """A kit step the model only answers (derive_axes ...): no readback, no say."""
    return (not mv.get('say') and not mv.get('readback') and mv.get('on_answer')
            and mv.get('kind') not in ('done', 'error', 'needs_data', 'paused'))


def _answer_command(mv):
    """The kit answer for a typed reply, whole: runner + answer_route + on_answer."""
    route, tail, runner = mv.get('answer_route'), mv.get('on_answer'), mv.get('cmd_runner')
    if not (isinstance(route, list) and isinstance(tail, list) and runner):
        return None
    words = [str(w) for w in list(route) + list(tail) if not str(w).startswith('(')]
    return ' '.join([str(runner)] + words)


def attach(mv):
    """Attach to speaking and silent moves, including kit passthroughs."""
    out = copy.deepcopy(mv)
    out['relay'] = dict(instruction=RELAY, intermediate_messages=False)
    if isinstance(out.get('then'), dict):
        out['relay']['instruction'] += (
            ' Send the approved then move as a SECOND message in the same '
            'reply after done, with its own say and choices. Do not stop at done.')
    if out.get('kind') == 'done':
        # No open stage: a program change is ONE sessions answer. Model-only.
        out['edit'] = dict(command=EDIT_COMMAND, example=edit_shape('<day>', '<lift code>'),
                           ops=EDIT_OPS,
                           slots='each day\'s lift codes, in order: files/program/program.yaml '
                                 'days.<day>.exercises[].name')
    ready = _answer_command(out)
    if ready:
        out['answer_command'] = ready
    if out.get('stage') in ('done', 'first'):
        return out
    if _silent_step(out):
        # RELAY ("send readback then say ...") has nothing to send here and the
        # capture block says "before replying": both read as an invitation to
        # narrate the step. A silent step carries neither.
        out['relay'] = dict(instruction=SILENT, intermediate_messages=False)
        return out
    out['owner_input'] = dict(
        instruction=CAPTURE,
        command='service/health/program-plan interpret --json <facts>',
        then='service/health/program-plan next',
        measure=dict(weekday='MON..SUN', moment='morning_fasted',
                     words='<exact owner words>', source='<message id/time>'),
        goal_attributes={'<goal item key>': dict(
            words='<exact owner words>', source='<message id/time>',
            items={'<section>': dict(after=['<section>'], before=['<section>'])},
            alternate=['<block>', '<block>'])})
    out['owner_input']['requests'] = REQUESTS
    out['owner_input']['owner_requests'] = [dict(
        text='<exact owner words>', anchor='<shown goal label>')]
    if out.get('stage') in ('sessions', 'goal'):
        out['owner_input']['arrangement'] = ARRANGEMENT
    return out
