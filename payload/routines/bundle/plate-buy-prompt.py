#!/usr/bin/env python3
"""Bind the one-tap plate offer to the shopping skill's model turn."""
import json
from pathlib import Path
import subprocess
import sys
sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'service/health'))


def emit(context):
    print(json.dumps(dict(hookSpecificOutput=dict(
        hookEventName='UserPromptSubmit', additionalContext=context))))


def main():
    import plate_shopping
    data = json.load(sys.stdin)
    context = plate_shopping.start(ROOT, data.get('prompt', ''))
    if context:
        emit(context)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, ImportError, subprocess.SubprocessError) as exc:
        # Internal diagnostic only. Never fabricate shopping results on failure.
        print('plate-buy hook: ' + str(exc), file=sys.stderr)
        emit('[plate product search / pack_health] The plate-search hook failed. '
             'Do not treat the callback label as a new shopping request, search '
             'or claim success. Tell the user in one short sentence that the plate '
             'product search could not start and that asking for 1.25kg plates again '
             'retries it.')
        sys.exit(0)
