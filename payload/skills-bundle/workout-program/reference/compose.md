# THE COMPOSE STEP (model lane)

Read when: program-plan returns a `compose` move (or `sessions` sent changed
sessions back). No user message; answer with `program-plan answer --stage
compose` in the move's `answer` payload shape.

## automatic drafts

The tool proposes a deterministic draft from the rulebook. These quality
rules govern automatic proposals; a safe explicit owner decision uses the
scoped authority record and returns policy trade-offs as facts:
- order: main -> compounds -> isolations -> core (region blocks, never
  revisit a region).
- main slot guaranteed per session (a compound in the session's main
  pattern).
- region integrity: every lift stays inside the session's assigned regions.
- at least one in-region unilateral lift when a practice slot is required; no maximum
  (minimum 1).
- goal practice picks (kit `handoff.practice`; rules as data in
  compose_rank_rules.json `practice_effects`), each one per session:
  - `unilateral`: the practice slot above (`E-UNILATERAL`).
  - `core`: a loaded core lift (`E-CORE-PRACTICE`; a breath/whole-body row
    does not count).
  - `breath_trunk`: slot `breath_trunk` -- a controlled movement, the
    roll-down (`E-BREATH-TRUNK`, exactly one). Pilates is slow controlled
    movement, not a hold: hollow hold does not fill this slot and no other
    slot offers it (`withheld_names`).
  - `whole_body`: slot `whole_body` -- bear crawl, or a light Turkish
    get-up when an open floor is on record; the pick is the get-up's
    technical opt-in; light dose from `practice_dose` (`E-WHOLE-BODY`,
    exactly one).
  - `mobility_flow`: the tool opens every session with a 5-minute flow of
    three drills (world's greatest stretch, cat-cow, ...) before the prep,
    none repeating the prep; drills reaching a caution site go first --
    a warm-up moves the site, never skips it (`E-MOBILITY-FLOW`).
  - `conditioning`: the tool ends every session with a 7-minute interval
    finisher (30 s hard / 30 s easy x 7: bike or rower at a gym, a
    bodyweight interval at home, none loading a caution site), before the
    cardio and cooldown (`E-CONDITIONING`).
  - `power`: right after the prep, before the first lift, one explosive
    move, low dose (3 x 3-5, full rest): box jump at a gym; kettlebell swing
    when a knee/ankle/foot caution rules out landing; med-ball slam only
    with its ball + throwing space on record; squat jump at home without a
    kettlebell. hinge moves avoid back/lower-back/hip cautions; no allowed
    move -> light speed sets (3 x 3, as fast as possible) of the session's
    first lift, which compose already screened; no lift at all ->
    `E-POWER`. the pick is the
    swing/slam's technical opt-in for this block only; the lift pool is
    unchanged.
  - `mixed_circuit`: a 10-minute no-rest circuit after the last lift, light
    load, 40 s per station x rounds (row/bike, kettlebell, bodyweight; home
    and caution fallbacks; never a lift of that session), on 1-2 sessions a
    week (`circuit_sessions`: floor(2 x rotation length / weekly days), at
    least one, spread evenly; `E-MIXED-CIRCUIT`).
  - `conditioning` + `mixed_circuit` (two picks): never stacked -- the
    circuit replaces the interval finisher on its sessions, every other
    session keeps the finisher (`E-END-STACK`); the budget reserves the
    longer one (10 min), not both.
  - legacy `unilateral` / `core` (the kit no longer offers them; a stored
    answer still composes as before).
  breath/whole-body rows appear ONLY in their own slot; flow, power,
  finisher and circuit minutes come out of the lift budget (a short window
  can fail the volume floor: fewer lifts fit). the model never sends these
  blocks -- the tool composes them.
- set cap 4 per lift.
- session lift budget from the time window (compound 12 min / isolation 8
  min + 2 min setup, minus prep/cooldown/cardio; hard cap 7 lifts).
- auto prep: mobility + activation drills, at most 4 total / 2 per category.
  An explicit owner add uses `program-plan prep-add` (reference/design-data.md),
  can exceed four drills / five minutes, and is retained after regeneration.
  This auto shortlist is not a whitelist for owner-requested drills.
- common-gym lifts only by default; a limited-equipment lift needs the
  matching facility on record.
- The engine doses automatic proposals. Explicit owner decisions stand through
  validation, regeneration, publication and daily serving. Policy findings are
  structured facts for copy review; safety contraindications
  and malformed data need resolution. Diagnostics remain internal.

## answer

- Accept the lift draft with `{"accept": true}`, or submit the edited draft.
  After fitting, complete the silent `prep_difficulty` composition substage below
  before the sessions preview. Lift acceptance alone does not compose mat order.
- Structured facts (trade-offs, weekly totals, durations) are data for review.
  New warning sentences require copy review; do not paraphrase placeholder keys
  into owner copy. Relay existing approved fixed copy (`say`) verbatim.
- Owner-pick authority: the user's explicit named changes (exercise, variant,
  placement, omission, order, dose) are recorded as asked. Refuse only safety
  (pain triage, caution-site veto) and malformed data. Never tell the user
  candidate counts, shortlists, exclusion lists or validator codes. A scoped
  pick never records a permanent dislike.
