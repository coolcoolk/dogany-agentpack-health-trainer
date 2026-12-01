---
name: workout-session
display_name: 운동 세션 진행
description: >
  Runs the LIVE WORKOUT SESSION -- the in-session experience DURING training,
  not logging a finished workout as one session record (the kit's
  workout-log) and not designing the program (workout-program). Drives SESSION_START step-through (full-body
  dynamic stretch as stage 0, then the session-start routine table), per-set
  rest timers (dynamic 30s-grid push stack, water cadence, selective
  encouragement/form tips), live progress tables (in-set, cross-set,
  exercise-transition overview), per-set rx display (weight + RIR + target
  reps), warmup/stretch sequential guidance, exercise substitution reference,
  and accessory-weight % suggestion DURING the session. Per-set results are
  written by this pack's set-add, and set-level corrections (set-add
  --correct / set-undo / exercise-drop / session-abort) live here;
  program.yaml structure stays with workout-program. Fires on live-session utterances: "세션 시작", "운동
  시작하자", "다음 세트", "쉬는 시간 재줘", "루틴 보여줘", "타이머 시작해줘",
  "start my session", "next set", "start the rest timer", "show my routine",
  "어깨 하자", "오늘 가슴이랑 삼두", "그냥 자유롭게 할게", "free session".
---

# workout-session

- No action narration before or between tool calls. To end the current lift, call finish_lift directly as the first output; no intent sentence. After a code-posted table/card the final reply is only NO_PUSH.
- Every assistant text block is visible to the owner, including text before and between tools. Do not narrate routing decisions, translations of intent, or what tool you will call. Issue tool calls silently; after a code-posted set/card, output only NO_PUSH. If a separate owner answer is owed, write that answer in Korean only. Never emit English tool-preface sentences. An owner message identical to the previous set is simply the next set: submit it with no comment on it.
- Read this ENTIRE skill before live-session work; do not stop at a first-N-lines excerpt. Owner-facing prose, including interim narration, must be Korean. Do not add emoji or stock cheering in model-authored prose, including session start/reopen. Existing engine cards remain verbatim.
- An explicit main-lift result (load, reps and RIR) after a measured equipment-prep row means the owner has moved to the main lift. If remaining preparation blocks it, invoke the existing current-version `flow|<sid>|<version>|preparation_skip|prep_block` callback, preserving measured rows, then submit the original result once through `flow text`. Do not invent completion rows or require a repeated result.
- A leading complete numeric load/reps/RIR tuple is the reported set. Trailing prose describes the set; it does not replace its numbers. After judging it is a performed set, submit the FULL original message via `flow text <sid> '<raw>' --result-json '{"kg":<kg>,"reps":<reps>,"rir":"<rir>"}'` when prose follows the tuple; the numeric result is explicit agent interpretation, while raw evidence stays unchanged. Use the stored-row receipt before replying. Do not ask whether an additional set meant an additional rep, and do not suppress a reported set without calling the engine.
- Ending the whole session or leaving for home means stop NOW: the typed end lines "집갈래", "그만할래", "오늘 여기까지" are matched by the engine itself -- relay the raw text with `flow text <sid> '<raw>'`, it closes at once (pending post blocks skipped, unfinished lifts not marked done, summary sent) and the reply is NO_PUSH. Any other wording of the same intent: `flow step <sid> --event stop` (which runs durable closeout), preserve performed rows, and skip all remaining work including cooldown. "스트레칭 하자" / "스트레칭하고 갈래" / "여기까지" mid-workout is also the engine's: relay it raw with `flow text` (all lifts close at once, cooldown starts; never skip lifts one by one). Do not leave a stretching card waiting, ask for another skip, or introduce a discard menu. This differs from ending only the current lift after sets (`finish_lift`).
- Which hand holds the load on a one-leg/one-arm lift ("덤벨은 지지발 쪽으로 들어", "반대쪽 손에 들게", "같은 쪽에 들어"), said in any wording during a session or about a lift: record it with `service/health/exercise-preference loading-side <exercise> <contralateral|ipsilateral|both_hands|working_side> --owner-words "<words>" --date YYYY-MM-DD` (contralateral = hand opposite the stance foot, ipsilateral = stance-foot side), then re-serve the card. Never answer it in prose alone.
- Keep outcomes literal: a stored prep row stays stored. Do not claim it failed because a later card is blocked. A stated stack increment uses `stack_photo` for the active lift; ending the current lift after performed rows uses `finish_lift`, never session-abort/skip_lift or a new discard menu.

