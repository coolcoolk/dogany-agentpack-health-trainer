# program edit lane -- volume audit, set-increase suppression, deload (the long form)

Read only for slot add / drop / resize, a focus-area edit, a safety-row reconcile or a deload
week. A single-lift swap never needs it (program-edit.md FAST PATH).

Read BEFORE confirming any program.yaml slot change: R6 revision, safety-row reconcile,
focus-area edit, "add / drop / resize a slot", deload week. First build does not use
this file: program-plan `compose` runs the audit itself (sets held in [3, 5] per slot,
or the working-set floor,
refuses E-VOLUME-FLOOR / E-VOLUME-CEILING, zero questions). Practice rows (roll-down,
bear crawl, get-up) never count in the band: the audit lists them under `practice`.
A LOADED functional move (kettlebell swing, a loaded get-up) counts half
(`muscle_credit`); `practice.<name>.muscle_sets_per_week` is what the band counts.

audit = arithmetic + statements, +0 questions. prompt-enforced, not tool-enforced
(DGN-316 grill r1): nothing stops an edit that skips it. do not skip it.

## Owner consultation amendments

For sessions edits with an unknown code, run `ax-jit resolve-exercise` then pass the resolved shaped JSON with `program-plan answer --stage sessions --json '<edit>' --identity '<json>'`, as in the workout flow; never tell the owner it is a name display problem.

Use the typed `edits` path in reference/compose.md. It carries named variants,
owner-defined exercises and scoped choices through validation and publication.
Include all owner-named days (including confirmed days), verbatim `owner_words`, and
`owner_edit_days` covering the entire turn. Apply all edits before approval or
the next question; an earlier day's confirmation does not prevent its amendment.
Shortlist limits and volume/core/unilateral policies produce advisory facts;
they do not authorize a substitute, an exclusion or a change to an untouched
lift's order or prescription. Safety/data checks remain separate.

An owner-defined identity with missing muscle/equipment facts stays in the
requested list with those facts pending. Do not replace it with a mapped lift
as a side effect of the audit. Report the missing facts without invented copy.

## volume-audit procedure (DGN-316 6.1/6.2 item 1)

1. DRAFT PATH: never edit the live card for an audit. write the proposal to
   `files/tmp/program-draft-<YYYY-MM-DD>.yaml` (files/tmp daily-clean owns it), audit it:
     service/health/rx-calc --volume-audit files/tmp/program-draft-<date>.yaml \
       <today> database/kit_life.db [<exclude_session_id>]
   live program.yaml changes only on owner confirm.
2. exclude_session_id: today has an OPEN placeholder workouts row (live session) -> pass
   its id (4th arg or stdin key "exclude_session_id"); else nothing. same for every run.
3. exit: 0 verdicts reliable; 1 fatal (fix inputs, no confirm); 3 unmapped lifts ->
   verdicts UNRELIABLE; an owner-defined lift stays selected with pending facts.
   For an automatic proposal, resolve its missing identity before publication.
   mapping = pack taxonomy
   (health_taxonomy_seed.sql), shipped as a reviewed seed row, never written at runtime
   (E9). Never substitute a mapped lift for a named owner choice. `service/health/program-plan volume-say --draft
   <file>` names unmapped lifts, exit 2.
4. SET-INCREASE SUPPRESSION (DGN-316 5.2, safety invariant) -- two runs, identical
   <today> + exclude_session_id: CURRENT live program.yaml (no card -> every muscle 0)
   and DRAFT. muscle with draft proposed_weekly_sets > current AND fatigue_state !=
   fresh (loaded AND fatigued both suppress) -> needs explicit owner yes, stated in the
   ONE confirm the turn already has, e.g. "등이 지금 회복이 덜 된 상태인데 세트를 늘리는
   안이에요. 이대로 갈까요?". no extra question.
