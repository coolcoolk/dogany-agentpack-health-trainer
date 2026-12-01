"""prep_cues.py -- how ONE prep drill is told to the owner, from data.

WHY (live 2026-10-08 06:19-06:27, session 1). prep.yaml carried a one-line
`howto` per drill, the live entry plan never printed it, and the owner asked
what a roll-down is -- the agent improvised a standing roll-down. Then "what
is one rep?" on the bear crawl: the agent defined one rep as a pair and, in
the same breath, offered "or count one step". A cue the model composes is a
cue that changes between two sentences. So the whole cue is data:

    <display> . <dose>                     the header (NEXT_HINT)
    1 rep = ...                            what ONE counted rep / side is
    1. ... 2. ... 3. ...                   ordered steps (one line if single)
    <warning sign> ...                     the one common mistake

SOURCES, strongest first (the owner's latest explicit cue always wins):
  1. the instance's local overlay (files/program/prep_cue_overlay.json,
      written ONLY by `program-plan prep-cue set`; outside payload, so a pack
      update never overwrites it) -- replaces the pack cue whole
  2. the prep.yaml drill's own `steps` / `fault` / `rep_unit`
  3. the pack's prep_cues.json entry for the drill code (ko + en)
  4. the drill's one-line `howto` as a single step (still readable when 1-3
     have nothing -- the old shape degrades, it does not disappear)
ABSENT STAYS ABSENT: no step, fault or count unit is ever generated from the
drill's name.
"""

import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "prep_cues.json")
FAULT_MARK = "\u26a0\ufe0f"
REP_MARK = "\U0001f3af"  # owner pick 2026-10-13 06:51
CUE_FIELDS = ("rep_unit", "steps", "fault")

# The dose header per language lives in the data file (`format`); per_side
# states BOTH sides explicitly (owner 2026-10-08), never a bare total.
LANGS = ("ko", "en")

_CACHE = {}

OVERLAY_NAME = "prep_cue_overlay.json"
# Retired plain-form seed strings (2026-10-30 owner_prep seed). A prep.yaml
# value equal to one of these is stale seed data, never an owner cue: ignored.
RETIRED = (
    "\ucc9c\ucc9c\ud788 \ub9e4\ub2ec\ub9ac\uba70 \uc5b4\uae68 \ud798\uc744 \uc11c\uc11c\ud788 \ube80\ub2e4; \uc6b0\uce21 \uc5b4\uae68 \ubed1\ubed1\ud558\uba74 \ubc1c\ub05d \ubcf4\uc870",
)


def _retired(val):
    if isinstance(val, (list, tuple)):
        return len(val) == 1 and _retired(val[0])
    return isinstance(val, str) and val.strip() in RETIRED


def data_dir():
    return (os.environ.get("LIFEKIT_HEALTH_STATE_DIR")
            or os.environ.get("WARG_STATE_DIR")
            or os.path.join(HERE, "..", "..", "files", "program"))


def overlay_path(base=None):
    return os.path.join(base or data_dir(), OVERLAY_NAME)


def overlay(base=None):
    """{code: {lang: cue}} from the local overlay ({} when absent/unreadable)."""
    try:
        with open(overlay_path(base), encoding="utf-8") as fh:
            return (json.load(fh) or {}).get("drills") or {}
    except (OSError, ValueError, AttributeError):
        return {}


def overlay_cue(code, lang=None):
    entry = overlay().get(code or "") or {}
    return dict(entry.get(_lang(lang)) or entry.get("ko") or {})


def _lang(lang=None):
    if lang in LANGS:
        return lang
    try:
        import ui_labels
        got = ui_labels.lang()
    except Exception:  # noqa: BLE001 -- no label layer -> the pack default
        got = "ko"
    return got if got in LANGS else "ko"


def _data(path=DATA):
    if path not in _CACHE:
        try:
            with open(path, encoding="utf-8") as fh:
                _CACHE[path] = json.load(fh)
        except (OSError, ValueError):
            _CACHE[path] = {}
    return _CACHE[path]


