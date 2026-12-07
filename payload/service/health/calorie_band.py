#!/usr/bin/env python3
"""One non-exercise maintenance model: BMR + walking + job activity.

Walking uses measured complete-day steps when available, otherwise the
answered baseline. The selected goal pace is independent of the target.
Exercise is added separately by the kit, once. Stored mirrors and renders
share an invariant gate; neither PAL nor a target remainder supplies NEAT.
"""

import math
import os
import re
import datetime
import json
import logging
import sqlite3
import hashlib
import sys
from pathlib import Path

_LOG = logging.getLogger('health.calorie.invariant')
if not _LOG.handlers:
    _LOG.addHandler(logging.StreamHandler(sys.__stderr__))
    _LOG.propagate = False

JOBS = ("seated", "feet", "physical")

ACTIVITY_POLICY = "independent-terms-v3"

# Operational guardrail from the 2026-11-03 invariant brief (100-400 kcal),
# NOT a measured physiological range. Job estimates are independent inputs;
# a PAL remainder must never change them. Walking uses the kit's NET formula
# (0.5 kcal/kg/km, stride height * .415), so kit and consult count it once.
OTHER_NEAT_BAND = (100, 400)
OTHER_NEAT_BY_JOB = {"seated": 150, "feet": 250, "physical": 400}


def step_basis(conn, day, answered=None, *, estimated=False):
    """Last 14 complete days, one measurement per date; >=7 days required.

    Excluding today keeps the morning choice stable later the same day.
    Zero steps are valid measurements. Never manufacture a missing baseline.
    """
    day = datetime.date.fromisoformat(str(day)[:10])
    try:
        rows = conn.execute("SELECT date, value FROM metric_log WHERE metric='steps' "
                            "AND date>=? AND date<? AND value IS NOT NULL "
                            "ORDER BY id DESC", ((day - datetime.timedelta(days=14)).isoformat(),
                                                  day.isoformat())).fetchall()
    except sqlite3.OperationalError:
        rows = []  # older installs / first consult can have no metric table
    daily = {}
    for date, value in rows:
        try:
            value = float(value)
            if date not in daily and math.isfinite(value) and 0 <= value <= 100000:
                daily[date] = value
        except (TypeError, ValueError):
            continue
    if len(daily) >= 7:
        return {"steps": round(sum(daily.values()) / len(daily)),
                "source": "measured_14d", "days": len(daily)}
    return {"steps": int(answered) if answered is not None else None,
            "source": "lifestyle_estimate" if estimated else "answered_baseline",
            "days": len(daily)}


def chosen_pace(conn, phase=None, metric=None):
    """Goal ledger's selected pace; no target or maintenance participates."""
    try:
        rows = conn.execute("SELECT metric, COALESCE(target_dir,'up'), detail FROM ledger_goal "
                            "WHERE status='active' AND (domain='health' OR domain IS NULL) "
                            "ORDER BY id DESC").fetchall()
    except sqlite3.OperationalError:
        return None
    if metric:
        rows = [r for r in rows if r[0] == metric]
    elif phase is None:
        cuts = [r for r in rows if r[0] in ('body_fat_pct', 'body_weight') and r[1] == 'down']
        rows = cuts or [r for r in rows if r[0] == 'skeletal_muscle_kg' and r[1] == 'up']
    for _, direction, raw in rows:
        if phase and direction != ('down' if phase == 'cut' else 'up'):
            continue
        try:
            value = json.loads(raw or '{}').get('diet_change_kcal')
            if not isinstance(value, bool) and value is not None:
                value = float(value)
                if math.isfinite(value) and value >= 0:
                    return round(value)
        except (TypeError, ValueError, AttributeError):
            continue
    return None