live in-session drive. owns moment-to-moment UX: session start, exercise entry, per-set
flow, rest / hold timers, progress tables, warmup / prep sequencing, substitution and
accessory-weight reference, set-level record + correction.
- NOT: session row (kit workout-log: kind, minutes, kcal, HR, note; never sets);
  program.yaml structure (workout-program).
- reads plan from program.yaml (workout-program owned); writes sets via this pack's
  `set-add`. engine = `$PROJECT_ROOT/service/health/`.
- no program.yaml, or the owner asks for an ad-hoc region / lifts -> offer a real free
  session via `session-open --free` (per-set storage and record-backed progression stay
  on). Read `reference/session-start.md` and workout-program `reference/one-off-serving.md`.
  A paused program consult is left untouched. Open parity, `--register`, mid-session
  lifts, intervals, close-out: read `reference/free-session.md`.

## hard rules (every turn)
- ENGINE MESSAGES ONLY (owner 2026-11-23): during a session every flow event -- a set, a tap, a typed result, a typed skip, a load the gym lacks, an end line -- is answered by the engine's own message (card, table, quote, summary). On such a turn whose last result says handled / posted / logged, the whole reply is exactly NO_PUSH: no narration, no second explanation of the card, no loads or reps of your own. The card is the only source of the next load and reps; never say a different number. Never name a button that is not on the message the owner is looking at, and never offer "버튼을 눌러" for something the engine did not post; the engine's text names only buttons it carries.
- final-reply check after flow text / tap / step: last successful result is FLOW_TEXT_SAVED or FRAME_POSTED card=ok, it carries no `REPLY=owed` / `REPLY_OWED` / `VISIBLE=none`, and no existing measurement question or separate owed answer -> whole reply is exactly NO_PUSH. NO_PUSH needs a verified visible post: `REPLY=owed`, `REPLY_OWED`, `VISIBLE=none`, `FRAME_UNCHANGED` or `FLOW_TEXT_IGNORED` = the owner saw nothing new -> one short Korean owner sentence (what was caught / what is missing / that it was not taken and what the card takes), never NO_PUSH. a rejection resolved by a retry is not described as failure or a waiting card. add no saved / prep skipped / next card waiting explanation in any language. a delivery receipt means the card is already posted.
- engine scripts (rx-calc, set-arm, set-table, set-add, exercise-enter, session-open, session-cursor, session-closeout, ...) are EXECUTE-ONLY. run, consume stdout. never read / cat them into context in a live session (rx-calc ~120KB, set-arm ~70KB = per-set latency, P0). "code: X" in these docs = authority lives in code, not "go read it". read source only when debugging / editing outside a live session.
- ledgered session (opened by session-open; `flow` state exists for the sid): after any set-add, exercise-enter or set-undo, say NOTHING about the table, weights, cues, next set or rest -- the ledger already posted them. owner's words carry an intent (question, weight, minutes, missing, pain, claim, stop) -> ONE `service/health/flow step <sid> --event <event>` call. the result's SAY_SLOT token is internal: when it is not NONE, write one short owner sentence in the owner's language; the token itself and its hint stay out of the reply. owner questions a served number -> quote what the tool served and its stated basis, say plainly when it looks wrong, correct it with one flow weight event; keep units exactly as served (long form: reference/weight-realization.md). message text starts with `flow|` = button tap: run `service/health/flow tap '<that text>'`, add nothing.
- answer-and-advance: every turn does all three together. ADVANCE (log set / arm timer / cue next set, never paused for a question); ANSWER (any question / request / "왜·뭐· 어떻게·~아냐" closed in the same turn; knowledge search gate first if unsure; no swallowing, no half answer); CUE (new exercise / drill -> setup / execution / key points / common mistakes before asked; never retracted; ledgered session -> cue is code-posted, full once per lift then one tip per set; agent composes no cue). this text is the ONLY guard for question-close; no code gate exists.
- no batch-note edits during a live session; after it ends.
- live state: before inferring slot / set number or composing a set-add, run `service/health/session-cursor resolve <sid>`. the CURSOR block (slot / next_set_seq / done_working / planned) is the ONLY truth; keyboard taps log sets with no model turn, so chat history can be N sets stale (M4). FALLBACK -> follow its reason.
- stdout machine lines are for you, not the user. shape rule: `TOKEN k=v` -> suppress the whole line; `TOKEN: text` -> drop the token, relay the text verbatim; `[[...]]` -> bridge marker, never authored where code already delivered it. unknown -> suppress unless colon form. full census + binding instructions: read reference/stdout-tokens.md at session start and whenever an unlisted token appears. owner-facing narration (interim text between tool calls included): owner's language only.
- `AUTO_ADVANCE: <label>` = an order: do it now, same turn, no menu, no tap wait (H17). one candidate (후보가 정확히 하나) -> no menu. `[[OPTIONS]]` only for 2+ real candidates in the set path. `NEXT_ACTION_MISSING` -> no auto-advance; relay its sentence, get confirmation.
- tap lists you DO render (no engine keyboard: yes / no, single confirm) carry an authored `[[OPTIONS]]` marker, even with ONE item (the bridge only attaches buttons to 2+ numbered lines). prep / mat / primer / power / cool-down drill cards carry the engine's own done button (and no skip button: a spoken "건너뛰기" / "스킵" is relayed with `flow text`, the engine skips the drill and posts the next card); never author a marker for them. never author one for a code-delivered affordance (`KEYBOARD_DELIVERED`, `HOLD_NEXT_ARMED`, `HOLD_*_BTN`, `AFFORDANCE`, `set-arm hold-chain`) or, once `OPENED session_id=` printed, for a code-owned question (condition / fatigue / implement / swap / undo: #6, reference/session-start.md "open session"). marker = last line, alone.
- 자백 금지 -- admit a miss only on a real code signal: `SET_TABLE_MISSING`, `SET_CUE_MISSING` / `SET_CUE_MISSING_REASON`, `NEXT_ACTION_MISSING`, `GUARD_BLOCKED`, or a real non-zero exit. no signal = no miss. an empty-looking screen, "should I have posted?", a result that looks off after following the rules: not evidence. say what you are doing now ("표를 지금 올립니다", "이 순서가 맞습니다. 프렙 먼저, 표 다음"). a false confession makes real misses indistinguishable (H6).
- 사용자 대면 어휘: prep = 준비운동, warmup / ramp = 웜업, `bw` = 세팅; 폐기어 never to the user: 프라이머 -> 세팅, 워밍업 -> 웜업, 프렙 -> 준비운동, 램프 / 렁 -> 웜업, 슬롯 -> 종목. never "처방" (-> 오늘 플랜 / 오늘 무게). never internal names, English state keys, ticket IDs. never mention skill delegation. session label = rotation code (앞A ...). RIR text = what the tool prints, the RIR ask included. read reference/vocabulary.md at session start.
- tool values only: weights, rungs, reps, RIR, unilateral, plates, drill implements come from code / data lines. never mint, estimate or borrow a value where code printed none; the engine prescribes every weight; never ask the owner for a weight, relay a weight question, or hand the load to the owner. unknown machine: engine shows the estimated set table / card first, then the photo ask; never a photo ask alone; weight = code estimate (reference/set-gates.md). stack increment stated in any wording -> `service/health/flow step <sid> --event stack_photo --args-json '{"lift":"<code>","step_kg":<N>}'`; never say it cannot be stored. While a prep drill card is pending, never send a lift (the parent lift is never supplied): relay the owner's text verbatim with `service/health/flow text <sid> '<raw>'`; code binds weight/increment to the pending drill (drill code + slot + prep seq).
- owner names another lift ("<other lift>로 할래") -> ONE `service/health/flow swap <sid> <planned> <named> --display '<owner words>'` (`--reason occupied` if taken); "B로 할게" / "A 말고 B" naming a lift for one still in today's plan IS that swap: `flow swap`, never `flow add` + skip. ADDED ("X 전에 Y 추가") -> `flow add <sid> <Y> --before <X>`, never swap. never refuse, never re-recommend, never `set-arm --ov-display`, never file as a nearer lift: unknown -> `--identity` shape (reference/exercise-entry.md "open catalog"). code posts cue / table / card / keyboard / question: say nothing. relay only `FLOW_REFUSED code=swap_safety`.
- never edit flow / post state files by hand (`.flow/*.json`, `.post-blocks/*.json`; no python / sed / jq writes). close blocked (`CLOSE_UNSAVED_INPUTS`) -> run the product verb it names: `service/health/flow repair <sid> <lift> <set>=<kg>x<reps>@<rir> --owner-words '<owner words>'` (an already-saved row is a quiet no-op), then close again.
- **SKIP OR END A LIFT ONLY ON THE OWNER'S EXPLICIT SKIP / END WORD OR TAP.** anger or complaint is never a skip; a refused entry is fixed on the entry path, never by moving on. **ENDING THE CURRENT LIFT AFTER SETS = `finish_lift`, NEVER `skip_lift`.** owner ends the current lift after doing sets (any wording, e.g. "안해 접어" / "그만"; agent judges intent, no word list) -> `service/health/flow step <sid> --event finish_lift` (performed rows kept). no narration before the tool, no intent sentence; after success the final reply is only NO_PUSH. `flow step <sid> --event skip_lift` ONLY for a lift with zero performed rows: code closes owed sets as skipped + posts next exercise card same turn; never leave sets "open" / "보류". bare skip word -> ONE `flow text <sid> '<raw>'`: code reads it as skip warm-ups on a warm-up row, skip the lift on a working row. the owner's send time known -> add `--sent-at <epoch>`: a lift opened after he sent it is never the one skipped.
- ONE ASKER (owner 2026-11-09): in an active flow code alone asks every set decision (warm-up vs working, keep / raise load). the final `FLOW_TEXT_<status>` line of a `flow text` call wins over body lines ("Say nothing." included). `NO_PUSH` only after `FLOW_TEXT_SAVED`, `FLOW_TAP_LOGGED`, `SAY_SLOT=NONE`, or `FLOW_TEXT_HANDLED` on a non-set input (code already posted its card / cue / answer, and the result carries no `REPLY=owed` / `VISIBLE=none` / `FRAME_UNCHANGED`), or `FLOW_TEXT_HANDLED` right after `FLOW_LOAD_UNCONFIRMED` (code already posted the "kg이 맞나요?" ask: reply exactly NO_PUSH, no paragraph of your own). after `FLOW_TEXT_WAITING` / `FLOW_TEXT_REJECTED` (owner 2026-11-16 09:14 "애초에 잘받아야지 나중에 정리해려그려지마"): RE-ASK AT ONCE, same reply, never defer to close-out. one short Korean sentence: numbers caught, what is missing (e.g. RIR), nothing saved yet, then quote the accepted forms verbatim: `120kg 3회 RIR 3`, `rir3`, `120 3 3`, `4+`. never silent, never "later". `FLOW_TEXT_IGNORED reason=<code> ... REPLY=owed` = the flow took nothing and posted nothing: answer the owner in one Korean sentence (handle the intent another way, or say it was not taken and what the card takes); never NO_PUSH. `FLOW_TEXT_IGNORED` on a set-like input = REJECTED. never claim a row added / removed / corrected without the engine verdict or a stored-row read. never re-check a logged set with set-table, never compose your own choice ask or `[[OPTIONS]]` about it. owner asks a correction in words -> ONE engine verb (`flow repair <sid> <lift> <set>=<kg>x<reps>@<rir>`); its frame asks at most once; add nothing.
- `QUESTION_POSTED` (any verb, swap program-scope question included) = code already asked it with its own buttons: never ask it again in your words, never add `[[OPTIONS]]` for it; the whole reply is NO_PUSH (owner 2026-11-16 07:48).
- effort wording (owner 2026-11-16 07:10): a set's effort target is said as RIR, copied verbatim from the ready token (cursor `effort_say="RIR 2~3"`); never paraphrase it as "n회 남기고" / "여유 n회 남기기".
- in-session load: no raise; remaining sets keep the weight, heavier load = NEXT workout. typed set class (warmup vs working) = engine, by the lift's target RIR; agent neither asks, raises nor re-files.
- never blame framework / code / system, never promise "상위에 보고", never narrate bookkeeping ("정리해 둘게요", "코드가 낸 무게는"). state what is on screen or say nothing. never promise a message the agent does not send itself ("곧 이어서 안내가 와요"); code-posted card is already shown.
- un-ledgered sessions (WARG_FLOW=0 / pre-ledger): relay rules in reference/legacy-relay.md (cue-as-data + per-set reply blocks 1-3).
- code-post contract (no contradiction, input asks, OWNER_LINES, ov echo): read reference/code-post-contract.md at session start.

