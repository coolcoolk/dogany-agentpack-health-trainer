#!/usr/bin/env python3
"""Install the owner-scoped workout start action using the kit config verbs."""
import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess

KEY = "task_start_session_actions"
COMMAND = "service/health/session-open"


def instance_owner(root):
    # Read only this instance's manifest; never infer an owner from a folder
    # name or an inherited environment variable, and never execute the file.
    for line in (root / ".instance.conf").read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\s*(?:export\s+)?DOGANY_AGENT_NAME\s*=\s*(.*)$", line)
        if match:
            words = shlex.split(match.group(1), comments=True)
            if len(words) == 1 and re.fullmatch(r"[A-Za-z0-9_-]+", words[0]):
                return words[0]
            raise ValueError("invalid DOGANY_AGENT_NAME in .instance.conf")
    raise ValueError("DOGANY_AGENT_NAME absent from .instance.conf")


def read_registry(cli):
    result = subprocess.run([str(cli), "config-get", KEY, "--json"],
                            capture_output=True, text=True, timeout=30)
    receipt = json.loads(result.stdout)
    if not isinstance(receipt, dict) or receipt.get("key") != KEY:
        raise ValueError("invalid config-get receipt")
    if result.returncode == 1 and receipt.get("set") is False:
        return {}
    if result.returncode != 0 or receipt.get("set") is not True:
        raise ValueError("config-get failed")
    registry = json.loads(receipt["value"])
    if not isinstance(registry, dict):
        raise ValueError("registry must be a JSON object")
    return registry


def ensure(root, dry_run=False, quiet=False):
    from legacy_retirement import refuse_retired
    refuse_retired(__file__)
    cli = root / "database/kit_life.sh"
    owner = instance_owner(root)
    registry = read_registry(cli)
    classes = registry.setdefault("task_class", {})
    if not isinstance(classes, dict):
        raise ValueError("task_class must be a JSON object")
    desired = {"label_key": "remind.start.btn.session", "command": COMMAND,
               "owner": owner}
    current = classes.get("workout")
    # Missing means uninstalled. An explicit empty/off declaration means the
    # owner disabled the action; install/update must preserve that choice.
    if "workout" in classes and (current is None or current is False or
            (isinstance(current, dict) and (current.get("enabled") is False or
                                           current.get("disabled") is True))):
        print("SESSION_ACTION\toff\topt-out")
        return
    if current == desired:
        if not quiet:
            print("SESSION_ACTION\tpresent")
        return
    if isinstance(current, dict) and current.get("owner") not in (None, owner):
        raise ValueError("workout action belongs to another owner; preserved")
    if dry_run:
        print("SESSION_ACTION\tunmet\tworkout declaration differs (dry-run)")
        return
    classes["workout"] = desired
    result = subprocess.run([str(cli), "config-set", KEY + "=" +
                             json.dumps(registry, sort_keys=True, separators=(",", ":"))],
                            capture_output=True, text=True, timeout=30)
    if result.returncode != 0:
        raise ValueError("config-set failed")
    if read_registry(cli) != registry:
        raise ValueError("registry verification failed")
    print("SESSION_ACTION\tconfigured")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    try:
        ensure(args.root, args.dry_run, args.quiet)
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print("SESSION_ACTION\tunmet\t%s" % str(exc).replace("\n", " "))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
