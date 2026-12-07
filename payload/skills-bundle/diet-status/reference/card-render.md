# card delivery (the diet card is code-sent text; diet-plan points here too)

## the rule
Before saying whether watch exercise was collected, read
`database/kit_life.sh ingest-status --source healthkit` and the matching
`ingest_ref` workout target using read-only SQLite. A ledger entry proves receipt;
quiet delivery is not a missing import. HealthKit arrivals already send their
notice and use this same queued/fenced card path; never send another copy.

The diet card is code-sent (posted by the hook after meal-add). Never render a card or an
image yourself; never re-type the card. For an explicit status ask run
`database/kit_life.sh meal-card [date]` and relay its block exactly as its relay line says,
or say nothing about it when the output reports CARD_POSTED.
- a planned add prints its card; confirm / upd / drop are hook-posted. after a planned
  swap: same command with the row's date.
- no image, no file, no photo push for diet. a card that did not print = say so in one
  plain line; never draw a replacement.

## engine JSON input (card.py projection mode; no image is drawn; all keys optional; passed keys override the kit_life.db auto-aggregate)
```json
{"date": "2026-06-25"}
```
- `date`: YYYY-MM-DD (omit = today KST). header shows "YYYY.MM.DD 요일".
- card auto-loads that date's meals + workouts from kit_life.db ONLY when both `meals`
  and `intake_kcal` are absent.
- `meals[].sugar` / `carbs.sugar` optional; auto-aggregate fills from meals.sugar.
- net carb: OPT-IN, default total carbs. owner turns it on with `kit_life.sh config-set
  diet_net_carb=1`; the card then shows 순탄수 (carb - fiber) in the header, the column
  and the macro bar. kcal NEVER changes with it: the kit's kcal is already net of fiber
  (generated). on but fiber unreadable -> total, never a half-net column. `net_carb`
  in the JSON overrides the config for one render.
- Daily target and exercise allowance come from kit `targets_for_date()` through
  `daily_target.py`; injected `burn_kcal.current` cannot replace the kit's value.
  Strength watch kcal adds at the kit's x0.5 allowance, once. The shown card is the
  kit `meal-card`.
- rows whose name ends ` (예정)` (diet-plan) are planned rows; the text card keeps the
  ` (예정)` tail.

manual check: `kit_life.sh agg-day <date>` (intake / macros / burn / balance),
`meal-day <date>`, `workout-find <date>`.

## NOTICE band (card foot, warn colour, grows downward only)
| notice starts with | producer | means |
|---|---|---|
| `안전 게이트: ...` | calorie_gate refused | target shown was hoisted to what the inviolable rows permit |
| `안전 하한/상한을 확인 못 했습니다 (...)` | gate `unverifiable` | rows unreadable; target UNCHECKED, not safe |
| `안전 게이트 미탑재` / `안전 게이트 실행 실패` | carrier missing / raised | same as unverifiable |
no notices = every safety check ran and cleared. never restate a notice in chat.

## KIT_SHAPE (stderr, agent-only -- never on the card, never to the owner)
kit-shape verdicts are NOT notices (0.36.0). card.py (render and projection mode)
prints at most one machine line to **stderr**:
`KIT_SHAPE<TAB><verdict><TAB>declared=<n><TAB>installed=<n>` (`-` = unknown).
| verdict | producer | means |
|---|---|---|
| `mismatch` | kitmode mismatch | declared shape N != installed kit M; maintainer re-verify (reference/kitmode.md) |
| `undeclared` | kitmode undeclared | `mimics_kit` missing / not an integer in product.yaml |
| `error` | kitmode raised | shape check produced no verdict |
no line = linked / standalone / migratable. it has no owner action: do NOT relay
it to the owner. mention it only if the owner asks why the numbers look off.

## trade-off line + "뭐 먹지" (engine numbers; the model does no arithmetic)

For a food the owner is weighing, run `card.py` with a `candidate` and relay
`projections[0].line`. Candidate numbers come from this turn, the kit food cache
(scaled to grams), or the owner's logged serving. `available: false` means no
trade-off number. The line gives kcal then protein, with an over-target clause
only when over target.

For what to eat now, run `suggest.py` (the existing entry point) or `eat_now.py`:

```bash
python3 .claude/skills-bundle/diet-status/suggest.py --now HH:MM \
  --planned '{"name":"프로틴 쉐이크", "kcal":120, "protein":25, "at":"20:00"}'
```

Relay `message` verbatim. On `suggest.py`, `plan.lines` is a compatibility alias
of that same answer; relay it once. The old per-slot combo renderer is retired
from the CLI. The answer has one rounded numbers line, home food first, a
repeat delivery option when supported, and a planned shake on its own line.
Do not add foods, portions, numbers or combinations. An absent home/delivery
line means no supported option. A once-eaten food is never called usual.

Pass every food still coming through `--planned` (repeat the option per food);
re-run when that changes. A shake's optional `at` is the owner's stated time.
The calculator accounts for planned food and the per-meal ceiling; do no manual
subtraction. `ask_home: true` means the message already asks once what the owner
keeps at home; do not ask again. `--no-mark` previews without marking that ask.

The home list uses the kit pantry, shared with cooking and meal capture:

```bash
python3 .claude/skills-bundle/diet-status/home_stock.py record "닭가슴살, 햇반"
python3 .claude/skills-bundle/diet-status/home_stock.py bought "닭가슴살"
python3 .claude/skills-bundle/diet-status/home_stock.py out "닭가슴살"
python3 .claude/skills-bundle/diet-status/home_stock.py list
```

Record only what the owner says is at home or bought; `out` handles used-up
food. Unknown quantity stays in stock without a guessed portion count. Meal
capture owns stock consumption when the owner states the quantity.

Only suggest when asked. A picked home/delivery choice goes to diet-plan to
record the owner's planned food; diet-status never calls meal-add.
