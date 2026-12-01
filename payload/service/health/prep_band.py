"""Catalogued band alternatives for the existing preparation slots.

Composition stores both doses, including when gear is still unknown. Serving
selects against current scoped facts, so later inventory answers need no plan
rebuild. The same annotation upgrades older plans on a copy, never on disk.
No benefit scores, extra drill slots or equipment questions are introduced.
"""
import copy
import re


# Preserve the purpose of each slot: scapular/cuff work, posterolateral hip
# activation, hip hinge practice, or a stretch of the same muscle group.
ALTERNATIVES = {
    'wall_slide': (('thera_band', 'band_pull_apart'),
                   ('loop_band', 'loop_band_external_rotation')),
    'shoulder_circles': (('thera_band', 'band_external_rotation'),
                         ('loop_band', 'loop_band_external_rotation')),
    'glute_bridge': (('loop_band', 'loop_band_clamshell'),
                     ('thera_band', 'band_glute_bridge')),
    'bodyweight_good_morning': (('thera_band', 'band_good_morning'),),
    'hip_hinge_drill': (('thera_band', 'band_good_morning'),),
    'stretch_triceps': (('thera_band', 'band_assisted_triceps_stretch'),),
    'stretch_calves': (('thera_band', 'band_assisted_calf_stretch'),),
    'stretch_hamstrings': (('thera_band', 'band_assisted_hamstring_stretch'),),
}


def prescription(code):
    from movement_catalog import MOVEMENTS
    dose = MOVEMENTS[code]['dose']
    amount = int(re.search(r'\d+', dose)[0])
    if '\ucd08' in dose:
        return dict(code=code, target_reps=1, target_unit='hold_sets', hold_sec=amount)
    return dict(code=code, target_reps=amount,
                target_unit='per_side' if '\uc88c\uc6b0' in dose else 'reps')


def catalog_row(code):
    from movement_catalog import MOVEMENTS
    row = MOVEMENTS[code]
    out = dict(name=code, display=row['ko'], zone='mat',
               load=row['equipment'], howto=row['how'])
    if row['category'] == 'stretch':
        out['timing'] = 'cooldown'
    return out


def allowed_choice(base, target, benefits):
    """An explicit preference for the saved drill wins over tool variety."""
    from movement_catalog import MOVEMENTS
    from prep_selection import avoided
    return not any(n['drill'] == base and n['stance'] == 'prefer'
                   for n in benefits.get('notes', ())) and not avoided(
                       benefits, target, MOVEMENTS.get(target, {}).get('areas', ()))


def annotate(prep):
    """Pre-build alternatives without changing the no-band prescription.

    Explicit additions, swap/session prescriptions and owner cue overrides
    keep their identity. Already-declared variants remain authoritative.
    """
    from movement_catalog import MOVEMENTS
    from exercise_warehouse import prep_benefits_view
    out = copy.deepcopy(prep)
    catalog = out.get('drills') or {}
    benefits = prep_benefits_view()
    for blocks in (out.get('days') or {}).values():
        if not isinstance(blocks, dict):
            continue
        for block in ('prep', 'cooldown'):
            items = blocks.get(block) or []
            codes = {d.get('code') for d in items if isinstance(d, dict)}
            for item in items:
                if not isinstance(item, dict):
                    continue
                code = item.get('code')
                if (code not in ALTERNATIVES or 'gear_variant' in item
                        or item.get('owner_added') or item.get('_session_seqs')
                        or item.get('gear_override')):
                    continue
                # Prefer the existing scapular slot to replacing a mobility
                # slot as well. Leave the rest of the shoulder sequence alone.
                if code == 'shoulder_circles' and 'wall_slide' in codes:
                    continue
                definition = catalog.get(code) or {}
                movement = MOVEMENTS[code]
                if definition.get('owner_added') or any(
                        field in item or field in definition for field in ('cue', 'steps', 'fault')):
                    continue
                if any(definition.get(field, expected) != expected
                       for field, expected in (('howto', movement['how']), ('display', movement['ko']))):
                    continue
                options = []
                for tool, target in ALTERNATIVES[code]:
                    if target in codes or not allowed_choice(code, target, benefits):
                        continue
                    catalog.setdefault(target, catalog_row(target))
                    options.append(dict(tool=tool, with_tool=prescription(target)))
                if options:
                    item['gear_variant'] = dict(options[0], source='catalog_band')
                    if len(options) > 1:
                        item['gear_variant']['alternatives'] = options[1:]
    if catalog:
        out['drills'] = catalog
    return out
