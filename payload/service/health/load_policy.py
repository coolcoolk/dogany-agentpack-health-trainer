"""Distance-aware strength history and capacity limits on loadable weights."""
import sqlite3
import statistics

import live_load as LL


def rules():
    return LL.rules()['load_progression']


def confidence(e1rm, reps, rir, band, target_rir=0):
    cfg = rules()['confidence']
    equivalent = float(reps) + float(rir or 0)
    distance = max(float(band[0]) + target_rir - equivalent,
                   equivalent - float(band[-1]) - target_rir, 0)
    excess = max(0, distance - cfg['full_distance_reps'])
    discount = excess * (cfg['discount_per_rep'] + max(
        0, equivalent - cfg['high_rep_from']) * cfg['high_rep_discount_per_rep'])
    factor = max(cfg['minimum_factor'], 1 - discount)
    return float(e1rm) * factor, factor


def history(db, name, sid, slot, identity, machine=None):
    """Robust session representatives, then median of the newest three.

    Every actual working set participates. Censored sets can raise the
    session median but cannot lower its uncensored measurement. The chosen
    anchor row is the observed set nearest that session's representative.
    No open-session or excluded-session evidence enters this window.
    """
    import e1rm_rx as E
    points = E.session_points(db, name, exclude_session_id=sid,
                              machine=machine or identity.get('machine_ref'), target=identity)
    # Summary-only/legacy points can lack a repetition observation. Prefer
    # their actual working rows; otherwise they cannot support a rep-distance
    # discount or prove a load in this band. Never invent reps from the slot.
    usable = []
    for point in points:
        rows = [r for r in (point.get('working_sets') or [point])
                if r.get('reps') is not None and r['reps'] > 0]
        if rows:
            usable.append(dict(point, working_sets=rows))
    points = usable
    if not points:
        return None
    band = slot.get('rep_range') or [slot.get('reps') or 10] * 2
    window = points[:int(E.load_rules()['estimate']['window_sessions'])]
    representatives = []
    for point in window:
        rows = point.get('working_sets') or [point]
        adjusted = []
        typical_reps = statistics.median(r['reps'] for r in rows)
        for row in rows:
            value, factor = confidence(row['e1rm'], row['reps'], row.get('rir'), band,
                                       float((slot.get('target_rir') or slot.get('rir_target') or [0])[-1]))
            # Stored target is the historical stopping point; a new target
            # band must not censor every old high-rep set as if it were new.
            ceiling = row.get('target_reps')
            if ceiling is None and band[0] <= typical_reps <= band[-1]:
                ceiling = band[-1]
            censored = ceiling is not None and row['reps'] >= ceiling
            adjusted.append(dict(row, adjusted_e1rm=value, confidence=factor,
                                 censored=censored))
        measured = [r['adjusted_e1rm'] for r in adjusted if not r['censored']]
        bounds = [r['adjusted_e1rm'] for r in adjusted if r['censored']]
        value = max(([statistics.median(measured)] if measured else []) + bounds)
        row = min(adjusted, key=lambda r: (abs(r['adjusted_e1rm'] - value), r['reps']))
        representatives.append(dict(point, **{k: row.get(k) for k in
            ('weight_kg', 'reps', 'rir')}, e1rm=value, confidence=row['confidence']))
    capacity = statistics.median(p['e1rm'] for p in representatives)
    representative = min(representatives, key=lambda p: abs(p['e1rm'] - capacity))
    rows = [r for p in window for r in (p.get('working_sets') or [p])]
    proved = [r['weight_kg'] for r in rows if r['reps'] >= band[0]]
    # One failed/short set from a higher-rep session does not establish a
    # heavier band. Require a representative share of a session in the band.
    proved_band = any(sum(band[0] <= r['reps'] <= band[-1]
                          for r in (p.get('working_sets') or [p])) /
                      len(p.get('working_sets') or [p]) >= rules()['band_proof_fraction']
                      for p in window)
    unproven = not proved_band and statistics.median(r['reps'] for r in rows) > band[-1]
    return dict(representative, e1rm=capacity, confidence_applied=True,
                history_window=[dict(session_id=p['session_id'], e1rm=p['e1rm'])
                                for p in representatives],
                proved_load=max(proved) if proved else None,
                unproven_band=unproven, latest_sets=points[0].get('working_sets') or [points[0]],
                evidence_sets=[r for p in points for r in (p.get('working_sets') or [p])])


