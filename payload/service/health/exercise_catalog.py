#!/usr/bin/env python3
# exercise_catalog.py -- the reviewed source of the 2026-09-26 taxonomy
# expansion, and the one place a lift's STABILIZER roles live today.
#
# WHY THIS FILE EXISTS
#   The planner (program-plan) only offers lifts that carry a muscle map (E9:
#   a map is never invented at runtime). The shipped seed had no bench press,
#   leg press, push-up, plank or lunge, so none of them could ever be planned.
#   Adding them is pack product knowledge, so it is written ONCE, here, as a
#   full creation-gate record, and the seed block in health_taxonomy_seed.sql
#   is GENERATED from it (`exercise_catalog.py --emit-sql`). A test holds the
#   two byte-identical, so the seed cannot drift from this table.
#
# THE CREATION GATE (worklog 2026-09-26-muscle-fatigue-function-tracking,
# owner 11:05 "종목 생성 시 세부 근육 연결 필수"): every lift carries
#   movement + equipment (+grip)   -> exercise_movement_grip
#   pattern                        -> exercise_pattern (substitution by pattern)
#   muscles {muscle: role}         -> exercise_muscle_map (primary|secondary)
#   subregions [(node, w, grade)]  -> exercise_subregion_map
#   stabilizers (node, ...)        -> HERE ONLY (see below); () = none, stated
#   fatigue high|med|low           -> exercise_fatigue_cost
#   rep_class compound|isolation|hold|core -> what program-plan's dose() must
#                                     derive from the rows above (tested)
#
# WHY STABILIZERS ARE NOT A SEED ROW YET
#   exercise_muscle_map.role is CHECK(primary|secondary) in the kit DDL, and a
#   stabilizer there would earn volume credit (rx-calc actual_sets). The spec
#   (muscle-fatigue-spec A2.4) puts them in ax_tag(tag_group='stabilizes') +
#   ax_exercise_tag -- but that tag hangs off an ax_exercise row, which a
#   machine/cable lift cannot have until ax-jit registers its machine. So the
#   roles are recorded here, for every lift in the shipped taxonomy, and the
#   spec's P1 tag seed materialises them. Nodes are restricted to muscle_node
#   rows that exist today (rotator_cuff / obliques are P1 node additions).
#
# SUBREGION RULE (same as the moved rows): per coarse muscle the subregion
#   weights sum to the role credit (primary 1.0, secondary 0.5). An extra
#   'functional' node (adductors on a squat) mirrors the existing rows.
#   Back is split trapezius (back_upper) / latissimus (back_lats) / erector
#   (back_erectors); a vertical pull or a supported row carries NO erector
#   share (worklog 11:25: the lat-pulldown erector mapping was an error).
#   Splits with no measured bias are 'even' -- no weight here is a new claim.
#
# stdlib only. Imported by tests; run directly to print the seed block.

from functools import lru_cache

import sys

# Shared by the G19 RIR floor and optional activation routing.
FREEWEIGHT_COMPOUND_EQUIPMENT = ("barbell", "dumbbell", "ez_bar", "t_bar",
                                "bodyweight_assist")
COMPOUND_EXEMPT_PATTERNS = ("isolation", "core")

# Movements whose work is a HOLD (seconds), not reps. ax_exercise cannot carry
# them without a hold_sec number nobody measured, so they get no seeded
# ax_exercise row and program-plan asks their amount (field move).
# ax_engine.HOLD_MOVEMENTS mirrors this tuple (a test keeps them equal).
HOLD_MOVEMENTS = ("plank", "wall_sit")

ROLE_CREDIT = {"primary": 1.0, "secondary": 0.5}

# Qualitative planning credit, not set/EMG fractions or therapeutic claims.
# Back's persisted taxonomy is coarse (back_upper); keep scapular actions
# distinct so a shrug cannot stand in for retraction or upward rotation.
# Basis: warehouse 066/074; explicit established movement identities.
PLANNING_STIMULUS = {
    'barbell_shrug': ('upper_trap_elevation',),
    'trap_bar_shrug': ('upper_trap_elevation',),
    'barbell_row': ('mid_trap_retraction',),
    'barbell_seal_row': ('mid_trap_retraction',),
    'pendlay_row': ('mid_trap_retraction',),
    'chest_supported_t_bar_row': ('mid_trap_retraction',),
    'inverted_row': ('mid_trap_retraction',),
    'seated_machine_row': ('mid_trap_retraction',),
    'single_arm_kettlebell_row': ('mid_trap_retraction',),
    'underhand_barbell_row': ('mid_trap_retraction',),
    'chest_supported_dumbbell_row': ('mid_trap_retraction',),
    'seated_cable_row': ('mid_trap_retraction',),
    'single_arm_cable_row': ('mid_trap_retraction',),
    'dumbbell_row': ('mid_trap_retraction',),
    'wall_slide': ('lower_trap_upward_rotation',),
    'bird_dog': ('diagonal',),
    'dead_bug': ('diagonal',),
    'bear_crawl': ('diagonal',),
    'turkish_get_up': ('diagonal',),
    'rotational_medicine_ball_throw': ('diagonal',),
}


def planning_roles(roles, pattern):
    """Core/anti-rotation shoulder support is stabilization, not upper work.

    Keep it available to load/fatigue screening, without creating a shoulder
    training day, volume credit or shoulder prep (owner 2026-11-08).
    """
    upper = {'shoulders', 'chest', 'back', 'back_upper', 'back_lats',
             'back_erectors', 'biceps', 'triceps', 'forearms'}
    return [(muscle, 'stabilizer' if muscle in upper
             and role == 'secondary' and pattern in ('core', 'anti_rotation')
             else role) for muscle, role in roles]

CHEST3 = (("chest_lower", 0.33, "even"), ("chest_mid", 0.33, "even"),
          ("chest_upper", 0.34, "even"))
TRI_HALF = (("triceps_lat_med", 0.25, "even"), ("triceps_long", 0.25, "even"))
TRI_FULL = (("triceps_lat_med", 0.5, "even"), ("triceps_long", 0.5, "even"))
BI_HALF = (("biceps_distal", 0.25, "even"), ("biceps_prox", 0.25, "even"))
BI_FULL = (("biceps_distal", 0.5, "even"), ("biceps_prox", 0.5, "even"))
FOREARM_HALF = (("brachioradialis", 0.25, "even"),
                ("forearm_flexors", 0.25, "even"))
BACK_NO_ERECTOR = (("back_lats", 0.5, "even"), ("back_upper", 0.5, "even"))
GLUTE_HALF = (("glute_max", 0.25, "even"), ("glute_med", 0.25, "even"))
GLUTE_FULL = (("glute_max", 0.5, "even"), ("glute_med", 0.5, "even"))
QUADS = (("quads", 1.0, "group"),)
HAMS_FULL = (("hamstrings", 1.0, "group"),)
HAMS_HALF = (("hamstrings", 0.5, "group"),)
ADDUCTORS = (("adductors", 0.5, "functional"),)
ABS = (("abs", 1.0, "group"),)
# kit_life 056 D5 sub-node shares (literature estimates, grade 'C'), used only
# by the two CLOSE_GAPS lifts the migration rewrites by name, so a fresh seed
# lands exactly where a migrated DB does. Same credit as the group row they
# replace (quads 1.0 / calves 1.0); only the split is new.
QUADS_SQUAT = (("rect_fem", 0.15, "C"), ("vast_lat", 0.45, "C"),
               ("vast_med", 0.40, "C"))
CALF_SEATED = (("calf_gastroc", 0.15, "C"), ("calf_soleus", 0.85, "C"))

# New variation splits use existing detailed nodes and neutral accounting
# shares, not measured activation ratios. Sources describe the movement family
# and form in movement_catalog.py; 'even' makes that evidence limit explicit.
QUADS_EVEN = (("rect_fem", 0.34, "even"), ("vast_lat", 0.33, "even"),
              ("vast_med", 0.33, "even"))
HAMS_EVEN = (("hams_lateral", 0.5, "even"), ("hams_medial", 0.5, "even"))
CALVES_EVEN = (("calf_gastroc", 0.5, "even"), ("calf_soleus", 0.5, "even"))


def _ex(movement, equipment, pattern, muscles, subregions, stabilizers,
        fatigue, rep_class, grip=None, unilateral=False, tempo=None):
    return {"movement": movement, "equipment": equipment, "grip": grip,
            "pattern": pattern, "muscles": dict(muscles),
            "subregions": tuple(subregions), "stabilizers": tuple(stabilizers),
            "fatigue": fatigue, "rep_class": rep_class,
            "unilateral": unilateral, "tempo": tempo}


PRESS = {"chest": "primary", "triceps": "secondary", "shoulders": "secondary"}
PRESS_SUB = CHEST3 + (("front_delt", 0.5, "functional"),) + TRI_HALF

