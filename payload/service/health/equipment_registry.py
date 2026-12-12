"""Supplement kit machine ids with explicit kinds and exercise links.

The kit owns ids, gyms and grids. Pack metadata retains those ids and never
merges machines on matching labels or stack endpoints.
"""
import hashlib
import json
import os
from pathlib import Path


def _path(db, ulid):
    root = (os.environ.get('LIFEKIT_HEALTH_STATE_DIR')
            or Path(__file__).resolve().parents[2] / 'files' / 'program')
    key = hashlib.sha256((os.path.realpath(db) + ':' + ulid).encode()).hexdigest()
    return Path(root) / '.equipment-registry' / (key + '.json')


def read(db, ulid):
    try:
        value = json.loads(_path(db, ulid).read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def link(db, ulid, exercise, kind=None):
    import machine_choices
    if kind and kind not in machine_choices.copy()['kinds']:
        raise ValueError('unknown equipment kind')
    path = _path(db, ulid)
    rec = read(db, ulid)
    if kind and rec.get('machine_kind') not in (None, kind):
        raise ValueError('equipment kind conflicts with its registered kind')
    rec.update(ulid=ulid, linked_exercises=sorted(set(rec.get('linked_exercises') or []) | {exercise}))
    if kind:
        rec['machine_kind'] = kind
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(rec, ensure_ascii=False))
    os.replace(tmp, path)


def view(db, machine, conn):
    """Canonical presentation from stated pins; history supplies links only."""
    import machine_choices
    m = dict(machine)
    m['registered_label'] = m.get('label')
    rec = read(db, m['ulid'])
    if rec.get('machine_kind'):
        m['machine_kind'] = rec['machine_kind']
    k = machine_choices.kind(m)
    links = set(rec.get('linked_exercises') or [])
    for query in ('SELECT exercise_name FROM ax_exercise WHERE machine_ref=?',
                  'SELECT DISTINCT exercise_name FROM workout_sets WHERE machine_ref=?'):
        links.update(r[0] for r in conn.execute(query, (m['ulid'],)))
    m['linked_exercises'] = sorted(links)
    m['machine_kind'] = k
    if rec.get('evidence'):
        m['evidence'] = rec['evidence']
    m['kind_status'] = 'known' if k else 'missing_kind'
    try:
        points = sorted(set(float(x) for x in json.loads(m.get('available_plates') or '[]')))
    except (TypeError, ValueError):
        points = []
    m['stack_points'] = points
    if k and points:
        import live_load
        m['label'] = (live_load.stack_label(True, points[0], points[-1]) if k == 'cable_station'
                      else '%s %g-%gkg' % (machine_choices.kind_name(k), points[0], points[-1]))
    return m