def caution_sites(db, name):
    """Use the existing safety-site parser and lift/site muscle map."""
    import compose_rank
    import split_model
    import ui_labels
    try:
        with sqlite3.connect('file:%s?mode=ro' % db, uri=True) as c:
            sites = c.execute("SELECT key FROM ledger_constraint WHERE class='safety' "
                              "AND status='active'").fetchall()
            muscles = c.execute('SELECT muscle,role FROM exercise_muscle_map WHERE '
                                'exercise_name=?', (name,)).fetchall()
            shape = c.execute('SELECT pattern FROM exercise_pattern WHERE exercise_name=?',
                              (name,)).fetchone()
        candidate = compose_rank.enrich(dict(name=name, pattern=shape[0] if shape else None,
            primary=[m for m, role in muscles if role == 'primary'],
            secondary=[m for m, role in muscles if role == 'secondary']))
        return sorted({site for key, in sites
                       for site, _ in [ui_labels.parse_site_key(key)]
                       if site and split_model.uses_site(candidate, site, compose_rank.shared_rules())})
    except sqlite3.Error:
        return []


def evidence_capacity(load, anchor):
    """Direct evidence at/above a load constrains extrapolation from lighter sets.

    Rows are already filtered by actual working set, execution, machine and
    excluded/open session. Use the best observation, so a single tired backoff
    cannot erase a successful set at that load.
    """
    rows = [r for r in anchor.get('evidence_sets', [])
            if r['weight_kg'] >= load - 1e-9]
    return min(anchor['e1rm'], max(r['e1rm'] for r in rows)) if rows else anchor['e1rm']


def evidence_limit(raw, slot, anchor):
    import e1rm_rx as E
    band = slot.get('rep_range') or [slot.get('reps') or 10] * 2
    reserve = E.backsolve_rir(slot.get('target_rir') or slot.get('rir_target') or [2])
    capacity = evidence_capacity(raw, anchor)
    if any(r['weight_kg'] >= raw - 1e-9 for r in anchor.get('evidence_sets', [])):
        return min(raw, E.backsolve_load(capacity, band[0], reserve))
    return raw


def limit(raw, slot, anchor, db, name, *, require_success=False):
    raw = evidence_limit(raw, slot, anchor)
    current = anchor.get('proved_load')
    if not current:
        return raw, None
    import e1rm_rx as E
    band = slot.get('rep_range') or [slot.get('reps') or 10] * 2
    reserve = E.backsolve_rir(slot.get('target_rir') or slot.get('rir_target') or [2])
    ceiling = E.backsolve_load(evidence_capacity(raw, anchor), band[0], reserve)
    if require_success:
        target_rir = (slot.get('target_rir') or slot.get('rir_target') or [2])[0]
        rows = anchor['latest_sets']
        if not all(r['reps'] >= band[-1] and r.get('rir') is not None
                   and r['rir'] >= target_rir for r in rows):
            ceiling = min(ceiling, max(r['weight_kg'] for r in rows))
    return min(raw, ceiling), dict(previous_load=current, ceiling=ceiling,
                                   e1rm=anchor['e1rm'], target_rir=reserve)


def snap_limit(raw, rounding, down):
    kg = rounding(raw)
    while kg is not None and kg > raw + 1e-9:
        lower = down(kg)
        if lower is None or lower >= kg:
            return None
        kg = lower
    return kg
