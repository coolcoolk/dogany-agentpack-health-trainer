# Live workout v2 interface freeze (WP0)

This package defines importable, strict JSON wire contracts. It does not start a
session, migrate an installed kit, publish a message, run a timer, or implement
M1/M2. Import with `payload/service/health` on the module search path:

```python
from v2 import CommandEnvelope, CommitReceipt, PreparedNext, TrainerDecision
command = CommandEnvelope.from_json(envelope_json)
wire = command.to_json()
assert CommandEnvelope.from_json(wire) == command
```

Every contract rejects missing required fields, extra fields, wrong primitive
types (including booleans as integers), invalid enums and malformed nested
values. Objects support mapping access, defensive `to_dict()`, `from_dict()`,
`to_json()` and `from_json()`. `.SCHEMA` is an inspectable JSON Schema subset;
validation is stdlib-only. Duplicate JSON keys and non-finite JSON are rejected.
Loads are integer grams; fresh times/durations are integer UTC milliseconds.
An actual load can be null for an unloaded preparation step; it is never silently
coerced to a measured zero. Zero implements represents bodyweight/no equipment;
the writer checks count against the pinned variant.
IDs are positive integers for canonical workout/lift/set rows and nonempty
strings for event, policy, evidence, approval and transport identities.

## Frozen producer/consumer boundaries

Current additive interface revision: `schema.INTERFACE_VERSION = "2.2"`
(A2); trainer catalog revision: `schema.CATALOG_VERSION = 5` (previously 4).
The v2 wire discriminator and kit SQL schema remain 2. Additive amendments
bump the interface revision and affected catalog with producer/consumer goldens
in the same revision; they do not renumber unrelated command or storage fields.

| Interface | Module / public symbols | Producer → consumer |
|---|---|---|
| Kit target schema | `kit_schema.TABLE_COLUMNS`, `SCHEMA_VERSION`, `MIGRATION_REQUIREMENTS`; `docs/design/v2-kit-migration-draft.sql` | WP1 migration → writer/readers, WP4 gate |
| Commands | `commands.CommandEnvelope`, `COMMAND_ARGS`, `COMMAND_ACTORS`, `CommandWriter.apply(conn, command)` | member/trainer/scheduler adapters → WP1 |
| Commit receipt | `CommitReceipt` | WP1 → WP2/WP3/WP4 |
| Prepared view | `PreparedNext`, `TrainerPreparer.prepare_next(session_id, revision)` | WP1/pure view builder → WP2 |
| Trainer AST | `TrainerDecision`, `DECISION_OPS`, `Template`, `TypedSlot`, `SLOT_TYPES`, `validate_decision` | WP2 → WP1 approval transaction/compiler |
| Policy and catalog | `PolicyRule`, `PolicyBundle`, `POLICY_KEYS`, `CatalogEntry`, `EquipmentSnapshot`, `Evidence` | pinned kit facts → calculator/trainer/compiler |
| Approved language | `TrainerApproval` | WP1/WP2 → WP3 |
| Composed frame | `Frame`, `EndCard`, `validate_frame`, `LiveSessionFrameGate` | sole publisher → M1 final send seat |
| Publisher/clock | `SessionPublisher`, `SessionScheduler`, `OutboxIntent` | WP1 outbox/clock → WP3 |
| Surfaces and delivery | `Surface`, `DeliveryJournalEntry`, `SURFACE_KINDS`, `PUBLISH_STAGES`, `JOURNAL_STATES`, `DELIVERY_STATES` | WP3 → recovery/WP4 evidence |
| Native callback installation | `CallbackCapability`, `CapabilityChallenge`, `CapabilityReceipt`, `CallbackAcknowledgement`, `validate_capability_response`, `CallbackBridge` | M2 installer/real handler → session-open |
| Acceptance specifications | `fixtures.Scenario`, `load_scenarios`, `require_archival_prep`, `skeleton_results`; `tests/fixtures/v2/C00.json` … `C21.json` | shared WP0 data → WP1–WP4 gate |

