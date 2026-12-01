# program edit lane -- volume audit, set-increase suppression, deload

## FAST PATH -- one lift swap / add / drop: stop reading here

The engine carries everything this edit needs; nothing else in this file or in
compose.md is required for a single-lift change.

1. `service/health/program-plan next`. An open stage (calorie, weights, ...) is
   spoken first (readback + say, choices as buttons); the edit follows after it.
2. No open stage: ONE call, from the `edit` block of the move `next` returned
   (command, example payload; lift codes under `slots`, or on a `done` move in
   files/program/program.yaml days.<day>.exercises[].name):
   `service/health/program-plan answer --stage sessions --json '{"pick":"change","day":"<day>","owner_words":"<owner message verbatim>","owner_edit_days":["<day>"],"edits":{"<day>":[{"op":"replace","target":"<lift code from slots>","exercise":{"name":"<catalog code or name>"}}]}}'`
   `exercise` is an object (a bare string is refused). add = `after` + exercise;
   remove = `target` only. "First lift" = the first code of that day in `slots`.
3. A recorded safety caution comes back as a refusal and nothing changes: relay
   it in the owner's terms. The identical call again is the owner's "do it
   anyway" and applies it. Unknown name: `service/health/ax-jit resolve-exercise
   --name <name>`, then `--identity '<json>'` on the same call.
4. Speak what the engine returned. No volume-audit run is needed for a swap; the
   sections below are for slot add/drop/resize, focus edits and deload only.

The volume-audit run procedure, set-increase suppression, owner-consultation
amendment rules and deload live in reference/program-edit-audit.md. Read it
only for a slot add / drop / resize, a focus-area edit, a safety-row reconcile or
a deload week.