def fitting_machines(db, gym, exercise, done_as=()):
    """[(ulid, name)] of this gym's registered machines that can do `exercise`
    (movement capability, never a look-alike label) or have a logged set of it
    (`done_as`: other names its sets are stored under). A name that is a stored
    key or a bare stack range reads as the machine's kind instead, in the
    user's language.

    Real machines only: every cable lift's name carries the word that classes
    a record as a cable station, so a provisional one with no stated stack is
    a placeholder for a lift, not a station. Two records that read the same
    and hold the same stack are one button."""
    import load_space
    import re
    import sqlite3
    import flow_adapter
    import machine_capture
    import machine_choices
    if not db:
        return []
    try:
        with sqlite3.connect(db) as conn:
            conn.row_factory = sqlite3.Row
            ranked = []
            for row in conn.execute("SELECT * FROM ax_machine WHERE status='active' "
                                    'ORDER BY ulid').fetchall():
                if gym and row['gym_id'] not in (None, '') and str(row['gym_id']) != str(gym):
                    continue
                if row['loading_method'] == 'plate_loaded':
                    continue
                ranked.append((view(db, row, conn), 'registered'))
            names = sorted({exercise, *done_as})
            try:
                used = {r[0] for r in conn.execute(
                    'SELECT DISTINCT machine_ref FROM workout_sets WHERE exercise_name IN (%s)'
                    % ','.join('?' * len(names)), names)}
            except sqlite3.Error:       # no logged history to read
                used = set()
    except sqlite3.Error:
        return []
    found, stacks = [], set()
    rx = flow_adapter._script('rx-calc')
    # The owner taps the station: only one recorded as single rules itself out.
    fits = {m['ulid']: m for m, _ in
            machine_choices.candidates(exercise, ranked, unstated_lines=True)}
    for row, _ in ranked:
        machine = fits.get(row['ulid'])
        if not machine:
            if row['ulid'] not in used:
                continue
            machine = dict(row, label=machine_choices.label(row))
        lattice = machine_capture.stated_lattice(db, machine['ulid'], rx)
        if (not lattice and machine.get('provisional')
                and machine.get('machine_kind') == 'cable_station'):
            continue
        name, spec = machine['label'], ''
        # "<generic word> 5-75kg" says nothing about which machine it is.
        bare = re.fullmatch(r'(?:머신|케이블|machine|cable)?\s*([\d.]+\s*-\s*[\d.]+\s*(?:kg|lb)?)',
                            name, re.I)
        if bare:
            kind = machine_choices.kind(machine)
            if kind:
                name, spec = machine_choices.kind_name(kind), bare[1]
            elif machine['ulid'] not in used:       # a used one keeps its stored name
                continue
        if lattice:
            stack = (name, spec, tuple(load_space._lattice_points(lattice) or ()),
                     load_space._lattice_step(lattice))
            if stack in stacks:
                continue
            stacks.add(stack)
        found.append((machine['ulid'], name, spec))
    names = [name for _, name, _ in found]
    return [(ulid, '%s %s' % (name, spec) if spec and names.count(name) > 1 else name)
            for ulid, name, spec in found]


def reconcile(db, apply=False):
    """Reconcile legacy links/kinds without coalescing physical identities.

    A kind is inferred only if all linked movements have one common explicit
    capability. Mixed/unknown histories stay open for owner identification.
    """
    import sqlite3
    import movement_semantics
    result = []
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        for row in conn.execute('SELECT * FROM ax_machine ORDER BY ulid').fetchall():
            m = view(db, row, conn)
            links = m['linked_exercises']
            choices = [set(movement_semantics.get(ex).get('machine_compatibility') or [])
                       for ex in links]
            possible = set.intersection(*choices) if choices and all(choices) else set()
            known = m['machine_kind']
            if known and any(not movement_semantics.compatible(ex, known) for ex in links):
                status, kind = 'conflicting_links', None
            elif known:
                status, kind = 'known', known
            elif len(possible) == 1:
                status, kind = 'inferred', next(iter(possible))
            else:
                status, kind = 'needs_identification', None
            if apply and kind:
                for ex in links:
                    link(db, m['ulid'], ex, kind)
            result.append(dict(ulid=m['ulid'], registered_label=m['registered_label'],
                machine_kind=kind, linked_exercises=links, status=status,
                applied=bool(apply and kind and links)))
    return result


# ---------------------------------------------------------------------------
# Standing per-gym exercise -> machine link (owner 2026-11-01, item 4b; owner quote in
# docs/reports/2026-11-01-crud-machine). One row per (gym, exercise): the machine this
# lift is done on AT THAT GYM. A photo/pick registration writes it
# (machine_capture.pick); every surface that asks "which machine" reads it
# through machine_capture.session_machine (basis 'gym_link'), so the set rows,
# the entry ask, rx-calc's confirmed grid and the swap carry all snap to the
# same stack.
#
# KIT CONTRACT (open item, kit-side): when the kit's training_axis exposes
#   gym_link_get(conn, gym, exercise)            -> (machine_ulid, source) | None
#   gym_link_set(conn, gym, exercise, machine, source)  (upsert; refuses an
#                                                 inactive machine)
#   gym_link_delete(conn, gym, exercise)         -> bool
#   gym_link_list(conn, gym=None)                -> [(gym, exercise, machine, source)]
# those are used and this pack file is not written. Until then the link is
# pack metadata beside the machine metadata above (same state root), keyed by
# the DB's real path -- never a kit table faked here.
# ---------------------------------------------------------------------------

