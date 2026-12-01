"""Kit pin SDK adapter; dev.60 compatibility until the helpers are installed.

The fallback keeps the kit's existing week-calendar verb for locale glyphs
and alignment. Only block formatting and composition need local equivalents.
"""
from functools import lru_cache
import importlib.util
import os
from pathlib import Path
import re

import ui_labels as UL
from quote_blocks import quote


_SLOTS = ("week_grid", "week_items", "today")
_MARKER = re.compile(r"^(?:\[[ v-]\] |[0-9]+[.)] |\u2022 )")


def format_block(lines, title=None, style="items"):
    if style not in ("items", "plain"):
        raise ValueError("unknown pin block style: %s" % style)
    rows = [str(line) for line in lines if str(line).strip()]
    if not rows:
        return ""
    if style == "items":
        rows = [line if _MARKER.match(line) else "\u2022 " + line for line in rows]
    title = re.sub(r"<(?=[/A-Za-z])", "<\u2060", title) if title else ""
    return (title + "\n" if title else "") + quote(rows)


class BlockRegistry:
    def __init__(self):
        self.blocks = []

    def register(self, module_id, slot, order, render):
        if not module_id or slot not in _SLOTS:
            raise ValueError("pin block needs a module id and a known slot")
        if not isinstance(order, int) or not callable(render):
            raise ValueError("pin block needs an integer order and render function")
        if any(b[:2] == (module_id, slot) for b in self.blocks):
            raise ValueError("duplicate pin block: %s/%s" % (module_id, slot))
        self.blocks.append((module_id, slot, order, render))

    def render(self, data, header, with_week=True):
        parts, previous = [], None
        for slot in _SLOTS:
            if not with_week and slot != "today":
                continue
            for _, _, _, render in sorted(
                    (b for b in self.blocks if b[1] == slot), key=lambda b: b[2]):
                block = render(data)
                if not block:
                    continue
                gap = ("\n" if previous in ("week_grid", "week_items")
                       and slot != "today" else "\n\n")
                parts.append((gap if parts else "") + block)
                previous = slot
        return header + "\n\n" + "".join(parts) if parts else ""


def week_grid(day, provider, lang=None):
    import datetime as dt
    monday = day - dt.timedelta(days=day.weekday())
    days = {key: provider(monday + dt.timedelta(days=i))
            for i, key in enumerate(UL.WEEKDAY_ORDER)}
    return UL.week_calendar(days, {UL.WEEKDAY_ORDER[day.weekday()]: "today"}, lang)


@lru_cache(maxsize=4)
def _sdk(path):
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("health_pin_kit_sdk", path)
    sdk = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(sdk)
    except (ImportError, AttributeError):
        return None  # older facade may not export the helpers yet
    names = ("PinBlockRegistry", "pin_format_block", "pin_week_grid")
    return sdk if all(callable(getattr(sdk, n, None)) for n in names) else None


def helpers():
    """Prefer the stable service SDK, never private core pin imports."""
    service = Path(os.environ.get("KIT_LIFE_SERVICE_DIR") or Path(__file__).resolve().parent.parent)
    sdk = _sdk(service / "kit_life" / "__init__.py")
    if sdk:
        return sdk.PinBlockRegistry, sdk.pin_format_block, sdk.pin_week_grid, "sdk"
    return BlockRegistry, format_block, week_grid, "fallback"