def goal_selection(conn):
    """Same earliest selected goal phase as program-plan, for later renders."""
    try:
        rows = conn.execute("SELECT metric, COALESCE(target_dir,'up'), detail FROM ledger_goal "
                            "WHERE status='active' AND metric IS NOT NULL ORDER BY id").fetchall()
    except sqlite3.OperationalError:
        return None, None
    metrics = set()
    try:
        strands = conn.execute("SELECT axis_key, phase_order FROM metric_axis "
                               "WHERE origin='user' AND role='picture'").fetchall()
        ordered = [(k, o) for k, o in strands if o is not None]
        if ordered:
            first = min(o for k, o in ordered)
            keys = {k for k, o in ordered if o == first}
        else:
            keys = {json.loads(raw or '{}').get('axis_key') for _, _, raw in rows}
        for key in keys - {None}:
            metrics.update(m for m, in conn.execute(
                'SELECT metric_token FROM goal_metric_source WHERE axis_key=?', (key,)))
    except (sqlite3.OperationalError, ValueError, TypeError, AttributeError):
        pass
    current = [r for r in rows if r[0] in metrics] or rows
    for metric in ('body_fat_pct', 'body_weight'):
        if any(m == metric and direction == 'down' for m, direction, _ in current):
            return 'cut', metric
    if any(m == 'skeletal_muscle_kg' and direction == 'up' for m, direction, _ in current):
        return 'grow', 'skeletal_muscle_kg'
    return None, None


def goal_signature(conn):
    try:
        rows = conn.execute("SELECT id, metric, target_dir, detail FROM ledger_goal "
                            "WHERE status='active' ORDER BY id").fetchall()
    except sqlite3.OperationalError:
        rows = []
    return hashlib.sha256(json.dumps([rows, goal_selection(conn)], sort_keys=True).encode()).hexdigest()


def chosen_terms(conn, deficit=0, surplus=0):
    """One food-delta precedence for consults and renders.

    An explicitly confirmed override belongs to this goal selection. A changed
    goal expires it; merely reopening the same consult does not.
    """
    phase, metric = goal_selection(conn)
    pace = chosen_pace(conn, phase, metric) if phase else None
    if pace is not None:
        deficit, surplus = (pace, 0) if phase == 'cut' else (0, pace)
    cfg = dict(conn.execute('SELECT key,value FROM config'))
    overridden = False
    try:
        delta = float(cfg['calorie_balance_override_kcal'])
        if math.isfinite(delta) and cfg.get('calorie_override_goal_signature') == goal_signature(conn):
            deficit, surplus = max(0, delta), max(0, -delta)
            overridden = True
    except (KeyError, TypeError, ValueError):
        pass
    return dict(deficit=round(deficit), surplus=round(surplus), pace=pace,
                override=overridden)


def invariant(terms, chosen_deficit=None, *, where="render"):
    """ONE write/render gate. Return violations and log every failed check.

    1 kcal tolerance accommodates separately rounded BMR and walking terms.
    """
    errors = []
    values = {}
    for key in ('bmr', 'neat', 'deficit', 'surplus', 'exercise', 'carry', 'target', 'other_neat'):
        try:
            value = float(terms[key])
            if not math.isfinite(value):
                raise ValueError(key)
            values[key] = value
        except (KeyError, TypeError, ValueError):
            errors.append('missing/nonfinite:' + key)
    if not errors:
        v = values
        if terms.get('steps_known') is False:
            errors.append('walking step basis unknown')
        if abs(v['bmr'] + v['neat'] - v['deficit'] + v['surplus']
               + v['exercise'] - v['carry'] - v['target']) > 1:
            errors.append('target != independent terms')
        if not OTHER_NEAT_BAND[0] <= v['other_neat'] <= OTHER_NEAT_BAND[1]:
            errors.append('other_neat outside 100-400')
        if chosen_deficit is not None and v['deficit'] != chosen_deficit:
            errors.append('deficit != chosen pace')
        if terms.get('maintenance') is not None:
            try:
                m = float(terms['maintenance'])
            except (TypeError, ValueError):
                m = float('nan')
            if not math.isfinite(m) or abs(m - v['bmr'] - v['neat']) > 1:
                errors.append('maintenance != bmr + neat')
        if min(v['deficit'], v['surplus'], v['exercise'], v['carry']) < 0:
            errors.append('negative allowance')
        if v['bmr'] <= 0 or v['target'] <= 0 or v['neat'] < v['other_neat']:
            errors.append('invalid activity/target')
    if errors:
        _LOG.warning('calorie invariant [%s]: %s', where, '; '.join(errors))
        report_failure(errors, terms, where)
    return errors


