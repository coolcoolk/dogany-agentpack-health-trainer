"""Per-split consult state (.program-plan.json) and the level-based day review.

The cardio pick defaults to the whole program. `cardio_by_split` retains
independent copies for session readers and explicit day differences.
An older partial map inherits its global pick on the remaining days without
another question. Explicit day choices update preferences; cautions are checked
with the user on the session day, without changing the program choice.

28 (owner pick 2026-11-01 12:08): intermediate and above review the plan
one day at a time and cannot advance before approving it; beginners keep
the whole-plan review. Day-card copy lives in health.plan.day_review_*
i18n keys in both language bundles.
"""


def day_type(code):
    """split_model.day_type, imported lazily (post_blocks / the session pin
    read this module and must not pay for the split model's rules load)."""
    import split_model
    return split_model.day_type(code)


def rotation(state):
    return list(((state.get("structure") or {}).get("rotation") or ()))


def groups(state):
    """[(day type, [codes in rotation order])], in first-appearance order."""
    out = []
    for code in rotation(state):
        kind = day_type(code)
        for k, codes in out:
            if k == kind:
                codes.append(code)
                break
        else:
            out.append((kind, [code]))
    return out


def group_of(state, code):
    kind = day_type(code)
    return next((codes for k, codes in groups(state) if k == kind), [code])


def multi(state):
    """True when the rotation has more than one day type."""
    return len(groups(state)) > 1


def _stored_cardio_for_split(state, code):
    """A split's own cardio. Legacy state (no map): the one global answer.
    With a map, a split never borrows another day type's pick."""
    saved = state.get("cardio_by_split")
    if not isinstance(saved, dict) or not saved:
        return state.get("cardio") or {}
    if code is None:
        return state.get("cardio") or {}
    item = saved.get(code)
    if isinstance(item, dict):
        return item
    kind = day_type(code)
    return next((v for c, v in saved.items()
                 if isinstance(v, dict) and day_type(c) == kind), {})


def store_cardio(state, code, cardio):
    """Persist one independent copy for every split of `code`'s day type;
    never alias another split's answer. Returns the codes written."""
    if code not in rotation(state):
        raise ValueError("unknown program split: " + str(code))
    saved = state.setdefault("cardio_by_split", {})
    _seed_legacy(state, saved)
    codes = group_of(state, code)
    for c in codes:
        saved[c] = dict(cardio)
    state.setdefault("cardio_preference_by_split", {})[
        day_type(code)] = dict(cardio)
    return codes


def _seed_legacy(state, saved):
    if not saved and state.get("cardio") and not state.get("cardio_redo") \
            and multi(state):
        for c in rotation(state):
            saved[c] = dict(state["cardio"])


def inherit_cardio(state):
    """Fill missing days, preserving recorded overrides and closing legacy
    per-day/safety questions without opening another decision."""
    if not state.get("cardio"):
        return
    saved = state.setdefault("cardio_by_split", {})
    for code in rotation(state):
        if code not in saved:
            saved[code] = dict(cardio_for_split(state, code) or state["cardio"])
    state.pop("cardio_pending", None)
    state["cardio_scope"] = "program"


def store_program_cardio(state, cardio):
    """One answer replaces the program default and fills every day."""
    state["cardio"] = dict(cardio)
    state["cardio_preference"] = dict(cardio)
    state.pop("cardio_preference_by_split", None)
    state["cardio_by_split"] = {}
    inherit_cardio(state)


def preferred_pick(state, code):
    """The pick this split's day type had before (a restart keeps it), else
    the global preference."""
    if code is not None:
        p = (state.get("cardio_preference_by_split") or {}).get(
            day_type(code)) or {}
        if p.get("pick"):
            return p["pick"]
    return (state.get("cardio_preference") or {}).get("pick")


# -- 28: the level-based day review --------------------------------------
BEGINNER = ("beginner",)


def is_beginner(state):
    """A first-timer or under a year of training sees the whole plan."""
    return (state.get("experience") in BEGINNER
            or state.get("years_band") in (None, "lt1"))


def day_lock(state):
    """Intermediate and above review each day before advancing."""
    return not is_beginner(state) and len(rotation(state)) > 1


def review_day(state):
    """The first split not yet approved, or None when every day is."""
    approved = set((state.get("day_review") or {}).get("approved") or ())
    return next((c for c in rotation(state) if c not in approved), None)


def approve_day(state, code):
    """Approve exactly the day on screen; refuses any other day."""
    if code != review_day(state):
        raise ValueError("approve the day on screen first: %s" % review_day(state))
    state.setdefault("day_review", {}).setdefault("approved", []).append(code)
    return review_day(state)


def cardio_for_split(state, code):
    """The persisted allocation is authoritative for cards and serving."""
    value = dict(_stored_cardio_for_split(state, code))
    day = ((state.get('time_receipt') or {}).get('days') or {}).get(code)
    if day is None:
        day = ((((state.get('time_plan') or {}).get('allocation') or {}).get('days')) or {}).get(code)
    if day and value:
        value['minutes'] = day['cardio']
        if not value['minutes']:
            value['pick'] = 'none'
    return value
