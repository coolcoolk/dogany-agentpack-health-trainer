#!/usr/bin/env python3
"""Carry dated gym commitments before generation, including on rest days."""
import importlib.util
import json
import os
from pathlib import Path
import sys
sys.dont_write_bytecode = True


def compose(data):
    here = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location('workout_plan_owner_gate', here / 'domain-onboarding-prompt.py')
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    root = Path(gate.instance_root(data))
    if not gate.session_is_interactive() or gate.identity_pending(str(root)) or gate.consult_live(str(root)):
        return None
    state = root / 'files/program'
    if (state / '.active-session').is_file():
        active = (state / '.active-session').read_text().strip()
        closed = (state / '.session-closed').read_text().strip() if (state / '.session-closed').is_file() else ''
        if active and active != closed:
            return None
    svc = root / 'service/health'
    if not (root / 'files/program/program.yaml').is_file():
        return None
    return ('[workout plan] Read the owner message in context. If it makes or cancels '
            'a workout plan for today or a future day, call service/health/workout-plan plan|cancel '
            '(plan: --date YYYY-MM-DD; --split CODE when the owner names the next session; '
            '--time HH:MM when supplied; omit for all-day). Read '
            'workout-session/reference/session-start.md for advance split assignments. '
            'Never use --calendar-title with plan: it is an internal title query, not a split setter. '
            'After success confirm the saved date/time and split; the calendar stays 헬스 '
            'until close in sequence mode. Never say the unchanged title failed or ask '
            'the owner to repeat the split at the next start. Do not create a '
            'session for a plan. Interpret the action and time yourself; no hook '
            'has changed the task or pin. If the owner says \u201c\uc6b4\ub3d9 \ubc29\uc2dd \ubc14\uafd4 \uc918\u201d or '
            '\u201cChange my training style\u201d, call service/health/program-plan training-style '
            'and relay only the returned question and buttons. Submit the pick to its '
            'answer stage and relay the returned readback; add no other sentence.')


def main():
    try:
        data = json.load(sys.stdin)
        result = compose(data) if isinstance(data, dict) else None
        if result:
            print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit',
                  'additionalContext': result}}, ensure_ascii=False))
    except Exception:
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
