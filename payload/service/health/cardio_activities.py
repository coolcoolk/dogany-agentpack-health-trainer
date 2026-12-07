"""Read-only activity view shared by the workbench and diet target.

Keep the stored receipts intact. A duplicate needs the same activity family,
durations within 20% of the longer duration, and clocks overlapping or at most
15 minutes apart. Missing clocks never establish a duplicate.
"""
import datetime as dt
import math
import re
import sqlite3

import ui_labels as UL

FAMILIES = {
    'stepmill': ('stairClimbing', 'stairStepper', 'type_44', 'type_61'),
    'run': ('running', 'type_37'),
    'incline_walk': ('walking', 'type_52'),
    'bike': ('cycling', 'type_13'),
    'row': ('rowing', 'type_35'),
}


def catalog_copy(kind, family):
    # Stored kit classifications are Korean regardless of the display locale.
    # Keep both legacy aliases and owner-facing names in the copy bundles.
    return UL.i18n('health.cardio.catalog.' + kind + '.' + family, 'ko')


def _stamp(raw):
    try:
        at = dt.datetime.fromisoformat(str(raw))
        if at.tzinfo:
            at = at.astimezone(dt.timezone(dt.timedelta(hours=9))).replace(tzinfo=None)
        return at
    except (ValueError, TypeError):
        return None


def _window(conn, row):
    note, day = row.get('note') or '', row['date']
    clock = re.search(r'healthkit \S+ (\d{2}:\d{2})-(\d{2}:\d{2})', note)
    if clock:
        start, end = [_stamp(day + 'T' + s) for s in clock.groups()]
        if start is None or end is None:
            return None
        if end < start:
            end += dt.timedelta(days=1)
        return start, end
    # A chat/watch receipt can be entered much later than the activity. For
    # session-scoped post-lift cardio, use its last logged working set as the
    # start anchor (the same session clock cardio-record uses for adoption).
    # Limit delayed capture to three hours; never use another day's session.
    captured = _stamp(row.get('created_at'))
    if row['session'] is not None:
        try:
            last = conn.execute(
                'SELECT MAX(recorded_at) FROM workout_sets WHERE session_id=? '
                'AND set_seq>=1', (row['session'],)).fetchone()[0]
        except sqlite3.Error:
            last = None
        start = _stamp(last)
        if (start and captured and start.date().isoformat() == day
                and 0 <= (captured - start).total_seconds() <= 3 * 3600):
            return start, start + dt.timedelta(minutes=row['minutes'])
        return None
    if captured:
        return captured - dt.timedelta(minutes=row['minutes']), captured
    return None