def _links_path(db):
    root = (os.environ.get('LIFEKIT_HEALTH_STATE_DIR')
            or Path(__file__).resolve().parents[2] / 'files' / 'program')
    key = hashlib.sha256(os.path.realpath(db).encode()).hexdigest()
    return Path(root) / '.equipment-registry' / ('gym-links-' + key + '.json')


def _kit(db, verb):
    try:
        import machine_capture
        ta = machine_capture.kit_axis(db)
    except Exception:  # noqa: BLE001
        return None
    return getattr(ta, verb, None) if ta is not None else None


def _links_read(db):
    try:
        value = json.loads(_links_path(db).read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _links_write(db, data):
    path = _links_path(db)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True))
    os.replace(tmp, path)


def _machine_row(db, ulid):
    import sqlite3
    try:
        with sqlite3.connect(db) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute('SELECT * FROM ax_machine WHERE ulid=?', (ulid,)).fetchone()
            return dict(row) if row else None
    except sqlite3.Error:
        return None


def link_get(db, gym, exercise):
    """{'gym','exercise','machine','source'} for the standing link, or None.
    A link to a machine that is no longer active is not served (it is a
    cleanup candidate instead)."""
    if gym in (None, '') or not exercise:
        return None
    gym = str(gym)
    fn = _kit(db, 'gym_link_get')
    if fn is not None:
        import sqlite3
        with sqlite3.connect(db) as conn:
            hit = fn(conn, gym, exercise)
        rec = dict(machine=hit[0], source=hit[1]) if hit else None
    else:
        rec = (_links_read(db).get(gym) or {}).get(exercise)
    if not rec or not rec.get('machine'):
        return None
    row = _machine_row(db, rec['machine'])
    if not row or row.get('status') != 'active':
        return None
    return dict(gym=gym, exercise=exercise, machine=rec['machine'],
                source=rec.get('source') or 'pick')


def link_set(db, gym, exercise, machine, source='pick'):
    """Create or update the standing link (U = set again). Refuses a missing
    or inactive machine; never merges machines."""
    if gym in (None, '') or not exercise or not machine:
        raise ValueError('gym, exercise and machine are required')
    row = _machine_row(db, machine)
    if not row or row.get('status') != 'active':
        raise ValueError('no active machine %s' % machine)
    gym = str(gym)
    fn = _kit(db, 'gym_link_set')
    if fn is not None:
        import sqlite3
        with sqlite3.connect(db) as conn:
            fn(conn, gym, exercise, machine, source)
            conn.commit()
    else:
        data = _links_read(db)
        data.setdefault(gym, {})[exercise] = dict(machine=machine, source=source)
        _links_write(db, data)
    return dict(gym=gym, exercise=exercise, machine=machine, source=source)


def link_delete(db, gym, exercise):
    gym = str(gym)
    fn = _kit(db, 'gym_link_delete')
    if fn is not None:
        import sqlite3
        with sqlite3.connect(db) as conn:
            ok = bool(fn(conn, gym, exercise))
            conn.commit()
        return ok
    data = _links_read(db)
    if exercise not in (data.get(gym) or {}):
        return False
    del data[gym][exercise]
    if not data[gym]:
        del data[gym]
    _links_write(db, data)
    return True


def link_list(db, gym=None):
    """Every stored link (active or not -- a reader that wants only servable
    links uses link_get), sorted by gym then exercise."""
    fn = _kit(db, 'gym_link_list')
    if fn is not None:
        import sqlite3
        with sqlite3.connect(db) as conn:
            rows = [dict(gym=str(g), exercise=e, machine=m, source=s)
                    for g, e, m, s in fn(conn, None if gym is None else str(gym))]
    else:
        rows = [dict(gym=g, exercise=e, machine=r.get('machine'), source=r.get('source'))
                for g, ex in _links_read(db).items() for e, r in ex.items()]
    if gym is not None:
        rows = [r for r in rows if r['gym'] == str(gym)]
    return sorted(rows, key=lambda r: (r['gym'], r['exercise']))


def set_kind(db, ulid, kind):
    """U for the machine's kind alone (pack metadata). Same validation as link()."""
    import machine_choices
    if kind not in machine_choices.copy()['kinds']:
        raise ValueError('unknown equipment kind')
    rec = read(db, ulid)
    rec.update(ulid=ulid, machine_kind=kind)
    path = _path(db, ulid)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(rec, ensure_ascii=False))
    os.replace(tmp, path)
    return rec