# New rows. Movement names are chosen so muscle-preset --validate still
# reconstructs every map from movement_muscle_base (+ grip delta) exactly.
CATALOG = {
    # chest -- flat press (barbell / dumbbell / bodyweight), fly, dip
    "bench_press": _ex("flat_press", "barbell", "horizontal_push", PRESS,
                       PRESS_SUB, ("back_upper", "back_lats", "forearms"),
                       "high", "compound", grip="pronated"),
    "dumbbell_bench_press": _ex("flat_press", "dumbbell", "horizontal_push",
                                PRESS, PRESS_SUB, ("back_upper", "forearms"),
                                "med", "compound", grip="pronated"),
    "push_up": _ex("flat_press", "bodyweight", "horizontal_push", PRESS,
                   PRESS_SUB, ("abs", "glute_max"), "low", "compound"),
    "pec_deck_fly": _ex("fly_isolation", "machine", "isolation",
                        {"chest": "primary"}, CHEST3, (), "low", "isolation"),
    "dip": _ex("dip", "bodyweight_assist", "horizontal_push",
               {"chest": "primary", "triceps": "primary",
                "shoulders": "secondary"},
               CHEST3 + TRI_FULL + (("front_delt", 0.5, "functional"),),
               ("abs", "back_upper"), "med", "compound"),
    # back -- horizontal pulls without a bent-over torso: no erector share
    "seated_cable_row": _ex("pull_compound", "cable", "horizontal_pull",
                            {"back": "primary", "biceps": "secondary"},
                            BACK_NO_ERECTOR + BI_HALF,
                            ("back_erectors", "forearms"), "low", "compound"),
    "dumbbell_row": _ex("pull_compound", "dumbbell", "horizontal_pull",
                        {"back": "primary", "biceps": "secondary"},
                        BACK_NO_ERECTOR + BI_HALF,
                        ("abs", "back_erectors", "forearms"), "med",
                        "compound", unilateral=True),
    # shoulders
    "dumbbell_shoulder_press": _ex(
        "overhead_press", "dumbbell", "vertical_push",
        {"shoulders": "primary", "triceps": "secondary"},
        (("front_delt", 1.0, "functional"),) + TRI_HALF,
        ("abs", "back_upper"), "med", "compound", grip="pronated"),
    "dumbbell_lateral_raise": _ex(
        "lateral_raise", "dumbbell", "isolation", {"shoulders": "primary"},
        (("side_delt", 1.0, "functional"),), ("back_upper",), "low",
        "isolation"),
    # arms
    "dumbbell_curl": _ex("curl", "dumbbell", "isolation",
                         {"biceps": "primary"}, BI_FULL, ("forearms",), "low",
                         "isolation", grip="supinated"),
    "lying_triceps_extension": _ex("tricep_isolation", "ez_bar", "isolation",
                                   {"triceps": "primary"}, TRI_FULL,
                                   ("forearms",), "low", "isolation", grip="pronated"),
    # legs -- bilateral
    "leg_press": _ex("squat", "machine", "squat",
                     {"quads": "primary", "glutes": "secondary"},
                     QUADS + GLUTE_HALF + ADDUCTORS, (), "med", "compound"),
    "leg_extension": _ex("leg_extension", "machine", "isolation",
                         {"quads": "primary"}, QUADS, (), "low", "isolation"),
    "goblet_squat": _ex("squat", "dumbbell", "squat",
                        {"quads": "primary", "glutes": "secondary"},
                        QUADS + GLUTE_HALF + ADDUCTORS,
                        ("abs", "back_erectors", "back_upper"), "med",
                        "compound"),
    "hip_thrust": _ex("hip_thrust", "barbell", "hinge",
                      {"glutes": "primary", "hamstrings": "secondary"},
                      GLUTE_FULL + HAMS_HALF, ("abs", "adductors"), "med",
                      "compound"),
    "hip_abduction_machine": _ex("hip_abduction", "machine", "isolation",
                                 {"glutes": "primary"},
                                 (("glute_med", 1.0, "functional"),), (),
                                 "low", "isolation"),
    # legs -- unilateral (lunge variants, single-leg hinge)
    "walking_lunge": _ex("split_squat", "dumbbell", "squat",
                         {"quads": "primary", "glutes": "primary"},
                         QUADS + GLUTE_FULL + ADDUCTORS, ("abs", "forearms"),
                         "med", "compound", unilateral=True),
    "reverse_lunge": _ex("split_squat", "dumbbell", "squat",
                         {"quads": "primary", "glutes": "primary"},
                         QUADS + GLUTE_FULL + ADDUCTORS, ("abs", "forearms"),
                         "med", "compound", unilateral=True),
    "bodyweight_lunge": _ex("split_squat", "bodyweight", "squat",
                            {"quads": "primary", "glutes": "primary"},
                            QUADS + GLUTE_FULL + ADDUCTORS, ("abs",), "low",
                            "compound", unilateral=True),
    "single_leg_rdl": _ex("single_leg_hinge", "dumbbell", "hinge",
                          {"hamstrings": "primary", "glutes": "primary"},
                          HAMS_FULL + GLUTE_FULL,
                          ("back_erectors", "adductors", "forearms"), "med",
                          "compound", unilateral=True),
    # Additional common variants; Korean names and sources in movement_catalog.py.
    "front_squat": _ex("squat", "barbell", "squat",
                       {"quads": "primary", "glutes": "secondary"},
                       QUADS + GLUTE_HALF + ADDUCTORS,
                       ("abs", "back_erectors"), "high", "compound"),
    "box_squat": _ex("squat", "barbell", "squat",
                     {"quads": "primary", "glutes": "secondary"},
                     QUADS + GLUTE_HALF + ADDUCTORS,
                     ("abs", "back_erectors"), "med", "compound"),
    "step_up": _ex("split_squat", "bodyweight", "squat",
                    {"quads": "primary", "glutes": "primary"},
                    QUADS + GLUTE_FULL + ADDUCTORS, ("abs",), "low",
                    "compound", unilateral=True),
    "dumbbell_rdl": _ex("hinge_bilateral", "dumbbell", "hinge",
                           {"hamstrings": "primary", "glutes": "secondary"},
                           HAMS_FULL + GLUTE_HALF,
                           ("back_erectors", "forearms"), "med", "compound"),
    "kettlebell_deadlift": _ex("hinge_bilateral", "kettlebell", "hinge",
                                {"hamstrings": "primary", "glutes": "secondary"},
                                HAMS_FULL + GLUTE_HALF,
                                ("back_erectors",), "med", "compound"),
    "incline_push_up": _ex("flat_press", "bodyweight", "horizontal_push",
                            PRESS, PRESS_SUB, ("abs", "glute_max"), "low",
                            "compound"),
    "cable_chest_press": _ex("flat_press", "cable", "horizontal_push",
                              PRESS, PRESS_SUB, ("abs",), "med", "compound"),
    "chest_supported_dumbbell_row": _ex(
        "pull_compound", "dumbbell", "horizontal_pull",
        {"back": "primary", "biceps": "secondary"},
        BACK_NO_ERECTOR + BI_HALF, ("forearms",), "low", "compound"),
    "single_arm_cable_row": _ex(
        "pull_compound", "cable", "horizontal_pull",
        {"back": "primary", "biceps": "secondary"},
        BACK_NO_ERECTOR + BI_HALF, ("forearms", "abs"), "low", "compound",
        unilateral=True),
    "landmine_press": _ex("overhead_press", "barbell", "vertical_push",
                          {"shoulders": "primary", "triceps": "secondary"},
                          (("front_delt", 1.0, "functional"),) + TRI_HALF,
                          ("abs", "back_upper"), "med", "compound",
                          unilateral=True),
    # 2026-09-27 strength variety; Korean labels / family sources live in
    # movement_catalog.py. No activation, prep or cooldown additions.
    "single_leg_press": _ex(
        "squat", "machine", "squat",
        {'quads': 'primary', 'glutes': 'secondary'},
        QUADS_EVEN + GLUTE_HALF + ADDUCTORS, (),
        "med", "compound", unilateral=True),
    "seated_leg_curl": _ex(
        "leg_curl", "machine", "isolation",
        {'hamstrings': 'primary'},
        HAMS_EVEN, (),
        "low", "isolation"),
    "seated_single_leg_curl": _ex(
        "leg_curl", "machine", "isolation",
        {'hamstrings': 'primary'},
        HAMS_EVEN, (),
        "low", "isolation", unilateral=True),
    "single_leg_lying_curl": _ex(
        "leg_curl", "machine", "isolation",
        {'hamstrings': 'primary'},
        HAMS_EVEN, (),
        "low", "isolation", unilateral=True),
    "cable_glute_kickback": _ex(
        "glute_extension", "cable", "isolation",
        {'glutes': 'primary'},
        (('glute_max', 1.0, 'functional'),), ('abs',),
        "low", "isolation", unilateral=True),
    "single_arm_dumbbell_bench_press": _ex(
        "flat_press", "dumbbell", "horizontal_push",
        PRESS,
        PRESS_SUB, ('abs', 'back_upper', 'forearms'),
        "med", "compound", unilateral=True, grip="pronated"),
    "seated_machine_row": _ex(
        "pull_compound", "machine", "horizontal_pull",
        {'back': 'primary', 'biceps': 'secondary'},
        BACK_NO_ERECTOR + BI_HALF, ('forearms',),
        "low", "compound"),
    "inverted_row": _ex(
        "pull_compound", "bodyweight_assist", "horizontal_pull",
        {'back': 'primary', 'biceps': 'secondary'},
        BACK_NO_ERECTOR + BI_HALF, ('abs', 'glute_max', 'forearms'),
        "low", "compound", grip="pronated"),
    "machine_shoulder_press": _ex(
        "overhead_press", "machine", "vertical_push",
        {'shoulders': 'primary', 'triceps': 'secondary'},
        (('front_delt', 1.0, 'functional'),) + TRI_HALF, (),
        "med", "compound"),
    "pike_push_up": _ex(
        "overhead_press", "bodyweight", "vertical_push",
        {'shoulders': 'primary', 'triceps': 'secondary'},
        (('front_delt', 1.0, 'functional'),) + TRI_HALF, ('abs', 'back_upper'),
        "med", "compound"),
    "machine_lateral_raise": _ex(
        "lateral_raise", "machine", "isolation",
        {'shoulders': 'primary'},
        (('side_delt', 1.0, 'functional'),), ('back_upper',),
        "low", "isolation"),
    "single_arm_dumbbell_lateral_raise": _ex(
        "lateral_raise", "dumbbell", "isolation",
        {'shoulders': 'primary'},
        (('side_delt', 1.0, 'functional'),), ('back_upper',),
        "low", "isolation", unilateral=True),
    "seated_dumbbell_reverse_fly": _ex(
        "rear_delt_isolation", "dumbbell", "isolation",
        {'shoulders': 'primary'},
        (('rear_delt', 1.0, 'functional'),), ('back_upper',),
        "low", "isolation"),
    "cable_reverse_fly": _ex(
        "rear_delt_isolation", "cable", "isolation",
        {'shoulders': 'primary'},
        (('rear_delt', 1.0, 'functional'),), ('back_upper',),
        "low", "isolation"),
    "cable_curl": _ex(
        "curl", "cable", "isolation",
        {'biceps': 'primary'},
        BI_FULL, ('forearms',),
        "low", "isolation", grip='supinated'),
    "dumbbell_overhead_triceps_extension": _ex(
        "tricep_isolation", "dumbbell", "isolation",
        {'triceps': 'primary'},
        TRI_FULL, ('forearms', 'abs'),
        "low", "isolation"),
    "dumbbell_triceps_kickback": _ex(
        "tricep_isolation", "dumbbell", "isolation",
        {'triceps': 'primary'},
        TRI_FULL, ('forearms', 'abs'),
        "low", "isolation", unilateral=True),
    "single_leg_calf_raise": _ex(
        "calf_raise", "bodyweight", "isolation",
        {'calves': 'primary'},
        CALVES_EVEN, ('abs', 'glute_med'),
        "low", "isolation", unilateral=True),
    "dumbbell_standing_calf_raise": _ex(
        "calf_raise", "dumbbell", "isolation",
        {'calves': 'primary'},
        CALVES_EVEN, ('abs', 'forearms'),
        "low", "isolation"),
    "standing_calf_raise_stack": _ex(
        "calf_raise", "machine", "isolation", {'calves': 'primary'},
        CALVES_EVEN, ('abs',), "low", "isolation"),
    "standing_calf_raise_plate_loaded": _ex(
        "calf_raise", "machine", "isolation", {'calves': 'primary'},
        CALVES_EVEN, ('abs',), "low", "isolation"),
    "leg_press_calf_raise": _ex(
        "calf_raise", "machine", "isolation",
        {'calves': 'primary'},
        CALVES_EVEN, (),
        "low", "isolation"),
    "crunch": _ex(
        "crunch", "bodyweight", "core",
        {'abs': 'primary'},
        ABS, (),
        "low", "isolation"),
    "reverse_crunch": _ex(
        "crunch", "bodyweight", "core",
        {'abs': 'primary'},
        ABS, (),
        "low", "isolation"),
    "machine_crunch": _ex(
        "crunch", "machine", "core",
        {'abs': 'primary'},
        ABS, (),
        "low", "isolation"),
    # 2026-09-27 barbell staples. Neutral shares, not activation measurements.
    "close_grip_bench_press": _ex(
        "close_grip_press", "barbell", "horizontal_push",
        {"triceps": "primary", "chest": "secondary", "shoulders": "secondary"},
        TRI_FULL + (("chest_lower", 0.165, "even"),
                    ("chest_mid", 0.165, "even"), ("chest_upper", 0.17, "even"),
                    ("front_delt", 0.5, "functional")),
        ("back_upper", "back_lats", "forearms"), "high", "compound", grip="close"),
    "decline_bench_press": _ex(
        "flat_press", "barbell", "horizontal_push", PRESS, PRESS_SUB,
        ("back_upper", "back_lats", "forearms"), "high", "compound", grip="pronated"),
    "barbell_reverse_lunge": _ex(
        "split_squat", "barbell", "squat",
        {"quads": "primary", "glutes": "primary"},
        QUADS_EVEN + GLUTE_FULL + ADDUCTORS,
        ("abs", "back_erectors"), "high", "compound", unilateral=True),
    "barbell_split_squat": _ex(
        "split_squat", "barbell", "squat",
        {"quads": "primary", "glutes": "primary"},
        QUADS_EVEN + GLUTE_FULL + ADDUCTORS,
        ("abs", "back_erectors"), "high", "compound", unilateral=True),
    "good_morning": _ex(
        "hinge_bilateral", "barbell", "hinge",
        {"hamstrings": "primary", "glutes": "secondary"},
        HAMS_EVEN + GLUTE_HALF, ("back_erectors", "abs"), "high", "compound"),
    "sumo_deadlift": _ex(
        "hip_hinge_deadlift", "barbell", "hinge",
        {"hamstrings": "primary", "glutes": "primary", "back": "secondary"},
        HAMS_EVEN + GLUTE_FULL + ADDUCTORS +
        (("back_erectors", 0.17, "even"), ("back_lats", 0.165, "even"),
         ("back_upper", 0.165, "even")),
        ("abs", "forearms", "adductors"), "high", "compound"),
    "barbell_shrug": _ex(
        "shrug", "barbell", "isolation", {"back": "primary"},
        # Explicit zero lat credit: shrug elevates the scapula, not a row.
        (("back_upper", 1.0, "functional"), ("back_lats", 0.0, "functional")),
        ("forearms", "abs", "back_erectors"), "low", "isolation", grip="pronated"),
    "barbell_glute_bridge": _ex(
        "hip_thrust", "barbell", "hinge",
        {"glutes": "primary", "hamstrings": "secondary"},
        GLUTE_FULL + HAMS_HALF, ("abs", "adductors"), "med", "compound"),
    "barbell_seal_row": _ex(
        "pull_compound", "barbell", "horizontal_pull",
        {"back": "primary", "biceps": "secondary"},
        BACK_NO_ERECTOR + BI_HALF, ("forearms",), "med", "compound", grip="pronated"),
    "dumbbell_crunch": _ex(
        "crunch", "dumbbell", "core", {"abs": "primary"}, ABS, (),
        "low", "isolation"),
    # 2026-09-27 grip/equipment variants. Shares are accounting estimates.
    # Grip research supports variants, not upper/lower lat activation ratios.
    "underhand_barbell_row": _ex(
        "pull_compound", "barbell", "horizontal_pull",
        {"back": "primary", "biceps": "secondary"},
        (("back_lats", 0.45, "even"), ("back_upper", 0.4, "even"),
         ("back_erectors", 0.15, "even")) + BI_HALF,
        ("forearms", "abs", "rear_delt"), "high", "compound", grip="supinated"),
    "wide_grip_lat_pulldown": _ex(
        "pull_compound", "cable", "vertical_pull",
        {"back": "primary", "biceps": "secondary"},
        BACK_NO_ERECTOR + BI_HALF, ("forearms",), "low", "compound", grip="wide"),
    "close_grip_lat_pulldown": _ex(
        "pull_compound", "cable", "vertical_pull",
        {"back": "primary", "biceps": "secondary"},
        BACK_NO_ERECTOR + BI_HALF, ("forearms",), "low", "compound", grip="close"),
    "neutral_grip_lat_pulldown": _ex(
        "pull_compound", "cable", "vertical_pull",
        {"back": "primary", "biceps": "secondary", "forearms": "secondary"},
        BACK_NO_ERECTOR + BI_HALF + FOREARM_HALF,
        ("abs",), "low", "compound", grip="neutral"),
    "underhand_lat_pulldown": _ex(
        "pull_compound", "cable", "vertical_pull",
        {"back": "primary", "biceps": "secondary"},
        BACK_NO_ERECTOR + BI_HALF, ("forearms",), "low", "compound", grip="supinated"),
    "neutral_grip_pullup": _ex(
        "pull_compound", "bodyweight_assist", "vertical_pull",
        {"back": "primary", "biceps": "secondary", "forearms": "secondary"},
        BACK_NO_ERECTOR + BI_HALF + FOREARM_HALF,
        ("abs",), "med", "compound", grip="neutral"),
    "kettlebell_swing": _ex(
        "kettlebell_swing", "kettlebell", "hinge",
        {"glutes": "primary", "hamstrings": "secondary"},
        GLUTE_FULL + HAMS_HALF, ("abs", "back_erectors", "forearms"),
        "med", "compound", grip="pronated"),
    "kettlebell_goblet_squat": _ex(
        "squat", "kettlebell", "squat",
        {"quads": "primary", "glutes": "secondary"},
        QUADS_EVEN + GLUTE_HALF + ADDUCTORS,
        ("abs", "back_erectors", "forearms"), "med", "compound"),
    "single_arm_kettlebell_row": _ex(
        "pull_compound", "kettlebell", "horizontal_pull",
        {"back": "primary", "biceps": "secondary", "forearms": "secondary"},
        BACK_NO_ERECTOR + BI_HALF + FOREARM_HALF,
        ("abs", "back_erectors"), "med", "compound", grip="neutral", unilateral=True),
    "kettlebell_clean": _ex(
        "kettlebell_clean", "kettlebell", "hinge",
        {"glutes": "primary", "hamstrings": "secondary"},
        GLUTE_FULL + HAMS_HALF, ("abs", "back_erectors", "forearms", "front_delt"),
        "med", "compound", unilateral=True),
    "trap_bar_deadlift": _ex(
        "trap_bar_hinge", "trap_bar", "hinge",
        {"quads": "primary", "glutes": "primary", "hamstrings": "secondary",
         "forearms": "secondary"},
        QUADS_EVEN + GLUTE_FULL + HAMS_HALF + FOREARM_HALF,
        ("abs", "back_erectors", "back_upper"), "high", "compound", grip="neutral"),
    "trap_bar_shrug": _ex(
        "shrug", "trap_bar", "isolation",
        {"back": "primary", "forearms": "secondary"},
        (("back_upper", 1.0, "functional"), ("back_lats", 0.0, "functional")) + FOREARM_HALF,
        ("abs", "back_erectors"), "low", "isolation", grip="neutral"),
    "ez_bar_curl": _ex(
        "curl", "ez_bar", "isolation", {"biceps": "primary"},
        BI_FULL, ("forearms",), "low", "isolation", grip="supinated"),
    "ez_bar_reverse_curl": _ex(
        "reverse_curl", "ez_bar", "isolation",
        {"forearms": "primary", "biceps": "secondary"},
        (("brachioradialis", 0.5, "even"), ("forearm_extensors", 0.5, "even")) + BI_HALF,
        (), "low", "isolation", grip="pronated"),
    "medicine_ball_slam": _ex(
        "ball_slam", "medicine_ball", "hinge",
        {"abs": "primary", "back": "secondary", "shoulders": "secondary"},
        ABS + (("back_lats", 0.25, "even"), ("back_upper", 0.25, "even"),
               ("front_delt", 0.5, "functional")),
        ("glute_max", "back_erectors", "forearms"), "med", "compound"),
    "rotational_medicine_ball_throw": _ex(
        "ball_rotation", "medicine_ball", "core", {"abs": "primary"},
        ABS, ("glute_max", "front_delt", "back_erectors"),
        "med", "isolation", unilateral=True),
    # core -- holds (seconds are asked, never filled)
    "plank": _ex("plank", "bodyweight", "core", {"abs": "primary"}, ABS,
                 ("front_delt", "glute_max"), "low", "hold"),
    "side_plank": _ex("plank", "bodyweight", "core", {"abs": "primary"}, ABS,
                      ("glute_med", "front_delt"), "low", "hold",
                      unilateral=True),
    # 2026-09-29 goal practice rows (breath_trunk / whole_body picks). Only
    # the matching practice slot offers them (compose_rank_rules.json
    # practice_effects); shares are accounting estimates, not measurements.
    # tempo 3030 (3 s up, 3 s down): a slow controlled movement, so its sets
    # count toward controlled_tempo_share_sets (Pilates = controlled
    # movement, not holds; owner 2026-09-30 19:51). Seeded as ax_exercise.tempo.
    "roll_down": _ex("crunch", "bodyweight", "core", {"abs": "primary"}, ABS,
                     (), "low", "isolation", tempo="3030"),
    "hollow_hold": _ex("plank", "bodyweight", "core", {"abs": "primary"}, ABS,
                       ("front_delt",), "low", "hold"),
    "bear_crawl": _ex(
        "crawl", "bodyweight", "core",
        {"abs": "primary", "shoulders": "secondary", "quads": "secondary"},
        ABS + (("front_delt", 0.5, "functional"), ("quads", 0.5, "group")),
        ("glute_max", "back_upper"), "low", "isolation"),
    "turkish_get_up": _ex(
        "get_up", "kettlebell", "core",
        {"abs": "primary", "shoulders": "secondary", "glutes": "secondary"},
        ABS + (("front_delt", 0.5, "functional"),) + GLUTE_HALF,
        ("glute_med", "back_upper", "forearms"), "med", "isolation"),
}

