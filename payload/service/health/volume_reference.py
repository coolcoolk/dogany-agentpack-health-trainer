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
