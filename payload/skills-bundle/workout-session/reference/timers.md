Owner prose is interpreted by the agent; see [set-recording.md](set-recording.md) for explicit control verbs. Never use `session-post text` to classify it.

# timers -- rest, hold, start gate, water (read when arming a hold / press-start timer or diagnosing a missing push)

## rest timer (live set-by-set only, DGN-303 path; never for bulk logging)
arming, two channels, fire condition, rest formula = code (service/health/set-arm,
set-add, rx-calc). the main path `set-arm <sid> <ex> <seq>` runs only after a real, newest
set write (`rest_bound` / `set_write_bound`, enforced since C12-B 2026-08-24), and refuses
after the last prescribed set (F14). countdown is placed LAST by code (`emit_countdown`
defer, F11), so table -> cue -> timer holds on screen.
channel-2 milestone pushes log attempt + result to `files/program/.ch2-push.log`
(`CH2_INTENT` / `CH2_OUT=SENT|FAILED|SUPPRESSED-gen`, #42). INTENT without OUT = dropped by a
connection blip. retry / queueing is the bridge transport layer (framework), not here.
rest-over push starts with "✅ {sec}초 휴식 완료" (not on hold sets).

## start gate (#22)
"~하자 / ~할게 / ~도 하자 / 마무리하자" = plan statements, not execution. never start a
timer on them. timers (incl. press-start hold countdowns) fire only on a real trigger:
explicit "시작" / "준비됐어" / [시작] button (start / ready) or a set / rep completion
(set_done). mechanism: `set-arm countdown <sec> --trigger <start|ready|set_done>`;
`--trigger` required, no valid trigger -> code refuses (`GUARD_BLOCKED`). pass the real
trigger. the bridge renderer countdown.py is the framework's; the gate lives in the arming decision.

## hold timer affordance (no dead air, 2026-08-17)
a message that arms a hold / isometric countdown (`set-arm countdown ... --label ...`)
carries its done / next affordance in the same message, unless code already delivered
one (`HOLD_SET_BTN` / `HOLD_CHAIN_BTN` / `KEYBOARD_DELIVERED` / `AFFORDANCE`).
- no code affordance -> end the message with an authored `[[OPTIONS]]` done / next button.
- scope: hold / isometric working sets, cooldown stretch holds, mat-prep hold drills, every
  set-arm countdown hold. not rest timers between rep sets (set logging advances those).
- rep-based working sets never get timer buttons; only timed holds (isometric hold / dead
  hang / stretch / cooldown) get countdown + done seconds + next / done branch.
- after the hold: `HOLD_NEXT: <label>` names the next action (다음 세트 / 다음(진행) / 완료),
  never a fixed "다음". `AUTO_ADVANCE` with it -> do it now; the label only names it.
  `[[OPTIONS]]` only for 2+ real candidates; `NEXT_ACTION_MISSING` -> no auto-advance,
  relay and confirm (D3, 2026-08-24).
- left / right unilateral holds: `set-arm hold-chain` (owner 2026-08-20/21) emits timer +
  buttons itself; never add buttons. left done fires the right timer at once, no "start"
  step between. right done = record + advance.
- detail (branch rules, self-advance wording, 3-way label SoT, unilateral chain):
  reference/hold-unilateral.md.

## Post-block controls (owner 2026-10-21)

`session-post` readiness has one “시작” action. A running block has no buttons;
`POST_KEYBOARD none=running` is a terminal control instruction, and printed
`POST_TAP_CMD` diagnostics never authorize adding a button. Due events follow
the block's real phase lengths. A 20-second hold has only its endpoint event;
a 30/30 interval has its own 30-second phase events. A unilateral hold emits
“🔄 반대쪽으로 바꿔요”, starts the second hold automatically, then emits
“✅ 스트레칭 끝, 다음은 <next>예요”. The user's `stretch_switch=wait`
preference stops at the side deadline until the agent relays readiness to
`session-post side`; reset restores automatic switching.

Cooldown readiness (owner 2026-10-23): entering the block first posts its
checklist and the current row's card with [시작], and arms no timer. On a
shown waiting row, the agent interprets readiness and runs that row's issued
`POST_TAP_CMD start` with explicit block/row arguments. This narrow waiting-row rule overrides
the general plan-statement rule above. Between rows, the next hold waits for
its own response; automatic side switching within one row is unchanged.
The last hold's timer/tap, or skipping all remaining blocks, also runs the
session closeout and posts the close card by code in the same step.