def report_failure(errors, terms, where):
    """Use the upstream-report outbox fallback, never an owner delivery.

    The existing upstream-report fallback uses files/outbox/upstream-*.md.
    Queue the same internal session-inbox handoff used by health-observer,
    instructing the agent to route the report to developers, never the owner.
    A stable fingerprint deduplicates repeated card/workbench/image reads.
    Pack sources and tests without an installed instance create no reports.
    """
    _LOG.error('calorie product bug [%s]: %s', where, '; '.join(errors))
    root = Path(__file__).absolute().parents[2]
    if not (root / '.instance.conf').is_file():
        return
    payload = dict(surface=where, errors=errors, terms=terms)
    evidence = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    fingerprint = hashlib.sha256(evidence.encode()).hexdigest()[:20]
    directory = root / 'files/outbox'
    path = directory / ('upstream-' + datetime.date.today().isoformat() +
                        '-calorie-invariant-' + fingerprint + '.md')
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with path.open('x') as stream:
            stream.write('coolcoolk/dogany-agentpack-health-trainer\n\n'
                         'Audience: developer; internal product defect.\n'
                         'Title: calorie invariant failed after forward resolution\n'
                         'Surface: pack_health calorie resolver\n'
                         'Observed: invariant rejected the terms below.\n'
                         'Expected: forward terms satisfy the calorie invariant.\n'
                         'Evidence (local numeric terms only):\n```json\n' + evidence +
                         '\n```\nProposed change: repair the shared resolver; reproduce on an isolated DB.\n'
                         'Severity: major\n'
                         'Do not ask the owner to confirm or repair product data.\n')
        _LOG.error('calorie product bug: developer upstream report queued: %s', path.name)
    except FileExistsError:
        pass
    except OSError as exc:
        _LOG.error('calorie developer report could not be saved: %s', exc)
        return
    try:
        inbox = root / '.telegram_bot/session-inbox'
        inbox.mkdir(parents=True, exist_ok=True)
        with (inbox / ('calorie-developer-' + fingerprint + '.md')).open('x') as stream:
            stream.write('[pack_health product defect; developer action only]\n'
                         'Use the existing dogany-upstream-report workflow to triage '
                         'the saved report: files/outbox/' + path.name + '\n'
                         'The calorie invariant failed after forward resolution. '
                         'The card uses forward-derived terms. Route this to the '
                         'health pack developer as an internal product bug. '
                         'Never relay this diagnostic to the owner or ask the owner '
                         'to confirm or fix old product values. No owner notification.\n')
    except FileExistsError:
        pass
    except OSError as exc:
        _LOG.error('calorie developer handoff could not be queued: %s', exc)


def forward_terms(conn, day, stats, bmr):
    """Shared update/read resolver. Recorded choices only, never a remainder."""
    cfg = dict(conn.execute('SELECT key,value FROM config'))
    def number(key, fallback=None):
        try:
            value = float(cfg[key])
            return value if math.isfinite(value) else fallback
        except (KeyError, TypeError, ValueError):
            return fallback
    food = chosen_terms(conn,
        number('calorie_chosen_deficit_kcal', max(0, stats.get('deficit_kcal', 0))),
        number('calorie_chosen_surplus_kcal', stats.get('surplus_kcal', 0)))
    activity = step_basis(conn, day, number('steps_weekly_mean', number('avg_steps')),
                          estimated=cfg.get('steps_answer_estimated') == '1')
    job = cfg.get('activity_job', 'seated')
    if job not in JOBS:
        job = 'seated'
    m = activity_maintenance(bmr, job, activity, stats.get('weight_kg'), stats.get('height_cm'))
    return dict(bmr=round(bmr), neat=m['neat']['neat'], other_neat=m['neat']['other_neat_kcal'],
                maintenance=m['middle'], deficit=food['deficit'], surplus=food['surplus'],
                target=m['middle'] - food['deficit'] + food['surplus'],
                exercise=0, carry=0, steps_known=activity['steps'] is not None,
                activity=activity, food=food, job=job)

# the step buttons: a representative count per range (the user's own number,
# when said, is kept as said)
STEP_PICKS = {"under5k": 4000, "5to10k": 7500, "over10k": 11000}

# energy balance off the middle, by phase. cut = deficit, grow = surplus
# (lean bulk), recomp / maintain = small or none. Every number still clears
# the G6 gate (calorie_gate.py) before it is spoken.
PHASE_SHIFT = {"cut": -0.20, "recomp": -0.10, "grow": 0.10, "maintain": 0.0}

ROUND = 50          # fallback phase delta, when no selected pace is recorded

# The consent kinds for this calorie-step link (currently disabled).
# Recorded workout energy reaches the kit separately; it never sets this base.
WATCH_IMPORT_KINDS = ("steps", "heart_rate", "resting_heart_rate")


