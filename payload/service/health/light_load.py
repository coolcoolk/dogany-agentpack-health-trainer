"""Shared activation-load policy for the engine payload and session cards."""
import json
import math
from pathlib import Path

RULES = json.loads(Path(__file__).with_name('light_load_rules.json').read_text())


def warmup_weights(work, points=None, reps=None, bar=None):
    """Snap down onto real settings; never substitute a heavier first rung."""
    work = float(work)
    if not math.isfinite(work) or work <= 0:
        return []
    cfg = RULES['warmup']
    moderate = reps and int(reps) >= cfg['moderate_rep_floor']
    fractions = cfg['fractions'][:1] if moderate else cfg['fractions']
    picks = []
    for fraction in fractions:
        target = work * fraction
        if points is None:
            step = cfg['fallback_step_kg']
            kg = round(math.floor(target / step + 1e-9) * step, 4)
        else:
            kg = max((p for p in points if 0 < p <= target + 1e-9), default=0)
        if 0 < kg < work and kg not in picks:
            picks.append(kg)
    if bar is not None:
        # The empty bar is the lightest possible barbell load, so it stays a
        # warm-up whenever it is lighter than the working set (owner 2026-11-10).
        if bar <= 0 or bar >= work:
            return []
        return [bar] + ([] if moderate else [p for p in picks if p > bar])
    if picks and picks[0] > work * cfg['first_max_fraction']:
        return []
    return picks
