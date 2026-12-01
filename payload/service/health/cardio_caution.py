"""Day-of cardio decisions from the local warehouse and current safety facts.

Program preferences are never edited here. A dated receipt, shared by sessions
on that date, holds the question and the user's answer. 055/057 and 056 triage
remain in force; an E-record changes modality preference, not pain clearance.
"""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import sqlite3

import caution_care as CC
import movement_catalog as MC
import post_blocks as PB
import caution_sites as CS

PLACEMENT = 'exercise/cut-cardio-placement-rule-063'
KNEE = 'exercise/knee-pain-symptom-guided-loading-057'
LOWER = {'knee', 'ankle', 'achilles', 'plantar', 'foot', 'calf', 'hip'}
LOADED = {'stepmill', 'incline_walk', 'run'}


def warehouse():
    return Path(os.environ.get('DOGANY_KIMWOG_DIR') or CC.KIMWOG)


def tolerance_records():
    """Read active instance E-records, not a pack constant or old memories.

    The optional cardio_tolerance block makes a prose conclusion routable;
    evidence_links keeps the connection to the graded placement rule explicit.
    """
    reader = CC._kimwog()
    records = []
    for path in reader.iter_item_files(str(warehouse())):
        if Path(path).parent.name != 'e':
            continue
        fm, _ = reader.read_frontmatter(path)
        routing = fm.get('cardio_tolerance') or {}
        if not isinstance(routing, dict):
            continue
        if (fm.get('status') == 'active' and fm.get('domain') == 'exercise'
                and str(fm.get('id', '')).startswith('e/exercise/')
                and fm.get('claim') and fm.get('date')
                and PLACEMENT in (fm.get('evidence_links') or [])
                and routing.get('caution_day') == 'ask_user'):
            records.append(dict(id=fm['id'], date=fm['date'], claim=fm['claim'],
                                path=path, routing=routing))
    return sorted(records, key=lambda r: (r['date'], r['id']))


def session_day(db, sid):
    with contextlib.closing(sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True)) as c:
        row = c.execute('SELECT date FROM workouts WHERE id=?', (int(sid),)).fetchone()
    if not row:
        raise ValueError('cardio caution needs the session date')
    return str(row[0])[:10]


def caution_items(db, program, sid):
    """Re-read current kit profiles; also consume today's flow pain checks."""
    from ui_labels import parse_site_key
    items = {}
    for it in CS.items(PB.plan_state(program).get('safety_items')):
        key = CS.key(it['site'], it.get('side'))
        items[key] = dict(it)
    with contextlib.closing(sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True)) as c:
        # Minimal legacy fixtures may not have the constraint ledger.
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='ledger_constraint'").fetchone():
            for key, in c.execute("SELECT key FROM ledger_constraint WHERE class='safety' AND status='active'"):
                site, side = parse_site_key(key)
                if site:
                    it = items.setdefault(CS.key(site, side), dict(site=site, side=side))
                    it['constraint_key'] = key
        for it in items.values():
            key = CS.record_key(it)
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='config'").fetchone():
                row = next((row for stored in CS.key_variants(key)
                            if (row := c.execute('SELECT value FROM config WHERE key=?',
                                                ('health_care.' + stored,)).fetchone())), None)
                if row:
                    it.update(json.loads(row[0]))
    import session_flow as F
    flow = F.load(sid) or {}
    for site in (flow.get('facts') or {}).get('pain') or []:
        site = CS.canonical(site)
        key = 'injury_' + site
        # A fresh pain report is not a historical mild profile. Keep the typed
        # tissue assessment when available, so 056 can retain loadable pain.
        matching = [v for v in items.values() if v.get('site') == site]
        if not matching:
            matching = [dict(site=site)]
            items[key] = matching[0]
        for it in matching:
            it['severity'] = 'current'
    return list(items.values())


def context(db, program, sid, pick):
    if pick not in MC.CARDIO_CATALOG:
        return None
    flagged = []
    for it in caution_items(db, program, sid):
        if it.get('site') not in LOWER:
            continue
        row = CC.intensity(CC.profile({k: it[k] for k in CC.PROFILE_FIELDS if k in it}, it['site']))
        if (row['level'] not in ('mild', 'history-old') or row.get('triage')
                or 'avoid' in row['care']):
            flagged.append(dict(site=it['site'], level=row['level'], triage=bool(row.get('triage'))))
    if not flagged:
        return None
    records = tolerance_records()
    if not records and pick not in LOADED and not any(r['triage'] for r in flagged):
        return None
    reader = CC._kimwog()
    placement, _ = reader.read_frontmatter(str(warehouse() / 'items' / (PLACEMENT.replace('/', '-') + '.md')))
    knee, _ = reader.read_frontmatter(str(warehouse() / 'items' / (KNEE.replace('/', '-') + '.md')))
    # With no local conclusion, retain 063's general alternatives as guidance,
    # with no automatically selected or recommended default.
    general = next(r for r in placement['placement_rules'] if r['rule'] == 'caution-site-mode')
    return dict(day=session_day(db, sid), sites=flagged, e_records=records,
                basis=PLACEMENT, general_guidance=general['do'] if not records else None,
                knee_pain_monitoring=knee['knee_pain_monitoring'],
                tendon_basis='exercise/tendon-fascia-load-management-055',
                triage=any(r['triage'] for r in flagged))


def question(minutes):
    """Verbatim approved modality question, without a timing/dose preamble."""
    import flow_adapter
    text = flow_adapter._script('program-plan').T('cardio_ask_agreed', minutes=minutes, reason='', where='')
    return text.split('. ', 1)[1]


def receipt_path(day):
    # Only an actual ISO date may form a filename.
    import datetime
    day = datetime.date.fromisoformat(day).isoformat()
    return Path(PB.state_dir()) / '.cardio-day' / (day + '.json')


@contextlib.contextmanager
def day_lock(day):
    path = receipt_path(day)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def read(day):
    try:
        return json.loads(receipt_path(day).read_text())
    except FileNotFoundError:
        return {}


def write(day, record):
    path = receipt_path(day)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2))
    tmp.replace(path)


def answer(db, program, sid, pick):
    day = session_day(db, sid)
    if pick not in MC.CARDIO_CATALOG:
        raise ValueError('unknown cardio pick')
    with day_lock(day):
        record = read(day)
        if not record.get('asked'):
            raise ValueError('no day-of cardio question pending')
        if record.get('pick'):
            return record  # a replay cannot change the day's answered choice
        record.update(pick=pick, answered_session=int(sid))
        write(day, record)
        return record
