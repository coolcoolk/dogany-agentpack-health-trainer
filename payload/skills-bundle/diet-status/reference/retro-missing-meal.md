# Evening retro: check completeness before judging intake

`service/health/session-retro --lane daily --part meal --date YYYY-MM-DD`
owns the check. Relay its lines; never turn an empty slot into zero intake or
add a low-intake verdict while the check is pending. It asks ONE short question
for all missing usual slots, with `기록하기` / `안 먹었어요`. No parentheses.
All copy comes from `service/health/brief_copy.json`, including English.
The attachment provider carries the buttons through the existing `opt:` label
callback contract. Bind the reply to the date of the originating retro card,
including replies after midnight; never silently use today's date.

The gate fires below `retro_low_intake_ratio` times the day's target, default
0.50, OR for an absent usual slot. The last 14 days of the owner's meal logs
define usual: at least three logged days, present on at least half of those
days. No default breakfast/lunch/dinner schedule is assumed. With low intake
but no identifiable missing slot, ask whether any meal log is missing without
inventing a slot. A repeat render waits without asking again or judging.

## Replies

Use the installed `service/health/session-retro` with `--lane daily --part meal
--date <original date>` on every command below. Reply commands never send.

- `기록하기`: add `--meal-answer log`. The JSON is **machine-only**. Say its
  `line`, then route the user's text or photo to the shared kit `meal-log`
  machine/skill with its `date`, `slots`, and `existing_meals` context. A typed
  meal sent directly in answer to the question takes this same path.
- **Read first**: re-read `kit_life.sh meal-day <date>` in the shared meal-log
  path before writing. If the same reported food is already logged, reuse its
  row; do not replay meal-add. A correction uses meal-upd on that row. New food
  uses the shared lookup/receipt/satiety and meal writer; this retro path must
  never construct its own food writer or bypass the duplicate check.
- After the shared machine has finished the requested records, add
  `--meal-answer recorded`. The provider re-reads actual rows; an unchanged
  record cannot close the check. All named slots must now be present. While
  still pending, speak only JSON `line`, never the JSON keys or a verdict.
  Complete any remaining slots from the user's reply; do not repeat the ask.
- `안 먹었어요`: add `--meal-answer skipped`. This answer covers the empty slots
  named in that one question. If the reply names only some slots, finish the
  eaten slots through meal-log first, then apply skipped to the remaining empty
  slots; never apply a partial answer to all slots. The command persists explicit
  `skipped_meal` facts for the remaining named slots, with date and user source.
  Without named slots it stores `no_additional_meals`, not an invented skipped
  breakfast. It never inserts fake zero-kcal meals. Repeat taps are idempotent.
- Completion returns the diet block on fresh data. Relay it this turn. No
  record at all after an explicit skip produces a skip acknowledgment, never
  an inferred zero-calorie day.

State lives under `$LIFEKIT_HEALTH_STATE_DIR/retro-meals`, defaulting to
`files/program/retro-meals`, scoped to the database and date. Writes are locked
and atomic. Food added through the shared lane also closes a pending check on
the next render when all its missing slots are filled. A completed check is
not asked again even if the day's confirmed intake remains below the threshold.

Resolve planned meal rows using diet-plan `reference/retro-confirm.md`
before the final diet verdict. This missing-log check does not confirm or
drop planned items.

For consumer-path sandbox review, `--html` emits each quoted row as its own
HTML block, with no blank line between rows. Do not enable it in the registry
until the kit reader preserves HTML quote rows under its section line cap.
The commands above are agent-reply Markdown and deliberately omit `--html`;
independent adjacent quote blocks there require bridge support. The kit owns
spacing between registry sections.
