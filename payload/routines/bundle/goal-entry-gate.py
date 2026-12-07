#!/usr/bin/env python3
"""Owner-session consultation guidance, injected independently of wording.

The agent chooses the explicit goal-interview intent and program handoff.
Read-only and fail-open; shared onboarding/session predicates own eligibility.
"""

import sys
sys.dont_write_bytecode = True     # the sibling is loaded by path; no cache
                                   # beside it (C4b residue on a pack tree)

import importlib.machinery         # noqa: E402
import importlib.util              # noqa: E402
import json                        # noqa: E402
import os                          # noqa: E402

def context(prompt=None, usage=None):
    return ("[goal-entry / pack_health] Read the owner message in context. If the "
            "owner requests a goal consultation or change, load the goal-session "
            "skill and call database/kit_life.sh goal-interview --start --domain "
            "health --json with the explicit --intent chosen by you (rebuild for "
            "a fresh start). Do not route by words or use --said as an intent "
            "classifier. Follow the kit moves; ask a fork only if returned. "
            "Consume EVERY owner message this turn before replying. Before a "
            "goal-move-note pick, persist accompanying measurement-day and "
            "practice placement/cadence facts with program-plan interpret. "
            "A promise or goal-move-note --words alone does not store these facts. "
            "For a stated measurement day use measure:{weekday:<MON..SUN>,"
            "moment:morning_fasted,words:<exact quote>,source:<message id/time>}; "
            "include moment only if established. Use that day without a "
            "confirmation or re-ask when its program step arrives. "
            "Off-slot additions (for example tendon strengthening) must be "
            "stored with program-plan interpret --json {owner_requests:[{"
            "text:<exact owner words>,anchor:<shown goal label>}]} this turn, "
            "not only as axis-direction. The existing request_placement path "
            "gets owner approval after split and carries items into sessions. "
            "Keep owner wishes on the relevant goal item with program-plan interpret "
            "--json '{\"goal_attributes\":{\"<goal item>\":{\"words\":\"<exact quote>\","
            "\"source\":\"<message id/time>\",<free attributes>}}}'. Preserve any future "
            "attributes too; no fixed position/alternation enum. A practice answer's "
            "placement and cadence words are required facts, not option-copy defaults: "
            "record start as items:<block>:{before:[lifts]}, after lifts or end as "
            "items:<block>:{after:[lifts]}, every-session or N/week cadence on that "
            "item, and alternating blocks as alternate:[<block>,<block>]. In particular, "
            "'1,3 번갈아서 세션뒤쪽에하고싶어' with power + conditioning is "
            "items.power.after:[lifts], items.finisher.after:[lifts], "
            "alternate:[power,finisher]. The card may use only its existing parts; keep "
            "the exact words in attributes rather than inventing copy. Interpret section "
            "relationships as items:{<section>:{after:[<section>],before:[<section>]}} "
            "and alternating practice blocks as alternate:[<block>,<block>]. "
            "Sections include prep, power, lifts, finisher, circuit, cardio, cooldown. "
            "For a later correction use this same supported interpret action "
            "and program-plan next to resume native day review. Never claim a "
            "capability is unavailable without attempting its engine action and "
            "receiving a refusal; a source search is not a refusal. Never invent "
            "a limitation menu. "
            "The finishing-interval block is finisher. After its wrap, continue "
            "with service/health/program-plan handoff "
            "in the same reply, silently: no preface, loading/progress/process "
            "line or intermediate message. Only readback/card/say are owner copy: never relay "
            "for_model, stderr, or an English/ASCII instruction line with the Korean "
            "message. Do not start a consultation for an unrelated message.")


def sibling():
    """domain-onboarding-prompt.py as a module (its predicates), or None."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "domain-onboarding-prompt.py")
    if not os.path.isfile(path):
        return None
    loader = importlib.machinery.SourceFileLoader("_dop_for_goal_gate", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def main():
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        return 0
    if not isinstance(data, dict):
        return 0
    dop = sibling()
    if dop is None or not dop.session_is_interactive():
        return 0
    root = dop.instance_root(data)
    if dop.identity_pending(root) or dop.consult_live(root):
        return 0
    dop.emit(context())
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException:
        try:
            sys.exit(0)
        except SystemExit:
            os._exit(0)