# Lifts that already had a pattern + fatigue row but NO muscle map (so the
# planner could never offer them). Only the missing tables are written; their
# existing pattern / fatigue rows are asserted equal by the test.
CLOSE_GAPS = {
    "smith_seated_calf_raise": _ex("calf_raise", "smith_machine", "isolation",
                                   {"calves": "primary"},
                                   CALF_SEATED, (), "low", "isolation"),
    "wall_sit": _ex("wall_sit", "bodyweight", "squat", {"quads": "primary"},
                    QUADS_SQUAT, ("glute_max",), "low", "hold"),
}

# New movement names -> movement_muscle_base rows (preset reconstruction).
NEW_MOVEMENTS = {
    "kettlebell_swing": {"glutes": "primary", "hamstrings": "secondary"},
    "kettlebell_clean": {"glutes": "primary", "hamstrings": "secondary"},
    "trap_bar_hinge": {"quads": "primary", "glutes": "primary", "hamstrings": "secondary"},
    "reverse_curl": {"forearms": "primary", "biceps": "secondary"},
    "ball_slam": {"abs": "primary", "back": "secondary", "shoulders": "secondary"},
    "ball_rotation": {"abs": "primary"},
    "close_grip_press": {"triceps": "primary", "chest": "secondary",
                         "shoulders": "secondary"},
    "shrug": {"back": "primary"},
    "glute_extension": {"glutes": "primary"},
    "flat_press": {"chest": "primary", "triceps": "secondary",
                   "shoulders": "secondary"},
    "dip": {"chest": "primary", "triceps": "primary", "shoulders": "secondary"},
    "hip_thrust": {"glutes": "primary", "hamstrings": "secondary"},
    "hip_abduction": {"glutes": "primary"},
    "single_leg_hinge": {"hamstrings": "primary", "glutes": "primary"},
    "hinge_bilateral": {"hamstrings": "primary", "glutes": "secondary"},
    "plank": {"abs": "primary"},
    "wall_sit": {"quads": "primary"},
    "crawl": {"abs": "primary", "shoulders": "secondary", "quads": "secondary"},
    "get_up": {"abs": "primary", "shoulders": "secondary", "glutes": "secondary"},
}