**Changing a frozen interface requires producer and consumer acceptance fixture
updates in the same revision.** Updating only a schema or one implementation is
not compatible. Golden round trips live in `tests/fixtures/v2/contracts/`, one
for every command and every named slot, with all other public wire types.
These golden examples are synthetic contract data, not a human-reviewed coaching
catalog or archival F14 export. Schemas, units, field meanings, enumerations and failure states are all part of
the freeze. Protocol method bodies intentionally have no implementation.

## Binding and authority

All 29 section 3.3 commands have separate strict argument schemas. Absent
`scope` on `change_load`/`change_reps` means `current_and_remaining`; a serializer
preserves omission rather than inventing a field. `start` uses a reserved stable
session ID; capability verification must precede insertion. Adapters translate
Done to explicit selected reps/count, preserving actual vs target dose. RIR 4+
is `{rir: 4, rir_is_lower_bound: true}`. Reclassification uses canonical `ramp`
for warm-up, not a new stored `warmup` set kind. Token handles are 128-bit hex;
callback payload is `flow2|<handle>|<opaque selector>` and must be below 64 UTF-8
bytes; selectors are 1–24 ASCII letters, digits, underscores or hyphens. Selector resolution, member/chat binding, authentication, stage, revision,
policy approval and idempotency are writer/bridge responsibilities, not inferred
from schema validity. A bare receipt is not delivery acknowledgement.

`TrainerDecision` parsing validates AST shape. Before approval, call
`validate_decision` with the current `PreparedNext` and pinned reviewed template
catalog. It rejects stale bindings, unknown/unreviewed copy, variant/cadence
mismatch, untyped literals/references and incompatible slot types. Supported
slots are Load, PlateDeltaPerSide (signed grams), PlateTotalPerSide, Reps, Count, RIR,
Duration (milliseconds), LiftName, SetOrdinal and EvidenceClaim. Each resolved
slot carries the snapshot receipt ID. EvidenceClaim references an explicit
matching evidence ID, scope and observation time; entry evidence cannot become
a session-wide claim. Template review owns the classification of factual copy;
structural validation does not prove arbitrary catalog copy true.

`Count.value` is `{value: positive integer, unit: "breaths" | "steps"}`,
bound from `next.target_count` and `next.target_unit`. Reps remain Reps;
seconds remain Duration. The counted-dose templates remain proposed copy.
`CatalogEntry.top_hold_ms` is an optional positive integer catalog fact. The
catalog producer pins `movement_semantics.leg_extension.top_hold_ms = 1000`
(owner selection, 2026-10-14 13:18 KST) into the leg-extension entry. The runtime
binds this fact as `TopHold: Duration`; the `hold` cue placeholder must reference
that slot, never target or elapsed rest. Missing facts fail cue validation rather
than inventing a duration. Catalog facts participate in the dependency digest,
so changing a hold invalidates rest-end reuse. No SQL change is required.
The leg-extension `full` and `tip_a` entries are owner-approved; all other shipped
copy remains proposed. Their `{hold}` renders as `1초` from the catalog fact, and
the numeric-copy guard remains unchanged. A2 producer/consumer goldens are the
`*-hold.json` contracts, exercised through approval and runtime compilation.
`PreparedNext.rest.elapsed_ms` is a required nonnegative integer supplied by
the clock owner from the rest-start event (zero when no rest has started).
It is independent of the existing `next.target_rest_ms` and `rest_deadline_at`.
The trainer only binds it as `RestElapsed: Duration`, never reads a clock or
calculates elapsed time. At early/rest-end release the resulting receipt supplies
the elapsed value; it is intentionally outside the stable semantic dependencies
so a new approval can rebind it. The optional `trainer.rest_elapsed` template is
also proposed. Existing `workouts.rest_started_at` and accepted event timestamps
suffice for the projection; no SQL column or migration change is needed.

A proposed load literal is allowed only in a decision/command. After a change,
the compiler resolves speech against the **resulting** committed snapshot and
receipt. It cannot publish the pre-change resolved slot values. A rest-end
rebind requires byte-identical semantic dependencies and a new revision-bound
approval. The dependency structure includes next row/prescription/actual effort,
variant, policy/catalog, cue index, session epoch and rest epoch.

