"""Reviewable prep regeneration, provenance and compare-before-apply writes."""
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import datetime

VERSION = "program-plan-prep-v2"
PREFIX = "# health-prep-generator: "
OWNER_EDIT = re.compile(r'(?im)^\s*#\s*(?:health-prep[-_: ]*)?'
                        r'(?:owner|user)[-_ ]edit(?:ed)?\b')
OWNER_ADDED = re.compile(r'(?m)^\s*owner_added:\s*true\s*$')


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def stamp(text):
    return PREFIX + VERSION + " sha256=" + digest(text) + "\n" + text


def provenance(text):
    if not text.startswith(PREFIX):
        return "legacy"
    header, _, body = text.partition("\n")
    return "generated" if header.endswith("sha256=" + digest(body)) else "edited"


def replace_pristine(path, candidate, previous=()):
    """Apply an already-confirmed consult, preserving edits byte for byte.

    A legacy file needs an exact rendering of the previous saved plan. A
    generator-looking comment alone is never evidence of ownership. Explicit
    '# owner-edit' / '# owner edited' markers always preserve the file.
    This is separate from the explicit preview/apply workflow.
    """
    path = Path(path)
    before = path.read_bytes().decode('utf-8')
    source = provenance(before)
    # An owner addition (the daily hang, owner 2026-11-01) is an owner edit
    # even inside a generator-stamped file: never replace it away.
    pristine = not OWNER_EDIT.search(before) and not OWNER_ADDED.search(before) and (
        source == 'generated' or (source == 'legacy' and before in previous))
    if not pristine:
        return dict(status='kept', before=before)
    # Keep the original as the explicit regeneration workflow does, and refuse
    # if an edit arrived while the candidate was being prepared.
    backup = path.with_name(path.name + '.bak-' + digest(before))
    if path.read_bytes() != before.encode('utf-8'):
        return dict(status='kept', before=path.read_bytes().decode('utf-8'))
    if not backup.exists():
        with backup.open('xb') as fh:
            fh.write(before.encode('utf-8'))
    elif backup.read_bytes() != before.encode('utf-8'):
        raise ValueError('prep backup differs')
    _atomic(path, stamp(candidate))
    return dict(status='replaced', backup=str(backup))


def preview(path, candidate, program):
    path, program = Path(path).resolve(), Path(program).resolve()
    before = path.read_text()
    record = dict(path=str(path), program=str(program), before_hash=digest(before),
                  program_hash=digest(program.read_text()), candidate=stamp(candidate),
                  provenance=provenance(before), generator=VERSION)
    token = digest(json.dumps(record, sort_keys=True))
    target = path.with_name('.prep-preview-' + token + '.json')
    _atomic(target, json.dumps(record, ensure_ascii=False))
    return dict(id=token, provenance=record['provenance'],
                applicable=record['provenance'] != 'edited',
                diff=''.join(difflib.unified_diff(before.splitlines(True),
                    record['candidate'].splitlines(True), fromfile=str(path),
                    tofile=str(path) + '.regenerated')))


def apply(path, program, token, validate):
    if not re.fullmatch('[a-f0-9]{64}', token or ''):
        raise ValueError('invalid prep preview id')
    path, program = Path(path).resolve(), Path(program).resolve()
    record = json.loads(path.with_name('.prep-preview-' + token + '.json').read_text())
    if digest(json.dumps(record, sort_keys=True)) != token:
        raise ValueError('prep preview changed')
    if record['path'] != str(path) or record['program'] != str(program):
        raise ValueError('prep preview belongs to another program')
    before = path.read_text()
    if before == record['candidate']:
        return dict(status='already_applied', id=token)
    if record['provenance'] == 'edited':
        raise ValueError('edited prep preserved; review the diff and retain edited drills')
    if digest(before) != record['before_hash'] or digest(program.read_text()) != record['program_hash']:
        raise ValueError('program or prep changed; create a fresh preview')
    problems = validate(record['candidate'])
    if problems:
        raise ValueError('invalid regenerated prep: ' + '; '.join(problems))
    backup = path.with_name(path.name + '.bak-' + token)
    if not backup.exists():
        with backup.open('x') as fh:
            fh.write(before)
    elif backup.read_text() != before:
        raise ValueError('prep backup differs')
    _atomic(path, record['candidate'])
    return dict(status='applied', id=token, backup=str(backup))