# ---------------------------------------------------------------------------
# Cleanup candidates (item 4c): PRESENTED, never executed on read.
# cleanup_proposal() is the dry half; cleanup_apply(token) is the confirmed
# half and refuses any token that is not the CURRENT proposal's (so an
# owner's yes only ever applies exactly what was shown). Pack-side actions
# (pack links) apply here; kit-side actions (ax_exercise.machine_ref, history
# re-pointing, archiving a duplicate) apply only through the kit verbs
#   exercise_machine_unlink(conn, exercise, machine)
#   machine_merge(conn, duplicate, keeper)   (re-point + archive duplicate)
# and are otherwise returned as 'pending_kit' -- never faked here.
# ---------------------------------------------------------------------------

def _norm_label(label):
    return ''.join(str(label or '').lower().split())


def cleanup_proposal(db):
    import sqlite3
    archived, dups = [], []
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        machines = {r['ulid']: dict(r) for r in conn.execute('SELECT * FROM ax_machine')}
        try:
            ex_rows = conn.execute(
                'SELECT DISTINCT exercise_name, machine_ref FROM ax_exercise '
                'WHERE machine_ref IS NOT NULL ORDER BY exercise_name, machine_ref').fetchall()
        except sqlite3.Error:
            ex_rows = []
        try:
            used = dict(conn.execute(
                'SELECT machine_ref, COUNT(*) FROM workout_sets '
                'WHERE machine_ref IS NOT NULL GROUP BY machine_ref').fetchall())
        except sqlite3.Error:
            used = {}
    def _dead(u):
        m = machines.get(u)
        return None if m and m.get('status') == 'active' else (m.get('status') if m else 'missing')
    for name, ref in ex_rows:
        st = _dead(ref)
        if st:
            archived.append(dict(side='kit', action='unlink', exercise=name, machine=ref,
                                 machine_label=(machines.get(ref) or {}).get('label'),
                                 machine_status=st))
    for rec in link_list(db):
        st = _dead(rec['machine'])
        if st:
            archived.append(dict(side='pack', action='unlink_gym_link', gym=rec['gym'],
                                 exercise=rec['exercise'], machine=rec['machine'],
                                 machine_label=(machines.get(rec['machine']) or {}).get('label'),
                                 machine_status=st))
    groups = {}
    for u, m in machines.items():
        if m.get('status') != 'active':
            continue
        groups.setdefault(('label', m.get('gym_id'), _norm_label(m.get('label'))), []).append(u)
        try:
            pts = sorted(set(float(x) for x in json.loads(m.get('available_plates') or '[]')))
        except (TypeError, ValueError):
            pts = []
        kind = read(db, u).get('machine_kind')
        if len(pts) > 1 and kind:
            groups.setdefault(('stack', m.get('gym_id'), kind, tuple(pts)), []).append(u)
    seen, merged = set(), set()
    for key, members in sorted(groups.items(), key=lambda kv: str(kv[0])):
        members = sorted(set(members))
        if len(members) < 2 or tuple(members) in seen:
            continue
        seen.add(tuple(members))
        keeper = sorted(members, key=lambda u: (-used.get(u, 0),
                                                str(machines[u].get('created_at') or ''), u))[0]
        for u in members:
            if u == keeper or u in merged:
                continue
            merged.add(u)
            dups.append(dict(side='kit', action='merge_into', machine=u, keeper=keeper,
                             basis=key[0], gym=machines[u].get('gym_id'),
                             machine_label=machines[u].get('label'),
                             keeper_label=machines[keeper].get('label'),
                             logged_sets=used.get(u, 0), keeper_logged_sets=used.get(keeper, 0)))
            for rec in link_list(db):
                if rec['machine'] == u:
                    dups.append(dict(side='pack', action='repoint_gym_link', gym=rec['gym'],
                                     exercise=rec['exercise'], machine=u, keeper=keeper))
    items = archived + dups
    token = hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False,
                                      default=str).encode()).hexdigest()[:16]
    return dict(token=token, archived_links=archived, duplicate_machines=dups,
                counts=dict(archived_links=len(archived),
                            duplicate_machines=len([d for d in dups if d['action'] == 'merge_into'])),
                applied=False)