Speech has one `speech` field with a discriminated segment union:

* `mode: template`, `template_id`, typed `slots`: reviewed copy.
* `mode: template`, `cue_id`, `catalog_version`, typed `slots`: reviewed cue.
* `mode: free`, `text`: trainer prose, permitted only when the effective
  `trainer.free_prose` policy is enabled; `validate_decision` defaults it off.

`free_prose_guard.json` is the frozen lexical denylist of English/Korean number
words and lifecycle/evidence/plate claim terms. The guard checks original and
NFKC-normalized numeric characters, invisible format characters, English words
and Korean substrings (including compound number words). It deliberately can
reject innocent Korean words containing a number syllable. **This is a guard,
not a proof**: paraphrases, typos, indirect claims and facts outside the list
cannot be exhaustively recognized. Enabling prose weakens the construction-based
speech guarantee. No factual-correctness claim follows from passing this guard.

`proposed_policy.json` includes section 7's proposed 5-rep cap, 8/5/2/1 taper,
rest fixtures, RIR vocabulary and default-off free prose. Every rule has
`approval_status: proposed`; these are not owner-approved production defaults.
Relative-load predicate thresholds use integer basis points (10000 = 1.0).
Missing heavy-selector thresholds, effort/history settings, activation rules,
equipment grids/inventories require supplied policy/facts. No e1RM, inventory,
unknown add-on or historical timestamp is fabricated by WP0.

## Transport and migration limits

`validate_frame` checks receipt/current revision/epoch binding; it is not the
installed M1 hook and does not authenticate a sender or prove compiled text.
M1 must buffer every model byte before send, validate approval/lease, fence old
turns even after CLOSED, and drain old in-flight operations. Publishing order is
retire markup → neutralize old numeric text → edit table → edit trainer → attach
keyboard → acknowledged. Unknown retirement withholds activation. Ambiguous
new sends become uncertain/quarantined, never blindly retried. Surface registry
uniqueness covers current records; the journal and real transport reconciliation
must also account for retired messages. No protocol return implies that an
unacknowledged frame is visible or active.

The SQL file is an executable **empty staging database target-schema draft**,
not an ALTER migration against arbitrary installed kit versions. It refuses an
existing schema. `kit_schema.py` lists the final migration's mandatory preflight
and reconciliation work. WP1 must preserve all actual kit columns/triggers,
convert/import exact legacy history, update every history reader, negotiate a
real kit schema version and reconcile old keyboards before activation. The
extra `member_id` makes the one-open-workout constraint explicit; the final kit
migration must map its actual member authority. Legacy `recorded_at` TEXT is
retained byte-for-byte; new event timestamps use UTC ms. SQL cannot enforce the
writer-service ACL or authenticate correction events. This draft is never
installed by the pack.

## Acceptance and verification

```sh
env -u PROJECT_ROOT -u PYTHONPATH PYTHONDONTWRITEBYTECODE=1 \
  python3 -B tests/v2/test_contracts.py
python3 -B tools/session-gate/v2_freeze.py
```

The skeleton loads every case and prints **NOT_IMPLEMENTED** for all 22, exiting
**2**. It does not call the old harness or count loading/round trips as workout
acceptance. Each JSON preserves verbatim design inputs/assertions plus structured
lanes, branches, explicit expected values and dependencies. `arrange` names are
fixture setup obligations; WP4 resolves them to actual installed snapshots.
`tap` selectors must come from the current transport keyboard. Checkpoints must
include DB, transport, clock and model journal. Global `G.json` assertions apply
after each input **and each transport operation**.

`F14.json` explicitly records missing immutable artifacts, history dates/machine
identity and the eighth archived drill. `require_archival_prep` fails until an
actual hashed eight-row export is present and validates its uniqueness, doses,
units and order. No substitute eighth drill is supplied. WP1–WP4 implementation,
real callback/model/clock routes, screen review and latency evidence remain
required for the whole-workout gate.
