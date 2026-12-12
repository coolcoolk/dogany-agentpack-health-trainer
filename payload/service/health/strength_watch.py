"""Owner's strength-watch correction; raw active energy stays in provenance.

Watch measurements and the MET estimate fallback share this factor. Cardio
keeps its own values. The stamp makes repeated closeouts idempotent.
"""
import math
import re

FACTOR = 0.5
RAW = "strength-watch-active-kcal:"
SCALE = "strength-watch-factor:%s" % format(FACTOR, ".15g")


def corrected(raw):
    value = float(raw)
    if not math.isfinite(value) or value < 0:
        raise ValueError("watch active kcal must be finite and nonnegative")
    return value * FACTOR


def provenance(note, raw):
    corrected(raw)  # validate before writing
    words = [w for w in (note or "").split()
             if not w.startswith((RAW, "strength-watch-factor:"))]
    return " ".join(words + [RAW + format(float(raw), ".15g"), SCALE])


def normalize_recorded(kcal, note):
    """Correct an older raw watch row once, or preserve its corrected value."""
    match = re.search(r"(?:^|\s)" + re.escape(RAW) + r"(\S+)", note or "")
    if match and SCALE in (note or "").split():
        try:
            if math.isclose(float(kcal), corrected(match[1])):
                return kcal, note
        except ValueError:
            pass
    return corrected(kcal), provenance(note, kcal)
