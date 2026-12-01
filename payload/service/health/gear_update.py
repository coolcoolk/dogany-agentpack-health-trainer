#!/usr/bin/env python3
"""Import a reviewed, instance-bound carried-plate statement during pack update.

No owner values ship in the pack. The optional instance receipt at
files/program/.reviewed-gear-import.json contains instance_root, source_file
(relative, beneath memories/ or files/records/), source_sha256, source_quote,
reviewed=true, confirmed_on, scope=carry and plate_kg. The source must still
contain the reviewed quote and each plate size. Missing/unverified evidence
leaves UNKNOWN and creates no state. Later gear answers always win.
"""
import argparse
import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re

import training_gear as gear

MIGRATION = 'reviewed-carried-plates-v1'


def reviewed_fact(root):
    root = Path(root).resolve()
    try:
        receipt = json.loads((root / 'files/program/.reviewed-gear-import.json').read_text())
        if (receipt.get('reviewed') is not True or receipt.get('scope') != 'carry'
                or receipt.get('instance_root') != str(root)):
            return None
        relative = Path(receipt['source_file'])
        source = (root / relative).resolve()
        if (relative.is_absolute() or not source.is_relative_to(root)
                or not (source.is_relative_to(root / 'memories')
                        or source.is_relative_to(root / 'files/records'))):
            return None
        raw = source.read_bytes()
        quote = receipt['source_quote']
        if (not quote or quote not in raw.decode()
                or hashlib.sha256(raw).hexdigest() != receipt['source_sha256']):
            return None
        plates = receipt['plate_kg']
        if not isinstance(plates, list) or not plates:
            return None
        maximum = 1.25  # Validation ceiling only; the quote must state each size.
        for plate in plates:
            if (isinstance(plate, bool) or not isinstance(plate, (float, int))
                    or not math.isfinite(plate) or not 0 < plate <= maximum
                    or not re.search(r'(?<![\d.])' + re.escape('%g' % plate)
                                     + r'(?![\d.])', quote)):
                return None
        confirmed = datetime.date.fromisoformat(receipt['confirmed_on']).isoformat()
        return dict(answer=True, step_kg=2 * min(plates), plate_kg=plates,
                    asked_at=confirmed, source=MIGRATION,
                    source_file=str(relative), source_sha256=receipt['source_sha256'],
                    source_quote=quote)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def migrate(root, *, dry_run=False):
    root = Path(root).resolve()
    db = root / 'database/kit_life.db'
    fact = reviewed_fact(root)
    if not db.is_file() or fact is None:
        return 'unknown'
    existing = gear.read(db)['facts'].get('carry', {}).get('light_plates', {})
    if existing.get('answer') is not None:
        return 'present'
    if dry_run:
        return 'pending'
    with gear._edit(db) as state:
        carried = state['facts'].setdefault('carry', {})
        if carried.get('light_plates', {}).get('answer') is not None:
            return 'present'
        carried['light_plates'] = fact
        state['queue'] = [q for q in state['queue']
                          if gear.known(db, q['place'], q['item'], state) is None]
    return 'changed'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    # Bind the same state destination the installed gear reader uses.
    os.environ.setdefault('LIFEKIT_HEALTH_STATE_DIR', str(args.root / 'files/program'))
    print('GEAR_UPDATE status=' + migrate(args.root, dry_run=args.dry_run))


if __name__ == '__main__':
    main()
