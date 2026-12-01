"""Session route selection. The default preserves the legacy command verbatim.

Read agent.conf as data, never source it. Invalid/duplicate switches fail closed.
The switch selects new commands; it does not migrate an in-flight session.
"""
import os
from pathlib import Path
import shlex


def selected(root=None, environ=None):
    env = os.environ if environ is None else environ
    value = env.get('HEALTH_SESSION_ENGINE')
    if value is None:
        root = Path(root or env.get('INSTANCE_ROOT') or Path(__file__).resolve().parents[2])
        path = root / 'config/agent.conf'
        values = []
        if path.is_file():
            for line in path.read_text().splitlines():
                line = line.strip()
                if line.startswith('export '):
                    line = line[7:].lstrip()
                key, sep, raw = line.partition('=')
                if sep and key.strip() == 'HEALTH_SESSION_ENGINE':
                    words = shlex.split(raw, comments=True)
                    if len(words) != 1:
                        raise ValueError('HEALTH_SESSION_ENGINE must be legacy or v2')
                    values.append(words[0])
        if len(values) > 1:
            raise ValueError('duplicate HEALTH_SESSION_ENGINE')
        value = values[0] if values else 'legacy'
    if value not in ('legacy', 'v2'):
        raise ValueError('HEALTH_SESSION_ENGINE must be legacy or v2')
    return value


def command_argv(args, root=None, environ=None):
    """No argv-to-domain coercion: v2 requires an authenticated envelope."""
    root = Path(root or (os.environ if environ is None else environ).get('INSTANCE_ROOT')
                or Path(__file__).resolve().parents[2])
    if selected(root, environ) == 'legacy':
        return [str(root / 'service/health/flow'), *args]
    if not args or args[0] not in ('apply', 'tap', 'due', 'probe'):
        raise ValueError('v2 requires session-command apply/tap/due/probe with authenticated input')
    return [str(root / 'service/health/session-command'), *args]
