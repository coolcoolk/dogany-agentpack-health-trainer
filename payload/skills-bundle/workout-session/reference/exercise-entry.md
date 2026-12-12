# exercise entry (read on every exercise entry)

## the call -- FIRST action of every entry
```bash
service/health/exercise-enter <session_id> <exercise_name>
```
- `session_id` from session-open; `exercise_name` snake_case (`lat_pulldown`).
- `--force` re-publish the table on a corrected re-entry; `--no-table` settings only.
- `--pause-left` when the owner switches away from a lift left part-way AND says they will
  come back ("자리가 없네 다른 거부터", machine busy): the lift being left (default: the
  latest-logged other lift; or `--pause-left <exercise>`) shows paused `[-] n/N` on the
  pin, still owed. Without it a lift moved on from reads done as-is `[v] n/N` (owner
  2026-10-02 10:12). Prints `PAUSED_LEFT <exercise>`.
- exit 0 = entry handled (sections best-effort, never blocks); 1 = argument error.
- before injury lookup, cues, warmup. no exception for compound entries (JIT machine
  registration, prep). safety net: a skipped entry is auto-fired by set-add on the
  first working set (table 2 publish, table 3 pin, settings, anchor), but then the
  payload lands late. call it at entry.
- idempotent per (session, exercise). `ENTERED_ALREADY` -> still echo CONFIRMED_SETTINGS /
  RECORD_PARAMS / ANCHOR (read-only, not re-asking); table not re-posted without `--force`.

## stdout handling
- `FATIGUE_SWAP <planned> <substitute>` (fatigue-brief swap chosen at start): entry ran as
  the substitute; record later sets under `<substitute>`. say `FATIGUE_SAY` as-is, render
  `FATIGUE_CHOICE` label (원래 종목으로) as a button. tapped ->
  `service/health/fatigue-brief revert --session <id> --exercise <planned>` then
  `exercise-enter <id> <planned>`.
- `ENTERED ...` -> session_id / exercise_name / first_entry for the flow.
- before-the-first-rep block (live 2026-10-08 batch 3; code: entry_setup.py,
  live_load.py), printed right after `ENTERED`, ahead of the table:
  - `VARIANT_ASK` + `VARIANT_OPTION ... cmd=` + `VARIANT_SAY:` + `[[OPTIONS: ...]]` -> the
    lift's real implements (일자 바벨 / EZ바 / 덤벨 / 케이블, from the taxonomy) as ONE
    question. relay `VARIANT_SAY` and the options line verbatim; name NO weight until the
    answer. answer -> run that option's `cmd` (`exercise-variant ...`), relay its output
    (the entry re-runs for the picked implement). `VARIANT_SESSION` = already picked.
    a lift whose name fixes the implement is never asked; never ask an implement yourself.
  - `SETUP_SAY:` -> attachment + grip (+ orientation), relay verbatim. a setup question
    ("그립 뭘로 해", a handle photo) is answered from this line, concretely -- never "정해
    드리기 어려워요" / a principle in its place (owner 2026-08-19).
    When the owner describes their own grip, attachment, or hand orientation (including
    while showing it in a photo), record the owner's exact words immediately with
    `service/health/exercise-setup <exercise_name> --grip "..." [--attachment "..."]
    [--orient "..."]`. Confirm in one line (for example, `다음부터 랫풀다운은 '…'로
    안내할게요`). Never say that this setup cannot be saved. Use `--clear` only when the
    owner asks to forget that lift's saved setup; the pack default then applies again.
  - `LOAD_ESTIMATE ... kg=` + `LOAD_ESTIMATE_SAY:` -> a lift with no measured basis gets a
    labelled starting weight, already armed (table, keyboard, a reps-only reply). relay the
    sentence (it says 추정 and its basis); never present it as measured, never ask "몇 kg으로
    하실래요". `held=variant_ask` = waiting on the implement. `none reason=no_anchor` = no
    anchor lift logged: the first set calibrates, set-add names the next weight.
    `skipped=armed` = someone already named the weight.
