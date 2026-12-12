"""Capacity-preserving repetition targets from observed load, reps and RIR."""
import math


def button_window(selected):
    """Owner 2026-11-11: five consecutive counts centered on the selection."""
    start = max(int(selected) - 2, 1)
    return list(range(start, start + 5))


def within_session(reps, rir, target_rir):
    """Keep the load and adjust reps only to the nearest RIR band boundary."""
    reps = int(reps)
    if rir is None:
        return reps
    band = target_rir or [0]
    lo, hi = int(band[0]), int(band[-1])
    rir = int(rir)
    reserve = min(hi, max(lo, rir))
    return max(1, reps + rir - reserve)


def at_load(previous_load, reps, rir, new_load, reserve):
    if previous_load <= 0 or new_load <= 0:
        return None
    capacity = previous_load * (1 + (int(reps) + int(rir or 0)) / 30.0)
    target = max(1, int(math.floor(30 * (capacity / new_load - 1) - reserve + 1e-9)))
    if abs(previous_load - new_load) < 1e-6 and int(rir or 0) >= reserve:
        target = max(int(reps), target)
    return target


def band(slot, fallback=None):
    """The served band: an accepted owner choice supersedes the plan band."""
    return ((slot or {}).get('owner_rep_range')
            or (slot or {}).get('rep_range')
            # Older added lifts kept their prescribed band only in the
            # increase decision. Capacity projections are not a rep band.
            or ((slot or {}).get('increase_guard') or {}).get('band')
            or [fallback, fallback])


def clamp(slot, reps):
    """Bound a working prescription; actual logged reps are never rewritten."""
    rr = band(slot)
    if rr[0] is None or reps is None:
        return reps
    return max(int(rr[0]), min(int(rr[-1]), int(reps)))


def adaptation(slot, seq):
    adj = slot.get('preparation_adaptation') or {}
    return adj if seq in adj.get('set_seqs', []) and adj.get('target_reps') is not None else {}


def for_set(slot, seq):
    """A numbered preparation prescription has its own repetition target.

    Keep the program band intact for the other sets and future sessions.
    An accepted owner band still takes precedence over a code adaptation.
    """
    adj = adaptation(slot, seq)
    if adj:
        reps = int(adj['target_reps'])
        return dict(slot, rep_range=[reps, reps])
    return slot
