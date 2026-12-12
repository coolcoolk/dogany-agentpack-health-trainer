"""Shared activation-load policy for the engine payload and session cards."""
import json
import math
from pathlib import Path

RULES = json.loads(Path(__file__).with_name('light_load_rules.json').read_text())


def _add(inventory, record, sign):
    for weight, count in (record or {}).items():
        if count == 'all':
            inventory[float(weight)] = 0
            continue
        key = float(weight)
        inventory[key] = max(0, inventory.get(key, 0) + sign * int(count))


def effective_inventory(additions=(), removals=(), base=None):
    """Gym default plates (rules data) plus the user's additions minus removals.

    Counts are single plates: a count of 2 is one pair. Returns {kg: count}
    with empty sizes dropped. A user layer never replaces the default.
    """
    inventory = {}
    _add(inventory, RULES['gym_default']['plates_kg'] if base is None else base, 1)
    for record in additions:
        _add(inventory, record, 1)
    for record in removals:
        _add(inventory, record, -1)
    return {w: c for w, c in inventory.items() if c > 0}


def plate_inventory(db=None, sid=None, lattice=None):
    """Effective {kg: count} plate inventory for one session's barbell."""
    lattice = lattice or {}
    if lattice.get('available_plates') is not None and lattice.get('plate_inventory') is None:
        # A machine's own declared plate list is that machine's whole set.
        ample = RULES['gym_default']['plates_kg']['20']
        return {float(w): ample for w in lattice['available_plates']}
    additions = [lattice['plate_inventory']] if lattice.get('plate_inventory') else []
    removals = [lattice['plate_removed']] if lattice.get('plate_removed') else []
    if not additions and not removals and db:
        import training_gear as gear
        facts = gear.read(db)['facts']
        for scope in (str(gear.place(db, sid)), 'carry'):
            record = facts.get(scope, {}).get('light_plates', {})
            if record.get('answer') is True:
                additions.append(record.get('plate_inventory'))
                removals.append(record.get('plate_removed'))
    return effective_inventory(additions, removals)


def plate_sizes(db=None, sid=None, lattice=None):
    """Paired plate sizes of the effective inventory, heaviest first."""
    inventory = plate_inventory(db, sid, lattice)
    return sorted((w for w, count in inventory.items() if count >= 2), reverse=True)


def _pairs(plates):
    if plates is None:
        plates = effective_inventory()
    if not isinstance(plates, dict):
        ample = RULES['gym_default']['plates_kg']['20']
        plates = {float(w): ample for w in plates}
    return {float(w): int(c) // 2 for w, c in plates.items() if int(c) >= 2}


def load_per_side(per_side, pairs):
    """Fewest-plate per-side loading from {kg: pairs}, or None."""
    sizes = sorted(pairs, reverse=True)

    def fill(rest, i):
        if abs(rest) < 1e-6:
            return []
        if i == len(sizes):
            return None
        size = sizes[i]
        for n in range(min(pairs[size], int(rest / size + 1e-6)), -1, -1):
            found = fill(rest - n * size, i + 1)
            if found is not None:
                return [size] * n + found
        return None
    return fill(per_side, 0)


def barbell_ramp(work, bar, plates=None, points=None, start=None, coarse=False):
    """Bar plus one rung per coarse plate jump, none at 95% of the work set.

    Every middle rung is kept; one the inventory cannot load exactly snaps down
    to the heaviest loadable weight above the previous rung (big plates first,
    none below the warm-up floor). `start` re-plans above an owner-set warm-up;
    a top rung over one heavy jump below the work set is topped up.
    """
    cfg = RULES['warmup']
    light, heavy = float(cfg['barbell_light_jump_per_side_kg']), float(cfg['barbell_jump_per_side_kg'])
    # coarse: a sled steps one 20 kg pair per side at any load (owner 2026-12-02: 60 -> 0, 40, 60)
    jump = light if work < cfg['barbell_light_below_kg'] and not coarse else heavy
    usable = {w: n for w, n in _pairs(plates).items() if w >= cfg['warmup_plate_floor_kg'] - 1e-9}
    big = {w: n for w, n in usable.items() if w > cfg['small_plate_max_kg'] + 1e-9}
    finest = min(big or usable or [jump])
    cap = work * cfg['top_rung_max_fraction']
    rungs = [base := bar if start is None else float(start)]

    def rung(per_side):
        while per_side > (rungs[-1] - bar) / 2 + 1e-9:
            kg = round(bar + 2 * per_side, 4)
            if ((points is None or any(abs(kg - p) < 1e-6 for p in points))
                    and any(pool and load_per_side(per_side, pool) is not None for pool in (big, usable))):
                return kg
            per_side = round(per_side - finest, 6)

    k = 1
    while base + 2 * jump * k < cap - 1e-9:
        rungs += [kg] if (kg := rung((base - bar) / 2 + jump * k)) else []
        k += 1
    while work - rungs[-1] > 2 * heavy + 1e-9 and (kg := rung(math.floor(((cap - bar) / 2 - 1e-9) / light) * light)):
        rungs.append(kg)
    return rungs


def warmup_weights(work, points=None, reps=None, bar=None, plates=None, sled=False, per_hand=False, coarse_first=True):
    """Snap down onto real settings; never substitute a heavier first rung."""
    work = float(work)
    if not math.isfinite(work) or work <= 0:
        return []
    cfg = RULES['warmup']
    moderate = reps and int(reps) >= cfg['moderate_rep_floor']
    if bar is not None and sled:
        # A plate-loaded machine: the empty machine (its measured sled, else 0 kg), then
        # one big plate per side at a time (owner 2026-12-08: 0, then +40). Only a load too
        # light for that takes the light pair (30 -> 0, 20). A smith (coarse_first off)
        # keeps its ordinary jumps and has no empty row.
        rungs = []
        if 0 <= bar < work:
            for coarse in ((True, False) if coarse_first else (False,)):
                rungs = [r for r in barbell_ramp(work, float(bar), plates, points, coarse=coarse) if r > bar + 1e-9]
                if rungs:
                    break
        if rungs:
            rungs = rungs[:1] if moderate else rungs
            return ([float(bar)] + rungs) if coarse_first else rungs
        return []        # too light for a plate jump: the caller falls back
    if bar is not None:
        if bar <= 0 or bar >= work:
            return []
        rungs = barbell_ramp(work, float(bar), plates, points) if work > bar * 1.5 else [bar]
        return rungs[:1] + rungs[1:][-1:] if moderate and rungs[-1] - bar <= 2 * cfg['barbell_jump_per_side_kg'] else rungs
    fractions = cfg['fractions'][:1] if moderate else cfg['fractions']
    picks = []
    for fraction in fractions:
        target = work * fraction
        if points is None:
            step = cfg['fallback_step_kg']
            kg = round(math.floor(target / step + 1e-9) * step, 4)
        else:
            kg = max((p for p in points if 0 < p <= target + 1e-9), default=0)
        gap = max(work * cfg['dumbbell_min_gap_fraction'], cfg['dumbbell_min_gap_kg']) * per_hand   # per-hand: two rungs a few kg apart are one
        if 0 < kg < work and kg not in picks and (not picks or kg - picks[-1] > gap + 1e-9):
            picks.append(kg)
    if picks and picks[0] > work * cfg['first_max_fraction']:
        return []
    return picks