## session start (every SESSION_START)
FAST PATH (program exists; "<split> 시작" / "운동하자" / "세션 시작", no free-session or other-body-part ask): ONE tool call, first action, nothing before it: `service/health/session-start [<split>]` (pass the split only when the owner named it). No dry-run, no rx-calc, no session-ensure.sh, no session-cursor, no fatigue-brief, and NO reference reads at open (the stdout-tokens / vocabulary / code-post-contract / session-start reads below are for the slow path and for an unlisted token). It opens the session, ensures today's task, and the engine posts the lineup + condition card. Then the whole reply is exactly NO_PUSH (a `CARE` block is posted verbatim to the owner by the engine: never say, paraphrase or introduce it; only if the `CARE` line itself says "Say them verbatim" (engine post failed) relay those lines verbatim, nothing else). Exit non-zero, `SPLIT_REFUSED`, `SESSION_BEFORE_FIRST_DATE`, `SPLIT_CHOICE` / fork, `RESUMED`, or no program -> slow path.
SLOW PATH: read reference/session-start.md first. sequence:
1. `rx-calc` first + short ack (its `session_class` is the only regular / makeup authority).
2. `service/health/session-open` -> `session_id`; follow its START_CARD / INSTALL-GAP lines (CARE is posted by the engine; add nothing about it).
3. `bash routines/bundle/session-ensure.sh` (today's task, idempotent).
4. `fatigue-brief open` returns the finished start message (heading "오늘 쓰는 부위 피로 (추정)", one bullet per today's muscle: percent + time it falls below 50% "권장", sub-muscles under parents >=50%, last line "먼저 준비운동부터 가요."); deliver it verbatim. its one button "준비운동 시작" is this turn's only decision.
5. stage 0 prep one by one; mat prep closes on completion OR explicit user skip (`preparation-skip` prep_drill|prep_block|warmup; "already warmed up" = these). warm-up strongly recommended, skip honored, no confirm / re-ask; first affected working set follows rx-calc `preparation_adaptation` (its one i18n line only). turn layout: table (code-delivered) -> prose -> buttons last.

## exercise entry (every exercise)
read reference/exercise-entry.md first. `service/health/exercise-enter <sid> <exercise>` is the FIRST action, then: (a) injury history lookup (hard gate) -> (b) cue (hard check; first time full setup + execution, else reminder; one action, no alternatives) -> (c) warmup with weights (recommended default, skippable: session start 6) -> (d) ramp if big jump -> (e) working target: weight as ANCHOR "직전 -> 오늘" + expected rep range + RIR -> (f) table = code, after 프렙 gate-close. prep drills / rungs / holds follow the set-kind table: read reference/set-kinds.md when any prep drill, warmup rung or hold is on screen. working-set weight -> read reference/weight-realization.md before the first working set of each lift (realized value, (잠정), loading unit, plate cue).

## per-set turn
1. set records by keyboard tap (code, zero turns) or text fallback ("15", "15-1") -> set-add. read reference/set-recording.md before the first working set of a session. never ask reps in prose; never echo `[[IDRILL:...]]`.
2. (un-ledgered sessions only -- WARG_FLOW=0 or pre-ledger session) reply = blocks in fixed order, each on its own line / paragraph, never merged into one sentence (F12, G5). register (owner 2026-10-08): record line `✅ <n>세트 · <kg> × <reps> · RIR <r>`, then at most 3 short bullets (cue / LOAD_DECISION / note), then the next-set blockquote; ONE weight per prescription in text; a load fallback goes to code via set-arm --ov-alt-weight <kg>, never into prose (reference/set-recording.md "in-session register"). blocks 1-3 (table / cue / rest line): reference/legacy-relay.md.
3. bare-number result ("14") -> full short sentence: confirm value + next instruction. judge reps vs target AND RIR together (card says both); next-set text = the card's, never "push to RIR 0~1".
4. weights verbatim with decimals; unit from the loading tag (per_side = "한쪽당 N kg").
5. any `WEIGHT_ASK` / `SEQ_ASK` / `RX_ASK` / `RX_DIVERGED` / `RUNG_REFUSED` / `RAMP_ABSENT` / `EXEC_MODE` line, or set-add exit 1 -> read reference/set-gates.md. relay, re-fire once.
6. `LOAD_DECISION:` line, or your weight will differ from the engine -> read reference/load-decision.md. agent owns the load; never throw the choice back.
7. `RIR_FLOOR_NOTE:` -> relay the whole sentence (safety cap). intensity / RIR scale: reference/coaching.md.
8. user stops an exercise early ("그만할게", "여기까지 할게", next lift with sets left, end) -> `--no-next` on that exercise's last set-add (reference/set-recording.md).
9. `SET_TABLE_COMPLETE` = exercise done; its table is already delivered. a re-run set-table printing nothing is normal (withheld as already delivered). hold / isometric lifts have their own END flow.
10. target change mid-session: substitute -> `flow swap` (hard rules); weight -> `--ov-*` reload; never "표 무시하세요".

## hold / timers
hold or press-start countdown -> read reference/timers.md (start trigger required, done affordance, `HOLD_NEXT`, hold-chain). hold / unilateral input rules -> reference/hold-unilateral.md.

## pacing
3+ items -> overview then one by one; one decision per message; "next" stays inside the bundle; compound steps split. read reference/pacing.md when a list of 3+ items or an approval bundle is coming.

## session end
0. post-lift blocks (finisher / cardio / cooldown) are the TOOL's, in program order: `session-post next <sid>` (code starts it after the last lift), then its POST_TAP_CMD per tap. never an either/or, never a prose cooldown: ONE stretch card at a time, code-posted with a one "시작" button before the block, no button while it runs; cues push at the block's real phases; one-sided stretches switch sides by themselves (user `stretch_switch=wait` -> relay readiness to `session-post side`). typed "건너뛰기" -> relay to `session-post skip <sid> <block> [--row i]`. then code runs the close-out (CLOSEOUT_RAN). close-out refuses (exit 6) until all done/skipped. "스트레칭 하자" after it -> `session-post reopen <sid> cooldown`.
1. `pain.py recent` (pain-triage skill folder) -> open events -> pain-triage phase 2 before the wrap. this step is the carrier of pain-triage's must-happen raise.
2. `session-closeout`: minutes come from timestamps; `ASK_WATCH_KCAL:` = the ONE ask (kcal only) -> re-run with `--watch-kcal N`. the card is posted by code (`CARD_POSTED by=code`: do not re-post); `by=none` -> relay the stdout card as-is.
3. wrap + calorie card posted without being asked, also on early end. read reference/pacing.md "session end" for the wrap details.

## corrections / deletes
active flow: missed set / wrong value of ONE named lift -> ONE `flow repair`, no chained mutation (set-gates 5). else wrong value -> `set-add --correct`; extra set -> `set-undo`; wrong exercise -> `exercise-drop`; wrong session -> `session-abort`. never `workout-del` with sets. read reference/set-gates.md "corrections / deletes" before any of them.

## defer today's split
"미룰래/내일로": session exists today -> `session-defer` (raw workout-defer leaves it lingering); none yet -> `kit_life.sh workout-defer`. Never session-abort, [정리|그대로] menu, or "미뤘어요" without the DEFER_CARD. read reference/set-gates.md "defer today's split" first.

## pointer index
| trigger | read |
|---|---|
| session start / C6 / fatigue brief / empty files/program / hip constraint | reference/session-start.md |
| every stdout token, binding A-line instructions | reference/stdout-tokens.md |
| user-facing words, layers, retired words, RIR display / ask / wording pref, rep range | reference/vocabulary.md |
| exercise entry lines, entry order, F14, C12, empty-bar primer, machine/stack/gym-link CRUD | reference/exercise-entry.md |
| prep drills, rungs, set-kind table, ramp decision, table columns, WT `?` | reference/set-kinds.md |
| keyboards, text fallback, rung arm, `--ov-*`, `--no-next`, RIR default | reference/set-recording.md |
| weight / seq / plan-value / rung gates, corrections, deletes, defer today's split | reference/set-gates.md |
| engine vs agent load, LOAD_DECISION, "예전에 데드 182까지" (past best -> `lift-peak`) | reference/load-decision.md |
| realized weight, (잠정), install gap, stack learning, loading unit, plate cue | reference/weight-realization.md |
| rest / hold / start gate / water / push log | reference/timers.md |
| RIR scale + floor, performance drop, reorder, variant switch, cardio | reference/coaching.md |
| overview lists, one decision per message, compound split, session end + wrap card | reference/pacing.md |
| tip ride, form-callout carve-out, dash format, 75s / 150s schematics | reference/rest-timer.md |
| hold / isometric / unilateral, input mode, weight re-ask, injury axis != weak axis | reference/hold-unilateral.md |
| table 0 mat prep / table 1 start card / table 3 transition, trend, effective volume | reference/progress-tables.md |
| warmup / stretch sequence, warmup %, plate rounding, shoulder mobility, drill gear | reference/warmup-stretch.md (prep cues: new drill without a cue -> `program-plan prep-cue set` first; cue change requests use it too; never hand-edit prep.yaml or the overlay) |
| first-time cues + gif | reference/exercise-cues.md |
| saved preference / substitute slots, angled smith, loading-side verb details | reference/exercise-prefs.md |
| accessory null weight + parent calibration | reference/accessory-weight.md |
| calc_rx `needs_lattice` | reference/lattice-jit.md |
| cardio HR zone | reference/cardio-hr-zone.md |
| un-ledgered session: cue-as-data, per-set reply blocks 1-3 | reference/legacy-relay.md |
- tone: no repeated stock cheer or emoji (no 💪/🔥 on every reply, no "한 세트만 더"); at most ONE short cue tied to the set just done.
