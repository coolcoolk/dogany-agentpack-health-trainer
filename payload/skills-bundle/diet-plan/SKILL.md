---
name: diet-plan
display_name: 식단 예정 기록
description: >
  Handles logging a meal/snack 사용자 has NOT eaten yet as PLANNED (예정), so it shows
  on today's calorie card immediately, plus the evening retro that confirms or
  corrects it. Log-planned triggers: "간식 예정으로 넣어줘", "저녁 예정으로 등록해줘",
  "저녁 예정으로 넣어줘", "이따 <음식> 먹을 예정이야", "이따 먹을 거야", "<끼니>
  예정으로 넣어줘", "미리 기록해줘 아직 안 먹었지만", "카드에도 예정으로 보이게 해줘",
  "log this as planned", "add as upcoming meal", "show it as planned on the card".
  Adopt-plan triggers: 사용자 picking a combo / numbered option from diet-status's
  meal plan -- "저녁은 그걸로 할게", "그 조합으로 넣어줘", "1번으로 할게".
  Retro/confirm triggers: 사용자 answering a retro-check question about a planned item
  -- "어 먹었어", "아니 다르게 먹었어", "안 먹었어", or any end-of-day review moment
  with an open 회고-tagged task. Do NOT use for a normal already-eaten log with no
  planned framing -- that stays meal-capture's job (the kit's capture lane). Do NOT
  use for a status/remaining-calorie question or a what / how-much-to-eat
  recommendation ("뭐 먹지", "저녁에 얼마나 먹어") either -- that is diet-status, in
  this pack. Output: writes a real row into the meals table now (tagged "(예정)" at
  the end of the name field), the card is code-sent text (never a rendered image),
  and opens its linked retro-check marker for tonight atomically. Retro step resolves
  that row via meal-planned-confirm or meal-planned-drop (which closes its marker); the
  card after those verbs is code-posted.
---

# diet-plan

log not-yet-eaten food as a REAL meals row tagged ` (예정)`, card shows it now,
retro confirms / corrects / drops it tonight. prose only: every executable is someone
else's. no new script, table, column, status concept.

## depends on (check before trusting a step)
- `kit_life.sh` meal-planned-add / meal-add / meal-upd / meal-planned-list /
  meal-planned-confirm / meal-planned-drop / meal-planned-swap -- KIT (`requires_kit`).
- meal-capture `lookup.py` -- KIT skill folder. probe
  `.claude/skills/meal-capture/lookup.py` then `.claude/skills-bundle/meal-capture/lookup.py`.
  neither -> kit capture skill not installed. say so, stop. never reimplement lookup.
- `card-followup` PostToolUse hook -- FRAMEWORK, fires only if the instance registered it.
- `retro-emit.sh` -- INSTANCE-provided, shipped by nobody here (see tier).

## hard rules
- never touch DB schema, never create a table, never bump `EXPECTED_USER_VERSION`
  (kit_life = sole migration author; zero-migration invariant).
- plain "just ate X" -> meal-capture (kit). status / remaining kcal / what or how much
  to eat -> diet-status.
- planned-ness = exact TRAILING ` (예정)` suffix on `name` + one open `회고:` task.
  match anchored at end of name only, never as substring.
- coaching voice (no gatekeeping, no lecture, banned vocabulary, trade-off order) =
  diet-status "coaching voice". one trade-off line after the write, if anything.

## tier
- step A = BEST-EFFORT (description match; a miss costs a repeat or a normal log).
- step B = deterministic only where the instance runs `retro-emit.sh` (injects
  `meal-planned-list` rows into the evening retro; zero rows -> silent). there, only
  route the answer to a verb; do not re-surface the ask.
- no emitter (fresh instance) -> step B is BEST-EFFORT and yours: on any daily retro /
  evening review, run `meal-planned-list` yourself and surface open `회고:` tasks.
- either way: user answers a retro-check directly -> step B.

## step A -- log now, tag planned
user stating a plan ("이따 목살 구워먹을 거야") = decision notice, not permission ask. log it.
1. resolve nutrition via meal-capture `lookup.py`, same doors as meal-capture. lookup
   the EXACT string passed to meal-add, ` (예정)` suffix included (lookup-receipt rule,
   else write refused). refused / clearly wrong -> one plain line, no tool / door /
   cache names.
2. write:
   ```bash
   $PROJECT_ROOT/database/kit_life.sh meal-planned-add \
     "<YYYY-MM-DD>" "<아침|점심|저녁|간식|운동>" "<식품명> (<그램수>g) (예정)" \
     <carb> <protein> <fat> <fiber> <sugar> <alt_sugar> <grams> [alcohol]
   ```
3. name MUST end with ` (예정)`. the card keeps that tail.
4. meal-planned-add prints the card itself; relay it as `MEAL_CARD_RELAY` says (nothing on
   CARD_POSTED). never render a card or an image.

## step A2 -- adopt a picked plan
flow: diet-status splits -> owner picks (decision notice) -> planned rows now -> step B.
1. pick = one combo in diet-status's last `suggest.py` `plan` (not in context -> re-run;
   unclear pick -> one plain question).
2. each of its `items` -> step A 1-4 into that meal's `slot` (SHORTFALL: `snack_slot`).
   names + slot verbatim, nutrition = lookup's; never rescale / re-split by hand.

## a captured meal overlaps a plan
meal-add printed `PLANNED_SWAP_ASK` -> ask its printed `question`; answer -> the
command `PLANNED_SWAP_RELAY` prints. then run `meal-card <date>`, relay its block.

## step B -- retro confirm
read reference/retro-confirm.md when step B fires (the three outcomes + verb
sequences). short form:
1. pending rows = `meal-planned-list <date>` ONLY (task-find is a reminder, not SoT).
2. one plain question per row. one answer covers only the row it was about.
3. ate as planned -> confirm. ate different -> confirm then meal-upd. did not eat ->
   drop (census, then `--confirm-kcal`).
4. after confirm / upd / drop the hook posts the card; relay only as its line says
   (nothing on CARD_POSTED). no image. done when `pending_remaining 0`. rule = diet-status reference/card-render.md.
5. then, before the intake verdict: diet-status `reference/retro-missing-meal.md`. its reply != planned-row
   drop; typed food -> shared `meal-log`, read-first, no duplicate write. absent record != zero intake.
