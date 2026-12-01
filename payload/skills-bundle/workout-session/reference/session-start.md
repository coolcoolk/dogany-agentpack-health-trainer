# session start detail (read on every SESSION_START)

## advance session assignment

For "내일 06:00 하체A로 할게" / "다음 운동 하체A로", resolve the date from
the conversation (or the next scheduled occurrence when no date is stated), then
run `service/health/workout-plan plan --date 2026-11-06 --split 하체A --time 06:00`.
This is the single public planning verb: it reuses that day's existing occurrence,
stores `workout_plan_split`, and leaves its full routine window intact. Omit
`--time` when no clock was stated. Check success before confirming. For this
example the readback is "내일 06:00은 하체A로 열어요." In sequence mode its title
stays "헬스" until close renames it "헬스 - 하체A". An unchanged title is success;
never report it as a failed rename or ask the owner to repeat "하체A로" tomorrow.
`--calendar-title` is an internal query and cannot be combined with `plan`.
The next "운동 시작" uses plain `session-open`: it reads the dated task's split
and opens its lineup without asking again. A plain reopen preserves a live
session's identity; an explicit same-day change uses the existing `--split` path.
Planning neither advances rotation nor changes the program. Completion keeps
the existing cycle-successor policy.

## single start card authority

For a ledgered session, this reference replaces the older abbreviated
`fatigue-brief open` step in the skill's session-start sequence. `session-open`
already posts fatigue and the condition card. Do not call `fatigue-brief open`
a second time, ask a body-condition question in prose, or append a second
keyboard. The engine posts CARE verbatim to the owner (relay it only when `CARE` stdout says to); the flow's condition card
and its buttons own the one condition check. After that card is delivered,
remain silent until the owner's answer. Bar kind, rack inventory and tare
questions belong to the relevant lift entry after its entry prep closes;
never ask them at session start or during mat prep. Reuse recorded answers.

## order of calls (F1 speed: no dead air)
Default: when the owner says start and has a program, run plain `session-open`.
Use its regular rotation lineup and prescriptions. Naming the scheduled body
part or its lifts does not request free mode. Only use `--free` after an explicit
free/ad-hoc choice, or when no program exists. `split_choice.fork_paths` lists
alternatives for a requested change; its presence never selects free mode.

Free session: `session-open --free ...` is the whole open -- it runs the install lane
(`INSTALL_ENSURE ...`), writes the 표3 pin, posts the lineup card (`START_CARD
delivered=yes`) and prints CARE. Do not run session-ensure.sh after it; if it runs anyway,
it prints `FREE<TAB><id>` and does nothing.

1. `service/health/session-open --dry-run` FIRST + short ack. It resolves the dated
   assignment through rx-calc's regular split-choice path. `PLANNED_SPLIT` means the
   owner already chose: no fork, no repeat question. If a separate prescription read
   is needed, pass that split to `rx-calc --split <code>`; a queue-only rx-calc read
   must never override the saved assignment. `session_class` in the resolved output
   is the authority: `regular` -> serve `rotation_day` slots; `makeup` -> hand off to
   workout-program "주말 보충세션 규칙". Never re-judge from weekday or inference.
2. `service/health/session-open` -- row birth via workout-add (DGN-231 dedupe kept),
   birth tag (`session_type_id` from rx-calc; regular = rotation code, makeup = 보충,
   provisional -> NULL, closeout tags later), active marker. idempotent, best-effort.
   never raw `kit_life.sh workout-add`. take `session_id` from `OPENED session_id=<id> ...`.
   its other stdout:
   - `START_CARD delivered=yes` -> lineup table is already on screen ABOVE your reply.
     never re-render the lineup in chat; prose below it, and no `[[OPTIONS]]`: the
     opening flow's own keyboard is the only live one (SKILL.md "open session").
   - `CARE <n> line(s)` + indented lines -> already posted verbatim by the engine
     -> never say, paraphrase or introduce them, add nothing. Only when the line says
     "Say them verbatim" (engine post failed): say them verbatim, below the lineup,
     above the buttons, nothing else.
   - `INSTALL_GAP status=...` / `taxonomy=` / `install=` are class A machine
     diagnostics. Never echo, summarise or translate them to the owner. The
     install/upgrade lane seeds missing reference documents; operators handle
     remaining diagnostics (reference/weight-realization.md "exit 3").
   - `NOTE <text>` -> read; relay only if it concerns the user.
   - `SESSION_BEFORE_FIRST_DATE -- ... : <line>` (exit 0, nothing opened: the agreed first session is still ahead) -> say that line only; an explicit "<split> 시작" opens that split with `--split`.
A plan for a LATER day ("내일 하체A부터") is `workout-plan plan --date <day> --split <code>`,
never session-open / session-ensure: both refuse to open a session before its date
(`SESSION_DATE_NOT_YET`, `FUTURE_DAY`); the session opens on its day.