def load(path=DATA):
    """{code: {lang: cue}} from the data file ({} when unreadable)."""
    return _data(path).get("drills") or {}


def _fmt(lang=None):
    fmts = _data().get("format") or {}
    return fmts.get(_lang(lang)) or fmts.get("ko") or {}


def warehouse_cue(code, lang=None):
    """Localized warehouse instructions shared by prep and full cue cards."""
    try:
        from exercise_warehouse import catalog_entry
        record = catalog_entry(code, locale=_lang(lang)) if code else None
    except ImportError:  # standalone cue readers can omit the warehouse
        record = None
    if record and record.get('cue'):
        cue = dict(steps=[record['cue']])
        if record.get('fault'):
            cue['fault'] = record['fault']
        dose = record.get('dose') or ''
        # Keep the warehouse's side/step wording while allowing the
        # actual saved prescription count to override its starting dose.
        if len(re.findall(r'\d+', dose)) == 1:
            words = re.sub(r'\d+', '%d', dose.replace('%', '%%'), count=1)
            cue['dose'] = dict(reps=words, per_side=words)
        return cue
    return {}


def pack_cue(code, lang=None, slot=None):
    """The pack's {rep_unit, steps, fault} for `code` in `lang` ({} if none)."""
    entry = load().get(code or "") or {}
    if not entry:
        from exercise_catalog import cached_identity
        entry = (cached_identity(code) or {}).get("cues") or {}
    if not entry:
        cue = warehouse_cue(code, lang)
        if cue:
            return cue
    if not entry:
        import movement_cues
        return (movement_cues.cue(code, _lang(lang), slot=slot)
                or movement_cues.cue(code, "ko", slot=slot))
    return dict(entry.get(_lang(lang)) or entry.get("ko") or {})


def resolve(drill, lang=None):
    """Resolve one drill, with an explicit local cue replacing older sources."""
    d = drill if isinstance(drill, dict) else {}
    local = overlay_cue(d.get("code"), lang)
    pack = pack_cue(d.get("code"), lang, slot=d)
    out = {}
    for key in CUE_FIELDS:
        if local:
            val = local.get(key)
        else:
            val = d.get(key)
            if _retired(val):
                val = None
            if val in (None, "", []):
                val = pack.get(key)
        if val not in (None, "", []):
            out[key] = val
    if isinstance(out.get("steps"), str):
        out["steps"] = [out["steps"]]
    if not out.get("steps"):
        howto = d.get("howto") or ((d.get("cue") or {}).get("setup")
                                   if isinstance(d.get("cue"), dict) else None)
        if howto and not _retired(howto):
            out["steps"] = [str(howto)]
    return out


def dose_text(spec, lang=None, code=None):
    """The header's dose ('6 reps' / '6 each side' / '20s' in the owner's
    language, from the data file's `format`; '' if none). A drill whose count
    word is its own (bear crawl: steps per side; halo / arm circles: per
    direction -- kimwog exercise 741) carries a `dose` map that overrides
    `format` for that drill only."""
    f = dict(_fmt(lang))
    if not f:
        return ""
    own = pack_cue(code, lang).get("dose") if code else None
    if isinstance(own, dict):
        f.update(own)
    spec = spec if isinstance(spec, dict) else {}
    value, unit, hold = spec.get("value"), spec.get("unit"), spec.get("hold_sec")
    if hold is not None:
        if value in (None, 1):
            return f["sec"] % int(hold)
        return f["sec_sets"] % (int(hold), int(value))
    if value is None:
        return ""
    if unit == "per_side":
        return f["per_side"] % int(value)
    return f["reps"] % int(value)


def header(drill, spec, lang=None):
    """'<display> . <dose>' -- the one-line NEXT_HINT for a drill."""
    d = drill if isinstance(drill, dict) else {}
    name = d.get("display") or d.get("code") or ""
    dose = dose_text(spec, lang, d.get("code"))
    kg = _kg(d.get("load_kg")) if d.get("load_kg") is not None else None
    if kg and "kg" not in str(name):
        dose = ("%s \u00b7 %skg" % (dose, kg)) if dose else "%skg" % kg
    return ("%s \u00b7 %s" % (name, dose)) if dose else name