class InvalidPrep(ValueError):
    """Validation problems, also compatible with existing refusal handlers."""
    def __init__(self, problems):
        self.problems = problems
        super().__init__('; '.join(problems))


def validated_write(path, text, validate, before_write=None, dry_run=False):
    """Validate the exact final text before any backup or destination write."""
    problems = validate(text)
    if problems:
        raise InvalidPrep(problems)
    if dry_run:
        return
    if before_write:
        before_write()
    _atomic(Path(path), text)


def _atomic(path, text):
    fd, tmp = tempfile.mkstemp(prefix='.prep-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w') as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _yaml_scalar(value):
    if value is None:
        return 'null'
    if value is True:
        return 'true'
    if value is False:
        return 'false'
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, dict)):
        # The prep parser accepts JSON collections as inline YAML. Preserve
        # structured owner cues/requirements when adding another catalog row.
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(str(value), ensure_ascii=False)


def dump_prep(doc):
    """Emit the deliberately small, public prep.yaml schema."""
    out = ["# prep.yaml -- generated drill lists; owner values and additions are preserved.",
           "# program-plan prep-refresh updates lists, writes a backup, and keeps owner edits."]
    for top in ('blocks', 'drills', 'days'):
        if top not in doc:
            continue
        out.append(top + ':')
        value = doc[top]
        if isinstance(value, dict):
            for key, body in value.items():
                out.append('  ' + str(key) + ':')
                if top == 'days':
                    for block, items in body.items():
                        if block == 'mobility_flow':
                            out.append('    mobility_flow: ' + _yaml_scalar(items))
                            continue
                        out.append('    ' + str(block) + ':')
                        for item in items or []:
                            fields = list(item.items())
                            out.append('      - %s: %s' % (fields[0][0], _yaml_scalar(fields[0][1])))
                            out += ['        %s: %s' % (k, _yaml_scalar(v)) for k, v in fields[1:]]
                else:
                    out += ['    %s: %s' % (k, _yaml_scalar(v)) for k, v in body.items()]
        else:
            for item in value or []:
                fields = list(item.items())
                out.append('  - %s: %s' % (fields[0][0], _yaml_scalar(fields[0][1])))
                out += ['    %s: %s' % (k, _yaml_scalar(v)) for k, v in fields[1:]]
    return stamp('\n'.join(out) + '\n')


def retain_owner_additions(current, desired):
    """Keep explicit doses and catalog rows, inserting ranked mat additions."""
    for day, blocks in (current.get('days') or {}).items():
        if day not in (desired.get('days') or {}) or not isinstance(blocks, dict):
            continue
        owned = [x for x in blocks.get('prep') or [] if x.get('owner_added') is True]
        if not owned:
            continue
        codes = {x['code'] for x in owned}
        target = desired['days'][day]
        from prep_sequence import insert_mat_item
        rows = [x for x in target.get('prep') or [] if x['code'] not in codes]
        catalog = dict(desired.get('drills') or {})
        catalog.update(current.get('drills') or {})
        for item in owned:
            rows = insert_mat_item(rows, item, catalog)
        target['prep'] = rows
    for code, row in (current.get('drills') or {}).items():
        if row.get('owner_added') is True:
            desired.setdefault('drills', {})[code] = row
    return desired