- For consultation changes, use `program-plan answer --stage sessions` with
  `pick: change`, verbatim `owner_words` (all owner messages in the turn,
  including corrections), `owner_edit_days: [all changed day codes]`, and
  `edits: {day: [operations]}`. Send EVERY day the owner named in ONE call,
  including already-confirmed days; `day` is the review cursor, never the edit
  scope. Apply a correction to the combined intent before calling the tool.
  For example, while reviewing lower B, a correction assigning Pallof press to
  lower A and Zercher squat to B means replace A's reverse crunch with
  `pallof_press` AND B's kickback/plank with `single_leg_deadlift`/`zercher_squat`.
  Keep A's confirmation; show its changed card once alongside B's review.
  Never defer an edit until the first-workout question or send `pick: ok` with
  edits. A failed or incomplete change blocks completion: correct and apply
  the full request before approving. If passing `owner_words` for approval
  alone, explicitly declare `owner_edit_days: []`. Code does not
  interpret Korean: choose the action from the owner's meaning. Each operation is
  `{op: add|replace|remove|variant, target?, exercise?, after?}`. `add` preserves
  every existing lift and appends unless `after` names an existing lift;
  `replace` needs an explicit target; `remove` needs only its target. Never turn
  ADD into REPLACE. Keep the barbell deadlift when adding a one-leg deadlift.
- `variant` patches the target's identity fields without changing its catalog ID.
  Keep equipment, laterality, load_form, grip/display_grip, posture and the owner's
  setup text (`owner_variant`) as supplied. Use the shared name/load composer;
  variants are persisted through publication and the common program reader.
  A different execution does not inherit the prior variant's working load.
- Resolve catalog aliases first. A catalog miss is the agent's resolution task:
  search the knowledge warehouse first, then use exercise knowledge. Never tell
  the owner a named lift cannot be added because it is off-list, never save an
  empty custom stub, and never ask the owner for muscle classes. Only if the
  exercise name itself is unknown or ambiguous, ask ONE short identification
  question, then resolve it. The owner may correct inferred facts later.
  The consultation and workout add/swap lanes read the warehouse library on an
  exact name/alias miss, before consuming agent knowledge. Bind
  `HEALTH_EXERCISE_LIBRARY` to its JSON file or `DOGANY_KNOWLEDGE_DIR` to the
  warehouse root; the installed knowledge path and repository sibling are also
  probed. Missing/ambiguous/unsupported records retain the agent-resolution
  path. Explicit `update` corrections retain the supplied facts.
  A warehouse alias for a shipped identity reuses that identity. If the kit
  flags a genuinely ambiguous near-match, identify it once; `new_confirmed`
  forwards an owner's confirmation that it is a distinct exercise. Never set
  this flag speculatively or ask for muscle taxonomy.
  Explicit physical `machine_ref` bindings survive knowledge lookup; that
  machine's recorded loading method takes precedence over a family default.