def cleanup_apply(db, token):
    """Apply exactly the proposal whose token the owner confirmed."""
    prop = cleanup_proposal(db)
    if not token or token != prop['token']:
        raise ValueError('stale or missing cleanup token (current %s): show the '
                         'proposal again and confirm it' % prop['token'])
    import sqlite3
    results = []
    unlink = _kit(db, 'exercise_machine_unlink')
    merge = _kit(db, 'machine_merge')
    for item in prop['archived_links'] + prop['duplicate_machines']:
        out = dict(item)
        if item['action'] == 'unlink_gym_link':
            out['result'] = 'applied' if link_delete(db, item['gym'], item['exercise']) else 'gone'
        elif item['action'] == 'repoint_gym_link':
            data = _links_read(db)
            rec = (data.get(str(item['gym'])) or {}).get(item['exercise'])
            if rec and _kit(db, 'gym_link_set') is None:
                rec['machine'] = item['keeper']
                _links_write(db, data)
                out['result'] = 'applied'
            elif rec:
                link_set(db, item['gym'], item['exercise'], item['keeper'], rec.get('source') or 'pick')
                out['result'] = 'applied'
            else:
                out['result'] = 'gone'
        else:
            fn = unlink if item['action'] == 'unlink' else merge
            if fn is None:
                out['result'] = 'pending_kit'
            else:
                with sqlite3.connect(db) as conn:
                    if item['action'] == 'unlink':
                        fn(conn, item['exercise'], item['machine'])
                    else:
                        fn(conn, item['machine'], item['keeper'])
                    conn.commit()
                out['result'] = 'applied'
        results.append(out)
    return dict(token=token, applied=True, results=results)


def equipment_facts(db, gym, equipment):
    """Measured gym resource attributes, in the existing equipment registry.

    Free bars have no ax_machine row. Reuse the registry's metadata storage;
    never create a fictitious stack or put the support bench in load math.
    """
    if gym is None:
        return {}
    return read(db, 'gym:%s:equipment:%s' % (gym, equipment))


def record_equipment(db, gym, equipment, base, step):
    import math
    if gym is None or equipment not in ('barbell', 'ez_bar', 'trap_bar', 't_bar', 'smith_machine'):
        raise ValueError('gym and a bar equipment entity are required')
    base, step = float(base), float(step)
    if not math.isfinite(base) or not math.isfinite(step) or base < 0 or step <= 0:
        raise ValueError('invalid equipment lattice')
    token = 'gym:%s:equipment:%s' % (gym, equipment)
    rec = dict(equipment_facts(db, gym, equipment), equipment=equipment,
               gym=str(gym), lattice_base=base, lattice_step=step, source='owner')
    rec['loading_method'] = 'plate_loaded'
    rec.pop('bar_load_unknown', None)
    rec.pop('load_anchor', None)
    path = _path(db, token)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(rec, ensure_ascii=False))
    os.replace(tmp, path)
    return rec


def bar_lattice(db, sid, name, equipment, slot=None):
    import machine_capture
    gym = machine_capture.session_gym(db, sid)
    if gym is None:
        gym = (slot or {}).get('bar_gym')
    if bar_loading(db, gym, equipment, slot=slot) == 'fixed':
        rec = equipment_facts(db, gym, equipment)
        points = rec.get('lattice', {}).get('points') or _bar_history(db, gym, sid, equipment)
        return dict(type='points', points=points, observed=not bool(rec.get('lattice')))
    # A guided-bar machine's measured resource is already an ax_machine at this gym.
    if equipment == 'smith_machine':
        hit = machine_capture.session_machine(db, sid, name)
        row = _machine_row(db, hit[0]) if hit else None
        if row and (gym is not None and str(row.get('gym_id')) == str(gym)):
            if row.get('lattice_base') is not None and row.get('lattice_step'):
                return dict(type='standard', base=row['lattice_base'], step=row['lattice_step'], machine=hit[0])
    rec = equipment_facts(db, gym, equipment)
    if rec.get('bar_load_unknown'):
        anchor = rec.get('load_anchor')
        if anchor is None:
            return dict(type='points', points=[], anchor_only=True)
        return dict(type='standard', base=anchor, step=2.5, anchor_only=True)
    if rec.get('lattice_base') is not None:
        return dict(type='standard', base=rec['lattice_base'], step=rec['lattice_step'])
    method, bar = gym_default_bar(equipment, rec)
    if method == 'plate_loaded':
        import light_load
        small = min(float(k) for k in light_load.RULES['gym_default']['plates_kg'])
        return dict(type='standard', base=bar, step=2 * small, gym_default=True)
    return None