def _round(x, step):
    """Half-up to the step (never banker's rounding: 2,725 -> 2,730)."""
    return int(step * math.floor(float(x) / step + 0.5))


def target(maint, phase):
    """{target, deficit, surplus}: the starting target off the middle.
    Never adds exercise or watch kcal."""
    shift = PHASE_SHIFT.get(phase or "maintain", 0.0)
    delta = _round(abs(maint["middle"] * shift), ROUND)
    if shift < 0:
        return {"target": maint["middle"] - delta, "deficit": delta,
                "surplus": 0}
    if shift > 0:
        return {"target": maint["middle"] + delta, "deficit": 0,
                "surplus": delta}
    return {"target": maint["middle"], "deficit": 0, "surplus": 0}


def kit_neat(maint, bmr, steps=None, weight=None, height=None, job="seated"):
    """Independent walking + bounded job activity; never a PAL remainder."""
    if weight is None or height is None:
        raise ValueError('walking energy requires weight and height')
    steps = int(steps or 0)
    walk = 0.5 * float(weight) * (float(height) / 100 * 0.415) * steps / 1000
    other = OTHER_NEAT_BY_JOB[job]
    return {"avg_steps": steps, "walk_kcal": round(walk),
            "neat": round(walk + other), "other_neat_kcal": other}


def activity_maintenance(bmr, job, activity, weight, height):
    """One component baseline. No independently centred PAL reference."""
    neat = kit_neat(None, bmr, activity['steps'], weight, height, job)
    middle = round(bmr) + neat['neat']
    return dict(middle=middle, activity=activity, neat=neat)


def parse_steps(value):
    """A said step count ('6500', '6,500', '6 cheon 5 baek' in Hangul
    units, '8 cheon') -> int, or None."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value) if value > 0 else None
    s = str(value).replace(",", "").replace(" ", "").replace("\ubcf4", "")
    s = s.replace("\uac78\uc74c", "").replace("\uc815\ub3c4", "").replace("\ucbe4", "")
    try:
        n = float(s)
        return int(n) if n > 0 else None
    except ValueError:
        pass
    total, num = 0.0, ""
    units = {"\ub9cc": 10000, "\ucc9c": 1000, "\ubc31": 100}
    for ch in s:
        if ch.isdigit() or ch == ".":
            num += ch
        elif ch in units:
            total += (float(num) if num else 1.0) * units[ch]
            num = ""
        else:
            return None
    if num:
        total += float(num)
    return int(total) if total > 0 else None


# ---------------------------------------------------------------------------
# the day-end settlement and the weekly signals (owner 2026-10-11 12:06;
# evidence kimwog nutrition 750 steps_to_kcal + 751 neat_rules)
# ---------------------------------------------------------------------------
# The daytime target stays the morning number. At day end the real step
# count re-reads today's NEAT against the steps the band was built on, with
# 750's per-step arithmetic (NET kcal per kg body weight per 1000 steps,
# 0.3-0.6, grade D: the middle is used and the line says "about"). Watch
# active kcal is never read (no brand is accurate, Apple pooled error about
# 28 percent, the sign flips by device / activity / body fat) and no brand
# factor is applied: there is none that is defensible.
STEPS_KCAL_PER_KG = (0.3, 0.6)      # per 1000 steps, 750 steps_to_kcal
DEFAULT_BASE_STEPS = 7000           # the band's step basis when never answered
KCAL_PER_KG = 7700                  # convention (751 recalibrate-from-trend)
NEAT_DROP = 0.20                    # 751 neat-drop-signal: 20 percent
RECAL_DAYS = 14                     # 751: the trend window opens at day 14
RECAL_LOGGED_DAYS = 10
SETTLE_ROUND = 10

_KNOWLEDGE_750 = "nutrition-neat-estimation-watch-steps-evidence-750.md"


def _knowledge_dirs():
    env = os.environ.get("HEALTH_KNOWLEDGE_DIR")
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(here))
    out = [env] if env else []
    out.append(os.path.join(root, "knowledge", "kimwog", "items"))
    return out


def steps_rule():
    """(low, high) NET kcal per kg per 1000 steps: the warehouse item 750's
    steps_to_kcal block when it is installed, else the same numbers."""
    for d in _knowledge_dirs():
        p = os.path.join(d, _KNOWLEDGE_750)
        if not os.path.isfile(p):
            continue
        try:
            text = open(p, encoding="utf-8").read()
        except OSError:
            continue
        m = re.search(r"^steps_to_kcal:\s*\n((?:[ \t]+.*\n)+)", text, re.M)
        if not m:
            continue
        lo = re.search(r"^\s+low:\s*([0-9.]+)", m.group(1), re.M)
        hi = re.search(r"^\s+high:\s*([0-9.]+)", m.group(1), re.M)
        try:
            pair = (float(lo.group(1)), float(hi.group(1)))
        except (AttributeError, ValueError):
            continue
        if 0 < pair[0] <= pair[1]:
            return pair
    return STEPS_KCAL_PER_KG


def steps_kcal(steps, weight_kg):
    """NET kcal for a step count at the rule's middle (derived arithmetic)."""
    lo, hi = steps_rule()
    return float(steps) / 1000.0 * float(weight_kg) * (lo + hi) / 2.0


