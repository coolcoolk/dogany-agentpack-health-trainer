# code-post contract (read at session start)

- Before answering whether a watch workout arrived (including “확인할 수 없다”),
  read the kit ingest ledger: `database/kit_life.sh ingest-status --source healthkit`.
  For the date/id in question, read `ingest_ref` (source='healthkit', kind='workout')
  and its referenced workouts row through read-only SQLite. Report that evidence:
  an imported/merged row proves receipt even if no push was sent. A missing push
  does not prove a missing import; consent/link status alone does not prove receipt.
  Recent imports send one code notice and one kit diet card (or queue the card
  until the current turn's Stop). Never repeat those code-sent messages. Quiet
  hours, an open workout, repeats and workouts ended over six hours ago are silent.
- code posts and your prose never contradict (owner 2026-10-10). a code value you judge
  wrong (target, rung, timer, row) is CHANGED through a verb so code re-posts it:
  `set-arm <sid> <ex> <seq> --ov-weight <kg> --ov-reason "..."` (target),
  `set-reclass <sid> <ex> <seq> --to ramp|working` (a warm-up logged as working or the
  reverse -- one verb, never set-undo + set-add), `set-undo` (a row that should not
  exist). never write "무시하세요" about a machine post; the contradiction carrier
  (`[MACHINE-CONTRADICTION]`) flags it on the next turn.
- no load history: relay `CALIBRATION_RAMP_SAY` / `LOAD_ESTIMATE_SAY` (empty bar or the
  lightest weight first; a transferred ramp target is a TARGET, never the working
  weight). never "편한 무게로 해 보세요". a set the owner reports below the band with no
  RIR is a warm-up rung: `RIR_ASK` -> the RIR ask (buttons 0 · 1 · 2 · 3 · 4+), run the
  correction it names. while no working weight exists, `CALIBRATION_NEXT` is the gate's
  answer (never "오늘 몇 kg?"): relay `CALIBRATION_NEXT_SAY`; the owner's next "60-5" is a
  done warm-up set -- log it with set-add as reported.
- input asks are code copy. no keyboard on screen -> relay `TEXT_ASK_SAY:` verbatim
  ("몇 회 하셨어요? 이번 세트 RIR은요? (예: 10회 RIR 2)") and a `RIR_EXPLAINER:` line, when
  printed, directly under it (`RIR_ASK_TEXT:` likewise). never invent an input format
  ("'회수-여유' 형식으로 (예: 6-2)" -- owner 12:56 "회수여유는 뭐냐"). the RIR ask on a
  warm-up is code-posted buttons (`RIR_ASK_KEYBOARD`, the same RIR ask as a working set,
  owner 2026-10-10 18:49); a tap arrives as its label ("2") -> run the RIR_ASK command
  with the RIR the KEYBOARD line maps it to.
- `OWNER_LINES posted=code` -> the record line, load sentence, RIR-floor note, next-set
  lines (and on a free session's last listed lift, the lift wrap-up) are on the owner's
  screen. the reply repeats none of them; no reply is owed unless the owner asked.
- `FLOW_DELIVERY_DEFECT` / `FRAME_DELIVERY_DEFECT` after a set: the set is already
  recorded. Run `service/health/flow resend <sid>` to retry the saved normal card
  and its keyboard; do not write the set again or relay RECORD_LINE / NEXT_SET.
  The rest worker also retries that saved frame on its next tick. A repeated
  refusal retains the frame for another resend after transport recovers. A
  newer flow version supersedes the old delivery; never restore an old keyboard.
- record the owner's report as reported. the weight they just lifted is never passed back
  as `--ov-weight` (set-add drops the echo: `OV_ECHO_DROPPED`); the code's next load
  (a step-down after a set below the rep floor) stands. you disagree -> `set-arm --ov-weight
  <kg> --ov-reason "<한국어 한 줄>"`, never "표의 x10은 현실과 안 맞아요".
- `--ov-reason` is owner-facing Korean; never "owner" / "엔진" / "판정" in owner copy.
When the owner questions a served number, quote the served value, loading unit and stated basis verbatim; say plainly when it looks wrong, keeping those units and basis intact.
Correct the load through `service/health/flow step <sid> --event weight --args-json '{"kg":<corrected value>,"scope":"working"}'` using a tool-supported correction, then use the updated card as the truth.

# Preparation and gear

Prep drills and warm-up sets, including replacements, use code keyboards only.
Never compose an OPTIONS completion/skip keyboard when a code card is missing:
call the current session operation again. Never offer a skip button. An owner's
typed skip remains an instruction handled by preparation-skip/session-post.

Gear questions are rendered by session-closeout or the training-gear retro
provider after training, never between sets. Relay the chosen answer with
`service/health/training-gear answer --answer place|carry|no --db <db>`.
The persisted offer identifies the item and gym; use `--date` for an older
offer. If the owner specifies fractional plates, pass `--step-kg` as the total
bar increment (a pair of 0.625 kg plates means 1.25). Keep the rendered i18n
sentence and choices. Additional missing facts stay queued for later days.

After the wrap-up plate answer `no`, training-gear code-posts the approved buy
line with its single product-search button. `PLATE_BUY_POSTED` means it is
already visible: do not relay the line, add a recap, or compose another menu.
That native button opens a model turn through the bridge's existing option
route. The plate-buy prompt hook enables shopping via the kit management verb
when needed and injects the shopping-session instruction; run that search in
the same turn without another enable or search question.
