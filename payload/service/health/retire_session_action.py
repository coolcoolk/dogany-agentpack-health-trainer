"""Retire only this owner's stored legacy workout-start action via kit verbs.

There is no approved v2 start-button adapter yet. Leave it absent until one is
available; preserve other task classes and explicit owner opt-outs.
"""
import argparse
import json
from pathlib import Path
import subprocess

from session_start_action import KEY, COMMAND, instance_owner, read_registry


def retire(root):
    cli = root / 'database/kit_life.sh'
    owner = instance_owner(root)
    registry = read_registry(cli)
    classes = registry.get('task_class', {})
    if not isinstance(classes, dict):
        raise ValueError('task_class must be a JSON object')
    current = classes.get('workout')
    if not isinstance(current, dict) or current.get('command') != COMMAND:
        return False
    if current.get('owner') not in (None, owner):
        raise ValueError('legacy workout action belongs to another owner')
    # An explicit disabled declaration remains an owner decision.
    if current.get('enabled') is False or current.get('disabled') is True:
        return False
    del classes['workout']
    result = subprocess.run([str(cli), 'config-set', KEY + '=' +
                            json.dumps(registry, sort_keys=True, separators=(',', ':'))],
                            capture_output=True, text=True, timeout=30)
    if result.returncode or read_registry(cli) != registry:
        raise ValueError('legacy start action retirement not verified by kit')
    return True


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(dict(key=KEY, retired=retire(args.root))))