def refresh(path, candidate, old_candidates, parse, validate, dry_run=False, program=None):
    """Merge a current generated list with owner-owned parts of an old file.

    For unmarked legacy data an item/value is generator-owned only when it is
    byte-for-value equal to the same item/value in a reproducible old generator
    rendering. Everything else is owner-owned. Unknown drills are owner-added.
    """
    path = Path(path)
    before_bytes = path.read_bytes()
    before = before_bytes.decode('utf-8')
    try:
        current = parse(before)
    except Exception as exc:
        raise ValueError('prep.yaml does not parse: %s' % exc)
    desired = parse(candidate)
    old = None
    for rendered in old_candidates:
        try:
            possible = parse(rendered.partition('\n')[2] if rendered.startswith(PREFIX) else rendered)
        except Exception:
            continue
        if set((possible.get('days') or {})) == set((current.get('days') or {})):
            old = possible
            break
    if old is None:
        raise ValueError('old generator output is unavailable; owner additions cannot be identified safely')

    # Catalog entries are entirely owner-owned when changed; generated entries
    # come from today's catalog. Owner-only catalog rows are retained.
    old_catalog, cur_catalog = old.get('drills') or {}, current.get('drills') or {}
    merged_catalog = dict(desired.get('drills') or {})
    for code, row in cur_catalog.items():
        if code not in old_catalog or row != old_catalog[code]:
            merged_catalog[code] = row
    desired['drills'] = merged_catalog
    summary = {}
    for day, new_blocks in (desired.get('days') or {}).items():
        cur_blocks = (current.get('days') or {}).get(day) or {}
        old_blocks = (old.get('days') or {}).get(day) or {}
        for block in ('prep', 'cooldown'):
            generated = list(new_blocks.get(block) or [])
            existing = list(cur_blocks.get(block) or [])
            former = list(old_blocks.get(block) or [])
            former_by_code = {x.get('code'): x for x in former}
            existing_by_code = {x.get('code'): x for x in existing}
            out = []
            for item in generated:
                code = item.get('code')
                prior, old_item = existing_by_code.get(code), former_by_code.get(code)
                if prior:
                    for key, value in prior.items():
                        # Loads are always stated by the owner/runtime. Other
                        # values are owner edits iff they differ from old output.
                        if key == 'load_kg' or old_item is None or value != old_item.get(key):
                            item[key] = value
                out.append(item)
            generated_codes = {x.get('code') for x in generated}
            owner_added = [x for x in existing
                           if x.get('owner_added') is True or (
                               x.get('code') not in former_by_code and x.get('code') not in generated_codes)]
            explicit_codes = {x.get('code') for x in owner_added if x.get('owner_added') is True}
            out = [x for x in out if x.get('code') not in explicit_codes]
            from prep_sequence import insert_mat_item
            for item in owner_added:
                out = (insert_mat_item(out, item, merged_catalog) if block == 'prep'
                       else out + [item])
            new_blocks[block] = out
            old_codes = [x.get('code') for x in existing]
            new_codes = [x.get('code') for x in out]
            summary.setdefault(day, {})[block] = dict(
                added=[x for x in new_codes if x not in old_codes],
                removed=[x for x in old_codes if x not in new_codes])
    # A carried owner addition or an old generated phase can override the new
    # candidate during the merge. Normalize the final placement as well.
    from prep_sequence import normalize_document
    desired = normalize_document(desired, program or {})
    text = dump_prep(desired)
    changed = text != before
    result = dict(status='dry_run' if dry_run else ('refreshed' if changed else 'no_op'),
                  changed=changed, summary=summary)
    def before_write():
        if path.read_bytes() != before_bytes:
            raise ValueError('prep changed; retry with current data')
        timestamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        backup = path.with_name(path.name + '.bak-' + timestamp)
        suffix = 1
        while backup.exists():
            backup = path.with_name(path.name + '.bak-' + timestamp + '-%d' % suffix)
            suffix += 1
        with backup.open('xb') as fh:
            fh.write(before_bytes)
        result['backup'] = str(backup)

    validated_write(path, text, validate, before_write,
                    dry_run=dry_run or not changed)
    return result