- `MACHINE_PHOTO ... cmd=` -> a photo of the weight stack answers the machine question:
  read it with "stack photo reading" below, then run the cmd with the observed pin values
  (`--stack 5,12.5,20,27.5,35,42.5,50,60,70,80,90,100,110,120,130` for an irregular stack;
  `--stack 2.5-47.5` only for a confirmed uniform stack), and
  `--addon <kg>|unknown` when a block sits on the stack. never ask "어느 기계" after a stack
  photo. never name an object in a photo with confidence (grip handle vs strap rack vs
  weight block): unsure -> ask what it is, once.
- `MACHINE_SESSION ... basis=gym_link` -> this gym's standing exercise->machine link (written
  by the photo/pick registration): the lift is on that machine and its stack; ask nothing.
  owner wants machines / stacks / links changed ("운동-기구-스택", "이 기계 아니야", "중복"):
  `service/health/ax-project crud` names the verb per object x C/R/U/D; `ax-project link
  get|set|list|delete`, `machine list|show|add|update|archive`, `stack get|set|clear`.
  cleanup = `ax-project cleanup` (dry: show the candidates), then `--apply <token>` ONLY
  after the owner says yes to that list; archive needs `--confirm`. never apply silently.
- `CONFIRMED_SETTINGS ...` -> grip / loading / setup_cue used verbatim in warmup + cues.
  use recorded grip / setup_cue; resolve a missing loading unit in the owner's order:
  confirmed machine unit -> owner-stated unit -> automatic estimate (reference/
  weight-realization.md "loading unit"). `none=no_record` -> reuse known conversation
  facts and omit unrecorded grip / setup_cue. grip includes WIDTH (#44): give kind +
  width up front; width missing -> confirm
  once, store, auto-apply after.
- resource facts are CAPTURED, not asked. user mentions gear ("스트랩 쓰고있어", "벨트는
  없어") -> hold it as fact that turn, never re-ask it this session. do not announce the
  capture, no confirmation question. a needed ownership fact not in the conversation ->
  workout-program "자원 ASK-GATE" first; UNKNOWN is not "not used". never infer gear from
  performance ("무게가 뛰었으니 스트랩"). carrier today = the model's memory only; nothing
  persists it (`ledger_resource` has no writer; the capture hooks were never shipped,
  correction 2026-09-15).
- `JIT_CALIBRATION need=yes ask="..."` (#12) -> un-calibrated machine / stack. `ask` is the
  final user wording (tell the stack marks, or send one photo); use verbatim. never build
  base / step questions by hand. `need=no` -> never ask for marks / photo.
  procedure: reference/weight-realization.md "stack learning".
- `RECORD_PARAMS ...` -> AUTO-LOAD; never re-ask anything on this line (#28).
  - `unilateral=<mode>` from program.yaml `unilateral.mode` only (no prose keyword
    inference; that caused #24/#25). `mode=both_one_record`: both sides, one result input,
    no weak/strong split, no rest between sides; rest timer after both
    (reference/hold-unilateral.md).
  - `weak_side_first=yes` -> weak side first, strong side matches its reps.
  - `weak_side=<left|right>` -> auto-load, never ask "약한 쪽 어디에요?".
  - `confirm_side=yes` -> only here ask the weak side ONCE, store it.
  - per-side LOADING ("한쪽당") is a weight unit, not unilateral execution.
- `ANCHOR ...` (#43) -> `prior=` last measured working weight, `today=` from the single
  resolver `set-table.resolve_today_weights` (same source as table WT, SET_CUE, rest-over
  push). put `note="직전 N kg -> 오늘 M kg"` beside the cue verbatim.
  - today's weight comes from ANCHOR `today=` / `note=` ONLY. never program.yaml slot
    weight, last session, or a number from chat (2026-08-24 D1: 140.0 vs 135 in one
    message from a second derivation).
  - no `today=` -> use an emitted `LOAD_ESTIMATE_SAY` / `CALIBRATION_RAMP_SAY` for
    the code's starting estimate or calibration step. An unknown stack follows
    reference/weight-realization.md's provisional path. For a bodyweight lift,
    cue the bodyweight target; retain a blank table WT when no load has been emitted.
  - ANCHOR today != table WT (working rows) -> state neither as fact: "표시된 무게가
    갈립니다. 확인 전까지 원판 끼우지 마세요." fix before continuing. equal is normal;
    different is a regression.
  - `first=yes` (prior=none) -> say in one line it is the first record.
- `PREP_PLAN` block (#10/#11/#26) from prep.yaml. every drill is a set (A3 D1):
  `PREP_SET` + `PREP_SET_CMD` per drill, row + `pN` table line + target each.
  user word = 준비운동. detail: reference/set-kinds.md.
  - `PREP_ENTRY` (phase mat_prep / equipment_prep): one by one right after entry (after
    injury lookup, before warmup / cue). text = `display` verbatim; full prose per
    stretch-matrix.md K-code glossary. mat prep arrives on slot 1's entry.
  - `PREP_IMMEDIATE` (phase immediate_primer, `defer=first_working_set`): NOT at entry.
    after cue + table + warmup / ramp, right before working set 1; `hold_sec` timer via
    set-arm countdown press-start then, never armed at entry. first occurrence this
    session: no "한 번 더" / "다시" / "또"; a drill done twice ("x2" in display) says
    "한 번 더" only on round 2 (owner 2026-08-20).
  - order (F2 3-bucket, code: exercise-enter): mat_prep -> equipment_prep -> [entry] ->
    immediate_primer.
  - zone (2026-09-11, owner: 「랫풀다운은 매트프렙이아닌데 구분이 전혀안돼있네」): never
    flatten to 준비운동 1 / 2 / 3. `PREP_ENTRY ... zone=mat|equipment requires=<>` read as
    is; `PREP_PLAN ... zones=mat:4,equipment:2` -> say the split first in the overview;
    `PREP_ZONE_MOVE ... say="..."` -> announce the move BEFORE that drill (say= text or
    same meaning). `requires=` gear not owned -> offer skip beside the done button.
  - `PREP_CUE code=<> setup="..." sensation="..."` (W3) -> verbatim. never assemble,
    rephrase, or invent a cue for a drill that has none.
  - `PREP_SWAP code=<> better=<> tool=<> say="..."` -> say= once at that drill, as a
    tip, never a question; the drill stays as planned.
- `SET_TABLE ...` -> receipt that code delivered table 2 (`delivered=yes by=code`); the
  table is not on stdout. only `SET_TABLE delivered=no` + `fallback=defenced` -> relay the
  rows below it verbatim. placement: 프렙 gate-close 다음 (F14).

## stack photo reading (one physical stack, one sequence)
- One physical stack = one ascending sequence of selectable pin weights. Labels repeated
  on both sides of the pin column, including labels staggered by half a plate, describe
  the same plates. Merge all visible values, deduplicate by value and sort ascending.
  Never ask which side/column the owner's handle follows; never offer left/right column
  buttons or treat the columns as two readings/scales of the same stack.
- A sticker such as "Weight stack label indicates resistance for each handle" describes
  load per handle. It does not create a second scale; do not multiply or halve the labels
  to merge the columns. Separate physical stacks remain separate.
- Preserve irregular steps as an explicit comma list for `machine-pick --stack`; do not
  interpolate unseen pins (for example 62.5) from a min/max range or a partial pattern.
- A stack the owner tells in words with its unit ("레그 컬 스택은 파운드야. 칸이 10 20 ... 100 lb")
  is passed as the numbers the owner said plus `--unit lb` (or `--unit kg`): `machine-pick <sid>
  leg_curl --stack 10-100 --unit lb`. Never convert the pins to kg yourself and never drop the
  unit when the owner named one; with no unit named, omit `--unit` and the stack stays kg.
- Ask only for a value the photo truly cannot show (for example a hidden bottom plate):
  ONE question naming that missing value. Repeated/staggered labels alone need no question,
  and never a pick between two readings of the same stack.

Photo-reading example (owner lat pulldown, 2026-11-04 07:54 KST):
```text
physical_stacks: 1
layout: two label columns beside one pin column, staggered about half a plate
sticker: Weight stack label indicates resistance for each handle
left reading (partial): 5,12.5,20,27.5,35,42.5
right visible: 12.5,20,27.5,35,42.5,50,60,70,80,90,100,110,120,130
merged pins: 5,12.5,20,27.5,35,42.5,50,60,70,80,90,100,110,120,130
action: machine-pick <sid> lat_pulldown --stack 5,12.5,20,27.5,35,42.5,50,60,70,80,90,100,110,120,130
owner question: none
```

## dumbbell rack inventory (gym equipment, not a per-lift exception)
- Judge the owner's words; code never matches missing-weight phrases. Record a stated
  gap, a newly available weight, or a substitution caused by a gap through the flow's
  explicit rack facts. Never edit inventory files or the kit DB by hand. A different
  typed weight alone is not evidence that the old weight is missing.
- Example owner turn `26키로 없어서 30으로 했어`: `flow text <sid>
  '26키로 없어서 30으로 했어' --rack-json '{"missing":[26],"available":[30],
  "used_kg":30,"date":"2026-11-11"}'`. This records availability and the owner's
  load choice; it does not invent reps/RIR or log a set. If the same turn supplies
  missed-set results, use ONE `flow repair <sid> <lift> --rack-json
  '{"missing":[26],"available":[30],"date":"2026-11-11"}' --owner-words
  '<verbatim turn>' <set>=30x<reps>@<rir>` (options before the result rows).
- A later `34 없어` means missing [34]; `이제 26 생겼어` means available [26].
  Supply the actual date and verbatim words. The kit machine-register/machine-upd
  facade stores the gym's `dumbbell_rack` equipment entry; machine-list --gym
  includes it with stacks, plates and cables. Source/date stay on its equipment
  metadata. Do not ask for the same gap again or infer any other missing weights.
- For a rack photo reuse the stack-photo reading above: read visible per-hand kg,
  merge duplicate labels, sort, preserve gaps, never interpolate unseen weights.
  While a dumbbell lift is open, propose via `flow step <sid> --event stack_photo
  --no-post --args-json '{"points":[12,16,18,24,28,30,34],"owner_words":
  "<photo reference>","date":"2026-11-11"}'`. Read `rack_proposal`, present those
  weights for confirmation using the existing photo confirmation practice. Until
  the owner confirms, no rack inventory is written. After confirmation call the same
  event with `{"confirmed":true}`; it writes exactly the proposal. A corrected
  reading must be proposed again. Never pass a gap delta as a complete photo list.
- No additional recording confirmation sentence: the flow owns the current frame.

## fixed-bar rack photo reading
- A pending `fixed_bar_weights_question` takes a typed number/list through `flow text`,
  or a rack photo through `flow step <sid> --event fixed_bar_photo --args-json
  '{"points":[10,15,20,25,30]}'`. Do not register a machine/stack for a free bar.
- Apply the "stack photo reading" rule above to the rack: every visible bar weight is
  one rung. Merge visible values, deduplicate by value and sort ascending into one
  sequence; preserve irregular gaps and never interpolate unseen bars.
- Ask only for a value the photo truly cannot show. A rack showing 10/15/20/25/30
  gives points 10,15,20,25,30; owner question: none. Typed `10 20 30` gives those
  three rungs; a single typed number is one rung, never a logged set or a bar tare.
- An unknown kind, unknown plate-bar tare, or unknown fixed rack uses the existing
  first-time calibration ask. The owner tries a comfortable first set and reports
  the total as read in weight-reps-RIR. Name no absolute load or assumed empty-bar
  mass. The first logged total anchors this gym/bar; plate loads step from that
  anchor using the known increment (2.5 kg or the owner's light plates); fixed bars
  use only observed rungs. Reuse at this gym without repeating the resource question.
- `health.gear.bar_weight_ask` is shipped: relay the frame's approved question and
  existing unknown button before asking for a working load. Text accepts one number
  (bare = kg), `kg`/`킬로`/`키로`/`킬로그램`/`키로그램`, or `lb`/`파운드`; pounds convert to kg.
- For a pending `bar_weight_question`, read the number and unit printed on the bar.
  Pass the visible label through `flow step <sid> --event bar_weight_photo --args-json
  '{"label":"EZ 15 LB"}'` (6.8 kg). Do not infer tare from the bar's shape or model.
  If the value or unit is unreadable, keep ONE question for that missing value:
  relay the existing approved question, without additional owner-visible prose.
  A complete readable label needs no follow-up question. Unknown uses the same
  no-guess first-total anchor path described above.

## delivery order at entry (all before the user asks)
- (a) HARD GATE injury history lookup for this lift (F10: prompt-level advice failed
  under live pressure). no cue / set talk before it.
- (b) HARD CHECK cue (G3): setup + execution cue (first time) or reminder cue
  (reference/exercise-cues.md). never move to (c) without it. a cue names ONE action for
  today's plan: no "또는 ~" / "~ 없으면 ~로" alternatives in live cues (owner 2026-08-17);
  alternatives live in stretch-matrix.md / exercise-prefs.md, pulled only on request.
- (c) warmup sets with concrete weight; (d) ramp-up if the jump is big.
- (e) working-set target: weight + expected rep RANGE for that set + RIR (reference/
  vocabulary.md "rep range"), weight as ANCHOR "직전 -> 오늘". full exercise name, not a
  bare weight (#43).
- (f) table: code delivers (never relayed, never typed). order =
  **프렙 gate-close -> table (code) -> warmup / first set (model)**. a table after prep is
  on spec; never narrate it as late or missing (자백 금지). "entry" = first message with
  warmup guidance, not "just before the first working set" (F28).
- `SET_TABLE_MISSING` fires only if even set-add's auto-enter could not publish; only then
  run set-table yourself.

## F14 prep before working delivery (owner 2026-08-14; code-enforced 2026-09-11)
prep drills (step_type=prep) in front of a lift go first, one by one with done
confirmation, then the lift's table + working cue.
- table gate `exercise-enter.entry_table_gate_open`: entry-phase prep band (mat_prep +
  equipment_prep) open -> table held: `F14_GATE table=held` + `SET_TABLE
  held=prep_incomplete entry_prep=<logged>/<planned>`. zero prep or unreadable prep.yaml ->
  fail-open.
- arm gate `set-arm.prep_lane_open`: open prep band closes ramp / working arms, incl. an
  explicit `set-arm reps-entry <sid> <ex> 1`. re-arm / correction after a logged working
  set is not blocked.
- held table is not `SET_TABLE_MISSING` and not a failure (자백 금지).
- `PREP_IMMEDIATE` is the deliberate exception (deferred to before working set 1).
- tests: `service/health/tests/test-prep-order-gate-f14.py` (incl. gate-removed mutant).

## knee-flag bodyweight primer (C12, owner 2026-07-31)
slots with `injury_knee` in program.yaml safety_note ONLY: one bodyweight (or empty-bar)
primer set before (c). runs beside the K2 band knee-out primer, does not replace it.
independent of the ax-project warmup array (G7): empty array still means do C12.

## empty-bar primer (F15 / F18)
all barbell compounds (deadlift / barbell row / incline barbell press): empty bar (20kg)
primer = first warmup step, REPLACES the light warmup (not added). big jump to working ->
bar -> middle weight -> working. never reorder.

## drill reference links (F5, on demand)
drills without exercise-form-demo coverage may get a YouTube link (shorts first,
timestamp if possible), added when the drill actually appears. no bulk pre-research.

## pulled on demand
first-time cues -> reference/exercise-cues.md · saved preference / substitute slots ->
reference/exercise-prefs.md · accessory slot null weight + parent calibration ->
reference/accessory-weight.md · calc_rx `needs_lattice` -> reference/lattice-jit.md

## Reported body state (record before continuing)

Every owner-reported injury, injection/procedure, pain, stiffness or fatigue is a
body signal, including yesterday's event, mild fatigue and a temporary condition.
Record each site separately with `service/health/fatigue-brief signal`; never
decide a report is too temporary or unimportant to record. A statement such as
"피로한 건 없음" does not cancel a reported injection or fatigue at another site.

Use `--sensation injection|injury|fatigue` for facts, `stiff|tight|sore` for those
sensations, and `--note "<owner's exact words>"`. Preserve side with `--side L|R`
and known observation time with `--ts "YYYY-MM-DD HH:MM"`; do not invent a time
from "yesterday" alone. Example calls for separate reports:

```bash
service/health/fatigue-brief signal --site shoulder --side L --sensation injection --note "어제 왼쪽 어깨에 주사 맞았는데 피로한 건 없음"
service/health/fatigue-brief signal --site back --sensation fatigue --note "데드 다음날이라 등 피로도 조금"
```

The existing kit verb stores these facts as zero-pain carriers with typed notes
(`[body-state:injection|injury|fatigue]`), since its closed sensation vocabulary
has no procedure/fatigue kind. That carrier is not an assertion of pain or a
medical diagnosis. Relay the success reply only after the write succeeds.
Reported pain with a known rating: `--sensation pain --pain <0-10> --note "..."`
records through the same verb, then routes to pain-triage. If the rating is
unknown, follow pain-triage to obtain it and record; never silently drop it.
Recording a condition does not authorize changing the workout.

Fatigue swaps use the same entry as a normal start: run `exercise-enter <id>
<planned>` (or the substitute returned by `fatigue-brief slot`). The confirmed
substitute is a session-local program row; its own load/setup, today's slot/dose
and the canonical prep.yaml are read by the normal renderer. Revert with the
emitted verb, then re-enter the original. If prep delivery fails, retry the
deterministic entry; never rebuild drills as chat text or hand-type completion
options. Automatic candidates come from the owner's program, retain movement
pattern and load family; externally loaded presses stay externally loaded.

## open catalog (items 9 / 10 / 20, 2026-11-01)
The shipped catalog is a cache, not a whitelist. A lift it does not carry still
resolves from the kit (`ax_exercise` + taxonomy rows): check with
`service/health/ax-jit resolve-exercise --name '<owner words or code>'`.
Exit 2 = nobody knows it: pass the lift's SHAPED identity on the same call that
uses it -- `flow swap ... --identity '<json>'` or `flow add ... --identity '<json>'`
with `{"code": "standing_cable_press", "ko": "스탠딩 케이블 프레스",
"movement": "flat_press", "equipment": "cable", "pattern": "horizontal_push",
"muscles": {"chest": "primary", "triceps": "secondary", "shoulders": "secondary"}}`.
Code validates it against the creation gate and registers it in the kit in that
turn. Never file it under a nearer lift's code and never rename it.
Add vs swap: "X 전에 Y 추가" / "Y도 할게" is `flow add <sid> <Y> --before <X>` (a new
slot; X stays). Only "X 대신 Y" is `flow swap`.
Rows already logged under a wrong lift: `ax-jit refile-propose --code <right>
--from <wrong> --sessions <ids>` prints a DRY proposal; show it, and only on the
owner's yes run `ax-jit refile-apply --proposal <file> --confirm`.

For a swap, the posted card owns the single swap confirmation. When `flow swap` has posted it, leave the extra reply empty; do not repeat the swap in prose or echo a tool confirmation. For a skip, use the posted card and leave the extra reply empty.

## Skip intent during a live session (owner 2026-11-11)

Use the injected LIVE_LIFTS snapshot and the resolved cursor, never stale chat
history, to identify the current lift and ordered next pending lifts. Interpret
the owner's free-text intent; do not add keyword-to-action routing. An exercise
skip request at ENTRY / SET_READY addresses the current lift, including before
its first set; during a transition it addresses the immediate next pending lift.
Apply the existing `service/health/flow step <sid> --event skip_lift` to that
lift (explicit `--args-json '{"lift":"<code>"}'` when needed). Preserve the
existing card/send-time binding for delayed inputs. Use the posted card and
leave the extra reply empty.

A pending lift is not the closing interval/cardio block. Ask only when the
owner's intended target is genuinely ambiguous, for example between a lift and
a closing block: use the existing option-menu mechanism, with labels made only
from the concrete item display names and existing skip wording. Bare row-skip
inputs still use the existing `flow text` path and its warm-up/working-row
semantics. This rule adds no word-matching action and no new owner-facing copy.
