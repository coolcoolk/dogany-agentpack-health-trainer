# Owner meaning enters as typed facts

Read the owner's message and existing kit records in context. Code does not choose
an action, policy or re-ask from words. Do not request a scripted sentence.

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
