"""Gym-scoped rack inventory. Facts are interpreted by the agent, never here.

The kit owns the equipment row and points (machine-register / machine-upd).
The existing equipment metadata retains evidence because ax_machine has no
source field. No unscoped venue JSON is imported into a gym's inventory.
"""
import datetime
import fcntl
import json
import math
import os
import sqlite3

LABEL = 'dumbbell_rack'


def points(values):
    out = sorted(set(float(v) for v in values))
    if not out or any(not math.isfinite(v) or v <= 0 for v in out):
        raise ValueError('positive rack weights required')
    return out


def find(db, gym):
    if not db or gym is None:
        return None
    import machine_capture as MC
    ta = MC.kit_axis(db)
    if ta is None:
        return None
    with sqlite3.connect(db) as conn:
        rows = ta.machine_list(conn, gym=str(gym))
    import equipment_registry as ER
    racks = [dict(m) for m, _ in rows if m['label'] == LABEL
             or ER.read(db, m['ulid']).get('machine_kind') == LABEL]
    if len(racks) > 1:
        raise ValueError('ambiguous dumbbell rack')
    return racks[0] if racks else None


def lattice(db, sid=None, gym=None):
    import machine_capture as MC
    row = find(db, gym if gym is not None else MC.session_gym(db, sid))
    if row is None or not json.loads(row['available_plates'] or '[]'):
        return None
    return dict(type='points', points=points(json.loads(row['available_plates'])),
                machine=row['ulid'], equipment='dumbbell')


def record(db, sid, fact, owner_words, day=None):
    """Serialize the shared gym inventory across independently locked sessions."""
    import machine_capture as MC
    import equipment_registry as ER
    gym = MC.session_gym(db, sid)
    if gym is None:
        raise ValueError('stated gym required')
    path = ER._path(db, LABEL + ':' + str(gym)).with_suffix('.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _record(db, sid, fact, owner_words, day)


def _record(db, sid, fact, owner_words, day=None):
    """Explicit complete photo inventory or missing/available delta, via kit verbs."""
    import implement
    import machine_capture as MC
    import equipment_registry as ER
    gym = MC.session_gym(db, sid)
    if gym is None:
        raise ValueError('stated gym required')
    if not str(owner_words or '').strip():
        raise ValueError('owner evidence required')
    day = str(day or datetime.date.today().isoformat())
    datetime.date.fromisoformat(day)
    if fact.get('points') is not None:
        if fact.get('confirmed') is not True:
            raise ValueError('rack photo confirmation required')
        inventory = points(fact['points'])
        missing, available = [], []
    else:
        missing = points(fact['missing']) if fact.get('missing') else []
        available = points(fact['available']) if fact.get('available') else []
        if fact.get('used_kg') is not None:
            available = points(available + [fact['used_kg']])
        if not (missing or available) or set(missing) & set(available):
            raise ValueError('nonconflicting rack facts required')
        lat = lattice(db, sid)
        current = lat['points'] if lat else implement.DUMBBELL_DEFAULT_POINTS
        inventory = points((set(current) - set(missing)) | set(available))
    row = find(db, gym)
    if row is None:
        ta = MC.kit_axis(db)
        if ta is None:
            raise RuntimeError('kit machine verbs unavailable')
        with sqlite3.connect(db) as conn:
            _, ulid = ta.machine_register(conn, MC._owning_agent(), MC._new_ulid,
                                         LABEL, gym=str(gym))
    else:
        ulid = row['ulid']
    MC.set_plates(db, ulid, inventory)
    path = ER._path(db, ulid)
    rec = ER.read(db, ulid)
    rec.update(ulid=ulid, machine_kind=LABEL)
    evidence = dict(source='owner_photo' if fact.get('points') is not None else 'owner_words',
                    owner_words=str(owner_words), date=day, missing=missing,
                    available=available, points=inventory)
    if not rec.get('evidence') or rec['evidence'][-1] != evidence:
        rec.setdefault('evidence', []).append(evidence)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(rec, ensure_ascii=False))
    os.replace(tmp, path)
    return dict(type='points', points=inventory, machine=ulid, equipment='dumbbell')


def apply(st, fact, owner_words, day=None):
    """Refresh future prescriptions at this gym; performed sets stay observations."""
    import load_space
    lat = record(st['env']['db'], st['sid'], fact, owner_words, day)
    import flow_adapter as A
    rx = A._script('rx-calc')
    pts = lat['points']
    def snap(value):
        import load_space
        return load_space.snap_to_lattice(value, lat)

    for name, ent in st['plan'].items():
        if ent.get('kind') != 'dumbbell':
            continue
        ent['lattice'] = dict(lat)
        st['facts']['gaps'][name] = [g for g in st['facts']['gaps'].get(name, []) if g not in pts]
        if ent.get('kg'):
            ent['kg'] = snap(ent['kg'])
        completed = sum(r['kind'] == 'warmup' for r in st['logs'].get(name, []))
        for row in (ent.get('warmups') or [])[completed:]:
            row['kg'] = snap(row['kg'])
        for key, target in (ent.get('targets') or {}).items():
            ent['targets'][key] = [snap(target[0]), target[1]]
        if name in st['facts']['weights']:
            st['facts']['weights'][name] = snap(st['facts']['weights'][name])
        ov = ent.get('projection_override') or {}
        if ov.get('weight_kg'):
            ov['weight_kg'] = snap(ov['weight_kg'])
            ent['external_weight'] = ov['weight_kg']
            A._script('set-arm').write_override(st['sid'], name, ov)
    for selection in (st.get('pending'), st.get('selected_load'), st.get('set_choice')):
        name = (selection or {}).get('lift') or st.get('lift')
        if selection and (st['plan'].get(name) or {}).get('kind') == 'dumbbell':
            for key in ('kg', 'next_kg', 'heavier'):
                if selection.get(key):
                    selection[key] = load_space.snap_to_lattice(selection[key], lat)
    return lat
