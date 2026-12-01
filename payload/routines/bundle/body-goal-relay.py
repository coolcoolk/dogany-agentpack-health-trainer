#!/usr/bin/env python3
"""Select the existing target question from a measurement write's GOAL-MOVE.

Cold health-log turns have no live program-plan prompt. Kit stdout also mixes
row receipts, a blank goal-summary readback, and the pending target proposal.
Give the model one explicit relay surface, without inventing copy, accepting
a target, starting another interview, or sending anything from this hook.
"""
import sys
sys.dont_write_bytecode = True

import json
import re


def relay(data):
    if data.get('hook_event_name') != 'PostToolUse' or data.get('tool_name') != 'Bash':
        return None
    command = (data.get('tool_input') or {}).get('command', '')
    if not re.search(r'(?:kit_life|lifekit)\.(?:sh|py)\b', command):
        return None
    if not re.search(r'(?:^|\s)(?:log-body-sheet|log-metric|metric-edit)(?:\s|$)', command):
        return None
    response = data.get('tool_response') or {}
    if (not isinstance(response, dict) or response.get('interrupted')
            or response.get('is_error') or response.get('exit_code', 0) != 0):
        return None
    for line in response.get('stdout', '').splitlines():
        if not line.startswith('GOAL-MOVE\t'):
            continue
        try:
            move = json.loads(line.split('\t', 1)[1])
        except ValueError:
            continue
        if (not isinstance(move, dict) or move.get('kind') != 'propose_pace'
                or not isinstance(move.get('say'), str) or not move['say'].strip()
                or not move.get('choices')):
            continue
        choices = move['choices']
        if not all(isinstance(c, dict) and c.get('pick') and c.get('label') for c in choices):
            continue
        # Multiple affected strands remain staged in the kit. Ask ONE existing
        # question now, in the same order as the kit's baseline continuation.
        return dict(kind=move['kind'], why_id=move.get('why_id'), axis_key=move.get('axis_key'),
                    say=move['say'], choices=[dict(pick=c['pick'], label=c['label']) for c in choices])
    return None


def wrap_move(data):
    """The kit's goal WRAP (the one carrying a bare `go` button), seen in a
    goal write / interview-next result. Returns the move or None."""
    if data.get('hook_event_name') != 'PostToolUse' or data.get('tool_name') != 'Bash':
        return None
    command = (data.get('tool_input') or {}).get('command', '')
    if not re.search(r'(?:kit_life|lifekit)\.(?:sh|py)\b', command):
        return None
    if not re.search(r'(?:^|\s)(?:goal-interview|goal-add|goal-edit|goal-move-note|goal-ok)(?:\s|$)', command):
        return None
    response = data.get('tool_response') or {}
    if (not isinstance(response, dict) or response.get('interrupted')
            or response.get('is_error') or response.get('exit_code', 0) != 0):
        return None
    candidates = []
    for line in response.get('stdout', '').splitlines():
        line = line.strip()
        if line.startswith('GOAL-MOVE\t'):
            line = line.split('\t', 1)[1]
        if line.startswith('{'):
            candidates.append(line)
    for raw in candidates:
        try:
            move = json.loads(raw)
        except ValueError:
            continue
        if (isinstance(move, dict) and move.get('kind') == 'wrap'
                and isinstance(move.get('handoff'), dict)
                and any(isinstance(c, dict) and c.get('pick') == 'go'
                        for c in move.get('choices') or ())):
            return move
    return None


def main():
    try:
        data = json.load(sys.stdin)
        selected = relay(data) if isinstance(data, dict) else None
    except (ValueError, TypeError, AttributeError):
        return
    try:
        wrapped = wrap_move(data) if not selected and isinstance(data, dict) else None
    except (ValueError, TypeError, AttributeError):
        wrapped = None
    if wrapped:
        # The wrap's own `go` button only exists to reach the pack's next
        # question; the pack speaks that question itself, so the owner is
        # never asked to press a bare continue button.
        context = (
            'GOAL_WRAP_CONTINUE: The goal card just settled. Do not show the wrap '
            "move's 'go' button and do not end this reply at it. In THIS reply run "
            'service/health/program-plan handoff and relay the existing next move '
            '(its card and buttons) verbatim; show the wrap readback only as that '
            "move's own fold. No extra message, menu or progress text.")
        print(json.dumps(dict(hookSpecificOutput=dict(
            hookEventName='PostToolUse', additionalContext=context)), ensure_ascii=False))
        return
    if selected:
        context = (
            'BODY_GOAL_RELAY: The saved measurement resumed a pending health target. '
            'In THIS reply relay the following say verbatim with its existing choice labels '
            'using goal-session\'s native choice mechanism. This is the one owner card for '
            'this turn. The kit already staged these picks: wait for the owner before '
            'goal-move-note or any target write. Do not replace it with a saved-values '
            'summary, add the blank readback/card scaffold, ask cadence, or start a new '
            'interview. After the owner picks, continue the existing goal/program flow.\n'
            + json.dumps(selected, ensure_ascii=False))
        print(json.dumps(dict(hookSpecificOutput=dict(
            hookEventName='PostToolUse', additionalContext=context)), ensure_ascii=False))


if __name__ == '__main__':
    main()
