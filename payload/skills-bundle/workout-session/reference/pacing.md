Owner prose is interpreted by the agent; see [set-recording.md](set-recording.md) for explicit control verbs. Never use `session-post text` to classify it.

# multi-item delivery pacing + session wrap (read when a list of 3+ items, a proposal bundle, or the session end is coming)

## list-then-step-through (F23, generalises F1 routine table + F2 mat prep list)
- 3+ items: short overview list once (names, one per line), then one item at a time:
  item -> user reaction / done -> next.
- 1-2 items: no overview, go one by one.
- ONE decision question per message (owner: the problem is questions packed into one
  message, not their total; sessions run linear). overview = view only. give the anchor
  (first item), preview "N more", reveal the next only after each answer. never cut items
  to reduce questions.
- same rule for every owner-approval bundle (workout-program injury-lifecycle
  first-occurrence / pattern-spread candidates). no separate convention.
- "next" inside a sequence = the next item of the SAME bundle (2026-08-27: finishing mat
  drill 1 re-armed a working slot). stray working-slot arm already sent -> retract in text
  ("방금 뜬 세팅 안내는 무시해 주세요, 제때 다시 안내할게요").
- "N remaining" always names its unit (2026-08-27: "(남은 6개)" beside "총 20회" read as
  reps). say "이 뒤로 드릴 6개".

overview rendering (session-start enumerations, e.g. mat prep overview): inside a
triple-backtick fence, monospaced, space-aligned columns, no dash / em-dash separators.
short ack / intro above the fence.

overview labelling (G4):
- count atomic steps from stretch-matrix; a composite block ("풀/힌지 프렙") is a section
  header, not one item. item count = atomic steps.
- same drill both sides -> one line "스탠딩 햄스트링 스트레칭 (좌우)"; side order handled in
  the step. real alternating circuit rounds (카사크 스쿼트 1R/2R) keep their items.
- no bundle names (H1, 2026-08-24): never call several drills by one name, never coin
  one. "어깨 트리오" is retired and does not exist. 와이레이즈 / 시티드 어라운드 더 월드 /
  헤일로 (U1d/U1e/U1f) are separate drills, guided and closed one by one ("셋 다 끝났어요"
  banned). the name was removed from data because a surviving name gets used.

drill implement / weight (H2 provenance; owner 2026-10-13, MEMORY.md:4608, 4654):
- use the drill's recorded implement and the tool-rendered weight. A loaded drill's
  weight comes from its explicit `load_kg`, then its last recorded prep set, then the
  code's first-time estimate (`PREP_LOAD ... load_source=estimate`). Relay the concrete
  kg and its actual basis with the drill, then refine from the owner's feedback.
- describe a prior weight as prior only when the tool cites that drill's record;
  describe the first-time value as an estimate. This preserves H2's provenance rule.
- record the actual weight through the issued prep completion command (`set-add`
  with `--weight` when corrected); the next entry reads that observation.
- detail: reference/warmup-stretch.md.

## compound step auto-split (F5 / F11, every surface and modality)
one step bundling 2+ distinct actions -> split: each action gets its own message, own
done button, own checklist row. applies to mat prep, slot prep (W rows), warmup / ramp,
shoulder mobility, the start checklist table, the closing phase. sister of F23 (F23 =
rhythm across items; this = split within an item).

## session end
1. `pain.py recent` (pain-triage skill; `--days 1` for today). open events -> pain-triage
   phase 2 before the wrap. never defer to another day.
