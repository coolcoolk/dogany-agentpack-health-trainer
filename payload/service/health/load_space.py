"""load_space: the one owner of "which loads can this machine/bar make for this lift".

AHLT-152 S1. The grid code (snap, points, lattice resolution, plate pairs) lives
here; rx-calc and the other readers forward to it and are recorded as debt in
tests/test_load_space.py. The LoadSpace contract (space/snap/ramp) is below the
moved code. The sled of a plate machine is only ever a MEASURED mass: unknown = 0.
"""
import math
import os
import sys
import sqlite3
from db_pool import connect as _db_connect
from decimal import Decimal
from dataclasses import dataclass, field

HERE = os.path.dirname(os.path.abspath(__file__))
try:
    sys.path.insert(0, HERE)
    try:
        from db_pool import connect as _db_connect
    finally:
        sys.path.remove(HERE)
except Exception:  # noqa: BLE001 -- plain connection per call
    _db_connect = sqlite3.connect

from implement import (DUMBBELL_DEFAULT_GRID, DUMBBELL_DEFAULT_POINTS,  # noqa: E402,F401
                       VENUE_DUMBBELL_FILE, venue_grid_gaps,
                       venue_dumbbell_points)


# ---- plate pairs (moved from plate_grid.py) ----
def plate_refine(lattice, inventory):
    if lattice.get('type') != 'standard' or not lattice.get('step'):
        return lattice  # Fixed bars and unknown anchors keep their own grid.
    offsets = {Decimal(0)}
    for weight, count in inventory.items():
        pair = 2 * Decimal(weight)
        offsets = {offset + pair * n for offset in offsets for n in range(count // 2 + 1)}
    period = Decimal(str(lattice['step']))
    residues = sorted({offset % period for offset in offsets} | {period})
    step = min(b - a for a, b in zip(residues, residues[1:]))
    return dict(lattice, step=float(step), plate_period=float(period),
                plate_offsets=sorted(float(offset) for offset in offsets))


def plate_points(lattice, top):
    base = float(lattice.get('base', 0))
    period = lattice['plate_period']
    return sorted({round(base + period * k + offset, 4)
                   for offset in lattice['plate_offsets']
                   for k in range(max(0, math.floor((top - base - offset + 1e-9) / period) + 1))})


def plate_snap(value, lattice):
    pts = plate_points(lattice, max(value, lattice.get('base', 0)) + lattice['plate_period'])
    return min(pts, key=lambda p: (abs(p - value), -p))


# ---- lattice resolution (moved from rx-calc) ----
def is_default_dumbbell_lattice(lattice):
    """True for the bare dumbbell class grid (`{type: even}`, no base/step)."""
    return (isinstance(lattice, dict) and lattice.get('type') == 'even'
            and lattice.get('step') is None and lattice.get('base') is None)



def snap_to_lattice(value, lattice):
    """Snap a computed weight onto the nearest achievable value defined by a
    lattice profile. lattice is a dict {type, base, step} or None.
      bare {type: even} -> the venue dumbbell rack (implement.venue_dumbbell_points)
      type 'even'     -> even-kg only          (base default 0.0, step 2.0)
      type 'stack'    -> pin stack base+k*step (base and step required)
      type 'standard' -> free 2.5 kg grid      (base 0.0, step 2.5)
    None / non-dict / unknown type / malformed profile -> value unchanged.
    Nearest achievable value; ties resolve UP (next harder load). Floor=base.
    """
    import math
    if value is None or not isinstance(lattice, dict):
        return value
    if lattice.get('plate_offsets'):
        return plate_snap(value, lattice)
    ltype = lattice.get('type', 'standard')
    if is_default_dumbbell_lattice(lattice):
        pts = venue_dumbbell_points(DUMBBELL_DEFAULT_POINTS)
        return round(min(pts, key=lambda p: (abs(p - value), -p)), 4)
    if ltype == 'even':
        base = lattice.get('base', 0.0)
        step = lattice.get('step', 2.0)
    elif ltype == 'stack':
        base = lattice.get('base')
        step = lattice.get('step')
        if base is None or step is None:
            return value   # malformed stack profile: do not guess
    elif ltype == 'standard':
        base = lattice.get('base', 0.0)
        step = lattice.get('step', 2.5)
    elif ltype == 'points':
        # A machine's own grid (kit 062): the pins the owner STATED, or the
        # loads ever LOGGED on it. Nearest point, ties up. An observed grid is
        # extended above its top by the learned step, with real caps and gaps
        # respected by the shared reader. Raw backsolves are not pin settings.
        pts = _lattice_points(lattice)
        if not pts:
            return value
        return round(min(pts, key=lambda p: (abs(p - value), -p)), 4)
    else:
        return value       # unknown type: leave the value alone
    if step is None or step <= 0:
        return value
    if value <= base:
        return round(base, 4)
    k = (value - base) / step
    lo_v = base + math.floor(k) * step
    hi_v = lo_v + step
    # nearest; tie (equidistant) resolves UP to hi_v (next harder load)
    chosen = lo_v if (value - lo_v) < (hi_v - value) else hi_v
    return round(chosen, 4)


def _lattice_points(lattice, top=None):
    """Sorted float points of a 'points' lattice (or the default dumbbell
    lattice), else []."""
    if isinstance(lattice, dict) and lattice.get('plate_offsets'):
        if top is None:
            return []  # Repeating grids need the caller's range, not a load cap.
        return plate_points(lattice, top)
    if is_default_dumbbell_lattice(lattice):
        return venue_dumbbell_points(DUMBBELL_DEFAULT_POINTS)
    if not isinstance(lattice, dict) or lattice.get('type') != 'points':
        return []
    out = []
    for p in lattice.get('points') or []:
        try:
            out.append(float(p))
        except (TypeError, ValueError):
            continue
    out = sorted(set(out))
    if lattice.get('observed'):
        out = _extend_observed_up(out, lattice)
    return out


OBSERVED_EXTEND_STEPS = 2
STACK_GAP_KEYS = ('stack', 'cable', 'machine', 'selectorized')


def _stack_gaps(lattice):
    """Weights the owner rejected on this stack (lattice['gaps'], or the
    venue gap file under the machine's ulid / a stack equipment key)."""
    gaps = set()
    for g in lattice.get('gaps') or []:
        try:
            gaps.add(round(float(g), 4))
        except (TypeError, ValueError):
            continue
    for key in STACK_GAP_KEYS + (lattice.get('machine'),):
        if key:
            gaps |= venue_grid_gaps(key)
    return gaps


def _extend_observed_up(pts, lattice):
    """An OBSERVED stack grid is only the loads the owner has used, so it has
    nothing above the top one (live 2026-10-23 cable_crunch 36.25 x15 RIR 3:
    no heavier button, reps pushed past the range). Extend above the top
    observed point by a uniform learned step, at most two points and never past
    a real stack max (lattice['max_kg']); a rejected weight is a gap and is
    skipped. Observed points also respect the real maximum and rejected gaps.
    A single observation or non-uniform spacing cannot establish a step."""
    try:
        cap = float(lattice['max_kg']) if lattice.get('max_kg') is not None else None
    except (TypeError, ValueError):
        cap = None
    gaps = _stack_gaps(lattice)
    out = [p for p in pts if p not in gaps and (cap is None or p <= cap + 1e-9)]
    if len(pts) < 2:
        return out
    step = round(pts[-1] - pts[-2], 4)
    if step <= 0 or any(abs(round(b - a, 4) - step) > 1e-9
                        for a, b in zip(pts, pts[1:])):
        return out
    added, k = 0, 1
    while added < OBSERVED_EXTEND_STEPS and k <= len(gaps) + OBSERVED_EXTEND_STEPS:
        p = round(pts[-1] + k * step, 4)
        k += 1
        if cap is not None and p > cap + 1e-9:
            break
        if p in gaps:
            continue
        out.append(p)
        added += 1
    return out


# ---------------------------------------------------------------------------
# A5 (program state step A, 2026-09-30): WHERE A SLOT'S GRID COMES FROM.
# Order fixed 2026-10-03 (program state step B): the confirmed machine beats
# the card, and a DERIVED card grid is only a class grid.
#   1. registered pins of a bound stack machine, or the STATED grid (pins,
#      or base+step) of the CONFIRMED machine (chosen
#      this session, or the machine of the newest logged set --
#      machine_capture.confirmed_machine). The card grid is per exercise; the
#      machine grid is the thing the set is actually done on, so once both are
#      known the machine wins. Two cable machines with different stacks snap to
#      their own grids (25 -> 23.75) even if the card carries an old grid;
#   2. an explicit grid on the card (a lattice with a usable base/step, or
#      points) that the owner set -- lattice-set, or typed;
#   3. the base+step grid of the machine when it is only remembered
#      (a static 'bound' binding), or an OBSERVED grid (the loads logged on it --
#      a partial grid extended by its learned step, so an owner-set card grid
#      outranks it);
#   4. the taxonomy CLASS grid of the lift's equipment (barbell standard 2.5
#      from 20, dumbbell even-kg), or a DERIVED card grid. program-init stamps
#      the class lattice onto every slot it writes and marks it
#      `derived: true`; a card lattice equal to the class lattice of the
#      lift's equipment (a card written before the marker) carries no owner
#      fact either and is read the same way. A machine class has no class
#      grid: its base/step ARE the specific machine.
# A card lattice that only names a TYPE (program-init stamps `{type: stack}`
# on a machine lift, and the plate gate reads that type) is not a grid, so it
# falls through.
# ---------------------------------------------------------------------------
CLASS_LATTICE_BY_EQUIPMENT = {
    # mirrors program-init LATTICE_BY_EQUIPMENT (test-machine-capture pins
    # the two equal)
    "barbell":           {"type": "standard", "base": 20.0, "step": 5.0},
    "ez_bar":            {"type": "standard", "step": 2.5},
    "t_bar":             {"type": "standard", "step": 2.5},
    "dumbbell":          {"type": "even"},
    "bodyweight_assist": {"type": "stack"},
    "machine":           {"type": "stack"},
    "cable":             {"type": "stack"},
    "smith_machine":     {"type": "stack"},
    "v_squat_machine":   {"type": "stack"},
}


def _usable_grid(lattice):
    return _lattice_step(lattice) is not None or bool(_lattice_points(lattice))


def _machine_capture():
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import machine_capture
        return machine_capture
    except Exception:  # noqa: BLE001
        return None


def machine_lattice(db_path, ulid):
    """A snap_to_lattice profile for one machine's grid (kit machine-grid),
    or None: stated pins -> points; stated base+step -> stack; else the loads
    logged on it -> observed points."""
    mc = _machine_capture()
    ta = mc.kit_axis(db_path) if mc else None
    if ta is None:
        return None
    try:
        conn = _db_connect(db_path)
        try:
            g = ta.machine_grid(conn, ulid)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return None
    if not g:
        return None
    if g.get('stated'):
        return {'type': 'points', 'points': list(g['stated']),
                'machine': ulid}
    if g.get('lattice'):
        base, step = g['lattice']
        return {'type': 'stack', 'base': base, 'step': step, 'machine': ulid}
    if g.get('observed'):
        return {'type': 'points', 'points': [kg for kg, _n in g['observed']],
                'observed': True, 'machine': ulid}
    return None


# A plate-loaded machine loads by plate pairs, never by pins. Its sled mass is
# unknown, so the grid counts the plates only, 2.5 kg a side (AHLT-79). The
# empty sled is a typed 0 kg warm-up, never a prescribed load. A stated machine grid or an owner card grid still wins.
PLATE_MACHINE_LATTICE = {"type": "standard", "base": 5.0, "step": 5.0}


def is_plate_machine(ex, db_path=None):
    """The working-load grid's own test (unchanged by AHLT-109: a plate machine's
    warm-ups follow implement.plate_loaded_machine, its working grid does not)."""
    from exercise_identity import resolve
    ex = ex or {}
    try:
        identity = resolve(ex.get('name') or '', slot=ex)
    except Exception:  # noqa: BLE001 -- unknown identity: the class grid stands
        return False
    method = ex.get('loading_method') or identity.get('loading_method')
    equipment = ex.get('equipment') or identity.get('equipment') or ''
    if method != 'plate_loaded' or equipment == 'smith_machine':
        return False
    return equipment == 'machine' or equipment.endswith('_machine')


def _equipment_of(db_path, name):
    import implement
    return implement.taxonomy_equipment(db_path, name)


def _card_is_derived(card, cls):
    """True when the card lattice is program-init's class derivation, not an
    owner answer: marked `derived: true`, or equal to the class lattice."""
    if not isinstance(card, dict):
        return False
    if card.get('derived') is True:
        return True
    if card.get('derived') is False:
        return False
    # Old program-init stamped this default without recording plate inventory.
    if cls == CLASS_LATTICE_BY_EQUIPMENT['barbell'] and card in (
            {'type': 'standard', 'base': 20.0, 'step': 2.5},
            {'type': 'standard'}):
        return True
    if cls is None:
        return False
    strip = {k: v for k, v in card.items() if k != 'derived'}
    return strip == cls


def resolve_lattice(ex, db_path=None, session_id=None):
    """(lattice, source) for one slot. source: machine | card | class | none.
    See the A5 block above for the order."""
    card = ex.get('lattice') if isinstance(ex, dict) else None
    name = (ex or {}).get('name') or ''
    eq = (ex or {}).get('equipment') or _equipment_of(db_path, name)
    if db_path and eq in ('barbell', 'ez_bar', 't_bar', 'trap_bar', 'smith_machine'):
        import equipment_registry
        measured = equipment_registry.bar_lattice(db_path, session_id, name, eq, slot=ex)
        if measured is not None:
            import training_gear
            measured = training_gear.load_lattice(db_path, training_gear.place(db_path, session_id), measured)
            return measured, 'equipment'
    if db_path and eq == 'dumbbell':
        import dumbbell_rack
        rack = dumbbell_rack.lattice(db_path, session_id)
        if rack is not None:
            return rack, 'equipment'
        # An unrecorded gym retains its own class/card grid. Never import a
        # legacy venue file lacking a gym identity into this gym.
        if (not _usable_grid(card) or is_default_dumbbell_lattice(card)
                or card.get('derived') or card.get('equipment') == 'dumbbell'):
            return dict(type='points', points=list(DUMBBELL_DEFAULT_POINTS), equipment='dumbbell'), 'class'
    mach_lat = None
    confirmed = False
    if db_path and name:
        mc = _machine_capture()
        if mc is not None:
            try:
                if mc.is_machine_exercise(db_path, name):
                    hit = mc.machine_for(db_path, session_id, name)
                    mach_lat = machine_lattice(db_path, hit[0]) if hit else None
                    confirmed = bool(
                        hit and mc.confirmed_machine(db_path, session_id, name)
                        == hit[0])
            except Exception:  # noqa: BLE001 -- a grid miss never breaks rx
                mach_lat = None
    # Registered stack pins are physical settings even when the machine is
    # only bound. A generic slot grid cannot add pins to that stack.
    if mach_lat is not None and mach_lat.get('type') == 'points' and not mach_lat.get('observed'):
        import implement
        if implement.kind_of(db_path, name, ex) == implement.STACK:
            return mach_lat, 'machine'
    # 1. the confirmed machine's stated grid
    if mach_lat is not None and confirmed and not mach_lat.get('observed'):
        return mach_lat, 'machine'
    cls = None
    if db_path and name:
        cls = CLASS_LATTICE_BY_EQUIPMENT.get(_equipment_of(db_path, name))
    derived = _card_is_derived(card, cls)
    # Owner-carried micro plates refine the working barbell grid even when
    # the gym/card inventory was recorded at a coarser increment.
    if db_path and _equipment_of(db_path, name) in ('barbell', 'ez_bar', 't_bar', 'trap_bar'):
        import training_gear
        base_grid = card if _usable_grid(card) and not derived else cls
        if base_grid:
            refined = training_gear.load_lattice(db_path, training_gear.place(db_path, session_id), base_grid)
            if refined != base_grid:
                return refined, 'gear'
    # 2. an owner-set card grid
    if _usable_grid(card) and not derived:
        return card, 'card'
    # Loads merely observed on a plate machine (one logged 80 kg) are not its
    # grid: the neighbours must stay selectable (AHLT-79).
    if (mach_lat is None or mach_lat.get('observed')) and is_plate_machine(ex, db_path):
        return dict(PLATE_MACHINE_LATTICE), 'class'
    # 3. a remembered / observed machine grid
    if mach_lat is not None:
        return mach_lat, 'machine'
    # Portable plates extend the derived free-bar grid; machine grids win.
    if db_path and _equipment_of(db_path, name) in ('barbell', 'ez_bar', 't_bar', 'trap_bar'):
        import training_gear
        if cls:
            refined = training_gear.load_lattice(db_path, training_gear.place(db_path, session_id), cls)
            if refined != cls:
                return refined, 'gear'
    # 4. the class grid, or the derived card grid standing in for it
    if cls is not None:
        return dict(cls), 'class'
    if _usable_grid(card) and not derived:
        return card, 'class'
    return None, 'none'


def _lattice_step(lattice):
    """(base, step) of a usable lattice profile, else None -- the same defaults
    snap_to_lattice applies."""
    if not isinstance(lattice, dict):
        return None
    ltype = lattice.get('type', 'standard')
    if ltype == 'even':
        base, step = lattice.get('base', 0.0), lattice.get('step', 2.0)
    elif ltype == 'standard':
        base, step = lattice.get('base', 0.0), lattice.get('step', 2.5)
    elif ltype == 'stack':
        base, step = lattice.get('base'), lattice.get('step')
    else:
        return None
    if base is None or step is None or step <= 0:
        return None
    return float(base), float(step)


# ---------------------------------------------------------------------------
# The LoadSpace contract (AHLT-152). One immutable answer to "which loads can
# this machine / bar make for this lift". Start mass comes from MEASURED
# sources only: a grid that names its machine (an ax_machine base), a recorded
# bar, or the gym default bar for a free bar. A plate machine whose sled is
# not measured starts at 0 -- a class grid's `base` is never read as a sled.
# ---------------------------------------------------------------------------
SNAP_MODES = ('estimate', 'progress', 'deload', 'nearest')
SLED_UNMEASURED_WHY = 'sled not measured: counted from 0'
FREE_BAR_EQUIPMENT = ('barbell', 'ez_bar', 't_bar', 'trap_bar')


def _plate_sums(plates, hi):
    """Every total a plate inventory {kg: count} can load in pairs, <= hi."""
    sums = {Decimal(0)}
    for weight, count in sorted((plates or {}).items(), key=lambda kv: -float(kv[0])):
        pair = 2 * Decimal(str(weight))
        if pair <= 0:
            continue
        sums = {s + pair * n for s in sums for n in range(int(count) // 2 + 1)
                if s + pair * n <= Decimal(str(hi))}
    return sorted(float(s) for s in sums)


@dataclass(frozen=True)
class LoadSpace:
    kind: str                      # bar | plate_machine | stack | dumbbell | other
    machine: str = None
    start_mass: float = 0.0
    plates: dict = field(default_factory=dict, compare=False)
    source: str = 'none'
    why: str = ''
    lattice: dict = field(default=None, compare=False)
    measured: tuple = ()

    def points(self, lo, hi):
        """Sorted loads in [lo, hi] this space can make."""
        lat = self.lattice
        pts = set(self.measured)
        if self.kind in ('plate_machine', 'bar') and self.plates:
            # the bar / sled mass plus every pair of plates the inventory holds:
            # a load the inventory cannot make is not a point (AHLT-152)
            pts |= {round(self.start_mass + s, 4) for s in _plate_sums(self.plates, hi)}
            if self.kind == 'bar' and not self.start_mass and lat and lat.get('step') and not lat.get('base'):
                # a bar whose own mass is not recorded (the EZ bar): the card's own step is its only grid
                step = float(lat['step'])
                pts |= {round(i * step, 4) for i in range(int(hi / step) + 1)}
        elif lat:
            pts |= {round(p, 4) for p in _lattice_points(lat, hi)}
            grid = _lattice_step(lat)
            if grid and not pts:
                base, step = grid
                n = max(0, int((hi - base) // step) + 1)
                pts |= {round(base + k * step, 4) for k in range(n)}
        return sorted(p for p in pts if lo - 1e-9 <= p <= hi + 1e-9)

    def _span(self, kg):
        return self.points(0.0, max(float(kg), self.start_mass) * 2 + 100.0)

    def above(self, kg):
        return next((p for p in self._span(kg) if p > kg + 1e-9), None)

    def raised(self, kg):
        """The load a lift that topped its rep range at `kg` opens on next (AHLT-110, AHLT-152): the
        next point above `kg` when the gym registered light plates (below the small-plate cap), so
        they serve small raises; otherwise the next total that big plates alone load; None when
        this space has no plate rule."""
        import light_load
        small_max = float(light_load.RULES['warmup']['small_plate_max_kg'])
        if any(w < small_max - 1e-9 for w in light_load._pairs(self.plates)):
            return self.above(kg)
        big = {w: c for w, c in light_load._pairs(self.plates).items() if w > small_max + 1e-9}
        for half_steps in range(1, 241):             # up to +120 kg total, 0.5 kg apart
            total = round(float(kg) + half_steps * 0.5, 4)
            if big and light_load.load_per_side(total / 2, big) is not None:
                return total
        return None

    def below(self, kg):
        return next((p for p in reversed(self._span(kg)) if p < kg - 1e-9), None)

    def snap(self, kg, mode='estimate'):
        """estimate: largest point <= kg (first point if below all); progress:
        next above; deload: next below; nearest: nearest, ties heavier."""
        if mode not in SNAP_MODES:
            raise ValueError('snap mode %r' % (mode,))
        if kg is None:
            return None
        pts = self._span(kg)
        if not pts:
            return kg
        kg = float(kg)
        if mode == 'estimate':
            return max((p for p in pts if p <= kg + 1e-9), default=pts[0])
        if mode == 'progress':
            return self.above(kg) if self.above(kg) is not None else pts[-1]
        if mode == 'deload':
            return self.below(kg) if self.below(kg) is not None else pts[0]
        return min(pts, key=lambda p: (abs(p - kg), -p))

    def lattice_snap(self, kg):
        """The card-grid snap (nearest on the resolved lattice, ties heavier) for callers that
        keep that rule (unchanged when this space has no lattice)."""
        return snap_to_lattice(kg, self.lattice)

    def lattice_points(self, top=None):
        """Points of the resolved lattice (observed / pins / stated), as a list."""
        return list(_lattice_points(self.lattice, top)) if self.lattice else []

    def lattice_step(self):
        """(base, step) of a stepped lattice, else None."""
        return _lattice_step(self.lattice) if self.lattice else None

    def ramp_from(self, work, start):
        """The coarse plate ramp above an owner-set `start` load (the rungs after `start`)."""
        import light_load
        return light_load.barbell_ramp(work, self.start_mass, self.plates, None, start=start, coarse=True)[1:]

    def ramp(self, work, reps=None):
        """Warm-up loads before `work`, from this space's start mass and plates."""
        import light_load
        if self.kind == 'plate_machine':
            rows = light_load.warmup_weights(work, None, reps, bar=self.start_mass,
                                             plates=self.plates, sled=True)
            return rows or light_load.warmup_weights(work, self.points(0.0, work) or None, reps)
        if self.kind == 'bar':
            return light_load.warmup_weights(work, None, reps, bar=self.start_mass,
                                             plates=self.plates)
        return light_load.warmup_weights(work, self.points(0.0, work) or None, reps)


# Grid arithmetic that callers used to repeat (AHLT-152 S4d): every step / rung / snap on a card's
# lattice is computed here, nowhere else.
NO_GRID_STEP_KG = 2.5   # the step a caller with no grid falls back to when it names none


def loadable_steps(lattice, weight, max_k=8):
    """Positive load steps the lattice can make from `weight`, ascending; None when it has no grid."""
    top = weight + max_k * lattice['plate_period'] if lattice and lattice.get('plate_offsets') else None
    pts = _lattice_points(lattice, top=top)
    if pts:
        return [round(p - weight, 4) for p in pts if p > weight + 1e-9][:max_k]
    grid = _lattice_step(lattice)
    if grid is None:
        return None
    out = []
    for k in range(1, max_k + 1):
        d = round(snap_to_lattice(weight + k * grid[1], lattice) - weight, 4)
        if d > 1e-9 and d not in out:
            out.append(d)
    return out


def above_on(lattice, kg):
    """The next lattice load above `kg` (stepped grids: one step up); None when none exists."""
    lattice = lattice or {}
    kg = float(kg)
    pts = (_lattice_points(lattice, top=kg + lattice['plate_period'])
           if lattice.get('plate_offsets') else _lattice_points(lattice))
    if not pts:
        step = _lattice_step(lattice)
        return kg + step[1] if step else None
    return next((p for p in sorted(pts) if p > kg + 1e-9), None)


def snap_down(lattice, value, fallback_step=NO_GRID_STEP_KG):
    """Highest lattice load <= value (never rounds up); None below the grid's base."""
    try:
        pts = _lattice_points(lattice)
        if pts:
            lower = [p for p in pts if p <= value + 1e-9]
            return max(lower) if lower else None
        grid = _lattice_step(lattice)
    except Exception:  # noqa: BLE001
        grid = None
    base, step = grid if grid is not None else (0.0, fallback_step)
    if value < base - 1e-9:
        return None
    return round(base + math.floor((value - base) / step + 1e-9) * step, 4)


def probe_between(lattice, lo, hi, fallback_step=NO_GRID_STEP_KG):
    """The settable load nearest the midpoint of (lo, hi), strictly between them, ties heavier; None if none."""
    try:
        pts = _lattice_points(lattice)
        if not pts:
            base, step = _lattice_step(lattice) or (0.0, fallback_step)
            pts = [base + k * step for k in range(0, int(hi / step) + 2)]
    except Exception:  # noqa: BLE001
        pts = [fallback_step * k for k in range(0, int(hi / fallback_step) + 2)]
    cands = [p for p in pts if lo + 1e-9 < p < hi - 1e-9]
    mid = (lo + hi) / 2.0
    return min(cands, key=lambda p: (abs(p - mid), -p)) if cands else None


def arm_lattice(slot, db_path=None, session_id=None):
    """The grid one slot loads on, for a caller that must never fail: resolve_lattice, else the card's own."""
    try:
        return resolve_lattice(slot, db_path, session_id)[0]
    except Exception:  # noqa: BLE001
        return (slot or {}).get('lattice')


def lattice_type(slot):
    """The grid kind a slot card names ('standard' bar+plates, 'even' fixed dumbbells, 'stack' pin), or None."""
    lat = (slot or {}).get('lattice')
    return lat.get('type') if isinstance(lat, dict) else None


def lift_step(slot, default=NO_GRID_STEP_KG):
    """The step a lift with no grid moves by: its own inc_override, else the caller's no-grid step setting."""
    inc = (slot or {}).get('inc_override')
    return float(inc) if inc else float(default)


def stack_points(lat, n=200):
    """The first `n` pin positions of a (base, step) stack."""
    return [round(lat[0] + k * lat[1], 4) for k in range(n)] if lat is not None else []


def grid_fns(ex, no_lattice_inc):
    """(round_fn, step_down_fn) on the slot's available increments -- "as
    today": a usable lattice snaps with snap_to_lattice (nearest, ties up);
    a machine's points grid (A5) rounds to its nearest pin and steps down to
    the next lower one; no lattice rounds to the nearest multiple of the
    slot's progression increment (inc_override, else the caller's no-lattice step)."""
    lat = ex.get('lattice')
    if lat and lat.get('plate_offsets'):
        def _down_plates(v):
            lower = [p for p in _lattice_points(lat, top=v) if p < v - 1e-9]
            return max(lower) if lower else None
        return lambda v: snap_to_lattice(v, lat), _down_plates
    pts = _lattice_points(lat)
    if pts:
        def _round_pts(v):
            return snap_to_lattice(v, lat)

        def _down_pts(v):
            lower = [p for p in pts if p < v - 1e-9]
            return max(lower) if lower else None
        return _round_pts, _down_pts
    grid = _lattice_step(lat)
    if grid is not None:
        base, step = grid

        def _round(v):
            return snap_to_lattice(v, lat)

        def _down(v):
            if v - step < base - 1e-9:
                return None
            return snap_to_lattice(v - step, lat)
        return _round, _down
    inc = ex.get('inc_override')
    if inc is None:
        inc = no_lattice_inc
    inc = float(inc)

    def _round_inc(v):
        return round(round(v / inc) * inc, 4)

    def _down_inc(v):
        nv = round(v - inc, 4)
        return nv if nv > 0 else None
    return _round_inc, _down_inc


def snap_slot(ex):
    """Snap ex['weight_kg'] onto the slot's equipment lattice (ex['lattice']).
    No lattice key = unchanged. Returns the same dict."""
    lattice = ex.get('lattice')
    if lattice and ex.get('weight_kg') is not None:
        value = ex['weight_kg']
        direction = ex.get('progression_applied')
        if (ex.get('base_source') == 'seed'
                and str(ex.get('weight_provenance') or '').startswith('reported-')
                and (ex.get('lattice_source') in ('class', 'gear') or lattice.get('derived'))
                and direction not in ('up', 'down', 'deload')):
            # A generic equipment class (including portable plate refinement)
            # cannot contradict the owner's measured load. A confirmed bar or
            # rack, an explicit card grid, and actual progression still snap.
            return ex
        pts = _lattice_points(lattice) if lattice.get('equipment') == 'dumbbell' else []
        reachable = ([p for p in pts if p >= value] if direction == 'up' else
                     [p for p in pts if p <= value] if direction in ('down', 'deload') else [])
        if reachable:
            ex['weight_kg'] = min(reachable) if direction == 'up' else max(reachable)
        else:
            ex['weight_kg'] = snap_to_lattice(value, lattice)
    return ex


def default_bar_kg(equipment='barbell'):
    """The mass of the empty free bar the gym offers by default (equipment_registry, from
    light_load_rules gym_default); the one place a bare 20 used to be written. A bar the owner
    measured is read by space(), never this offer."""
    import equipment_registry
    return float(equipment_registry.gym_default_bar(equipment)[1] or 0.0)


def _has_measured_sled(grid):
    """A sled mass counts only from a grid that names its machine."""
    return bool((grid or {}).get('machine')) and grid.get('base') is not None


def measured_sled_kg(grid):
    """The mass a plate machine's warm-ups start from: its measured sled, else 0."""
    return float(grid['base']) if _has_measured_sled(grid) else 0.0


def space(db, session_id, lift, slot=None):
    """The LoadSpace of one lift in one session (see the block above)."""
    ex = dict(slot or {}, name=lift)
    lattice, source = resolve_lattice(ex, db, session_id)
    eq = ex.get('equipment') or (_equipment_of(db, lift) if db else None)
    lat = lattice if isinstance(lattice, dict) else {}
    measured_sled = _has_measured_sled(lat)
    plate = is_plate_machine(ex, db) or bool(db and plate_loaded_machine(db, lift, ex))
    # An unread pin stack ({'type': 'stack'}, no pins read) that only the CATALOG calls plate-loaded
    # opens on its estimate grid as shipped (R-STACK-ASK-ON-SWAP-1116), on every entry route, whether
    # or not the card is marked stack_pending yet. It keeps the plates its light-pair warm-up reads.
    guessed = bool(plate and db and lat.get('type') == 'stack' and not lat.get('machine') and not _usable_grid(lat)
                   and not plate_loaded_machine(db, lift, dict(ex, stack_pending=True)))
    if plate and not guessed:
        # one kind for every path: a machine registered plate-loaded is one, smith or not (its loading
        # method beats its identity), so its next load counts every plate the gym holds, light ones included
        kind, start, why = 'plate_machine', 0.0, SLED_UNMEASURED_WHY
        if measured_sled:
            start, why = measured_sled_kg(lat), ''
    elif eq in FREE_BAR_EQUIPMENT:
        kind, why = 'bar', ''
        start = lat.get('base')
        if start is None and db:
            import equipment_registry
            start = equipment_registry.gym_default_bar(eq)[1]
        start = float(start or 0.0)
    elif eq == 'dumbbell':
        kind, start, why = 'dumbbell', 0.0, ''
    else:
        kind, start, why = ('stack' if lat else 'other'), 0.0, ''
    plates = {}
    if kind in ('plate_machine', 'bar') or guessed:
        try:
            import light_load
            plates = light_load.plate_inventory(db, session_id, lat if kind == 'bar' else None)
        except Exception:  # noqa: BLE001 -- the gym default stands
            plates = {}
    measured = ()
    if kind == 'plate_machine' and lat.get('observed'):
        measured = tuple(sorted(float(p) for p in lat.get('points') or []))
    return LoadSpace(kind=kind, machine=lat.get('machine'), start_mass=start, plates=plates,
                     source=source, why=why, lattice=lattice, measured=measured)


def rung_points(lattice, top):
    """Real positive settings of a card/machine grid up to `top`, including irregular, rack and
    plate grids (the one enumeration the warm-up producers share)."""
    points = _lattice_points(lattice, top=top)
    if not points:
        step = _lattice_step(lattice)
        if step and float(step[1]) > 0:
            base, inc = map(float, step)
            top = max(top, base + inc)
            points = [round(base + i * inc, 4)
                      for i in range(max(0, int((top - base) / inc) + 1))]
    return sorted({float(p) for p in (points or []) if math.isfinite(float(p)) and float(p) > 0})


def plate_loaded_machine(db_path, name, slot=None):
    """THE decision: is this lift a plate-loaded machine. Every warm-up path
    (the table's ramp, the every-lift fill, the flow's inferred rows, a swap,
    a restored or re-planned ramp, an owner-set load) reads it, so the plate
    rule cannot hold on one path and not on another (AHLT-109, owner
    2026-12-02: "아니 괄호에 플레이트라고 심지어돼있는데").

    Order: the registered machine's own loading method when it states one (a
    stack leg press stays a stack, whatever the catalog calls it), else the
    identity / slot's loading method on a machine, else the catalog's implement
    kind. An unregistered smith machine and a non-machine are never one. Never raises."""
    try:
        conn = _db_connect(db_path) if db_path else None
        try:
            row = conn.execute(
                "SELECT m.loading_method FROM ax_exercise e JOIN ax_machine m "
                "ON m.ulid = e.machine_ref WHERE e.exercise_name=? AND "
                "e.status='active' LIMIT 1;", (name,)).fetchone() if conn else None
        finally:
            if conn:
                conn.close()
        from exercise_identity import resolve
        slot = slot or {}
        ident = resolve(name or '', slot=slot)
        equipment = slot.get('equipment') or ident.get('equipment') or ''
        if row and row[0]:
            return row[0] == 'plate_loaded'      # as before AHLT-109: a registered smith keeps its sled ramp
        if equipment == 'smith_machine':
            return False
        if not (equipment == 'machine' or equipment.endswith('_machine')):
            return False
        method = slot.get('loading_method') or ident.get('loading_method')
        if method:
            return method == 'plate_loaded'
        if _pin_stack_slot(slot):
            # A pin stack, unread or read: no sled. The catalog's guess never
            # puts plate arithmetic over its marked estimate or its own pins.
            return False
        from exercise_catalog import plate_loaded_machine as catalog
        return bool(catalog(name))
    except Exception:  # noqa: BLE001 -- a gate miss never breaks a ramp
        return False


def _pin_stack_slot(slot):
    """The card is on a pin stack: still unread, or read from its own pins/step."""
    grid = slot.get('lattice') or {}
    return bool(slot.get('stack_pending') or (grid.get('machine') and not grid.get('observed')
                                              and (grid.get('points') or grid.get('base') == 0)))


def catalog_plate_on_pins(db_path, name, slot=None):
    """A pin stack on a lift only the CATALOG calls plate-loaded: it warms up on
    one light plate pair (snapped to read pins), never the empty machine, as
    shipped."""
    slot = slot or {}
    return _pin_stack_slot(slot) and plate_loaded_machine(
        db_path, name, dict(slot, stack_pending=False, lattice=None))


def coarse_plate_machine(db_path, name, slot=None):
    """The plate decision for the fill and inferred rows: a plate-loaded machine
    that is not a smith (a smith keeps the rows it had before AHLT-109)."""
    return plate_loaded_machine(db_path, name, slot) and not smith_machine(db_path, name, slot)


def smith_machine(db_path, name, slot=None):
    """A smith machine (registered or by identity). Its warm-ups keep the rows
    they had before AHLT-109: the sled ramp without the coarse 20 kg pair."""
    try:
        conn = _db_connect(db_path) if db_path else None
        try:
            row = conn.execute(
                "SELECT m.smith_type, m.label FROM ax_exercise e JOIN ax_machine m "
                "ON m.ulid = e.machine_ref WHERE e.exercise_name=? AND "
                "e.status='active' LIMIT 1;", (name,)).fetchone() if conn else None
        finally:
            if conn:
                conn.close()
        label = str(row[1] or '') if row else ''
        return bool((row and row[0]) or 'smith' in label.lower() or '스미스' in label
                    or 'smith' in (name or '').lower() or (slot or {}).get('equipment') == 'smith_machine')
    except Exception:  # noqa: BLE001
        return False


def plate_ramp_inputs(db, session_id, name, slot=None):
    """The plates and the sled mass a plate machine's warm-ups start from (sled 0 when unmeasured)."""
    sp = space(db, session_id, name, slot)
    return dict(plates=sp.plates, sled_kg=sp.start_mass)


def card_lattice(slot):
    """The grid a slot card carries (read-only view for callers that only forward it)."""
    return (slot or {}).get('lattice')


def attach_lattice(lattice, *slots):
    """Write one resolved lattice onto slot cards (None removes it)."""
    for slot in slots:
        if lattice:
            slot['lattice'] = lattice
        else:
            slot.pop('lattice', None)


def stored_weight(db, session_id, ex):
    """A weight program.yaml stores for a slot. It is not an estimate, so it is never snapped down.

    On a bar or plate machine with a plate inventory, a value the plates cannot make
    (older code wrote 63.75) reads as the nearest load they can, ties heavier. Every other
    stored number (pin stacks, dumbbells, an owner-reported load) is handed on as stored
    and resolves on the slot's own grid. The file is never rewritten."""
    kg = (ex or {}).get('weight_kg')
    if not db or not ex or not ex.get('name') or isinstance(kg, bool) or not isinstance(kg, (int, float)) or kg <= 0:
        return kg
    if str(ex.get('weight_provenance') or '').startswith('reported-'):
        return kg
    try:
        sp = space(db, session_id, ex['name'], ex)
        if sp.kind not in ('bar', 'plate_machine') or not sp.plates:
            return kg
        return sp.snap(kg, 'nearest')
    except Exception:  # noqa: BLE001 -- the stored number stands, never a crash
        return kg


def sled_unmeasured(db, name):
    """True when `name` is a registered plate-loaded machine whose ax_machine row
    records neither a sled (lattice base+step) nor pins. Its sled is counted
    from 0 (see space()); the flag only marks the card for the setup prompts."""
    import json
    import exercise_catalog as C
    record = C.cached_identity(name) or {}
    if not C.registered_plate_machine(name):
        return False
    conn = C._ro(db)
    if conn is None:
        return True
    try:
        row = conn.execute('SELECT lattice_base,lattice_step,available_plates FROM ax_machine WHERE ulid=?',
                           (record.get('machine_ref'),)).fetchone()
        if not row:
            return True
        try:
            plates = json.loads(row[2] or '[]')
        except (TypeError, ValueError):
            plates = []
        return not ((row[0] is not None and row[1] is not None and row[1] > 0) or plates)
    finally:
        conn.close()


def window_points(rx, slot, db_path, session_id, exercise_name, center):
    """Loadable weights around `center` for one lift: this lift's space (machine
    pins first, a plate machine's inventory sums when its sled is not measured),
    else the default increment. Never echoes `center` back as a point."""
    import live_load as LL
    rules = LL.rules()
    lo_kg = max(0.0, center * float(rules["next"]["search_low"]))
    hi_kg = max(center * float(rules["next"]["search_high"]), center + 5)
    ex = dict(slot or {})
    ex.setdefault("name", exercise_name)
    lat = None
    if ex.get("_variant"):
        # The owner picked another implement (entry_setup): the slot's own
        # grid is the wrong one. This session's machine for the lift (a
        # cable/machine variant), else the variant equipment's class grid.
        ulid = LL.session_machine(db_path, session_id, exercise_name)
        try:
            lat = machine_lattice(db_path, ulid) if ulid else None
        except Exception:  # noqa: BLE001
            lat = None
        lat = lat or ex.get("lattice")
    else:
        try:
            lat, _src = resolve_lattice(ex, db_path, session_id)
        except Exception:  # noqa: BLE001
            lat = ex.get("lattice")
    if ex.get('_variant'):
        import implement
        if implement.taxonomy_equipment(db_path, ex['_variant']) == 'dumbbell':
            lat, _ = resolve_lattice(dict(ex, name=ex['_variant'], equipment='dumbbell'), db_path, session_id)
    if not ex.get('_variant') and not (lat or {}).get('machine'):
        try:
            sp = space(db_path, session_id, exercise_name, slot)
        except Exception:  # noqa: BLE001 -- the lattice route below stands
            sp = None
        if sp is not None and sp.kind == 'plate_machine':
            pts = [p for p in sp.points(lo_kg, hi_kg) if p > 0]
            if pts:
                return pts
    pts = []
    try:
        pts = list(_lattice_points(lat, top=hi_kg) if lat and lat.get('plate_offsets')
                   else _lattice_points(lat))
    except Exception:  # noqa: BLE001
        pts = []
    if not pts:
        step = None
        try:
            step = _lattice_step(lat)
        except Exception:  # noqa: BLE001
            step = None
        if step is None:
            try:
                inc = float(rx.default_inc(exercise_name))
            except Exception:  # noqa: BLE001
                inc = 2.5
            step = (0.0, inc)
        base, st = step
        k0 = max(0, int(math.floor((lo_kg - base) / st)))
        k1 = int(math.ceil((hi_kg - base) / st)) + 1
        pts = [round(base + k * st, 4) for k in range(k0, k1 + 1)
               if base + k * st > 0]
    pts = sorted(set(p for p in pts if p > 0))
    near = [p for p in pts if lo_kg - 1e-9 <= p <= hi_kg + 1e-9]
    return near or pts


# ---- grid operations callers used to repeat (AHLT-152 S5) ----
def grid_pins(lattice, top=None):
    """The enumerable settings of a grid (pins / observed / plate sums), [] for a stepped or absent one."""
    return list(_lattice_points(lattice, top) or []) if lattice else []


def base_step(lattice):
    """(base, step) of a stepped grid, else None."""
    return _lattice_step(lattice) if lattice else None


def usable(lattice):
    return bool(lattice) and bool(_usable_grid(lattice))


def total_step(lattice):
    """(base, total-load increment) of a bar grid: the plate period of a plate-refined one."""
    if lattice and lattice.get('plate_offsets'):
        return lattice.get('base', 0), lattice['plate_period']
    return base_step(lattice)


def on_pins(kg, pins, step):
    """Whether `kg` is a setting of a stack given by its pins, else by its step."""
    if kg is None or kg <= 0:
        return False
    if pins:
        return any(abs(kg - p) < 1e-6 for p in pins)
    return abs(kg / step - round(kg / step)) < 1e-6


def grid_floor(lattice):
    """The smallest load a bar grid states (first point, else its base), as (known, kg)."""
    if lattice and lattice.get('type') == 'points':
        return True, (min(lattice['points']) if lattice.get('points') else None)
    if lattice and lattice.get('base') is not None:
        return True, float(lattice['base'])
    return False, None


def floor_on(lattice, raw):
    """Highest positive grid load <= raw (a transfer never rounds up); None when the grid has none."""
    if raw is None or not math.isfinite(raw) or raw <= 0 or not lattice:
        return None
    points = _lattice_points(lattice)
    if points:
        return max((p for p in points if 0 < p <= raw + 1e-9), default=None)
    step = _lattice_step(lattice)
    if step:
        base, inc = step
        kg = base + math.floor((raw - base) / inc + 1e-9) * inc
        return round(kg, 4) if kg >= base and kg > 0 else None
    return None


def estimate_under(lattice, raw):
    """A derived estimate on the lift's grid: the largest load <= raw (never rounded up), None when the
    grid has none that low. No grid: the no-grid step below."""
    if lattice is None:
        return snap_down(None, raw)
    if is_default_dumbbell_lattice(lattice):
        return max((p for p in venue_dumbbell_points(DUMBBELL_DEFAULT_POINTS) if p <= raw + 1e-9), default=None)
    if _lattice_points(lattice, raw) or _lattice_step(lattice):
        return snap_down(lattice, raw)
    return raw   # an unknown grid type: leave the value alone


def lighter_on(lattice, candidate, current, bar_floor=None):
    """The load of a deliberately lighter opening: `candidate` floored on the card grid, else `current`
    (no grid, below the grid or below the bar: use reps instead of inventing a plate or pin)."""
    if lattice and lattice.get('type') == 'points':
        points = [float(p) for p in lattice.get('points', []) if float(p) <= candidate]
        return max(points) if points else current
    if not lattice or lattice.get('type', 'standard') not in ('standard', 'even', 'stack'):
        return current
    base = float(lattice.get('base') or 0)
    step = float(lattice.get('step') or (2.0 if lattice.get('type') == 'even' else NO_GRID_STEP_KG))
    known = (lattice.get('type') != 'stack' or
             (lattice.get('base') is not None and lattice.get('step')))
    out = (base + math.floor((candidate - base) / step) * step
           if known and step > 0 and candidate >= base else current)
    if bar_floor is not None and out < bar_floor:
        return current
    return out


def flow_points(entry, bar, center, gaps):
    """The loads the session keyboard offers for a bar / stack flow entry (`bar`: it is a barbell)."""
    lattice = entry.get('lattice') or {}
    step = float(entry.get('step') or (5.0 if bar else NO_GRID_STEP_KG))
    base = float(entry.get('base', default_bar_kg() if bar else 0))
    top = max(float(entry.get('kg') or 0) * 2, float(center or 0) + 2 * step, 200.0)
    if lattice.get('type') == 'points' or lattice.get('plate_offsets'):
        lattice = dict(lattice, gaps=list(gaps) + list(lattice.get('gaps') or []))
        return _lattice_points(lattice, top=top) if lattice.get('plate_offsets') else _lattice_points(lattice)
    return [round(base + step * k, 4) for k in range(int((top - base) // step) + 1)
            if base + step * k > 0]


def machine_row_lattice(mac):
    """The grid an ax_machine row measured (lattice_base + lattice_step), else None."""
    if mac is None:
        return None
    base, step = mac["lattice_base"], mac["lattice_step"]
    if base is None or step is None:
        return None
    return {"type": "stack", "base": float(base), "step": float(step)}


def machine_row_plates(mac):
    """The plate list an ax_machine row records, else None."""
    if mac is None or not mac["available_plates"]:
        return None
    import json
    try:
        return json.loads(mac["available_plates"])
    except Exception:  # noqa: BLE001
        return None


def rule_lattice(param, exercise_name, step_type):
    """A lattice_round rule's freeweight_grid entry for one lift, as a grid, else None. coarse_step
    serves warm-up / ramp sets; working_step (the owner's light plates) only working sets."""
    grids = param.get("freeweight_grid") if isinstance(param, dict) else None
    g = grids.get(exercise_name) if isinstance(grids, dict) else None
    if not isinstance(g, dict):
        return None
    working = g.get("working_step")
    step = working if working is not None and step_type == "working" else g.get("coarse_step")
    if step is None:
        return None
    return {"type": g.get("type", "standard"), "base": float(g.get("base", 0.0)), "step": float(step)}


def rule_ramp_points(lattice, top):
    """The settings a warm-up may use on a rule / rack grid up to `top`, else None."""
    if not lattice:
        return None
    if lattice.get('type') == 'points':
        return lattice['points']
    if lattice.get('type') == 'even':
        if lattice.get('base') == 0 and lattice.get('step') == 2:
            return venue_dumbbell_points()
    elif not lattice.get('step'):
        return None
    base, inc = lattice.get('base', 0), lattice['step']
    return [base + i * inc for i in range(int(top / inc) + 1)]


def project_plates(target, available_plates, loading_side="per_side", bar_kg=None):
    """Round `target` onto a plate combination of a gym-scoped plate list: (realized, detail).
    per_side: plates on both ends of the bar (the gym default bar unless named); else plates count once.
    Greedy descending fill."""
    plates = sorted([float(p) for p in (available_plates or [])], reverse=True)
    if target is None:
        return None, None
    if not plates:
        return round(float(target), 4), {"note": "no_plates", "target": target}
    per_side = str(loading_side) == "per_side"
    if per_side and bar_kg is None:
        bar_kg = default_bar_kg()
    remaining = max(0.0, (float(target) - bar_kg) / 2.0) if per_side else max(0.0, float(target))
    used = []
    for p in plates:
        while remaining + 1e-9 >= p:
            used.append(p)
            remaining -= p
    realized = bar_kg + 2.0 * sum(used) if per_side else sum(used)
    detail = {"loading_side": loading_side, "bar_kg": bar_kg if per_side else None,
              "plates_per_side" if per_side else "plates": sorted(used, reverse=True),
              "target": float(target)}
    return round(realized, 4), detail


def machine_stack(db_path, ulid):
    """(stated pin points, (base, step) | None) of an ax_machine row."""
    import json
    try:
        c = _db_connect(db_path)
        try:
            row = c.execute("SELECT available_plates, lattice_base, lattice_step FROM "
                            "ax_machine WHERE ulid = ?", (ulid,)).fetchone()
        finally:
            c.close()
    except sqlite3.Error:
        return [], None
    if not row:
        return [], None
    try:
        pts = sorted(set(float(x) for x in json.loads(row[0] or "[]")))
    except (TypeError, ValueError):
        pts = []
    return pts, ((float(row[1]), float(row[2])) if row[1] is not None and row[2] is not None else None)


# ax_machine.loading_method -> grid type; 'assisted' is a pin stack read the other way round.
_MACHINE_LOADING_TO_GRID_TYPE = {"plate_loaded": "standard", "even": "even",
                                 "stack": "stack", "assisted": "stack"}


def backing_machine_grid(db_path, exercise_name):
    """The measured grid of the machine an exercise is bound to, else None (an unmeasured grid is a
    data gap, never a number to guess)."""
    try:
        conn = _db_connect(db_path)
        try:
            row = conn.execute(
                "SELECT m.loading_method, m.lattice_base, m.lattice_step "
                "FROM ax_exercise e JOIN ax_machine m ON m.ulid = e.machine_ref "
                "WHERE e.exercise_name=? AND e.status='active' LIMIT 1;",
                (exercise_name,)).fetchone()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return None
    if not row:
        return None
    loading, base, step = row
    gtype = _MACHINE_LOADING_TO_GRID_TYPE.get(loading)
    if gtype is None or base is None or step is None or step <= 0:
        return None
    return {"type": gtype, "base": float(base), "step": float(step)}


def facts_grid(facts, resolved):
    """A drill's grid: the gym's recorded one, else `resolved`, else the recorded base + step."""
    grid = facts.get('lattice') or resolved
    if not grid and facts.get('lattice_step'):
        grid = dict(type='stack', base=facts.get('lattice_base', 0), step=facts['lattice_step'])
    return grid


def facts_bar_mass(facts, grid, default):
    """The empty bar of a barbell drill: the recorded base, else a standard grid's base, else `default`."""
    if facts.get('lattice_base') is not None:
        return float(facts['lattice_base'])
    if grid and grid.get('type') == 'standard':
        return float(grid.get('base', default))
    return default


# ---- the last callers' arithmetic (AHLT-152 S5b). Callers pass their own data and offers in. ----
def round_down_to_step(value, step):
    """Round value DOWN to the nearest multiple of step."""
    return math.floor(value / step) * step


def step_multiples(step, count):
    """The first `count` positive multiples of `step`."""
    return [round(k * step, 4) for k in range(1, count + 1)]


def step_neighbours(kg, step):
    """[lighter, heavier] one step either side of `kg`, positive ones only."""
    return [w for w in (kg - step, kg + step) if w > 0]


def range_points(lo, hi, step, limit=400):
    """lo, lo+step ... up to `hi`: the pins a stated stack range names."""
    out, k = [], 0
    while lo + k * step <= hi + 1e-9 and k < limit:
        out.append(round(lo + k * step, 4))
        k += 1
    return out


def nearest_point(kg, points, ties='heavier'):
    """The point nearest `kg`; a tie goes to the heavier one, 'lighter', or the
    first listed (None)."""
    if ties is None:
        return min(points, key=lambda p: abs(p - kg))
    sign = -1 if ties == 'heavier' else 1
    return min(points, key=lambda p: (abs(p - kg), sign * p))


def nearest_beside(kg, points, prefer='lower'):
    """The setting nearest `kg` that is not `kg` itself, from the preferred side
    when it has one; None when there is no other positive setting."""
    pts = sorted(set(float(p) for p in points if p > 0 and p != kg))
    if not pts:
        return None
    lower = [p for p in pts if p < kg]
    higher = [p for p in pts if p > kg]
    if prefer == "lower" and lower:
        return lower[-1]
    if prefer == "higher" and higher:
        return higher[0]
    return nearest_point(kg, pts, 'lighter')


def nearest_pin(value, pins=None, step=None):
    """The stack's own number nearest `value` (same unit): of its pins, else of
    its step's positive multiples; a tie goes up."""
    if pins:
        return nearest_point(value, pins)
    return max(1, int(value / step + 0.5)) * step


def stack_head(points=None, base=None, step=None, count=4):
    """(first `count` numbers of a stack, its top number when more exist) from its
    pins; a stack known by base + step has no known top."""
    if points:
        return points[:count], points[-1] if len(points) > count else None
    return [(base or step) + step * i for i in range(count)], None


# Barbell warm-up ladder: bar + one uniform per-side plate per rung.
BAR_RAMP_TARGET_INTS = 2     # bar + 2 intermediates + working
BAR_RAMP_MIN_INTS = 1
BAR_RAMP_MAX_INTS = 3
BAR_RAMP_FINAL_TIGHT_FRAC = 0.15   # heavy final-approach cap


def bar_ramp_rungs(working, step_plate, bar):
    """bar + 2*step_plate*k (k=1,2,...) strictly below `working`, ascending."""
    out, k = [], 1
    while True:
        w = bar + 2.0 * step_plate * k
        if w >= working - 1e-9:
            return out
        out.append(round(w, 4))
        k += 1


def pick_bar_ramp(working, bar, step_plates, heavy=False):
    """(step plate, rungs) whose rung count is closest to the target, ties to the
    larger plate (`step_plates` descending). `heavy`: a final jump inside the cap
    leads. (None, []) when no plate gives an in-range count."""
    cands = []
    for p in step_plates:
        ints = bar_ramp_rungs(working, p, bar)
        n = len(ints)
        if BAR_RAMP_MIN_INTS <= n <= BAR_RAMP_MAX_INTS:
            tight = 0 if (working and (working - ints[-1]) <=
                          working * BAR_RAMP_FINAL_TIGHT_FRAC + 1e-9) else 1
            dist = abs(n - BAR_RAMP_TARGET_INTS)
            cands.append(((tight, dist) if heavy else (dist,), p, ints))
    if not cands:
        return None, []
    best = min(cands, key=lambda c: c[0])
    return best[1], best[2]


# Stack / dumbbell ladder shape: no unloaded start, one clean unit per rung.
STACK_RAMP_UNITS = (20.0, 15.0, 10.0, 5.0, 2.5)   # clean load steps, desc
STACK_RAMP_MIN_KG = 5.0        # never ramp a load this light
STACK_RAMP_FLOOR_FRAC = 0.45   # first rung is about this fraction of working


def stack_ramp_rungs(working):
    """Ascending rungs below `working`, unsnapped (the caller gates them on the
    lift's own grid). Equal rung-count distance: the fuller ladder wins."""
    if working is None or working <= STACK_RAMP_MIN_KG:
        return []
    floor = working * STACK_RAMP_FLOOR_FRAC
    best = None
    for unit in STACK_RAMP_UNITS:
        rungs, k = [], 1
        while True:
            w = working - unit * k
            if w <= floor + 1e-9:
                break
            rungs.append(round(w, 4))
            k += 1
        n = len(rungs)
        if BAR_RAMP_MIN_INTS <= n <= BAR_RAMP_MAX_INTS:
            key = (abs(n - BAR_RAMP_TARGET_INTS), -n)
            if best is None or key < best[0]:
                best = (key, list(reversed(rungs)))
    if best is None:
        smallest = STACK_RAMP_UNITS[-1]
        snapped = round(floor / smallest) * smallest
        if STACK_RAMP_MIN_KG - 1e-9 < snapped < working - 1e-9:
            return [round(snapped, 4)]
        return []
    return best[1]