# Stabilizer roles of the lifts that were already in the seed (spec A2.4 draft
# seed, restricted to nodes that exist; () = none, stated on purpose).
EXISTING_STABILIZERS = {
    "back_squat": ("back_erectors", "abs", "adductors"),
    "barbell_row": ("back_erectors", "forearms", "rear_delt"),
    "bicep_curl": ("forearms",),
    "bulgarian_split_squat": ("glute_med", "adductors"),
    "cable_crunch": (),
    "cable_fly": (),
    "cable_lateral_raise": (),
    "chest_press_machine": (),
    "chest_supported_t_bar_row": ("forearms",),
    "chinup": ("forearms",),
    "deadlift": ("back_erectors", "forearms", "adductors"),
    "face_pull": (),
    "hammer_curl": (),
    "incline_barbell_press": ("back_upper",),
    "incline_dumbbell_curl": ("forearms",),
    "incline_dumbbell_press": ("back_upper",),
    "lat_pulldown": ("forearms",),
    "leg_curl": (),
    "leg_raise": ("quads",),
    "overhead_press": ("abs", "back_erectors"),
    "overhead_press_smith_seated": (),
    "pendlay_row": ("back_erectors", "forearms", "rear_delt"),
    "preacher_curl": (),
    "pullup": ("forearms", "abs"),
    "rdl": ("back_erectors", "forearms", "adductors"),
    "reverse_pecdec": (),
    "seated_calf_raise": (),
    "single_leg_extension": (),
    "standing_calf_raise": ("abs",),
    "tricep_overhead_extension": (),
    "tricep_pushdown_rope": (),
    "v_squat": (),
}

SEEDABLE_EQUIPMENT = ("barbell", "dumbbell", "ez_bar", "t_bar",
                      "bodyweight_assist", "bodyweight", "kettlebell",
                      "trap_bar", "medicine_ball")
FREEWEIGHT_EQUIPMENT = ("barbell", "dumbbell", "ez_bar", "t_bar", "kettlebell",
                        "trap_bar", "medicine_ball")
# Keep previously shipped ULIDs stable. An existing seeded DB may already
# hold 17-31; reusing one for a new name would silently skip that new row.
ORIGINAL_AX_NAMES = (
    'bench_press', 'bodyweight_lunge', 'dip', 'dumbbell_bench_press',
    'dumbbell_curl', 'dumbbell_lateral_raise', 'dumbbell_row',
    'dumbbell_shoulder_press', 'goblet_squat', 'hip_thrust',
    'lying_triceps_extension', 'push_up', 'reverse_lunge',
    'single_leg_rdl', 'walking_lunge',
    # Previously shipped expansion IDs 32 onward, in their original order.
    'box_squat',
    'chest_supported_dumbbell_row',
    'dumbbell_rdl',
    'front_squat',
    'incline_push_up',
    'kettlebell_deadlift',
    'landmine_press',
    'step_up',
    # Shipped strength expansion IDs 40 onward; append-only.
    'crunch',
    'dumbbell_overhead_triceps_extension',
    'dumbbell_standing_calf_raise',
    'dumbbell_triceps_kickback',
    'inverted_row',
    'pike_push_up',
    'reverse_crunch',
    'seated_dumbbell_reverse_fly',
    'single_arm_dumbbell_bench_press',
    'single_arm_dumbbell_lateral_raise',
    'single_leg_calf_raise',
    # Barbell staples; reserve these IDs before any future expansion.
    'barbell_glute_bridge',
    'barbell_reverse_lunge',
    'barbell_seal_row',
    'barbell_shrug',
    'barbell_split_squat',
    'close_grip_bench_press',
    'decline_bench_press',
    'dumbbell_crunch',
    'good_morning',
    'sumo_deadlift',
    # Grip/equipment additions, IDs 61 onward; append-only.
    'ez_bar_curl',
    'ez_bar_reverse_curl',
    'kettlebell_clean',
    'kettlebell_goblet_squat',
    'kettlebell_swing',
    'medicine_ball_slam',
    'neutral_grip_pullup',
    'rotational_medicine_ball_throw',
    'single_arm_kettlebell_row',
    'trap_bar_deadlift',
    'trap_bar_shrug',
    'underhand_barbell_row',
    # Goal practice rows (2026-09-29); append-only.
    'bear_crawl',
    'roll_down',
    'turkish_get_up',
)

# Technical lifts require an explicit compose profile opt-in. This is catalog
# metadata only; it does not change taxonomy rows or volume credit.
for _table in (CATALOG, CLOSE_GAPS):
    for _name, _entry in _table.items():
        _entry['technical'] = any(token in _name for token in
                                  ('clean', 'snatch', 'swing', 'turkish', 'get_up', 'jerk', 'slam', 'throw'))

AX_ULID_START = 17          # 01KZAXEX...0001-0016 are the 2026-09-14 rows
AX_STAMP = "2026-09-26T00:00:00Z"


def stabilizers(name):
    """Stabilizer nodes of a shipped lift, or None when unknown."""
    for table in (CATALOG, CLOSE_GAPS):
        if name in table:
            return table[name]["stabilizers"]
    return EXISTING_STABILIZERS.get(name)


def _q(v):
    return "NULL" if v is None else "'%s'" % v


def _w(w):
    return repr(float(w))