5. verdicts: floor / ceiling finding on a programmed muscle is FIXED in the draft or
   STATED -- statement = `program-plan volume-say --draft <file>` sentence verbatim
   (E8: verdict tokens + band acronyms are internal; user sees only e.g. "가슴 운동이
   일주일에 N세트라, 흔히 쓰는 최소 기준(M세트)보다 적어요"). quote exit-0 findings only.
   untrained = info, never a violation. non-empty unmapped_actual = history coverage
   hole (step 3). respect insufficient_data / ramp_guard_active (no floor claims on thin
   data).
6. pattern / focus advisory (C16, owner 2026-07-31): read `pattern_balance`.
   same_day_doubling -> note each day stacking >= 2 same compound push / pull slots as
   redundancy CONTEXT, not an auto-trim. hv_imbalance -> plane skew as a design note;
   prefer ADDING the under-trained plane over trimming. advisory, never a block.
7. on confirm: feed the SAME answers to `service/health/program-init write --answers
   @<file> --force` (incl. weekly_frequency, DGN-316 2.5). `--force` = confirmed
   REVISION (first build refuses to overwrite). session_type rows re-derived same call.
   changelog line -> `files/program/program-history.json` `changelog`; touched
   safety_note prose -> its `safety_notes` `<day>.<slot>.<name>` (DGN-773), never
   program.yaml.

source grade (volume bands): floor / target / ceiling (MEV / MAV / MRV) are grade C-D
practitioner anchors (RP landmark heuristics), not graded research; no validated
per-muscle numbers exist (volume-research 2026-07-18 MAJOR GAP; rx-calc GROUP_BANDS_4 /
GROUP_MUSCLE_BANDS comments say so). never "과학이 그렇다" / "연구가 이렇다"; honest
wording = practitioner heuristic, ungraded. the audit's decision procedure (in_band /
below_floor / above_ceiling) stays authoritative -- weak are the numbers, not the gate.

## edit-lane extras

- Owner rejects a lift because they dislike it: record the statement through
  `service/health/exercise-preference exclude <exercise_id> --owner-words
  '<exact owner words>' --date YYYY-MM-DD` before replacing the slot. This also
  records an earlier statement that exists only in conversational memory; use
  the statement's date. Never write a preference by hand or infer one from a
  non-pick. A busy machine, fatigue, pain or another one-day substitution alone
  is not a dislike. The store survives program restarts; the composer picks the
  next available ranked alternative and the sessions summary states the skip
  in one line, with no per-exercise consult question.

- FOCUS-VS-INJURY RE-RUN (safety invariant): an edit that ADDS or CHANGES a focus area
  re-runs program-plan's `emphasis` stage and its sentence BEFORE volume emphasis. the
  audit is SAFETY-BLIND (no injury field in its schema). recommend protect; "protect"
  drops the emphasis for that area.
- FATIGUE-COST TRIM PRIORITY (C16): over-target -> rank trim candidates by
  per_slot[].fatigue_cost, trim HIGH before LOW (high-cost freeweight / spinal sets cost
  more systemic recovery). never trim a LOW slot on set-count redundancy alone.
- FOCUS-SLOT PROTECTION (C16): before any trim check `focus.focus_conflicts`:
  - `focus_slot_trim_risk` -> slot reinforces a declared focus muscle that carries a
    fatigue signal. pinned decision line: "이 슬롯(<name>)은 <muscle> 포커스 보강
    슬롯이라 트림 후보에서 빼고, 대신 고피로(fatigue_cost=high) 비포커스 슬롯을 먼저
    줄일게요." trim it only on explicit owner override.
  - `focus_above_ceiling` -> rebalance non-focus volume first.
  - a day's focus_slot whose primary muscle is not in focus.focus_muscles -> tell the
    owner the marker may point at the wrong slot.
  - rx-calc only EXPOSES focus_conflicts; the decision line is this skill's; writes stay
    owner-confirmed.
- module state (done@date) unchanged by edits; an edit is not a re-run and never makes
  an offer.
- set floor, micro-anchor lattice, rest: reference/program-rules.md.

## 세트 수와 노력 조정

Use the ordinary program-edit / effort lane for requests such as "세트 적게 대신 세게"
or "램프업하고 워킹 두 세트". Keep the three-working-set floor (trained lifter:
3+ sets per slot, mains 3~4); adjust effort within the lift's safety band and
weekly dose constraints. Explain in one plain line, in the model's own words,
that sets stay at three and effort can go up. Do not offer or switch a mode.
Warm-up sets stay on their own line and never count toward working or weekly sets.

## 디로드 / 주기화 (N2, owner 2026-07-28)

hybrid; this skill writes it.
- planned baseline: deload every N weeks; cut phase -> shorter (e.g. 4 weeks, tune by
  measured recovery). periodization axis = week cell (DGN-389), not session count /
  weekday.
- early summon: user self-reports fatigue ("이번 주 좀 빼자", "몸이 안 올라와") -> insert
  before plan.
- one cycle: volume -40-50 % OR lower intensity + wider RIR (pick per lift).
- confirmed instance (owner 2026-07-29): 「디로드 처방: 볼륨 60% 스케일, RIR +2」 --
  default anchor for the next deload week; not hard-coded, re-confirm once when program /
  phase changes.
