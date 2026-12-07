"""Close legacy executable seats after the framework begins replacement.

Imports of the pinned legacy calculators/renderers remain available to v2.
Only the real installer's durable replacement intent closes these CLI seats;
the default legacy installation has no such intent.
"""
from pathlib import Path
import sys


def refuse_retired(source):
    root = Path(source).resolve().parents[2]
    intent = root / 'config/packs/pack_health.replacement.json'
    if intent.exists() or intent.is_symlink():
        print('LEGACY_RETIRED: pack_health replacement admission is closed', file=sys.stderr)
        raise SystemExit(2)