def sql_lines():
    """The generated seed block, statement per line, fixed order."""
    out = []
    names = sorted(CATALOG)
    gaps = sorted(CLOSE_GAPS)
    both = sorted(names + gaps)
    allx = dict(CATALOG, **CLOSE_GAPS)
    out.append("-- exercise_muscle_map (+%d rows)" % sum(
        len(allx[n]["muscles"]) for n in both))
    for n in both:
        for m in sorted(allx[n]["muscles"]):
            out.append("INSERT OR IGNORE INTO exercise_muscle_map VALUES"
                       "(%s,%s,%s);" % (_q(n), _q(m), _q(allx[n]["muscles"][m])))
    out.append("-- exercise_subregion_map (+%d rows)" % sum(
        len(allx[n]["subregions"]) for n in both))
    for n in both:
        for sub, w, grade in sorted(allx[n]["subregions"]):
            out.append("INSERT OR IGNORE INTO exercise_subregion_map VALUES"
                       "(%s,%s,%s,%s);" % (_q(n), _q(sub), _w(w), _q(grade)))
    out.append("-- exercise_movement_grip (+%d rows)" % len(both))
    for n in both:
        e = allx[n]
        out.append("INSERT OR IGNORE INTO exercise_movement_grip VALUES"
                   "(%s,%s,%s,%s);" % (_q(n), _q(e["movement"]),
                                       _q(e["equipment"]), _q(e["grip"])))
    out.append("-- exercise_fatigue_cost (+%d rows)" % len(names))
    for n in names:
        out.append("INSERT OR IGNORE INTO exercise_fatigue_cost VALUES"
                   "(%s,%s,'explicit');" % (_q(n), _q(CATALOG[n]["fatigue"])))
    out.append("-- exercise_pattern (+%d rows)" % len(names))
    for n in names:
        out.append("INSERT OR IGNORE INTO exercise_pattern VALUES(%s,%s);"
                   % (_q(n), _q(CATALOG[n]["pattern"])))
    out.append("-- movement_muscle_base (+%d rows)" % sum(
        len(v) for v in NEW_MOVEMENTS.values()))
    for mv in sorted(NEW_MOVEMENTS):
        for m in sorted(NEW_MOVEMENTS[mv]):
            out.append("INSERT OR IGNORE INTO movement_muscle_base VALUES"
                       "(%s,%s,%s);" % (_q(mv), _q(m), _q(NEW_MOVEMENTS[mv][m])))
    seed = [n for n in names if CATALOG[n]["equipment"] in SEEDABLE_EQUIPMENT
            and CATALOG[n]["movement"] not in HOLD_MOVEMENTS]
    out.append("-- ax_exercise (+%d rows, same derivation rule as above)"
               % len(seed))
    new_names = sorted(set(seed) - set(ORIGINAL_AX_NAMES))
    ids = {name: AX_ULID_START + i for i, name in
           enumerate(ORIGINAL_AX_NAMES)}
    ids.update({name: AX_ULID_START + len(ORIGINAL_AX_NAMES) + i
                for i, name in enumerate(new_names)})
    for n in seed:
        e = CATALOG[n]
        ulid = "01KZAXEX%018d" % ids[n]
        movement = "isolation" if e["pattern"] == "isolation" else "compound"
        load = ("freeweight" if e["equipment"] in FREEWEIGHT_EQUIPMENT
                else "bodyweight")
        out.append(
            "INSERT OR IGNORE INTO ax_exercise SELECT '%s',@@OWNING_AGENT@@,"
            "'%s','%s','reps','%s',%s,NULL,NULL,'active','%s','%s' WHERE "
            "NOT EXISTS (SELECT 1 FROM ax_exercise WHERE exercise_name='%s');"
            % (ulid, n, movement, load, _q(e.get("tempo")), AX_STAMP,
               AX_STAMP, n))
    return out


BLOCK_BEGIN = "-- @@CATALOG-2026-09-26 BEGIN (generated: exercise_catalog.py --emit-sql)"
BLOCK_END = "-- @@CATALOG-2026-09-26 END"


def main(argv):
    if argv[1:] != ["--emit-sql"]:
        sys.stderr.write("usage: exercise_catalog.py --emit-sql\n")
        return 2
    print(BLOCK_BEGIN)
    for line in sql_lines():
        print(line)
    print(BLOCK_END)
    return 0


# Explicit spoken names; never guess implement facts from a fuzzy name match.
NAME_ALIASES = {
    "calf_raise_machine": "standing_calf_raise",
    "원레그 덤벨 데드리프트": "single_leg_rdl",
    "카프레이즈 머신": "standing_calf_raise",
}


def resolve_name(name, db=None):
    """Catalog id for an id, registered spoken alias or unique display name.

    The shipped tables are a CACHE, not a whitelist (owner 2026-11-01, item
    10: a static list is what a static app does, not an agent): with `db`, a name the tables miss is looked up in the kit's ax_exercise
    (and the pack's registered-identity cache) before giving up. Ambiguous or
    unknown text still returns None so the caller can ask -- never a nearest
    other lift (item 9: never relabel standing_cable_press as another lift).
    """
    name = bar_loading_name(name)
    explicit = _named_preacher(name)
    if explicit:
        return explicit
    if _bare_preacher(name):
        return preacher_choice(db) if db else None
    hit = _name_index().get(_name_key(name))
    if hit is not None:
        return hit
    found = kit_identity(db, name) if db else cached_identity(name)
    if not found:
        from exercise_warehouse import catalog_entry
        found = catalog_entry(str(name))
    return found["code"] if found else None


def _name_key(name):
    import unicodedata
    return ''.join(unicodedata.normalize('NFKC', str(name)).casefold().split())


@lru_cache(maxsize=1)
def _name_index():
    import ui_labels
    from movement_semantics import load
    from movement_catalog import MOVEMENTS
    names = set(CATALOG) | set(CLOSE_GAPS) | set(load()) | set(MOVEMENTS)
    candidates = {}
    for code in sorted(names):
        for label in (code, ui_labels.exercise_ko(code),
                      ui_labels._exercise_name_ko(code),
                      *(MOVEMENTS.get(code) or {}).get('aliases', ()),
                      *(load().get(code) or {}).get('aliases', ()),
                      (MOVEMENTS.get(code) or {}).get('ko', code)):
            candidates.setdefault(_name_key(label), set()).add(code)
    result = {key: next(iter(values)) for key, values in candidates.items() if len(values) == 1}
    result.update({_name_key(code): code for code in names})
    result.update({_name_key(alias): code for alias, code in NAME_ALIASES.items()})
    return result


# ===========================================================================
# OPEN CATALOG (items 9 / 10, 2026-11-01): the tables above are a cache.
#
# A lift the shipped tables do not carry is still a lift. It resolves from the
# kit (ax_exercise + the exercise_* taxonomy rows), or -- when the agent hands
# over a SHAPED identity (code, Korean name, movement, equipment, pattern,
# muscles) -- it is validated against the same creation gate the shipped rows
# pass (movement + equipment, pattern, >=1 primary muscle, fatigue, rep_class)
# and registered in the kit IN THE SAME TURN, then served from the cache.
#
# The kit-side facade verbs (ax_exercise create/read) are a kit dependency.
# When the kit module exposes `ax_exercise_register`, it is used; otherwise the
# rows are written with the same INSERT shapes the shipped seed uses (above),
# guarded by the tables this DB actually has. Nothing is invented: a shaped
# identity that misses a gate field is refused with the missing field names.
# ===========================================================================
import json as _json
import os as _os
import re as _re

PATTERNS = tuple(sorted({e["pattern"] for t in (CATALOG, CLOSE_GAPS)
                         for e in t.values()}))
MUSCLES = tuple(sorted({m for t in (CATALOG, CLOSE_GAPS) for e in t.values()
                        for m in e["muscles"]}))
EQUIPMENT = tuple(sorted({e["equipment"] for t in (CATALOG, CLOSE_GAPS)
                          for e in t.values()} | {'preacher_curl_machine', 'band', 'mini_band'}))
REP_CLASSES = ("compound", "isolation", "hold", "core")
SHAPED_REQUIRED = ("code", "ko", "movement", "equipment", "pattern", "muscles")
_CODE_RE = _re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)+$|^[a-z][a-z0-9]{2,}$")


def _state_dir():
    base = (_os.environ.get("LIFEKIT_HEALTH_STATE_DIR")
            or _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                             "..", "..", "files", "program"))
    return base


def cache_path():
    return _os.path.join(_state_dir(), ".exercise-identity-cache.json")


_CACHE_MEMO = {}


def _read_cache():
    """The identity cache, parsed once per file version (stat-keyed). The
    dict is SHARED and read-only; a writer uses _read_cache_copy()."""
    path = cache_path()
    try:
        st = _os.stat(path)
        stamp = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    hit = _CACHE_MEMO.get('v')
    if hit is None or hit[0] != stamp:
        try:
            with open(path, encoding="utf-8") as fh:
                data = _json.load(fh)
            data = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}
        hit = _CACHE_MEMO['v'] = (stamp, data)
    return hit[1]


def _read_cache_copy():
    return _json.loads(_json.dumps(_read_cache()))


def _write_cache(data):
    path = cache_path()
    _os.makedirs(_os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        _json.dump(data, fh, ensure_ascii=False, indent=1, sort_keys=True)
    _os.replace(tmp, path)


def cached_identity(name):
    """A registered identity by code or Korean name, or None."""
    data = _read_cache_copy()
    if name in data:
        return dict(data[name])
    key = _name_key(name)
    hits = [v for v in data.values() if key in {
        _name_key(label) for label in (v.get('ko', ''), v.get('en', ''),
                                      *v.get('aliases', [])) if label}]
    return dict(hits[0]) if len(hits) == 1 else None


def add_aliases(code, aliases):
    data = _read_cache()
    if code not in data:
        return
    record = data[code]
    record['aliases'] = sorted(set(record.get('aliases', [])) | set(aliases) - {code})
    _write_cache(data)


def plate_loaded_machine(name):
    """A machine loaded with plates, read from the catalog's implement kind:
    an explicit loading method on the identity decides, else the machine kind
    the lift is compatible with (rules data plate_loaded_machine_kinds). A
    bar-loaded lift or a stack/cable is never one."""
    import light_load
    from movement_semantics import get
    facts = get(name) or cached_identity(name) or {}
    identity = facts.get('identity') or {}
    method = identity.get('loading_method') or facts.get('loading_method')
    equipment = facts.get('equipment') or ''
    if equipment != 'machine' and not equipment.endswith('_machine') or equipment == 'smith_machine':
        return False
    if method:
        return method == 'plate_loaded'
    kinds = facts.get('machine_compatibility') or []
    return bool(kinds) and all(
        k in light_load.RULES['gym_default']['plate_loaded_machine_kinds'] for k in kinds)


def registered_plate_machine(name):
    """A registered plate lever has no transferable barbell resistance."""
    record = cached_identity(name) or {}
    return (record.get('source') == 'registered' and record.get('load_type') == 'machine'
            and record.get('loading_method') == 'plate_loaded')


def registered_plate_machine_ref(machine_ref):
    return any(record.get('source') == 'registered'
               and record.get('load_type') == 'machine'
               and record.get('loading_method') == 'plate_loaded'
               and record.get('machine_ref') == machine_ref
               for record in _read_cache().values())


def unmeasured_plate_machine(db, name):
    record = cached_identity(name) or {}
    if not registered_plate_machine(name):
        return False
    conn = _ro(db)
    if conn is None:
        return True
    try:
        row = conn.execute('SELECT lattice_base,lattice_step,available_plates FROM ax_machine WHERE ulid=?',
                           (record.get('machine_ref'),)).fetchone()
        if not row:
            return True
        try:
            plates = _json.loads(row[2] or '[]')
        except (TypeError, ValueError):
            plates = []
        return not ((row[0] is not None and row[1] is not None and row[1] > 0) or plates)
    finally:
        conn.close()


def _tables(conn):
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}


