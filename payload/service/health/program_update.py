#!/usr/bin/env python3
"""Upgrade existing rep roles using program-rebalance's proposal, once.

The journal precedes the card write so an interrupted upgrade can recover its
notice. No load, exercise, set count, preparation or owner answer is invented.
"""
import argparse
from contextlib import contextmanager
from datetime import date
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
MIGRATION = 'rep-roles-2026-10-14'


def _rx():
    loader = importlib.machinery.SourceFileLoader('program_update_rx', str(HERE/'rx-calc'))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def _digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def _paths(program, state_dir):
    key = _digest(str(Path(program).resolve()))[:16]
    return Path(state_dir)/('.program-update-' + key + '.json')


@contextmanager
def _lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _read(path):
    return json.loads(path.read_text()) if path.exists() else {}


def _write(path, text):
    fd, scratch = tempfile.mkstemp(prefix='.program-update-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            os.chmod(scratch, path.stat().st_mode & 0o777)
        os.replace(scratch, path)
    finally:
        if os.path.exists(scratch):
            os.unlink(scratch)


def _patch(raw, changes, proposed, rx, program):
    """Edit only the proposed fields, keeping comments and unrelated data.

    Match slots by day/name, never by file order (the loader sorts priorities).
    The canonical loader verifies the complete result before publication.
    """
    if raw.lstrip().startswith('{'):
        # Keep owner fields and raw display names in JSON cards too.
        parsed = json.loads(raw)
        for change in changes:
            slots = [s for s in parsed['days'][change['day']]['exercises']
                     if s.get('name') == change['exercise']]
            if len(slots) != 1:
                raise ValueError('ambiguous program slot: ' + change['exercise'])
            slots[0][change['field']] = change['after']
        text = json.dumps(parsed, ensure_ascii=False, indent=2) + '\n'
        if rx.normalize_program(parsed, program) != proposed:
            raise ValueError('rep-role patch changed unrelated program data')
        return text
    lines = raw.splitlines(keepends=True)
    for change in changes:
        day, name, field = (change[k] for k in ('day', 'exercise', 'field'))
        day_line = [i for i, line in enumerate(lines)
                    if re.match(r'^  [^ ].*:', line)
                    and rx._yaml_value(line.strip().split(':', 1)[0]) == day]
        if len(day_line) != 1:
            raise ValueError('ambiguous program day: ' + day)
        start = day_line[0] + 1
        end = next((i for i in range(start, len(lines))
                    if lines[i].strip() and not lines[i].lstrip().startswith('#')
                    and len(lines[i]) - len(lines[i].lstrip()) <= 2), len(lines))
        spans = []
        for i in range(start, end):
            if not re.match(r'^      - ', lines[i]):
                continue
            j = next((j for j in range(i+1, end)
                      if lines[j].strip() and not lines[j].lstrip().startswith('#')
                      and len(lines[j]) - len(lines[j].lstrip()) <= 6), end)
            parsed = rx._parse_yaml_lines(lines[i:j])
            if isinstance(parsed, list) and parsed[0].get('name') == name:
                spans.append((i, j))
        if len(spans) != 1:
            raise ValueError('ambiguous program slot: ' + name)
        start, end = spans[0]
        hits = [i for i in range(start, end)
                if re.match(r'^(?:        |      - )' + field + r':', lines[i])]
        value = json.dumps(change['after'])
        if not hits:
            lines.insert(end, '        ' + field + ': ' + value + '\n')
        elif len(hits) == 1:
            i = hits[0]
            clean = rx._strip_inline_comment(lines[i].rstrip())
            suffix = lines[i].rstrip()[len(clean):]
            prefix = lines[i].split(':', 1)[0] + ': '
            j = i + 1
            if not clean.split(':', 1)[1].strip():
                while j < end and (not lines[j].strip()
                                  or len(lines[j]) - len(lines[j].lstrip()) > 8):
                    j += 1
            lines[i:j] = [prefix + value + suffix + '\n']
        else:
            raise ValueError('duplicate prescription field: ' + field)
    text = ''.join(lines)
    parsed = rx.normalize_program(rx._parse_yaml_lines(text.splitlines()), program)
    if parsed != proposed:
        raise ValueError('rep-role patch changed unrelated program data')
    return text


def migrate(program, db, state_dir, *, dry_run=False):
    program = Path(program)
    if not program.is_file() or not Path(db).is_file():
        return 'absent'
    journal = _paths(program, state_dir)
    # A preview creates neither state directories nor locks.
    if dry_run:
        return 'pending' if not journal.exists() else 'present'
    with _lock(journal):
        raw = program.read_text()
        record = _read(journal)
        if record.get('migration') == MIGRATION:
            if record.get('complete') or record.get('after') == _digest(raw):
                if not record.get('complete'):
                    record['complete'] = True
                    _write(journal, json.dumps(record))
                return 'present'
            if record.get('before') != _digest(raw):
                raise ValueError('program changed during interrupted migration; review required')
        result = subprocess.run(
            [sys.executable, str(HERE/'program-rebalance'), str(program),
             date.today().isoformat(), str(db), '--rep-roles-only', '--json'],
            check=True, capture_output=True, text=True, timeout=20)
        proposal = json.loads(result.stdout)
        changes = proposal['rep_role_changes']
        text = _patch(raw, changes, proposal['proposed_program'], _rx(), program) if changes else raw
        record = dict(migration=MIGRATION, before=_digest(raw), after=_digest(text),
                      changes=changes, complete=False, delivered=False)
        _write(journal, json.dumps(record, ensure_ascii=False))
        if changes:
            if program.read_text() != raw:
                raise ValueError('program changed while preparing migration; review required')
            # Preserve owner symlinks; replace the resolved target atomically.
            _write(program.resolve(), text)
        record['complete'] = True
        _write(journal, json.dumps(record, ensure_ascii=False))
        return 'changed' if changes else 'present'


def pending_notice(program, state_dir):
    record = _read(_paths(program, state_dir))
    if (record.get('complete') and record.get('changes') and not record.get('delivered')):
        from ui_labels import i18n
        return i18n('health.start.program_updated')
    return None


def acknowledge_notice(program, state_dir):
    path = _paths(program, state_dir)
    with _lock(path):
        record = _read(path)
        if record.get('complete') and record.get('changes'):
            record['delivered'] = True
            _write(path, json.dumps(record, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=HERE.parents[1])
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--quiet', action='store_true')
    args = parser.parse_args()
    data = Path(os.environ.get('WARG_DATA_DIR') or args.root/'files/program')
    state = Path(os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or args.root/'files/program')
    status = migrate(data/'program.yaml', args.root/'database/kit_life.db', state,
                     dry_run=args.dry_run)
    if status != 'present' or not args.quiet:
        print('PROGRAM_UPDATE status=' + status)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print('PROGRAM_UPDATE status=failed error=' + str(error), file=sys.stderr)
        sys.exit(1)