def note_bar_weight_asked(db, gym, equipment):
    """One question per gym resource, persisted beside its measured facts."""
    token = 'gym:%s:equipment:%s' % (gym, equipment)
    rec = dict(equipment_facts(db, gym, equipment), bar_weight_asked=True)
    path = _path(db, token)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(rec, ensure_ascii=False))
    os.replace(tmp, path)


BAR_KINDS = ('plate_loaded', 'fixed')
FREE_BARS = ('barbell', 'ez_bar')


def bar_loading(db, gym, equipment, slot=None):
    """Explicit execution, then this gym's resource; never a class guess."""
    if equipment not in FREE_BARS:
        return None
    method = (slot or {}).get('loading_method')
    if method in BAR_KINDS:
        return method
    rec = equipment_facts(db, gym, equipment)
    return (rec.get('loading_method') or ('plate_loaded' if rec.get('lattice_base') is not None else None)
            or gym_default_bar(equipment, rec)[0])


def gym_default_bar(equipment, rec=None):
    """(loading method, bar kg) the gym default assumes for a free bar, from
    light_load_rules.json gym_default (owner 2026-11-17 09:34: a power rack
    implies a 20 kg power bar). (None, None) once the user said the gym lacks
    it (equipment fact absent) or for any bar the default does not cover."""
    import light_load
    default = light_load.RULES['gym_default']
    if (equipment not in default.get('assumed_present', ()) or (rec or {}).get('absent')
            or equipment not in FREE_BARS):
        return None, None
    return default.get('bar_loading'), float(default['bar_kg'])


def _write(db, token, rec):
    path = _path(db, token)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(rec, ensure_ascii=False))
    os.replace(tmp, path)


def presence_key(key):
    """Canonical equipment key for a stated presence (rules data aliases), else
    the key itself (an exercise code such as leg_press)."""
    import light_load
    key = str(key or '').strip()
    return light_load.RULES['gym_default'].get('equipment_aliases', {}).get(key, key)


def set_presence(db, gym, key, present):
    """Record that this gym lacks (present=False) or has again (present=True) a
    piece of equipment, beside its other measured facts (owner 2026-11-17 09:34:
    whatever the user says the gym lacks is removed from then on). Absence is a
    stated fact only; saying it exists again restores the default."""
    if gym is None or type(present) is not bool:
        raise ValueError('gym and a boolean presence are required')
    key = presence_key(key)
    if not key:
        raise ValueError('equipment key required')
    rec = dict(equipment_facts(db, gym, key), equipment=key, gym=str(gym))
    if present:
        rec.pop('absent', None)
    else:
        rec.update(absent=True, source='owner')
    _write(db, 'gym:%s:equipment:%s' % (gym, key), rec)
    index = read(db, 'gym:%s:absent-index' % gym)
    keys = set(index.get('absent') or [])
    keys = keys - {key} if present else keys | {key}
    _write(db, 'gym:%s:absent-index' % gym, dict(gym=str(gym), absent=sorted(keys)))
    return rec


def absent_keys(db, gym):
    """The equipment keys the user said this gym lacks."""
    if gym is None or not db:
        return set()
    return set(read(db, 'gym:%s:absent-index' % gym).get('absent') or [])