def _ro(db):
    import sqlite3
    if not db or not _os.path.isfile(str(db)):
        return None
    try:
        return sqlite3.connect("file:%s?mode=ro" % _os.path.abspath(db), uri=True)
    except sqlite3.Error:
        return None


_KIT_ID = {}


def _stamp(path):
    try:
        st = _os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def kit_identity(db, name):
    """Memoised while neither the kit file (db, -wal) nor the identity cache
    changed: the draft search asks the same lift thousands of times."""
    if not db:
        return _kit_identity(db, name)
    try:
        path = _os.path.abspath(str(db))
    except (TypeError, ValueError):
        return _kit_identity(db, name)
    stamp = (_stamp(path), _stamp(path + '-wal'), _stamp(cache_path()))
    key = (path, str(name))
    hit = _KIT_ID.get(key)
    if hit is None or hit[0] != stamp:
        hit = _KIT_ID[key] = (stamp, _kit_identity(db, name))
    return _json.loads(_json.dumps(hit[1])) if hit[1] is not None else None


def _kit_identity(db, name):
    """The kit's own record of `name` (exercise code or a registered Korean
    name): {code, ko, movement, equipment, pattern, muscles, load_type,
    rep_class, source}. None when neither the kit nor the cache knows it."""
    import sqlite3
    cached = cached_identity(name)
    code = cached["code"] if cached else str(name)
    conn = _ro(db)
    if conn is None:
        return cached
    try:
        have = _tables(conn)
        row = None
        if "ax_exercise" in have:
            row = conn.execute(
                "SELECT exercise_name, movement, load_type, measure FROM ax_exercise "
                "WHERE exercise_name=? AND (status IS NULL OR status='active')",
                (code,)).fetchone()
        grip = (conn.execute("SELECT movement, equipment FROM exercise_movement_grip "
                             "WHERE exercise_name=?", (code,)).fetchone()
                if "exercise_movement_grip" in have else None)
        pattern = (conn.execute("SELECT pattern FROM exercise_pattern WHERE exercise_name=?",
                                (code,)).fetchone()
                   if "exercise_pattern" in have else None)
        muscles = (dict(conn.execute("SELECT muscle, role FROM exercise_muscle_map "
                                     "WHERE exercise_name=?", (code,)).fetchall())
                   if "exercise_muscle_map" in have else {})
        if row is None and grip is None and pattern is None and not muscles:
            return cached
    except sqlite3.Error:
        return cached
    finally:
        conn.close()
    out = dict(cached or {})
    out.update(code=code, source="kit" if row is not None else "kit_taxonomy",
               movement=(grip[0] if grip else out.get("movement")),
               equipment=(grip[1] if grip else out.get("equipment")),
               pattern=(pattern[0] if pattern else out.get("pattern")),
               muscles=muscles or out.get("muscles") or {},
               load_type=(row[2] if row is not None else out.get("load_type")),
               rep_class=out.get("rep_class") or (row[1] if row is not None else None))
    out.setdefault("ko", None)
    return out


def identity(name, db=None):
    """(code, ko, source) for any lift name: shipped table, kit, or cache.
    None when nothing knows it (the caller asks for the shaped identity)."""
    import ui_labels
    name = bar_loading_name(name)
    if _bare_preacher(name):
        name = preacher_choice(db)
    hit = _named_preacher(name) or _name_index().get(_name_key(name))
    if hit is not None:
        return hit, ui_labels.exercise_ko(hit), "catalog"
    found = kit_identity(db, name) if db else cached_identity(name)
    if not found:
        return None
    ko = found.get("ko")
    if not ko:
        label = ui_labels.exercise_ko(found["code"])
        ko = None if label == ui_labels.exercise_ko("\x00") else label
    return found["code"], ko, found.get("source") or "cache"


def validate_shaped(shaped, db=None):
    """Missing / invalid creation-gate fields of an agent-supplied identity."""
    bad = [k for k in SHAPED_REQUIRED if not (shaped or {}).get(k)]
    if bad:
        return bad
    if not _CODE_RE.match(str(shaped["code"])):
        bad.append("code")
    if shaped["pattern"] not in PATTERNS:
        bad.append("pattern")
    if shaped["equipment"] not in EQUIPMENT:
        bad.append("equipment")
    muscles = shaped["muscles"]
    nodes = set(MUSCLES)
    if db:
        conn = _ro(db)
        if conn is not None:
            try:
                nodes.update(row[0] for row in conn.execute('SELECT node FROM muscle_node'))
            finally:
                conn.close()
    if (not isinstance(muscles, dict) or not muscles
            or any(m not in nodes or r not in ROLE_CREDIT for m, r in muscles.items())
            or "primary" not in muscles.values()):
        bad.append("muscles")
    if shaped.get("rep_class") and shaped["rep_class"] not in REP_CLASSES:
        bad.append("rep_class")
    if shaped.get("fatigue") and shaped["fatigue"] not in ("high", "med", "low"):
        bad.append("fatigue")
    return bad


def planning_admissibility(name, metadata):
    """One fail-closed creation gate for selection, repair and final serving.

    A taxonomy ID is not a complete exercise. Names must resolve independently
    of a slot's display override; implement-qualified fallback copy is never
    evidence of a named movement. Missing anatomy/cost is not inferred.
    """
    import ui_labels
    from exercise_identity import resolve
    base = (resolve(name).get('names') or {}).get('ko') or ui_labels._exercise_name_ko(name)
    equipment = metadata.get('equipment')
    fallback = ui_labels._exercise_name_ko('\x00')
    generic = {name, fallback, *EQUIPMENT}
    for code in ('ko','en'):
        for key, word in ui_labels._bundle(code).items():
            if key.startswith('health.exercise.equipment.'):
                generic.add(word)
                generic.add(qualify_display(fallback,key.rsplit('.',1)[-1],word,code))
    generic.update(ui_labels.exercise_laterality_name(label,'unilateral',code='ko')
                   for label in tuple(generic))
    generic = {_name_key(label) for label in generic}
    missing = []
    if (not isinstance(base, str) or not base.strip() or _name_key(base) in generic
            or any(c in base for c in '\r\n')):
        missing.append('display_name')
    for key in ('movement', 'equipment', 'pattern', 'muscles'):
        if not metadata.get(key):
            missing.append(key)
    for key, values in (('equipment',EQUIPMENT),('pattern',PATTERNS)):
        if metadata.get(key) and metadata[key] not in values:
            missing.append(key)
    # An explicit empty source map means no quantified regional shares;
    # an absent map is incomplete metadata. Never manufacture fractions.
    if metadata.get('subregions') is None:
        missing.append('subregions')
    if 'primary' not in (metadata.get('muscles') or {}).values():
        missing.append('primary_muscle')
    if metadata.get('fatigue') not in ('high', 'med', 'low'):
        missing.append('fatigue')
    if metadata.get('rep_class') not in REP_CLASSES:
        missing.append('rep_class')
    return dict(admissible=not missing, missing=missing,
                display=(ui_labels.exercise_display(name, base, equipment=equipment)
                         if 'display_name' not in missing else None),
                metadata=metadata)


def _load_type(shaped):
    eq = shaped["equipment"]
    if eq in FREEWEIGHT_EQUIPMENT or eq == "band":
        return "freeweight"
    if eq in ("bodyweight", "bodyweight_assist"):
        return "bodyweight"
    return "cable" if eq == "cable" else "machine"


