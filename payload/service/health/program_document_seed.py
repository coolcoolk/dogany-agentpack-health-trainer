#!/usr/bin/env python3
"""Seed missing reference documents on install/upgrade; never replace owner files.

These are prose references, not prescriptions. prep.yaml and program.yaml
must still be authored with the owner; neither is seeded here.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
DOCUMENTS = ("stretch-matrix.md", "gym-layout.md")


def seed(root, *, data_dir=None, dry_run=False):
    root = Path(root)
    destination = Path(data_dir) if data_dir else root / "files/program"
    results = []
    for name in DOCUMENTS:
        target = destination / name
        # Includes dangling symlinks: an existing owner entry is never replaced.
        if os.path.lexists(target):
            results.append((name, "present"))
            continue
        source = root / "service/health/sot" / name.replace(".md", ".TEMPLATE.md")
        if dry_run:
            results.append((name, "missing" if source.is_file() else "template_missing"))
            continue
        raw = source.read_bytes()
        destination.mkdir(parents=True, exist_ok=True)
        # Publish only a complete file, with an exclusive link. Another install
        # or an owner write winning the race is preserved just like an old file.
        fd, scratch = tempfile.mkstemp(prefix=".health-seed-", dir=destination)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
            try:
                os.link(scratch, target)
                status = "seeded"
            except FileExistsError:
                status = "present"
        finally:
            os.unlink(scratch)
        results.append((name, status))
    return results


def pristine_reference(path, template_dir):
    """Only exact shipped prose is ignorable during fresh-user admission."""
    path = Path(path)
    if path.name not in DOCUMENTS or path.is_symlink() or not path.is_file():
        return False
    template = Path(template_dir) / path.name.replace(".md", ".TEMPLATE.md")
    return template.is_file() and path.read_bytes() == template.read_bytes()


def emit_install_gaps(gaps, *, stream=None):
    """Class A machine line: no colon payload or following prose to relay."""
    if gaps:
        print("INSTALL_GAP status=incomplete count=%d items=%s" % (
            len(gaps), json.dumps(gaps, ensure_ascii=True, separators=(",", ":"))),
            file=stream or sys.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--data-dir", default=os.environ.get("WARG_DATA_DIR"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    for name, status in seed(args.root, data_dir=args.data_dir, dry_run=args.dry_run):
        if status != "present" or not args.quiet:
            print("PROGRAM_DOCUMENT file=%s status=%s" % (name, status))


if __name__ == "__main__":
    try:
        main()
    except OSError as error:
        print("PROGRAM_DOCUMENT status=failed error=%s" % json.dumps(str(error)), file=sys.stderr)
        sys.exit(1)