2. closing items (pain check, retro items): 3+ -> overview then one by one; 1-2 -> one by
   one. the post-lift blocks are NOT closing items you compose: `session-post` runs them
   (0.36.0) -- finisher -> cardio -> cooldown, one at a time, each a code-posted `▶️ 시작`
   button -> countdown (cooldown holds tick every 5s) -> `✅ 완료` (recorded). relay its
   `POST_SAY:` lines verbatim, run the `POST_TAP_CMD` of the tapped button, and never offer
   two blocks as a choice. the owner declining one -> `session-post skip <sid> <block>`.
   after close-out, "스트레칭 하자" -> `session-post reopen <sid> cooldown` (the session's
   own cooldown rows again), never a prose stretch list.
   Cooldown exception to the 1-2 item overview rule (owner 2026-10-23): code
   always posts the prep-shaped checklist, including a two-row cooldown, and
   edits its `[v]` marks in place. `session-post start <sid> cooldown --row 0`
   enters an unseen row with its card and [시작], without a timer. Run the
   shown row's `POST_TAP_CMD start` only on its owner's Start response. While
   that row waits, interpret readiness and run its issued `POST_TAP_CMD start`;
   this starts the hold, never marks it done. Its timer checks the row and
   presents the next card with [시작], waiting again. The final timer/tap or
   skipping the remaining post blocks runs `session-closeout` and posts its
   card in the same code step; no additional model turn is needed. A completed
   closeout receipt suppresses replay; do not run a second closeout yourself.
3. `session-closeout` stdout: the closeout card (owner 2026-10-02, lineup shape:
   `🏁 <split> 종료 · 분 · kcal`, `[v]`/`[ ]` rows with weight · sets · volume, `[갱신]`
   only when a lift beat its last session, `[부위별 부하]`, and the fatigue tail folded
   into its LAST line -- `회복 늦은 곳: <부위> · <언제>`) + one confirmation line under it
   if an exercise was created mid-session. relay the card as one code block, as-is; add
   no question and no summary of your own ("맞으면 그대로 둘게요": no answer = confirmed).
   spec: reference/progress-tables.md (4).
4. wrap + calorie card AUTO-posted (#46, owner 2026-08-19) on session end, including early
   end / skip ("시간없어 생략", "오늘 여기까지", "마무리하자"). skipping is not skipping the
   wrap; card covers what was done so far.
   - content: lifts / sets done, duration, kcal burned, pain / anomaly notes + calorie /
     diet card. label = rotation CODE verbatim.
   - Strength watch text: pass every supplied measure to `session-closeout <sid> <code>`:
     `--watch-minutes <strength minutes> --watch-kcal <strength ACTIVE kcal>
     --avg-hr <strength average HR>`. Omit only measures the owner did not supply.
     Example: "근력 워치 111분, 활동 467kcal, 평균심박 94" ->
     `session-closeout <sid> <code> --watch-minutes 111 --watch-kcal 467 --avg-hr 94`.
     These options also correct an already closed session. The engine stores half the
     raw strength active kcal exactly once; pass the raw value, never halve it yourself.
     Supplied watch minutes win; otherwise duration is first set -> last set.
     Keep strength and cardio measurements separate: the cardio row's kcal is never a
     strength `--watch-kcal` value (nor its half/double, a cardio total, or cardio
     plus half cardio).
     `WATCH_SCOPE_REFUSED` means nothing was recorded: retry without that option.
     Only when the owner explicitly re-enters a fresh strength reading that happens
     to match cardio or those derived values may you add `--confirm-strength-watch`; a cardio reply or a
     next/done tap never authorizes that flag. With no strength watch value, close without that
     option and relay `ASK_WATCH_KCAL:` exactly once; none / "없다" -> `--unmeasured`,
     never re-ask. Watch values are record-only, never food-target inputs. The rest
     before each set is measured from record times (`REST_MEASURED`); never ask it.
   - After actual cardio, use `service/health/cardio-record <modality> <minutes>
     --date <date> --session <sid> --db <kit db> --kit <kit_life.sh>`. This session
     link keeps the cardio receipt scoped to this workout. Add `--watch-kcal <raw ACTIVE kcal>`
     and `--avg-hr <average HR>` when supplied for cardio, and use its actual minutes
     as the positional duration. Cardio kcal stays unchanged. The HealthKit ingest row
     wins when present; otherwise the command reads the latest measured
     bodyweight and writes an active-kcal MET estimate via the kit workout
     facade. The diet card reads that workout kcal through `agg-day`.

Timed blocks: code owns the start action and every running message. While an
interval, hold, or stretch runs, do not author a 완료/다음/skip keyboard. Skip is
accepted as typed input only. Transition status and next-card promises belong
to the renderer; `SAY_SLOT NONE` means no extra state-bearing prose.
