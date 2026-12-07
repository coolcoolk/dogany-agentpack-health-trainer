#!/usr/bin/env python3
"""Append one warehouse miss to the instance log; never modify curated items.

Run from the instance root:
  python3 knowledge/kimwog/tools/gap_append.py --question '...' \
      --claim '...' --source-url 'https://...'
--root overrides the warehouse directory (not the instance root).
The seed matches knowledge-snapshot.sh; each invocation appends one dated line.
"""

import argparse
from datetime import date
import fcntl
from pathlib import Path
from urllib.parse import urlsplit


SEED = (
    "# Kimwog instance gap log\n"
    "# Design-layer skills append one line per warehouse miss.\n"
    "# Feeds the next warehouse collection sprint (see GAPS.md for the publisher-side queue).\n"
)


def one_line(value):
    value = " ".join(value.split())
    if not value:
        raise argparse.ArgumentTypeError("must not be blank")
    return value


def source_url(value):
    value = value.strip()
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an HTTP(S) source URL") from exc
    if (parsed.scheme not in ("http", "https") or not parsed.netloc
            or any(c.isspace() for c in value)):
        raise argparse.ArgumentTypeError("must be an HTTP(S) source URL")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--question", type=one_line, required=True)
    parser.add_argument("--claim", type=one_line, required=True)
    parser.add_argument("--source-url", type=source_url, required=True)
    args = parser.parse_args()
    path = args.root / "GAPS-instance.md"
    # Lock the append target itself so parallel misses cannot duplicate the seed
    # or interleave entries. Existing instance text is preserved byte for byte.
    with path.open("a+", encoding="utf-8") as log:
        fcntl.flock(log, fcntl.LOCK_EX)
        log.seek(0, 2)
        if log.tell() == 0:
            log.write(SEED)
        else:
            log.seek(0)
            if not log.read().endswith("\n"):
                log.write("\n")
        log.write(f"- {date.today().isoformat()} | question: {args.question} | "
                  f"claim: {args.claim} | source: {args.source_url}\n")
        log.flush()
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