def register_shaped(db, shaped, machine_ref=None):
    """Register an agent-supplied shaped identity in the kit, this turn.

    Returns {code, ko, written: [table...], pending: [reason...]}. Refuses
    (ValueError naming the fields) a shape that misses a creation-gate field.
    A shipped catalog code is never overwritten. ax_exercise needs a machine
    for machine/cable lifts (kit CHECK); without one that row is reported
    pending, the taxonomy rows still land and the cache serves the name."""
    import sqlite3
    bad = validate_shaped(shaped, db)
    if bad:
        raise ValueError("shaped identity missing/invalid: %s" % ", ".join(bad))
    code = shaped["code"]
    if code in CATALOG or code in CLOSE_GAPS:
        return dict(code=code, ko=shaped["ko"], written=[], pending=["shipped"])
    rep_class = shaped.get("rep_class") or (
        "isolation" if shaped["pattern"] == "isolation" else
        "core" if shaped["pattern"] == "core" else "compound")
    fatigue = shaped.get("fatigue") or ("low" if rep_class in ("isolation", "core") else "med")
    load_type = _load_type(shaped)
    record = dict(code=code, ko=shaped["ko"], en=shaped.get("en"),
                  movement=shaped["movement"], equipment=shaped["equipment"],
                  grip=shaped.get("grip"), pattern=shaped["pattern"],
                  muscles=dict(shaped["muscles"]), rep_class=rep_class,
                  fatigue=fatigue, load_type=load_type,
                  laterality=shaped.get("laterality") or "bilateral",
                  source="registered")
    for key in ('aliases', 'knowledge_source', 'equipment_label', 'loading_method',
                'load_basis', 'load_form', 'cues', 'posture', 'support_station',
                'movement_key', 'implement_count', 'attachment', 'grip_width', 'setup_key',
                'owner_variant', 'custom_exercise', 'prep_variant'):
        if key in shaped:
            record[key] = shaped[key]
    if machine_ref:
        record['machine_ref'] = machine_ref
    elif load_type not in ('machine', 'cable'):
        record.update(machine_ref=None, loading_method=None)
    written, pending = [], []
    if db and _os.path.isfile(str(db)):
        try:
            import ax_engine
            lk = ax_engine._lk()
        except Exception:  # noqa: BLE001 -- no kit module: direct rows below
            lk = None
        facade = getattr(lk, "ax_exercise_register", None) if lk else None
        conn = sqlite3.connect(str(db))
        try:
            if facade is not None:
                facade(conn, record, machine_ref=machine_ref)
                written.append("kit:ax_exercise_register")
            else:
                have = _tables(conn)
                def put(table, sql, args):
                    if table in have:
                        conn.execute(sql, args)
                        if table not in written:
                            written.append(table)
                for m, role in sorted(record["muscles"].items()):
                    put("exercise_muscle_map", "INSERT OR IGNORE INTO exercise_muscle_map VALUES (?,?,?)", (code, m, role))
                if shaped.get('update') and 'exercise_movement_grip' in have:
                    conn.execute('UPDATE exercise_movement_grip SET movement=?,equipment=?,grip=? WHERE exercise_name=?',
                                 (record['movement'], record['equipment'], record['grip'], code))
                put("exercise_movement_grip",
                    "INSERT OR IGNORE INTO exercise_movement_grip VALUES (?,?,?,?)",
                    (code, record["movement"], record["equipment"], record["grip"]))
                put("exercise_pattern",
                    "INSERT OR IGNORE INTO exercise_pattern VALUES (?,?)",
                    (code, record["pattern"]))
                put("exercise_fatigue_cost",
                    "INSERT OR IGNORE INTO exercise_fatigue_cost VALUES (?,?,'registered')", (code, fatigue))
                if "ax_exercise" in have:
                    exists = conn.execute("SELECT 1 FROM ax_exercise WHERE exercise_name=?",
                                          (code,)).fetchone()
                    if exists:
                        if shaped.get('update'):
                            # Older kit exercise-add updates maps/patterns,
                            # leaving axis metadata to this catalog adapter.
                            import ax_engine
                            conn.execute('UPDATE ax_exercise SET movement=?,load_type=?,machine_ref=?,updated_at=? WHERE exercise_name=?',
                                ('compound' if rep_class == 'compound' else 'isolation',
                                 load_type, machine_ref if load_type in ('machine', 'cable') else None,
                                 ax_engine.now_iso(), code))
                            written.append('ax_exercise')
                    elif load_type in ("machine", "cable") and not machine_ref:
                        pending.append("ax_exercise:machine_ref")
                    else:
                        try:
                            import ax_engine
                            ulid, agent, ts = (ax_engine.new_ulid(),
                                               ax_engine.owning_agent_for(conn),
                                               ax_engine.now_iso())
                        except Exception:  # noqa: BLE001
                            import time
                            ulid = "01REG%021d" % int(time.time() * 1e6)
                            agent, ts = "warg", "registered"  # estate-scrub:allow(legacy DB slug value, a data contract kept for pre-049 DBs)
                        conn.execute(
                            "INSERT INTO ax_exercise (ulid, owning_agent, exercise_name, "
                            "movement, measure, load_type, machine_ref, status, created_at, "
                            "updated_at) VALUES (?,?,?,?,?,?,?,'active',?,?)",
                            (ulid, agent, code,
                             "isolation" if rep_class == "isolation" else "compound",
                             "hold_sec" if rep_class == "hold" else "reps", load_type,
                             machine_ref if load_type in ("machine", "cable") else None,
                             ts, ts))
                        written.append("ax_exercise")
                else:
                    pending.append("ax_exercise:table")
            conn.commit()
        except sqlite3.Error as exc:
            conn.rollback()
            pending.append("kit_write:%s" % exc)
        finally:
            conn.close()
    else:
        pending.append("kit_db")
    data = _read_cache_copy()
    if not pending:
        if 'aliases' in record:
            record['aliases'] = sorted(set((data.get(code) or {}).get('aliases', [])) | set(record['aliases']))
        data[code] = dict(data.get(code) or {}, **record)
        _write_cache(data)
    return dict(code=code, ko=record["ko"], written=written, pending=pending)


def resolve_or_register(name, db=None, shaped=None, machine_ref=None):
    """One call for every entry/swap/add path: (code, ko, source).

    Known anywhere (shipped table, kit, cache) -> that identity, as is. Unknown
    with an agent-supplied shape -> registered in the kit now, then served.
    Unknown with no shape -> None (ask for the shape; never a nearest lift)."""
    owner_axes = named_axes(name)
    name = bar_loading_name(name)
    if _bare_preacher(name):
        name = preacher_choice(db)
    explicit = _named_preacher(name)
    if explicit:
        name = explicit
    if name in _PREACHER_VARIANTS and db and not kit_identity(db, name):
        import consult_catalog
        code = consult_catalog.register_runtime(db, preacher_shape(name), machine_ref=machine_ref)
        return code, cached_identity(code)['ko'], 'registered'
    if shaped:
        axes = dict(named_axes(name), **owner_axes)
        if axes.get('equipment'):
            shaped = dict(shaped, **axes)
            shaped['load_type'] = _load_type(shaped)
    found = identity(name, db)
    if found:
        return found
    if db:
        import exercise_warehouse
        reviewed = exercise_warehouse.lookup(str(name))
        # A reviewed library row is distinct by construction: the kit's
        # spelling-similarity guard (hack_squat ~ back_squat) must not push the
        # caller into minting a second code for it (AHLT-79).
        shaped = dict(reviewed, new_confirmed=True) if reviewed else shaped
        if shaped:
            found = identity(shaped['code'], db)
            if found:
                return found
    if shaped:
        shaped = dict(shaped)
        shaped.setdefault("ko", str(name))
        import consult_catalog
        code = consult_catalog.register_runtime(db, shaped, machine_ref=machine_ref)
        return code, cached_identity(code)['ko'], "registered"
    return None


def remember(code, ko, source="kit"):
    """Cache a kit-resolved identity's name so every later surface (and a
    re-resolve with no DB in hand) serves the same lift under the same name."""
    if not code or not ko:
        return
    data = _read_cache_copy()
    rec = dict(data.get(code) or {})
    if rec.get("ko") == ko:
        return
    rec.update(code=code, ko=ko)
    rec.setdefault("source", source)
    data[code] = rec
    try:
        _write_cache(data)
    except OSError:
        pass


def refile_proposal(db, code, wrong_codes, session_ids=None):
    """DRY proposal (item 9): logged rows filed under another lift that were
    really `code`. Reads only. Each candidate is (session_id, exercise_name,
    set_seq, weight_kg, reps); applying it is `refile_apply` with confirm=True."""
    import sqlite3
    conn = _ro(db)
    if conn is None:
        return dict(code=code, rows=[], note="no_db")
    try:
        if "workout_sets" not in _tables(conn):
            return dict(code=code, rows=[], note="no_workout_sets")
        q = ("SELECT session_id, exercise_name, set_seq, weight_kg, reps FROM workout_sets "
             "WHERE exercise_name IN (%s)" % ",".join("?" * len(wrong_codes)))
        args = list(wrong_codes)
        if session_ids:
            q += " AND session_id IN (%s)" % ",".join("?" * len(session_ids))
            args += [int(s) for s in session_ids]
        rows = [tuple(r) for r in conn.execute(q + " ORDER BY session_id, set_seq", args)]
    except sqlite3.Error as exc:
        return dict(code=code, rows=[], note=str(exc))
    finally:
        conn.close()
    return dict(code=code, rows=rows, from_codes=list(wrong_codes),
                session_ids=list(session_ids or []), applied=False)


def refile_apply(db, proposal, confirm=False):
    """Apply a refile_proposal. Never silent: without confirm=True nothing is
    written and the proposal comes back unchanged."""
    import sqlite3
    if not confirm:
        return dict(proposal, applied=False, note="confirm_required")
    conn = sqlite3.connect(str(db))
    try:
        n = 0
        for sid, old, seq, _kg, _reps in proposal["rows"]:
            n += conn.execute("UPDATE workout_sets SET exercise_name=? WHERE session_id=? "
                              "AND exercise_name=? AND set_seq=?",
                              (proposal["code"], sid, old, seq)).rowcount
        conn.commit()
    finally:
        conn.close()
    return dict(proposal, applied=True, updated=n)




# Equipment for the original seed rows (new catalog rows carry it above).
# Display resolution uses these same identities without opening a database.
LEGACY_EQUIPMENT = {
    "back_squat": "barbell",
    "v_squat": "v_squat_machine",
    "bulgarian_split_squat": "dumbbell",
    "single_leg_extension": "machine",
    "deadlift": "barbell",
    "rdl": "barbell",
    "leg_curl": "machine",
    "seated_calf_raise": "machine",
    "standing_calf_raise": "machine",
    "barbell_row": "barbell",
    "chest_supported_t_bar_row": "t_bar",
    "chinup": "bodyweight_assist",
    "pullup": "bodyweight_assist",
    "lat_pulldown": "cable",
    "pendlay_row": "barbell",
    "incline_barbell_press": "barbell",
    "incline_dumbbell_press": "dumbbell",
    "chest_press_machine": "machine",
    "overhead_press": "barbell",
    "overhead_press_smith_seated": "smith_machine",
    "cable_fly": "cable",
    "face_pull": "cable",
    "cable_lateral_raise": "cable",
    "tricep_pushdown_rope": "cable",
    "tricep_overhead_extension": "cable",
    "cable_crunch": "cable",
    "bicep_curl": "barbell",
    "preacher_curl": "ez_bar",
    "incline_dumbbell_curl": "dumbbell",
    "hammer_curl": "dumbbell",
    "reverse_pecdec": "machine"
}

