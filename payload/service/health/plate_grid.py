"""Finite carried plate pairs added to an existing repeating barbell grid."""
from decimal import Decimal
import math


def refine(lattice, inventory):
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


def points(lattice, top):
    base = float(lattice.get('base', 0))
    period = lattice['plate_period']
    return sorted({round(base + period * k + offset, 4)
                   for offset in lattice['plate_offsets']
                   for k in range(max(0, math.floor((top - base - offset + 1e-9) / period) + 1))})


def snap(value, lattice):
    pts = points(lattice, max(value, lattice.get('base', 0)) + lattice['plate_period'])
    return min(pts, key=lambda p: (abs(p - value), -p))
