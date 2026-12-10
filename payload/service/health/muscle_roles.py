"""Pack-owned corrections to the muscle roles an instance DB carries.

The kit DB's exercise_muscle_map is seeded or agent-authored per user, so a
wrong row there outlives any pack fix. These overrides (rules data
`muscle_role_overrides`) apply on every read that feeds planning and the
weekly audit, without touching the user's DB:
  set: replace the primary/secondary lists of the lift;
  add_secondary: add a muscle at secondary credit when it has no role yet.
Stabilizer rows are kept.
"""
import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _overrides():
    rules = json.loads(Path(__file__).with_name('compose_rank_rules.json').read_text())
    return rules.get('muscle_role_overrides') or {}


def apply(roles_by_name):
    """roles_by_name: {exercise: [(muscle, role), ...]}; returns a corrected copy."""
    out = {name: list(roles) for name, roles in roles_by_name.items()}
    for name, spec in _overrides().items():
        if name.startswith('_') or name not in out:
            continue
        roles = out[name]
        if 'set' in spec:
            keep = [(m, r) for m, r in roles if r not in ('primary', 'secondary')]
            roles = ([(m, 'primary') for m in spec['set'].get('primary', ())]
                     + [(m, 'secondary') for m in spec['set'].get('secondary', ())] + keep)
        for muscle in spec.get('add_secondary', ()):
            if all(m != muscle for m, _ in roles):
                roles.append((muscle, 'secondary'))
        out[name] = roles
    return out
