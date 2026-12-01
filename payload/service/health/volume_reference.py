"""Existing coarse-muscle weekly evidence bands, shared without engine imports.

Values are the original rx-calc anchors; inference provenance lives in receipts.
"""
GROUP_MUSCLE_BANDS = {
    'chest':      (8, 12, 22),
    'back':       (10, 14, 25),
    'shoulders':  (8, 16, 26),
    'quads':      (8, 12, 20),
    'hamstrings': (6, 10, 20),
    'glutes':     (0, 4, 16),
    'triceps':    (6, 10, 18),
    'biceps':     (8, 14, 26),
    'calves':     (8, 12, 20),
}

# Original rx-calc default for optional muscles without a group-specific band.
MINOR_BAND = (4, 8, 14)

# Muscles that count as stimulus (display, heatmap, reports) but never get a
# weekly floor band. Restores the 0.38.7 floor policy after the hammer-curl
# taxonomy made them primary roles (owner 2026-11-13: card label/roles only).
# back_erectors: same policy: no weekly floor.
NO_FLOOR_MUSCLES = frozenset({'brachialis', 'brachioradialis', 'back_erectors'})