def receipts(conn, day):
    """Cardio receipts, including raw HealthKit enums misclassified by old kits."""
    try:
        cur = conn.execute('SELECT * FROM workouts WHERE date=? ORDER BY id', (str(day),))
        names = [c[0] for c in cur.description]
        workouts = [dict(zip(names, r)) for r in cur.fetchall()]
        types = conn.execute(
            'SELECT wc.workout_id,t.category,t.subtype FROM workout_classifications wc '
            'JOIN workout_types t ON t.id=wc.type_id JOIN workouts w ON w.id=wc.workout_id '
            'WHERE w.date=? ORDER BY t.id', (str(day),)).fetchall()
        category_cardio = UL.i18n('health.cardio.catalog.category', 'ko')
        catalog_labels = {r[0] for r in conn.execute(
            "SELECT subtype FROM workout_types WHERE category=?", (category_cardio,))}
    except sqlite3.Error:
        return []
    catalog = {}
    for wid, category, subtype in types:
        catalog.setdefault(wid, []).append((category or '', subtype or ''))
    out = []
    for row in workouts:
        note = row.get('note') or ''
        tags = catalog.get(row['id'], [])
        flow = re.search(r'(?:^|\s)cardio-(?:watch|estimate):(\w+)(?:\s|$)', note)
        hk = re.search(r'(?:^|\s)healthkit (\S+) ', note)
        family = flow.group(1) if flow else None
        aliases_by_family = {key: values + tuple(catalog_copy('aliases', key).split('|'))
                             for key, values in FAMILIES.items()}
        if family not in FAMILIES:
            family = next((key for key, aliases in aliases_by_family.items()
                           if (hk and hk.group(1) in aliases)
                           or any(sub in aliases for cat, sub in tags if cat == category_cardio)), None)
        if not family and not any(cat == category_cardio for cat, _ in tags):
            continue
        label = next((sub for cat, sub in tags if cat == category_cardio and sub), '')
        family = family or 'catalog:' + label
        # Owner catalog names survive normalization; raw HealthKit enums still
        # use the reviewed catalog's generic activity label.
        canonical = catalog_copy('label', family) if family in FAMILIES else None
        owner_entered = bool(flow) or not hk
        if owner_entered:
            label = label or canonical or family
            if flow and label == canonical:
                label = catalog_copy('owner', family) or label
        else:
            label = canonical if canonical in catalog_labels else label or canonical or family
        session = re.search(r'(?:^|\s)session:(\d+)(?:\s|$)', note)
        row.update(family=family, label=label, owner_label=label if owner_entered else None,
                   session=int(session.group(1)) if session else None)
        try:
            minutes = float(row.get('minutes') or 0)
        except (TypeError, ValueError):
            minutes = 0
        row['minutes'] = minutes if math.isfinite(minutes) and minutes > 0 else 0
        row['window'] = _window(conn, row) if row['minutes'] else None
        out.append(row)
    return out


def overlaps(a, b):
    if a['family'] != b['family'] or not a['window'] or not b['window']:
        return False
    if a['session'] is not None and b['session'] is not None and a['session'] != b['session']:
        return False
    longest = max(a['minutes'], b['minutes'])
    if not longest or abs(a['minutes'] - b['minutes']) > longest * .2:
        return False
    return max(a['window'][0], b['window'][0]) <= (
        min(a['window'][1], b['window'][1]) + dt.timedelta(minutes=15))


def _preference(row):
    note = row.get('note') or ''
    measured = row.get('kcal_origin') == 'measured' or 'cardio-watch:' in note or 'hk:' in note
    if 'cardio-estimate:' in note:
        measured = False
    return (row.get('kcal') is not None, measured,
            measured and 'hk:' in note, row['id'])


def activities(conn, day):
    """Preferred measurements with the owner's name and all accounting ids."""
    groups = []
    for row in receipts(conn, day):
        # Require pairwise evidence: a chain of near matches must not swallow
        # a separate second activity at the far end of that chain.
        group = next((g for g in groups if all(overlaps(row, r) for r in g)), None)
        if group is None:
            groups.append([row])
        else:
            group.append(row)
    out = []
    for group in groups:
        preferred = max(group, key=_preference)
        owners = [r for r in group if r['owner_label']]
        label = max(owners, key=_preference)['owner_label'] if owners else preferred['label']
        out.append(dict(preferred, label=label, receipt_ids=[r['id'] for r in group]))
    return out


def duplicate_ids(conn, day):
    return {wid for activity in activities(conn, day)
            for wid in activity['receipt_ids'] if wid != activity['id']}


def diet_burn(conn, life, day):
    """None without duplicates; otherwise (burn, missing, known).

    Preserve the kit's per-row allowance rule (notably strength calibration
    and rounding). Pending status is never a reason to drop measured energy.
    """
    excluded = duplicate_ids(conn, day)
    if not excluded:
        return None
    if hasattr(life, 'meal_workouts'):
        rows = life.meal_workouts(conn, day)
    else:  # older kit's targets_for_date sums the stored kcal directly
        rows = [dict(id=wid, kcal=kcal) for wid, kcal in conn.execute(
            'SELECT id,kcal FROM workouts WHERE date=?', (str(day),))]
    kept = [r for r in rows if r['id'] not in excluded]
    return (sum(r['kcal'] or 0 for r in kept), sum(r['kcal'] is None for r in kept),
            not kept or any(r['kcal'] is not None for r in kept))