def cardio_kcal(met, weight_kg, minutes):
    """A cardio session's NET kcal, the exercise 094 / 095 rule the
    cardio-record verb already uses: (MET - 1) x kg x h. The kit handles
    the separate calibrated strength allowance; this helper is cardio only."""
    if not met or met <= 1 or not weight_kg or not minutes or minutes <= 0:
        return 0
    return int(round((float(met) - 1.0) * float(weight_kg) * minutes / 60.0))


def day_settlement(maint_middle, weight_kg, eaten_kcal, steps=None,
                   base_steps=None, cardio=0):
    """The day-end estimate. {burn, eaten, diff, steps, base_steps, basis}:
    basis = 'steps' when today's real step count re-read the NEAT, 'default'
    when there was none (the band's own activity stands, said as such)."""
    base = int(base_steps or DEFAULT_BASE_STEPS)
    burn = float(maint_middle)
    basis = "default"
    if steps is not None and steps > 0 and weight_kg:
        burn += steps_kcal(steps - base, weight_kg)
        basis = "steps"
    burn += float(cardio or 0)
    burn = _round(burn, SETTLE_ROUND)
    eaten = int(round(eaten_kcal or 0))
    return {"burn": burn, "eaten": eaten, "diff": eaten - burn,
            "steps": int(steps) if basis == "steps" else None,
            "base_steps": base, "basis": basis}


def weekly_change_kg(delta_kcal):
    """A daily deficit (-) / surplus (+) as kg a week, 0.1 kg steps."""
    return round(float(delta_kcal) * 7.0 / KCAL_PER_KG, 1)


def protein_per_kg(protein_g, weight_kg):
    if not protein_g or not weight_kg:
        return None
    return round(float(protein_g) / float(weight_kg), 1)


def age_from(birth, today):
    """Age in whole years from a birth year ('1995') or a birth date
    ('1995-03-02'); None when unreadable."""
    s = str(birth or "").strip()
    m = re.match(r"^(\d{4})(?:[-./](\d{1,2})[-./](\d{1,2}))?$", s)
    if not m:
        return None
    y = int(m.group(1))
    if not 1900 <= y <= today.year:
        return None
    age = today.year - y
    if m.group(2):
        try:
            if (today.month, today.day) < (int(m.group(2)), int(m.group(3))):
                age -= 1
        except ValueError:
            return None
    return age


def neat_drop(ref_mean, week_mean, prev_week_mean=None):
    """751 neat-drop-signal, said ONCE: True only the first week the weekly
    step mean sits NEAT_DROP or more under the cut's first two weeks (the
    week before was still above the line, or unknown)."""
    if not ref_mean or not week_mean or ref_mean <= 0:
        return False
    line = ref_mean * (1.0 - NEAT_DROP)
    if week_mean > line:
        return False
    return prev_week_mean is None or prev_week_mean > line


def logged_maintenance(day_kcals, weight_change_kg_week):
    """751 recalibrate-from-trend: mean logged kcal over complete logged
    days minus the confirmed weekly weight change in kcal a day -- in the
    user's own logged units. None below the logged-day floor."""
    days = [float(k) for k in day_kcals if k]
    if len(days) < RECAL_LOGGED_DAYS or weight_change_kg_week is None:
        return None
    mean = sum(days) / len(days)
    return _round(mean - weight_change_kg_week * KCAL_PER_KG / 7.0, ROUND)
