"""Target schema description for the kit-owned migration DRAFT.

The SQL is a fresh staging-schema draft, deliberately refusing an existing kit
DB. WP1 must rebuild the existing tables with their full kit-owned columns,
validate the old trigger fingerprint, and reconcile imports before cutover.
No migration is installed or executed by importing this package.
"""
SCHEMA_VERSION = 2
TIMESTAMP_UNIT = "utc_integer_ms"
LOAD_UNIT = "integer_grams"
TABLE_COLUMNS = {
    "workouts": "id date type note member_id session_version revision phase active_lift_id active_set_id action_token_hash action_kind input_stage policy_bundle_id catalog_version session_epoch rest_epoch rest_started_at rest_deadline_at rest_duration_ms closed_at close_reason kcal_status".split(),
    "workout_lifts": "id session_id exercise_id exercise_name slot_num order_index status closed_reason closed_revision execution_index variant_id machine_ref implement_resolution_id".split(),
    "workout_sets": "id session_id exercise_name slot_num set_seq set_kind weight_kg reps rir target_reps hold_sec drill_code machine_ref raw_input recorded_at lift_id row_status step_order target_load_g target_rir_min target_rir_max target_rest_ms target_unit target_count target_hold_sec actual_hold_sec actual_unit rir_is_lower_bound actual_source prescribed_revision recorded_revision policy_bundle_id basis_event_id equipment_snapshot_id".split(),
    "session_commands": "session_id command_id event_version actor expected_revision input_digest event_type input_json committed_revision receipt_json accepted_at source_message_id undo_of".split(),
    "session_outbox": "session_id revision frame_kind session_epoch rest_epoch view_digest trainer_approval_id not_before_at state stage attempts lease_fence last_error".split(),
    "session_surfaces": "session_id surface_kind chat_id message_id published_revision body_digest markup_digest markup_state delivery_key receipt_id".split(),
    "session_trainer_approvals": "id session_id base_revision view_digest decision_json cue_ast dependency_digest policy_bundle_id catalog_version expires_epoch status".split(),
    "session_equipment_snapshots": "id session_id catalog_version variant_id machine_ref grid_version inventory_version load_basis implement_count mounted_load_g evidence_id".split(),
    "session_evidence": "id session_id event_id kind value unit scope observed_at source_kind source_ref".split(),
    "session_delivery_journal": "journal_seq operation_id session_id command_id revision frame_kind sender surface_kind message_id callback_digest session_epoch rest_epoch operation request_digest state acknowledged_result latency_ms error artifact_digest delivery_key lease_fence".split(),
    "training_policy_bundles": "id owner_id version parent_defaults_version effective_at digest".split(),
    "training_policy_rules": "bundle_id key value_type value_json scope source_ref source_date approval_status".split(),
}
ROW_STATUSES = ("planned", "logged", "void", "omitted")
ACTUAL_SOURCES = ("tap_confirmed", "typed", "legacy_unknown")
HISTORY_PREDICATE = "row_status = 'logged'"
MIGRATION_REQUIREMENTS = (
    "Offline isolated copy; no active v2 session; negotiate kit schema version",
    "Reject unknown legacy trigger set; preserve machine-known validation",
    "Rebuild preserving ALL existing kit columns, indexes, FKs and end fields",
    "Import legacy rows logged/legacy_unknown retaining IDs, raw timestamps and NULL actuals",
    "Reject ambiguous legacy open lifecycle/prescription conflicts until explicit reconciliation",
    "Keep legacy session/exercise/set_seq uniqueness and never reuse set_seq",
    "Update all analytics/history readers to logged rows only before activation",
    "Retire every legacy action surface and verify real capability challenge before activation",
    "Writer service enforces BEGIN IMMEDIATE, idempotent receipt, one revision, atomic outbox",
)

# SQLite affinities are also frozen; timestamps other than legacy recorded_at
# and source_date use INTEGER, weight_kg alone retains the kit REAL boundary.
_INTEGER_COLUMNS = set("session_version revision active_lift_id active_set_id catalog_version session_epoch rest_epoch rest_started_at rest_deadline_at rest_duration_ms closed_at session_id slot_num order_index closed_revision execution_index set_seq reps rir target_reps hold_sec lift_id step_order target_load_g target_rir_min target_rir_max target_rest_ms target_count target_hold_sec actual_hold_sec rir_is_lower_bound prescribed_revision recorded_revision event_version expected_revision committed_revision accepted_at base_revision expires_epoch implement_count mounted_load_g not_before_at attempts lease_fence published_revision observed_at journal_seq latency_ms version effective_at".split())
TABLE_TYPES = {
    table: {column: ("REAL" if column == "weight_kg" else "INTEGER" if column in _INTEGER_COLUMNS or (column == "id" and table in ("workouts", "workout_lifts", "workout_sets")) else "TEXT") for column in columns}
    for table, columns in TABLE_COLUMNS.items()
}