def _count(spec):
    spec = spec if isinstance(spec, dict) else {}
    if spec.get("hold_sec") is not None:
        return spec["hold_sec"]
    return spec.get("value")


def _kg(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return ("%d" % f) if f.is_integer() else ("%g" % f)


def tool_text(drill):
    """The owner's RECORDED implement (+ the load when known): '<implement> 8kg' /
    '<implement>', or None when no implement is recorded. Owner 2026-10-08: an
    implement drill names the implement they actually use and its weight,
    never the catalog's generic 'a light implement'. No default
    implement and no default load (ui_labels H2 contract)."""
    d = drill if isinstance(drill, dict) else {}
    imp = d.get("implement")
    if not (isinstance(imp, str) and imp.strip()):
        return None
    kg = _kg(d.get("load_kg")) if d.get("load_kg") is not None else None
    return "%s %skg" % (imp.strip(), kg) if kg else imp.strip()


def block(drill, spec, lang=None, ordinal=None):
    """The whole cue as lines: header, count unit, steps, fault."""
    values = dict(spec) if isinstance(spec, dict) else {}
    values.update(drill if isinstance(drill, dict) else {})
    cue = resolve(values, lang)
    n = _count(spec)
    n = str(n) if n is not None else "N"
    tool = tool_text(drill)
    pack = pack_cue((drill or {}).get("code") if isinstance(drill, dict)
                    else None, lang)
    named = []

    def fill(text):
        text = str(text).strip().replace("{n}", n)
        if "{tool}" in text:
            named.append(True)
            text = text.replace("{tool}", tool or pack.get("tool_default")
                                or "")
        return text
    title = header(drill, spec, lang)
    if ordinal is not None:
        title = _fmt(lang)["item"].format(n=ordinal, item=title)
    lines = [title]
    # Reading order (owner 2026-10-13 06:47): the steps first, then what one
    # rep is (marked, owner pick 06:51), then the warning.
    steps = [s for s in cue.get("steps") or [] if str(s).strip()]
    if len(steps) == 1:
        lines.append(fill(steps[0]))
    else:
        lines += ["%d. %s" % (i, fill(s)) for i, s in enumerate(steps, 1)]
    if cue.get("rep_unit"):
        lines.append("%s %s" % (REP_MARK, fill(cue["rep_unit"])))
    if cue.get("fault"):
        lines.append("%s %s" % (FAULT_MARK, fill(cue["fault"])))
    if tool and not named:
        # the steps do not place the implement: say it on its own line,
        # right under the header
        fmt = _fmt(lang).get("implement")
        if fmt:
            lines.insert(1, fmt % tool)
    return lines


def quote(lines):
    """Blockquote a run of cue lines (every line, so the quote is one block)."""
    return ["> %s" % ln for ln in lines if str(ln).strip()]


def card_lines(drill, spec, lang=None, ordinal=None, load_in_title=True, dose=None,
               max_steps=None):
    """The D6 card: quote title and rep unit; leave steps/warning outside.

    No stack-photo ask is ever carried here (D4, AHLT-7: the ask belongs to a
    main lift before its set 1 -- step_engine POLICY.stack), so a prep machine
    never asks for a photo. `load_in_title=False` (the step engine) keeps the
    load out of the title: the set row and the now-line carry it. `dose`
    overrides the spec's dose words (a cooldown side's "right 20 s")."""
    import post_blocks as PB
    lines = block(drill, spec, lang)
    d = drill if isinstance(drill, dict) else {}
    name = d.get("display") or d.get("code") or ""
    dose = dose if dose is not None else dose_text(spec, lang, d.get("code"))
    kg = _kg(d.get("load_kg")) if d.get("load_kg") is not None else None
    if load_in_title and kg and "kg" not in str(name):
        dose = "%s %skg" % (dose, kg)
    muscles = PB.row_muscles(d, lang)
    title = PB.t("health.post.card.title", code=lang, name=name, dose=dose, muscles=muscles)
    if not muscles:
        title = title.replace(" ()", "")
    rep = [ln for ln in lines[1:] if ln.startswith(REP_MARK)]
    steps = [ln for ln in lines[1:] if not ln.startswith((REP_MARK, FAULT_MARK))]
    if len(steps) == 1 and not steps[0].startswith("1."):
        steps = ["1. " + steps[0]]
    fault = [ln for ln in lines[1:] if ln.startswith(FAULT_MARK)]
    if max_steps is not None:
        steps = steps[:max_steps]
    return quote([title] + rep) + steps + fault


def missing(drill, lang=None):
    """The cue fields this drill cannot resolve (the lint's question)."""
    cue = resolve(drill, lang)
    return [k for k in CUE_FIELDS if not cue.get(k)]


# ---- local cue overlay: validation + the one writer ----------------------
MAX_LINE = 120
_SENT = re.compile(r"[.!?]+")


def _glyph_bad(text):
    for ch in text:
        cp = ord(ch)
        if (ch == "\u00b7" or cp in (0xfe0f, 0x200d) or 0x2190 <= cp <= 0x2bff
                or cp >= 0x1f000 or ch in "\n\r\t"):
            return True
    return "\ucc98\ubc29" in text  # banned owner word, see flow_adapter


def _haeyo(text):
    """Every sentence of a Korean line ends in 'yo' (haeyo-che)."""
    parts = [x.strip() for x in _SENT.split(text) if x.strip()]
    return bool(parts) and all(x.endswith("\uc694") for x in parts)


def _plain_end(text):
    """A plain (-da / -ra / -ja) verb ending; nouns like the rep unit pass."""
    return text.rstrip(" .!?").endswith(("\ub2e4", "\ub77c", "\uc790"))


def validate_cue(cue, lang="ko"):
    """Machine reasons ('code:detail') a cue is refused; [] when acceptable."""
    if not isinstance(cue, dict):
        return ["cue_shape:cue must be an object {rep_unit?, steps[], fault?}"]
    bad = ["cue_shape:unknown field %s" % k for k in cue if k not in CUE_FIELDS]
    steps = cue.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 4:
        bad.append("cue_shape:steps must be a list of 1-4 lines")
        steps = steps if isinstance(steps, list) else []
    lines = [("steps[%d]" % i, v) for i, v in enumerate(steps)]
    lines += [(k, cue[k]) for k in ("rep_unit", "fault") if k in cue]
    for name, val in lines:
        if not isinstance(val, str) or not val.strip() or len(val) > MAX_LINE:
            bad.append("cue_shape:%s must be a non-empty string up to %d chars"
                       % (name, MAX_LINE))
            continue
        if _glyph_bad(val):
            bad.append("cue_glyph:%s has a banned glyph, newline or word" % name)
        if lang == "ko":
            if re.match(r"\s*\d+[.)]", val):
                bad.append("cue_shape:%s must not carry its own number" % name)
            if name == "rep_unit":
                if _plain_end(val):
                    bad.append("cue_register:rep_unit must not end in a plain verb form")
            elif not _haeyo(val):
                bad.append("cue_register:%s must be haeyo-che (every sentence ends in yo)" % name)
    return bad


def set_cue(code, ko, en=None, base=None):
    """Create or replace the overlay cue for `code`; raises ValueError('reason; ...')."""
    if not isinstance(code, str) or not re.fullmatch(r"[a-z0-9_]{1,64}", code):
        raise ValueError("cue_shape:code must be [a-z0-9_]")
    bad = validate_cue(ko, "ko")
    if en is not None:
        bad += ["en." + b for b in validate_cue(en, "en")]
    if bad:
        raise ValueError("; ".join(bad))
    path = overlay_path(base)
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        doc = {}
    entry = {"ko": {k: ko[k] for k in CUE_FIELDS if k in ko}}
    if en is not None:
        entry["en"] = {k: en[k] for k in CUE_FIELDS if k in en}
    doc.setdefault("drills", {})[code] = entry
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)
    return entry