- Supply `catalog_exercises` alongside the typed edit. Each resolved record has
  `code`, `ko`, `aliases`, `movement` (motion family), `equipment` (taxonomy
  implement), `equipment_label`, `pattern`, `muscles` ({node: primary|secondary}),
  `laterality` (bilateral|unilateral), `load_type`
  (freeweight|machine|cable|bodyweight), `loading_method` for machines
  (plate_loaded|stack|cable), and `knowledge_source` (warehouse item or source URL;
  explicitly label own exercise knowledge). `rep_class` and `fatigue` may also
  be supplied. Keep cues empty unless sourced. Never infer a machine's brand,
  starting resistance, weight increment, plate inventory, or working load.
  The tool calls kit exercise-add and the shared catalog adapter, with a
  provisional machine where needed. Existing custom names upgrade to the full
  catalog identity, preserving recorded set keys. No per-exercise allowlist.
- The existing exercise row shows the name and muscle map. Use the existing
  warning slot for a caution; it never substitutes or blocks an explicit owner
  choice. Do not build a new card layout. State the resolved implement, pattern,
  laterality and load convention in one line using approved copy only; any new
  sentence must be queued for copy review with its exact text. Plate-loaded
  machines record added plates in kg and never add a bar's weight.
- `exercise-preference un-exclude <exercise> --db <db>` (or `restore`) retires
  exclusions through the kit and preserves history. Use exclude only for an
  explicit durable dislike; never to promote a choice past a shortlist.
- Policy findings are structured facts with neutral `consult.warning.*` keys
  and `copy_status: candidate_required`. These are copy-review placeholders.
  Do not invent warning or custom-confirmation sentences. Keep existing approved
  consultation copy until the owner approves candidates separately.
- Keep diagnostics, ranking scores, option counts, exclusion mechanics and codes
  out of owner messages. Explain actual duration, volume and caution facts in
  the health agent's own words.
- no `candidates` / flat list, no `titles` -- the tool derives session
  titles later (sessions stage) from primary-muscle working sets.
- No invented numbers. Explicit user prescriptions go in `owner_intent.<day>.dose`, keyed by exercise; include the source words. The engine validates data and preserves the scoped prescription.
- caution intensity is read from `caution_care.intensity` using each site's
  mode, severity and recency. Mild: the site's preparation drills, with no
  split load penalty. Old history: preparation plus the mode's normal split
  score. Recent history: preparation plus double the mode score, the
  `caution_policy.intensity_substitutions.recent` rows and exclusion of
  `high` joint-load candidates. Current pain: exclude every candidate loading
  that site (`low`, `medium`, `high`), use only substitutions that also pass
  that filter, and hand off to the pack's `pain-triage` skill. No pain triage
  is implemented by the composer. No safe candidate for a required slot
  means composition fails; the tool never restores a painful lift to fill it.
- base `caution_policy.substitutions` still applies (walking lunge to reverse
  lunge), preserving the r7 live plan. Added substitutions inherit rank and
  carry `replaces`, `replaces_display`, `for_site`, and `why`. Substitution
  destinations are filtered against ALL sites. An edited replacement must
  match the applicable table; other replacements get `E-SWAP-TABLE`.
- prep drills come from `caution_policy.site_prep`, in every session using
  the site, within the existing prep budget. Current-pain loading is
  excluded before prep selection. Kept range/load modifiers remain notes
  (leg press depth, light leg extensions), not exercise swaps.