- no e1RM auto trigger (knowledge mismatch): only plan + self-report.
- deload week edit goes through this audit like any structure change (a cut never trips
  suppression), one confirm.
- basis (PROVISIONAL / own-rule wording): volume-landmarks-015 (grade D),
  doseresponse-007 (B), deficit-volume-016 (D, contested). no "과학이 그렇다".

## 운동 순서 / 워치 사용 (per-user preferences)

- A chat request to change the post-increase floor uses `service/health/program-plan
  answer --stage increase_floor --json '{"6_8":90}'`. Keys `6_8`, `9_12`,
  and `13_plus` are percentages of the goal band's lower edge (40–100);
  `strength` is the fixed whole-rep floor (at least 1). Map the user's stated
  band and value to those keys; a partial request changes that band only.
  Example: “8~12회 증량 하한 90%로” → `{"6_8":90}`;
  “근력 증량 하한 4회로” → `{"strength":4}`.
- “증량 하한 기본값으로” uses the same command with `{"reset":true}`.
  Deliver the returned `say` verbatim. The outcome reports all effective values.
  These settings stay with the user's plan across consultation restarts.

For an explicit drill addition, execute `program-plan prep-add` immediately
with the call shape in reference/design-data.md. The owner's request is the
approval; this lane accepts supplied drills outside the auto shortlist and
may exceed the auto warm-up budget. Report the recorded result after success.
A drill with no cue gets one first via `program-plan prep-cue set` (neutral
haeyo-che, standard shape; see reference/design-data.md); a requested cue change
uses the same verb. Never hand-edit prep.yaml or the cue overlay.

For a request to regenerate preparation, run `service/health/program-plan
prep-review` with the user's existing program/state/db arguments. The tool posts the complete diff and an apply button bound to that exact `id`.
If delivery fails, use `prep-preview` to show the diff and bind the owner's confirmation to its `id`.
Apply with `program-plan prep-apply --prep-confirm <id>` and the same arguments;
relay the returned outcome. A redo's `prep_preview` uses the same review path.
An edited file remains available with its diff; a missing consultation context
routes to program review. The preview/apply tool owns provenance, validation,
backup and stale-preview checks.

- “유산소 먼저 하고 근력할게”, “유산소 먼저” → run `service/health/program-plan
  answer --stage session_order --json '{"pick":"cardio_first"}'`.
- “다시 근력 먼저” → same command with `{"pick":"lifts_first"}`.
- “워치 안 차”, “워치 없어” → `service/health/program-plan answer --stage
  watch_usage --json '{"pick":"no_watch"}'`.
- “다시 워치 차”, “워치 사용할게” → same command with `{"pick":"watch"}`.
- Speak the returned `say` exactly. Do not promise before the command succeeds.
  These preferences belong to this user's existing plan state and survive a
  program restart. Never ask them as additional consult questions. No lecture.
- Keep cardio's existing minutes. The early-cardio block runs after preparation
  through session-post and resumes lifts after done/skip; never run it again
  after lifts. No-watch closes missing kcal as 측정없음 without a question or
  estimate; a real measurement already recorded remains a measurement.
- V2 cutover: import `session_frames.preference_contract(plan_state)` into the
  owner policy (`session.order`, `session.watch_usage`) before scheduling canonical
  rows. Use its phases for the plan, and resolve absent kcal to unmeasured for
  no-watch. A renderer must not reorder committed rows to fake this preference.


A request to wait before switching stretch sides runs the existing preference
command: `program-plan answer --stage stretch_switch --json '{"pick":"wait"}'`.
Automatic switching uses `{"pick":"auto"}`; resetting uses `{"reset":true}`.
Relay `say` verbatim. These share the floor preferences' per-user plan state.

Typed skip is the default block control. `program-plan answer --stage skip_mode
--json '{"pick":"typed"}'` stores the explicit per-user setting;
`{"reset":true}` restores that default. Other values are refused. Skip mode,
stretch switching and floor overrides share `.program-plan.json` and survive
both restart scopes. The typed request still invokes the existing skip command.

## Training order preference (owner 2026-11-04 17:22)

- “운동 방식 바꿔 줘” / “Change my training style” outside a consult → run
  `service/health/program-plan training-style`. Speak only its approved `say`
  and offer its two buttons; use its `answer.stage` and payload for the pick.
- The answer stores the preference and updates existing future workout calendar
  occurrences from the next day. Speak its returned `readback` once; add no
  follow-up sentence, consult restart or session card.
- During the consult, a training-style button's next move begins with the
  returned `readback` line, then continues with the existing move verbatim.
