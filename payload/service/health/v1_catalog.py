"""Exact v1 movement admission; source definitions remain available for audit."""
import json
from pathlib import Path

MISSING_V1 = (
    'ankle_mobility', 'back_squat', 'bicep_curl', 'bike', 'bird_dog',
    'cable_crunch', 'cable_external_rotation', 'cable_lateral_raise', 'cat_cow', 'chinup', 'deadlift',
    'doorway_pec_stretch', 'dumbbell_halo', 'glute_bridge',
    'hip_adduction_machine', 'hip_flexor_stretch', 'hip_knee_mobility',
    'incline_dumbbell_press', 'leg_curl', 'leg_raise', 'leg_swing',
    'seated_calf_raise', 'shoulder_circles', 'stepmill', 'stretch_calves',
    'stretch_chest', 'stretch_lats', 'stretch_quads', 'stretch_triceps',
    'thoracic_rotation', 'worlds_greatest_stretch')
# Existing v1 seed identities (exercise_movement_grip), not nearby variants.
LIFTS = {
    'back_squat': ('squat', 'compound'),
    'bicep_curl': ('curl', 'isolation'),
    'cable_crunch': ('crunch', 'core'),
    'cable_lateral_raise': ('lateral_raise', 'isolation'),
    'chinup': ('pull_compound', 'compound'),
    'deadlift': ('hip_hinge_deadlift', 'compound'),
    'incline_dumbbell_press': ('incline_press', 'compound'),
    'leg_curl': ('leg_curl', 'isolation'),
    'leg_raise': ('leg_raise', 'core'),
    'seated_calf_raise': ('calf_raise', 'isolation'),
}


def definitions(here=None):
    here = Path(here or Path(__file__).parent)
    semantics = json.loads((here/'movement_semantics.json').read_text())['movements']
    prep = json.loads((here/'prep_cues.json').read_text())['drills']
    cues = json.loads((here/'movement_cues.json').read_text())['movements']
    import movement_catalog as mc
    return {name: dict(equipment=(semantics[name]['equipment'] if name in semantics else name),
                      semantics=semantics.get(name), prep_cues=prep.get(name),
                      movement_cues=cues.get(name), movement_catalog=mc.MOVEMENTS.get(name),
                      cardio_catalog=mc.CARDIO_CATALOG.get(name)) for name in MISSING_V1}


def supplement(rows, semantics):
    """Add only the 30 reviewed gaps, retaining v1's implement semantics."""
    import movement_catalog as mc
    result = dict(rows)
    for name in MISSING_V1:
        if name in result:
            continue
        if name in mc.CARDIO_CATALOG:
            semantics[name] = dict(equipment='other', implement_count=0,
                grip='not_applicable', laterality='bilateral', machine_compatibility=[])
            movement, rep_class = 'cardio', 'isolation'
            equipment = name  # preserve bike versus stepmill in the source definition
        else:
            equipment = semantics[name]['equipment']
            movement, rep_class = (LIFTS[name] if name in LIFTS else
                                   (mc.MOVEMENTS[name]['category'], 'isolation'))
        result[name] = dict(movement=movement, equipment=equipment, rep_class=rep_class)
    return result