# Equipment for the reviewed movement/prep rows. Mobility/stretch rows use
# the body alone; apparatus is explicit rather than inferred from display text.
DRILL_EQUIPMENT = dict.fromkeys((
    'hip_knee_mobility', 'ankle_mobility', 'cat_cow', 'thoracic_rotation',
    'shoulder_circles', 'wrist_circles', 'leg_swing', 'worlds_greatest_stretch',
    'hamstring_sweep', 'hip_flexor_stretch', 'doorway_pec_stretch',
    'sleeper_stretch', 'glute_bridge', 'dead_bug', 'bird_dog',
    'copenhagen_plank', 'bodyweight_good_morning', 'hip_hinge_drill',
    'stretch_quads', 'stretch_hamstrings', 'stretch_hip_flexors',
    'stretch_glutes', 'stretch_calves', 'stretch_chest', 'stretch_lats',
    'stretch_shoulders', 'stretch_triceps', 'stretch_forearms',
    'mountain_climber', 'jumping_jack', 'high_knee_march', 'squat_jump', 'leg_raise'), 'bodyweight')
DRILL_EQUIPMENT.update(adductor_squeeze='ball', hip_adduction_machine='machine',
    cable_external_rotation='cable', dumbbell_halo='dumbbell',
    band_external_rotation='band', pallof_press='band', band_pull_apart='band',
    band_good_morning='band', box_jump='box', reverse_pec_deck_fly='machine',
    loop_band_external_rotation='mini_band', band_glute_bridge='band',
    band_assisted_triceps_stretch='band', band_assisted_calf_stretch='band',
    band_assisted_hamstring_stretch='band',
    single_leg_deadlift='dumbbell', standing_cable_press='cable')


def qualify_display(name, equipment, word, code='ko'):
    """Qualify a catalog name once while preserving established word order."""
    if not word:
        return name
    tokens = [word]
    if equipment == 'smith_machine':
        tokens += ['스미스'] if code == 'ko' else ['Smith']  # estate-scrub:allow(Smith machine search token)
    if equipment == 't_bar':
        tokens += ['T바', '티바'] if code == 'ko' else ['T-Bar', 'T Bar']
    return name if any(t.casefold() in name.casefold() for t in tokens) else word + ' ' + name


def display_equipment(name):
    known = ((CATALOG.get(name) or CLOSE_GAPS.get(name) or {}).get('equipment')
             or LEGACY_EQUIPMENT.get(name) or DRILL_EQUIPMENT.get(name))
    return known or (cached_identity(name) or {}).get('equipment')


# Exact spoken entity words, independent of a pad/bench supporting the lift.
_EQUIPMENT_WORDS = {
    'ez_bar': ('이지바', 'ez바', 'ezbar', 'ez_bar'),
    'dumbbell': ('덤벨', 'dumbbell'), 'barbell': ('바벨', 'barbell'),
    'kettlebell': ('케틀벨', 'kettlebell'), 'cable': ('케이블', 'cable'),
    'smith_machine': ('스미스', 'smith'),
}
from movement_semantics import equipment_variants as _equipment_variants
_PREACHER_VARIANTS = dict(preacher_curl='ez_bar', **{
    code: row['equipment'] for code, row in _equipment_variants().items()
    if row['base'] == 'preacher_curl'})


_BAR_LOADING_WORDS = {
    'fixed': ('일체형', '고정식', '고정바'),
    'plate_loaded': ('원판끼우는', '원판끼는'),
}


def bar_loading_name(words):
    """Loading prose qualifies the bar; it does not create another exercise."""
    import re
    text = re.sub(r'고정\s*(?=바벨)', '', str(words))
    for aliases in _BAR_LOADING_WORDS.values():
        for alias in aliases:
            text = re.sub(r'\s*'.join(map(re.escape, alias)), '', text)
    return text.strip()


def named_axes(words):
    text = _name_key(words).replace('프리쳐', '프리처')
    result = {}
    for station, aliases in {
            'preacher_bench': ('프리처벤치', 'preacherbench'),
            'incline_bench': ('인클라인벤치', 'inclinebench'),
            'flat_bench': ('플랫벤치', 'flatbench')}.items():
        if any(alias in text for alias in aliases):
            result['support_station'] = station
            for alias in aliases:
                text = text.replace(alias, '')
    found = [eq for eq, aliases in _EQUIPMENT_WORDS.items()
             if any(word in text for word in aliases)]
    if len(found) == 1:
        result['equipment'] = found[0]
    methods = [method for method, aliases in _BAR_LOADING_WORDS.items()
               if any(word in text for word in aliases)]
    if len(methods) == 1:
        result['loading_method'] = methods[0]
    for posture, aliases in {'standing': ('스탠딩', 'standing'),
            'seated': ('시티드', 'seated'), 'lying': ('라잉', 'lying'),
            'incline': ('인클라인', 'incline')}.items():
        if any(alias in text for alias in aliases):
            result['posture'] = posture
    return result


def _preacher_text(name):
    text = _name_key(name).replace('프리쳐', '프리처')
    for suffix in ('으로', '로'):
        if text.endswith(suffix):
            text = text[:-len(suffix)]
            break
    return text


def _bare_preacher(name):
    return _preacher_text(name) in ('프리처컬', 'preachercurl')


def _named_preacher(name):
    if name in _PREACHER_VARIANTS:
        return name
    text = _preacher_text(name)
    if '프리처' not in text and 'preacher' not in text:
        return None
    eq = named_axes(text).get('equipment')
    if not eq and any(word in text for word in ('머신', '기계', 'machine')):
        eq = 'preacher_curl_machine'
    rest = text
    for word in ('프리처', 'preacher', '컬', 'curl', '벤치', 'bench',
                 '머신', '기계', 'machine', *[w for ws in _EQUIPMENT_WORDS.values() for w in ws]):
        rest = rest.replace(word, '')
    if not rest:
        return next((code for code, equip in _PREACHER_VARIANTS.items() if equip == eq), None)
    return None


class EquipmentChoiceRequired(ValueError):
    def __init__(self, codes):
        import ui_labels
        self.options = [(code, ui_labels.exercise_ko(code)) for code in codes]
        self.card = [ui_labels.i18n('health.setup.variant.pick',
            name=ui_labels._exercise_name_ko('preacher_curl'),
            labels=' / '.join(label for _, label in self.options))]
        super().__init__(self.card[0])


def preacher_choice(db, session_id=None):
    """Only gym evidence chooses a bare movement; a seed is not gym evidence."""
    import sqlite3
    import machine_capture
    import equipment_registry
    gym = machine_capture.session_gym(db, session_id) if db else None
    recorded = set()
    conn = _ro(db)
    if conn is not None:
        try:
            if gym is not None:
                try:
                    rows = conn.execute('SELECT DISTINCT s.exercise_name FROM workout_sets s '
                        'JOIN workouts w ON w.id=s.session_id WHERE w.place_id=?', (gym,)).fetchall()
                except sqlite3.Error:
                    rows = conn.execute('SELECT DISTINCT s.exercise_name FROM workout_sets s '
                        'JOIN ax_machine m ON m.ulid=s.machine_ref WHERE m.gym_id=?', (gym,)).fetchall()
                for code, in rows:
                    if code in _PREACHER_VARIANTS:
                        recorded.add(code)
                for code in _PREACHER_VARIANTS:
                    if equipment_registry.link_get(db, gym, code):
                        recorded.add(code)
                for code, in conn.execute('SELECT e.exercise_name FROM ax_exercise e '
                        "JOIN ax_machine m ON m.ulid=e.machine_ref WHERE m.gym_id=? AND m.status='active'",
                        (gym,)):
                    if code in _PREACHER_VARIANTS:
                        recorded.add(code)
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    if len(recorded) == 1:
        return next(iter(recorded))
    # Unrecorded != absent: offer the known kinds as well as recorded ones.
    raise EquipmentChoiceRequired(sorted(recorded) + [c for c in _PREACHER_VARIANTS if c not in recorded])


def preacher_shape(code):
    from exercise_identity import resolve
    import ui_labels
    facts = resolve(code)
    return dict(code=code, ko=ui_labels.exercise_ko(code), movement='curl',
        movement_key='preacher_curl', equipment=facts['equipment'],
        loading_method=facts.get('loading_method'),
        support_station=facts.get('support_station'),
        implement_count=facts['implement_count'], load_basis=facts['load_basis'],
        laterality=facts['laterality'], grip=facts['grip'], pattern='isolation',
        muscles={'biceps': 'primary'}, fatigue='low', rep_class='isolation',
        knowledge_source='movement_semantics:preacher_curl')


if __name__ == "__main__":
    sys.exit(main(sys.argv))


# Explicit reviewed variant relationships. Destinations must be full catalog
# identities; no string modifier or equipment inference creates an exercise.
EXECUTION_VARIANTS = {
    'dumbbell_row': {'unilateral': 'dumbbell_row'},
    'cable_row': {'unilateral': 'single_arm_cable_row'},
    'seated_cable_row': {'unilateral': 'single_arm_cable_row'},
    'cable_lateral_raise': {'unilateral': 'cable_lateral_raise'},
    'seated_leg_curl': {'unilateral': 'seated_single_leg_curl'},
    'leg_curl': {'unilateral': 'single_leg_lying_curl'},
    'leg_extension': {'unilateral': 'single_leg_extension'},
}


def execution_variant(name, kind):
    """Resolve the relationship to a real identity before prescribing it."""
    target = (EXECUTION_VARIANTS.get(name) or {}).get(kind)
    if target is None:
        return None
    from exercise_identity import resolve
    identity = resolve(target)
    if kind == 'unilateral' and identity.get('laterality') != 'unilateral':
        return None
    return dict(name=target, identity=identity)
