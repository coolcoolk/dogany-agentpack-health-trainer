#!/usr/bin/env python3
"""Rate, once, the mat drills of an existing program that have no stored rating.

Owner 2026-11-17 (R-MAT-ORDER-PERFORMANCE-1117, zero owner setup): a program
made before ratings were stored must still show its mat list easy -> hard on
the first session, without a consult and without a question. This step hands
the model the same criteria the consult's prep_difficulty move carries
(prep_difficulty_store.CRITERIA), stores its answer through the same store
(never replacing an entry, so an owner correction always stays), and the
serve-time overlay (prep_difficulty_store.overlay) orders the list. No drill
value lives in code or data. Failure of any kind leaves the saved order.

  prep_difficulty_rate.py [--root DIR] [--quiet] [--dry-run] [--detach]

--detach: start the rating in a separate process and return at once (the
session-start lane; the card is served from the store when it lands).
PREP_RATE_CLAUDE_CMD replaces the headless model call (tests); the command
reads the prompt on stdin and prints the answer JSON.
"""
import argparse
import fcntl
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import prep_difficulty_store as DS  # noqa: E402

MODEL_TIMEOUT_S = int(os.environ.get('PREP_RATE_TIMEOUT_S', '90'))


def _rx():
    loader = importlib.machinery.SourceFileLoader('prep_rate_rx', str(HERE / 'rx-calc'))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def pending(program):
    """({code: display}, prep document) for the mat drills still unrated."""
    prep_path = Path(program).parent / 'prep.yaml'
    if not prep_path.is_file() or not Path(program).is_file():
        return {}, {}
    rx = _rx()
    doc = rx._parse_yaml_lines(prep_path.read_text(encoding='utf-8').splitlines(True))
    codes = DS.unrated(doc, program)
    catalog = doc.get('drills') or {}
    return {c: str((catalog.get(c) or {}).get('display') or c) for c in codes}, doc


def prompt(program, todo):
    rated = {c: v['difficulty'] for c, v in DS.load(program).items()}
    return (DS.CRITERIA + ' Rate only the drills in `unrated`; `rated` is the scale already stored for '
            'this user, so place the new drills on it. No user text, no static ranks.\n'
            'Answer with ONE JSON object and nothing else: '
            '{"<code>": {"difficulty": <positive int>, "basis": "<one line on the performance demand>"}} '
            'for every code in `unrated`.\n'
            + json.dumps(dict(unrated=[dict(code=c, display=d) for c, d in todo.items()], rated=rated),
                         ensure_ascii=False))


def ask_model(text, root):
    override = os.environ.get('PREP_RATE_CLAUDE_CMD')
    if override:
        out = subprocess.run(override, shell=True, input=text, capture_output=True, text=True,
                             timeout=MODEL_TIMEOUT_S, cwd=str(root))
    else:
        env = {k: v for k, v in os.environ.items() if k not in ('CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT')}
        out = subprocess.run(['claude', '-p', text, '--allowedTools', ''], capture_output=True, text=True,
                             timeout=MODEL_TIMEOUT_S, cwd=str(root), env=env)
    if out.returncode:
        raise RuntimeError('model call failed rc=%s %s' % (out.returncode, (out.stderr or out.stdout)[-200:].strip()))
    return out.stdout


def parse_answer(text, todo):
    start, end = text.find('{'), text.rfind('}')
    if start < 0 or end < start:
        raise ValueError('no JSON object in the answer')
    answer = json.loads(text[start:end + 1])
    if isinstance(answer.get('ratings'), dict):
        answer = answer['ratings']
    rated = {}
    for code in todo:
        row = answer.get(code)
        if (not isinstance(row, dict) or type(row.get('difficulty')) is not int or row['difficulty'] < 1
                or not isinstance(row.get('basis'), str) or not row['basis'].strip()):
            raise ValueError('no valid rating for %s' % code)
        rated[code] = (row['difficulty'], row['basis'])
    return rated


def rate(root, dry_run=False):
    data = Path(os.environ.get('WARG_DATA_DIR') or Path(root) / 'files/program')
    program = str(data / 'program.yaml')
    todo, _ = pending(program)
    if not todo:
        return 'present', 0
    if dry_run:
        return 'pending', len(todo)
    lock = data / '.prep-difficulty-rate.lock'
    with lock.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        todo, _ = pending(program)  # a concurrent run may have finished it
        if not todo:
            return 'present', 0
        rated = parse_answer(ask_model(prompt(program, todo), root), todo)
        DS.record_model(program, rated)
        return 'rated', len(rated)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=HERE.parents[1])
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--quiet', action='store_true')
    parser.add_argument('--detach', action='store_true')
    args = parser.parse_args()
    if args.detach:
        data = Path(os.environ.get('WARG_DATA_DIR') or args.root / 'files/program')
        todo, _ = pending(str(data / 'program.yaml'))
        if todo and not args.dry_run:
            log = open(data / '.prep-difficulty-rate.log', 'a')
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--root', str(args.root), '--quiet'],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        if todo and not args.quiet:
            print('PREP_RATING\tstarted\t%d' % len(todo))
        return 0
    try:
        status, count = rate(args.root, args.dry_run)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print('PREP_RATING\tfailed\t%s' % error, file=sys.stderr)
        return 0  # never blocks an install or a session
    if status != 'present' or not args.quiet:
        print('PREP_RATING\t%s\t%d' % (status, count))
    return 0


if __name__ == '__main__':
    sys.exit(main())
