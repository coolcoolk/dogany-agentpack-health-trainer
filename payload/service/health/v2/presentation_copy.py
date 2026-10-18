"""Presentation-only copy; numeric values remain receipt-bound in the caller."""
import json
from pathlib import Path

_COPY = json.loads(Path(__file__).with_name("presentation_copy.ko.json").read_text(encoding="utf-8"))


def copy_text(key):
    return _COPY[key]
