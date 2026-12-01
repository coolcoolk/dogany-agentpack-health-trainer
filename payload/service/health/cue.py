"""cue.py -- the ONE owner of how a lift's instructions reach a set card.

Cadence (owner 2026-10-12 07:52, the 08-28 design): the FULL cue is shown once
per lift per session, then ONE standalone tip per set, rotating through
authored tips or complete instructions from the exercise's cue data without
consecutive repeats. A session that resumes (a new process, the same session id) does not
repeat the full cue: the ledger is on disk, keyed by (date, session id).

The wording stays in movement_cues.json / prep_cues.json (data); this module
selects complete sentences without list prefixes. It posts nothing.

Idempotent per set: asking again for the same (session, lift, set_seq) returns
the same answer and does not advance the rotation, so a re-arm of one set (an
owner correction, a stale-tap refresh) never burns a tip.
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = (os.environ.get("LIFEKIT_HEALTH_STATE_DIR")
             or os.path.join(HERE, "..", "..", "files", "program"))

FULL = "full"
TIP = "tip"
NONE = "none"


def _dir():
    base = os.environ.get("LIFEKIT_HEALTH_STATE_DIR") or STATE_DIR
    return os.path.join(base, ".cue-shown")


def today_kst():
    import datetime
    return (datetime.datetime.utcnow() + datetime.timedelta(hours=9)).date().isoformat()


def _path(session_id, day=None):
    """The ledger is keyed by (date, session id): a session id the kit reuses on
    another day (a restored DB, a re-minted id) must show its full cue again."""
    return os.path.join(_dir(), "%s.%s.json" % (day or today_kst(), re.sub(
        r"[^A-Za-z0-9_.-]", "_", str(session_id))))


def _read(session_id, day=None):
    from session_state import guard
    if not guard(session_id):
        return {}
    try:
        with open(_path(session_id, day), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(session_id, data, day=None):
    try:
        os.makedirs(_dir(), exist_ok=True)
        tmp = _path(session_id, day) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.rename(tmp, _path(session_id, day))
    except OSError:
        pass            # a lost ledger degrades to a repeated cue, never a crash


def parts(code, lang="ko", recorded=None, slot=None):
    """The cue as an ordered list of tip-sized parts: each step, then the fault."""
    import movement_cues
    body = movement_cues.lines(code, lang, recorded, slot=slot)
    if body:
        return body
    if lang == 'ko':
        from movement_catalog import MOVEMENTS, HOWTO_ALIASES
        how = (MOVEMENTS.get(code) or MOVEMENTS.get(HOWTO_ALIASES.get(code)) or {}).get('how')
        if how:
            return ['1. ' + how]
    return []



def tip_parts(code, lang="ko", recorded=None, slot=None):
    """Use authored tips, or complete instructions from the exercise data.

    Numbered cue fragments are never tips. A source without a complete sentence
    simply has no tip; punctuation alone cannot turn a fragment into guidance.
    """
    import movement_cues
    data = movement_cues.cue(code, lang, slot=slot)
    authored = data.get('tips')
    sources = authored or parts(code, lang, recorded, slot)
    result = []
    for source in sources:
        source = re.sub(r'^\s*(?:\d+[.)]\s*|⚠️?\s*)', '', source).strip()
        for sentence in re.split(r'(?<=[.!?])\s+', source):
            sentence = sentence.strip()
            if not sentence or re.search(r'^(?:그다음|이 자세|그 상태|then|it\b)', sentence, re.I):
                continue
            if lang == 'ko' and not re.search(r'(?:요|다|세요)[.!?]?$', sentence):
                continue
            if lang != 'ko' and not sentence.endswith(('.', '!', '?')):
                continue
            sentence = sentence.rstrip('.!?') + '.'
            if sentence not in result:
                result.append(sentence)
    return result


def card(session_id, exercise, set_seq=None, lang="ko", recorded=None, day=None,
         slot=None, tip_only=False):
    """-> {"kind": full|tip|none, "lines": [...]} for this set's card.

    FULL on the lift's first card of the session; afterwards one tip, rotating,
    never repeating while another part remains."""
    body = parts(exercise, lang, recorded, slot=slot)
    if not body:
        return {"kind": NONE, "lines": []}
    ledger = _read(session_id, day)
    ent = ledger.get(exercise) or {}
    key = None if set_seq is None else str(set_seq)
    tips = tip_parts(exercise, lang, recorded, slot)
    if (key is not None and ent.get("last_key") == key and ent.get("last")
            and not (tip_only and ent["last"]["kind"] == FULL)):
        out = dict(ent["last"])
        if out["kind"] == FULL:
            out["lines"] = body
        elif out["kind"] == TIP:
            index = ent.get('tip_index')
            if index is None:
                # Upgrade an old ledger without reviving a numbered fragment.
                index = (tips.index(out['lines'][0])
                         if out.get('lines') and out['lines'][0] in tips else 0)
            out['lines'] = [tips[index % len(tips)]] if tips else []
            out['kind'] = TIP if tips else NONE
            ent['tip_index'] = index
        if out != ent['last']:
            ent['last'] = out
            if out['kind'] == TIP:
                ent['used_tips'] = list(dict.fromkeys(
                    (ent.get('used_tips') or []) + out['lines']))
            ledger[exercise] = ent
            _write(session_id, ledger, day)
        return out
    if not ent.get("full") and not tip_only:
        out = {"kind": FULL, "lines": body}
        ent = {"full": True, "used_tips": [], "last_key": key, "last": out}
    else:
        # Rotate unique sentence values, not numbered cue offsets. Exclude the
        # previous sentence even across a cycle boundary or a data update.
        previous = (ent.get('last') or {}).get('lines') or []
        used = ent.get('used_tips') or []
        available = [t for t in tips if t not in used and [t] != previous]
        if not available:
            used = []
            available = [t for t in tips if [t] != previous]
        pick = available[0] if available else None
        out = {"kind": TIP if pick else NONE, "lines": [pick] if pick else []}
        ent = {"full": True, "used_tips": used + ([pick] if pick else []),
               "last_key": key, "last": out,
               "tip_index": tips.index(pick) if pick else None}
    ledger[exercise] = ent
    _write(session_id, ledger, day)
    return dict(out)


def note_side_change(session_id, exercise, day=None):
    """The owner just chose which hand holds the load for this lift: the NEXT
    card of the lift carries that one sentence as its tip (once)."""
    ledger = _read(session_id, day)
    ent = ledger.get(exercise)
    if not ent:
        return False
    ent['side_pending'] = True
    ledger[exercise] = ent
    _write(session_id, ledger, day)
    return True


def take_side_tip(session_id, exercise, lang="ko", day=None):
    """-> the loaded-hand sentence once after a change, else None. It also takes
    the sentence's place as the lift's current tip, so the rotation never shows
    it twice in a row."""
    ledger = _read(session_id, day)
    ent = ledger.get(exercise)
    if not ent or not ent.get('side_pending'):
        return None
    import movement_cues
    text = movement_cues.loading_text(exercise, lang)
    ent.pop('side_pending', None)
    if text:
        ent['used_tips'] = list(dict.fromkeys((ent.get('used_tips') or []) + [text]))
        ent['last'] = {"kind": TIP, "lines": [text]}
    ledger[exercise] = ent
    _write(session_id, ledger, day)
    return text or None