3. `bash routines/bundle/session-ensure.sh` -- creates today's "헬스" task if
   missing, otherwise links the existing task without changing its title or
   full routine window. Never shorten the window to a session estimate or
   assign its label ahead of time in the default `health.training_style=sequence`
   mode (an absent key has the same meaning). With the explicit `weekday` pick,
   the recorded training weekdays bind to the split labels in rotation order;
   their occurrences show "헬스 - <session label>" in advance and session-open
   uses that weekday's split. A missed bound split is offered first on the
   next unbound training day in the same Monday–Sunday week, through the
   existing supplementary flow (unfinished main work first, owner chooses).
   Other weekday bindings stay fixed; nothing carries into the next week.
   In both modes the existing `session-closeout` carrier writes the performed
   label and actual workout start/end after completion (owner 2026-11-04).
4. `session-open` posts fatigue, condition and preparation start in ONE code-owned
   flow: the fatigue picture, at most four fatigue lines, the fatigue choices (only when
   `fatigue-brief open` returns choices), then the one-line condition question with its
   three buttons `통증 있음` / `피로함` / `이상 없음`, one per row (owner 2026-07-31;
   buttons 2026-08-22; restored in code 2026-10-27). Continue from its confirmed actions;
   do not add a condition question or `[[OPTIONS]]` keyboard, and never repeat the fatigue
   or lineup text: a second copy of the same buttons is a defect (owner 2026-10-28,
   repeated complaint), and a model-handled "이상 없음" skips mat prep. Typed pain/fatigue
   answers still use pain-triage or `fatigue-brief open/pick`; fatigue adjustments
   require the owner's choice. Never add numbers, lifts or times to the returned fatigue
   copy. The model stays silent (NO_PUSH) until a tap or typed answer arrives.
   `통증 있음` routes to pain-triage, `피로함` routes to fatigue brief / the
   adjustment proposal, and `이상 없음` starts preparation.
   Typed pain/fatigue answers use the same routes; fatigue adjustments require
   the owner's choice.
   `rx-calc exercises[].fatigue_proposal` is a candidate, while `sets` remains
   the original regular prescription. Never promote the candidate into a plan
   from the condition answer alone.
   Fatigue is a proposal, never consent. Name the proposed set/RIR adjustment
   and its reason only; the choices are code-owned (`fatigue-brief open` posts
   them). Once the session is open never author `[[OPTIONS]]` for them, even
   when they seem missing (#6: a stale model menu is a second keyboard).
   Wait for the owner's explicit choice. Until `조정안 적용`, keep every planned
   exercise, set count and RIR unchanged; never auto-cut one set per exercise.
   `정규 세션 그대로` always continues the original regular session. No answer
   leaves the plan unchanged. A pain answer still routes to pain-triage.
6. `FRAME_POSTED` / `SAY_SLOT=NONE`: no model-authored state or transition text
   (`FRAME_UNCHANGED` / `VISIBLE=none` / `REPLY_OWED`: nothing new reached the owner;
   one short owner sentence is owed).
   Never promise a card is coming. The renderer owns the next action and delivery
   status. A delivery defect retries the deterministic command.
7. stage 0 (mat prep) one by one. NO working-slot arm before mat prep closes (2026-08-27:
   "이상 없음" armed a working slot at once, keyboard and all). missing drill targets do not
   stop the session (`PREP_TARGET_MISSING`, reference/set-kinds.md).

## another body part today -- split choice (owner 2026-10-12)
The owner wants a different body part than `rotation_day` ("오늘 상체해야겠는데"). rx-calc's
`split_choice` block is the whole answer; never offer an option the tools cannot run.
- `split_choice.recent_load[].line` -> say it verbatim, one line each ("토요일 자유 세션에
  하체(데드리프트)를 했어요"). A free session is recent load only; never rewrite its row.
- the fork is `split_choice.fork`, in order: `[[OPTIONS: <swap> 정규로 | 자유 세션]]`
  (e.g. `[[OPTIONS: 상체B 정규로 | 자유 세션]]`). `fork_paths` is what each entry runs:
  `<swap> 정규로` -> `rx-calc --split <swap>` then `session-open --split <swap>` (that
  split's lineup, prescription, progression and week tally; the queue day stays in this
  week's remaining splits; step 3 becomes `session-ensure.sh "" <swap>`); `자유 세션` -> `session-open --free --regions ...`. no `swap`
  (no other split remains) -> the fork is `자유 세션` alone.
- never offer "순번 변경" / "순서 바꾸기" or any option without a command behind it. unsure
  whether a path runs -> dry-run it first (`session-open --split <code> --dry-run` ->
  `SPLIT_OK`), then offer it. `session-open --dry-run` prints the same block
  (`SPLIT_CHOICE` / `RECENT_LOAD` / `SPLIT_FORK`).
- `SPLIT_REFUSED <SPLIT_UNKNOWN|SPLIT_LIVE> ... remaining=<csv>` (exit 4) ->
  nothing was created; offer only a `remaining` split or the free session. `--subtype` is a
  row label, never a split change.

## start-turn block order (owner 2026-09-11: 「표-평문-버튼 이게 기본이라고 왜 표가 제일
아래에나와」)
applies to the start turn and every turn that shows a table:
```
1  표     (top, if any; at session start the code-delivered START_CARD)
2  평문   (question / explanation / cue)
3  버튼   (`[[OPTIONS: ...]]` always the last line, alone)
```
- buttons never above the body; a table never below prose.
- the pinned card is a bridge-managed separate message; its position is not yours. never
  confess "the table came out at the bottom" over the pin (자백 금지, SKILL.md).
- F14 holding the table (`SET_TABLE held=prep_incomplete`) -> no row 1 that turn; go 2 -> 3.
- this order has no code gate except START_CARD delivery and the set-arm countdown defer.

## session label (batch #19)
label / caption / wrap / summary / retro name the session by rotation CODE
(`session_type.code`: 앞A / 뒷A / 앞B / 뒷B / 보충). muscle display names ("가슴+쿼드") only
as a parenthetical after the code.

## `files/program/` empty (fresh instance)
`prep.yaml` and `program.yaml` are owner-authored prescriptions; no install
lane invents them. Missing Markdown references (`stretch-matrix.md` and
`gym-layout.md`) are seeded from templates during install/upgrade, without
replacing existing files. Their examples are never owner measurements.
This skill consumes prep data:
- no `prep.yaml` -> prep / cooldown blocks stay empty. never invent drills, never grep
  stretch-matrix prose to rebuild them. tell the user once, quietly, that prep is not
  designed yet; route to workout-program.
- no `stretch-matrix.md` -> no drill prose (setup / execution / mistakes). `display`
  verbatim only; never invent cues.
- templates ship at `service/health/sot/prep.TEMPLATE.yaml` and
  `service/health/sot/stretch-matrix.TEMPLATE.md`. never copy the template to
  `files/program/prep.yaml` (example drills would fire as a real plan).
- prep design (add / move / delete drills, session-type blocks) = workout-program.

## hip constraint in the user ledger (F20)
- mat prep: hip drill volume high every session (reference/warmup-stretch.md hip step).
- cooldown is data: `files/program/prep.yaml` `days.<세션>.cooldown` (peer of `.prep`).
  hip stretch = drill code HP1 in all four sessions, rendered as the morning card's
  "C 쿨다운(세션 마무리 · 하나씩 순차)" block. wording owned by prep.yaml, verbatim. not a
  set; not in volume.
- active hip pain event in the ledger -> treat response to that volume as observation data
  for the event. side / event number / symptoms come from the ledger only.

## Free-session routing (owner override, 2026-09-28)

"어깨 하자", "오늘 가슴이랑 삼두", and "그냥 자유롭게 할게" route to a real
free session, even without program.yaml or during a paused consult. Read
`workout-program/reference/one-off-serving.md` for the proposal, safety, calibration,
and trailing-offer rules. Use `session-open --free --regions shoulders` (recorded
venue) or add `--venue gym` only when confirmed. Lifts the owner named go in
`--exercises` in their words, every one (`--exercises 데드리프트,클린`; the open
registers an uncatalogued one). Normal per-set tools select the
session-local prescription from the session id. Close with `session-closeout <id>`;
never write a planned rotation code onto this session. Leave the consult resumable.

Preparation completion: "준비운동 했어" / "이미 몸을 풀었어" reports completion.
Never call `preparation-skip` for completion and never lower the working load for it.
Use the planned `PREP_SET_CMD` for completed drills; with no planned prep, enter the
lift normally. `PREPARATION_NOT_PLANNED` means there is no prep block to skip.
Warmup text follows the emitted `RUNG_SET_CMD`: empty bar seq=0, later rungs=-1/-2.
The table and live card share the session ladder; use its load and reps verbatim.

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

## open session (#6, owner 2026-11-01 "여기서이거왜물어봐..", "이건그대로네 버튼 두개")
Once `OPENED session_id=` has printed, the condition / fatigue / implement / prep / swap /
undo questions belong to the code flow (session-open, flow, session-post). Never
author an `[[OPTIONS]]` question for any of them -- not the condition menu, not
`정규 세션 그대로 | 조정안 적용`, and not a halo implement or swap -- and never
re-ask one the code already posted. Exactly one live keyboard: the code's. A typed answer
goes to its code route (`flow text` / `fatigue-brief pick` / pain-triage), never a model menu.
