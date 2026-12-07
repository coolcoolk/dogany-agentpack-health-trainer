# Owner meaning enters as typed facts

Read the owner's message and existing kit records in context. Code does not choose
an action, policy or re-ask from words. Do not request a scripted sentence.

Consume every owner message in the current turn before replying, including
facts accompanying a button pick or side question. Record each fact when it is
said, during the goal walk too. Acknowledging a wish or keeping only a kit
`goal-move-note --words` quote does not apply its program meaning.

The existing native writers also accept these facts:

```json
{"measure":{"weekday":"THU","moment":"morning_fasted","words":"<exact owner words>","source":"<message id/time>"},"goal_attributes":{"<actual goal item key>":{"words":"<all exact owner words>","source":"<message id/time>","items":{"power":{"after":["lifts"],"before":["cardio"]},"finisher":{"after":["lifts"],"before":["cardio"]}},"alternate":["power","finisher"]}}}
```

This example applies only when the owner stated those relationships. Interpret
the actual day and section relationships; include `moment` only if established.
Keep unrelated attributes when correcting an item. Run `program-plan interpret`
before the goal pick's kit command, then continue that native move. The stated
measurement day is settled: use it without confirmation or a re-ask when the
program reaches measurement scheduling.

A later practice correction uses the same `interpret` action, followed by
`program-plan next`. That recomputes practice blocks and resumes native day
review. Try the engine action before claiming a capability is unavailable;
only an actual engine refusal can establish that. A source search is not a
refusal. Do not substitute a limitation menu or ask the owner to drop a pick.

Move `owner_input` and `relay` fields are model instructions, never owner copy.
Relay only the approved readback and say with their buttons. Complete silent
work and the goal-to-program handoff in the same turn without a preface,
loading/process line or intermediate message.

An off-slot goal addition (such as tendon strengthening) uses the same
`interpret` command with `owner_requests:[{text:<exact words>,anchor:<shown goal label>}]`.
Keep the original request even if it also clarifies an axis; `axis-direction`
alone is not its carrier. Fetch `program-plan next` for the annotated card and
goal wrap, then use the existing owner-approved `request_placement` path after
split to carry the chosen warehouse items into sessions.

Before `program-plan next`, carry already-known consultation facts with:

```sh
service/health/program-plan interpret --json '{"goal_features":["size","functional","body_composition","health","performance"],"activity_venue":"gym","activity_frequency":4,"safety_items":[{"site":"knee","side":"r","words":"<original evidence>","care":["prep"],"severity":"mild","recency":null,"tissue":null,"red_flag":false,"load_pain_picture":null,"drills":["hip_adduction_machine"]}]}'
```

Supply only facts the owner/records establish. Goal features are explicit IDs, not
labels to match. Venue is gym/home/outdoor; frequency is an integer 1..7 or a typed [low,high] range (preserving the existing range readback). Safety
items update named sites and preserve the others. Severity is mild/history/current/
unknown (or null when genuinely missing); history recency is recent/old/unknown.
Tissue is fascia/tendon/ligament/muscle/joint-cartilage. A loadable knee joint picture
uses tissue and load_pain_picture = joint-cartilage; red_flag is boolean. Drills are
movement catalog IDs. Preserve established facts when updating an item. A missing
fact may be asked once; paraphrasing an established fact is not a reason to ask.

`interpret` stores typed safety and goal facts through the kit config writer on the explicitly selected database, and the plan
state through its own writer. Owner quotes remain evidence. Existing structured
ledger_constraint.care drill IDs are read directly when no newer drill list exists.
For a split:care answer use `program-plan answer --stage split:care --json
'{"pick":"other","words":"<quote>","profile":{"severity":"mild","care":["prep"]}}'`.
An issued severity/recency button remains its typed pick. Tools use `tools:"words"`
with explicit `gym` and `carry` lists of band/ball/foam_roller/mini_band IDs (or the
issued preset pick). Never pass free prose expecting keyword interpretation.

Goal entry uses the kit's explicit --intent/--scope, selected by the agent; owner
words must not choose it via --said. Session control verbs and planning are in
workout-session/reference/set-recording.md.