- evidence: [Aspetar ACL rehabilitation guidance](https://www.aspetar.com/en/professionals/aspetar-clinical-guidelines/recommendations-on-rehabilitation-after-aclr)
  supports criteria-based progression and monitoring pain when adjusting
  load. [NHS dislocated shoulder guidance](https://www.nhs.uk/conditions/dislocated-shoulder/)
  describes variable recovery and physiotherapy-guided return. Neither
  establishes this product's one-year threshold, score multipliers, inferred
  care modes or exact exercise substitutions: these are explicitly marked
  product judgments in the table. Elapsed time is never medical clearance.
- ORDER (owner 17:31, 09-11 rule): execution order, one body region finished
  before the next, never returning inside a session
  (`E-ORDER-BACK-AND-FORTH`).

## per session also send (on edit)

- `prep.<session>`: mat-prep drill keys from `drills` (slot `prep`).
  Automatic drafts place activation movements here. A named owner choice may
  put Pallof press in the work list. Its hypertrophy credit remains zero;
  explain its actual purpose as a structured fact. Required preparation for
  a loaded caution site remains mandatory. A new lift gets that preparation
  automatically unless the owner explicitly edited the preparation list too.
- `cooldown.<session>`: stretch keys (slot `cooldown`) for what the session
  worked.
- session titles are derived by the tool from primary-muscle working sets;
  never send `titles`.

## names

every name the user reads is a display name. drill names come from the
display layer (ui_labels.PLAN_DRILL_KO), never an internal term ("내전근
프라이머" -> "허벅지 안쪽 깨우기").

Current pain returns a `handoff` move at the split screen, with
`handoff_skill: pain-triage`, one pain sentence and no split choices. A
split answer is refused while current pain is recorded. The existing
pain-triage skill owns assessment; this flow only resumes after the safety
record reflects the outcome. No unavailable split is offered as a remedy
for pain, and extra time or different equipment is not proposed as one.


## Mat difficulty (agent judgment at composition)

When `program-plan` returns the silent `prep_difficulty` move, read the user's
custom knowledge and current cautions, including side and current limitations.
The move lists the final general mat drills after flow merge, identity dedupe,
and lift-primer placement. Judge **each drill for this user in this program**:

1. Load on the user's caution sites: body weight or end range on the sites
   recorded in their custom knowledge/cautions; less load first. Do not bake
   a particular person's sites into the rules.
2. Balance and coordination: fixed body → limbs moving separately → travelling.
3. Range of motion: small → large.
4. Trunk holding force: none → braced.

Use these criteria together to assign an ordinal `difficulty` (positive integer;
shared values are allowed) and a one-line `difficulty_basis` to every listed
mat drill, separately for each session. The basis explains the relevant caution
load, coordination, range and trunk demand. There is no fixed score table,
position grouping, universal easiest/hardest drill, or code-name order. Keep
all listed drills. Code only sorts your assigned values and checks consistency.

Answer `program-plan answer --stage prep_difficulty --json` with
`{"days":{"<day>":[{"code":"<listed drill>","difficulty":1,"difficulty_basis":"<one-line judgment>"}, ...]}}`.
Supply every day and each listed drill exactly once. The writer saves these
fields on each day's prep prescription, orders mat drills ascending by your
values, and keeps equal values stable. Lift-bound primers and cooldown are
outside this mat judgment. A changed drill list returns to this silent stage;
reassess judgments after changes to the user's cautions or program.

At `prep-add` time, the agent must judge an added mat drill by the same criteria
against that session's existing assignments and pass `difficulty` and
`difficulty_basis`. For `sessions: "all"`, use `difficulty_by_session` mapping
each day to those two fields when the judgment differs. No static fallback is
allowed. Incomplete existing assignments require explicit recomposition before
writing; do not infer missing scores during add, refresh, or serving.

Legacy prep without assignments renders its saved order and carries only the
internal `prep_recomposition_required` flag on resolved rows. Do not invent
visible flag wording. Recompose a saved live program only on the user's explicit
order; this flag itself is not authorization to rewrite it.

Owner rulings (verbatim):
- 2026-11-11 06:07: "내가 얘기한 규칙응ㄴ맞는데 하드코딩하면안돼 순서를 / 에이전트가 프로그램짤때 난이도보고배치해야지"
- 2026-11-11 06:17: "1. 난이도만 보기"