def unavailable(db, gym, name, equipment=None):
    """True when the user said this gym lacks this lift's equipment: the lift
    itself, its implement kind (barbell/cable/machine), or plate-loaded
    machines as a class."""
    absent = absent_keys(db, gym)
    if not absent:
        return False
    import exercise_catalog
    equipment = equipment or (exercise_catalog.CATALOG.get(name) or {}).get('equipment')
    plate = exercise_catalog.plate_loaded_machine(name)
    return bool(name in absent or equipment in absent
                or (equipment in ('machine', 'selectorized') or plate) and 'machine' in absent
                or plate and 'plate_loaded_machine' in absent)


def absent_implement_kinds(db, gym):
    """Catalog implement kinds removed wholesale (for equipment-class filters)."""
    absent = absent_keys(db, gym)
    out = set(absent & {'barbell', 'cable', 'machine'})
    if 'barbell' in out:
        out |= {'rack'}
    if 'machine' in out:
        out |= {'selectorized'}
    return out


def record_bar(db, gym, equipment, *, loading_method=None, points=None, asked=None, sid=None):
    """Bar attributes and rack points live beside the existing measured bar grid."""
    import math
    if gym is None or equipment not in FREE_BARS:
        raise ValueError('gym and a free bar are required')
    rec = dict(equipment_facts(db, gym, equipment), equipment=equipment, gym=str(gym))
    if loading_method is not None:
        if loading_method not in BAR_KINDS:
            raise ValueError('invalid bar loading method')
        rec.update(loading_method=loading_method, source='owner')
    if points is not None:
        points = sorted(set(float(x) for x in points))
        if not points or any(not math.isfinite(x) or x <= 0 for x in points):
            raise ValueError('invalid fixed bar numbers')
        rec['lattice'] = dict(type='points', points=points)
    if asked:
        rec[asked] = True
    if sid is not None:
        rec['sessions'] = sorted(set(rec.get('sessions') or []) | {int(sid)})
    path = _path(db, 'gym:%s:equipment:%s' % (gym, equipment))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(rec, ensure_ascii=False))
    os.replace(tmp, path)
    return rec


def _bar_history(db, gym, sid, equipment):
    """Observed rack rungs, restricted to sessions with evidence of this gym.

    Old kits lack workouts.place_id. Their current session has the stated
    program gym; previously bound sessions are retained in the same registry.
    Unlocated historical sessions cannot silently populate another gym's rack.
    """
    import sqlite3
    from exercise_identity import resolve
    sessions = set(equipment_facts(db, gym, equipment).get('sessions') or [])
    if sid is not None:
        sessions.add(int(sid))
    with sqlite3.connect(db) as conn:
        if 'place_id' in {r[1] for r in conn.execute('PRAGMA table_info(workouts)')}:
            sessions.update(r[0] for r in conn.execute('SELECT id FROM workouts WHERE CAST(place_id AS TEXT)=?', (str(gym),)))
        columns = {r[1] for r in conn.execute('PRAGMA table_info(workout_sets)')}
        active = " AND row_status='logged'" if 'row_status' in columns else ''
        rows = conn.execute('SELECT session_id, exercise_name, weight_kg FROM workout_sets WHERE weight_kg>0' + active).fetchall()
    return sorted({float(kg) for session, name, kg in rows
                   if session in sessions and resolve(name).get('equipment') == equipment})


def record_bar_load(db, sid, name, equipment, kg, slot=None):
    """A reported total is an anchor/rung, never evidence of the bar's mass."""
    import machine_capture
    import math
    gym = machine_capture.session_gym(db, sid)
    if gym is None:
        gym = (slot or {}).get('bar_gym')
    if gym is None or equipment not in FREE_BARS or not math.isfinite(kg) or kg <= 0:
        return
    rec = equipment_facts(db, gym, equipment)
    method = bar_loading(db, gym, equipment, slot=slot)
    if method == 'fixed':
        points = set((rec.get('lattice') or {}).get('points') or _bar_history(db, gym, sid, equipment))
        return record_bar(db, gym, equipment, loading_method='fixed', points=points | {kg}, sid=sid)
    if rec.get('bar_load_unknown') and rec.get('load_anchor') is None:
        rec['load_anchor'] = kg
        path = _path(db, 'gym:%s:equipment:%s' % (gym, equipment))
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(rec, ensure_ascii=False))
        os.replace(tmp, path)
    return rec
