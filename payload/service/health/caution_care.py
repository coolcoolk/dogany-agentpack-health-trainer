"""Site-scoped care mode, severity and recency from typed facts.

The mode vocabulary and intensity tables live in compose_rank_rules.json.
Missing severity opens one merged ask; history missing time gets one narrow
follow-up. The table documents inferred care policies separately from the
user's explicit modes and clinical sources separately from product choices.
"""
import copy
import os
import sys

import compose_rank
import caution_sites as CS

UNKNOWN = 'unknown'

# The warehouse sits beside the service in both layouts: the pack repo
# (payload/service/health -> payload/knowledge/kimwog) and the installed
# instance (<root>/service/health -> <root>/knowledge/kimwog, pack_install.sh).
KIMWOG = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      '..', '..', 'knowledge', 'kimwog')
_LADDER = {}


def rules():
    return compose_rank.shared_rules()['caution_care']


def ladder_path():
    return os.path.join(os.environ.get('DOGANY_KIMWOG_DIR') or KIMWOG, 'items',
                        rules()['ladder_item'] + '.md')


def _kimwog():
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.dirname(ladder_path())), 'tools', 'kimwog.py')
    spec = importlib.util.spec_from_file_location('caution_kimwog_reader', path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def ladder():
    """{level: rung} from the installed caution ladder (kimwog 056
    decision_ladder), read once per file version. The reader returns
    site_weight as a string; it is cast here. A missing item raises: the
    split never runs on a guessed ladder."""
    path = ladder_path()
    stamp = (path, os.stat(path).st_mtime_ns)
    if _LADDER.get('stamp') != stamp:
        fm, _body = _kimwog().read_frontmatter(path)
        rungs = {}
        for n, r in enumerate(fm['decision_ladder']):
            rungs[r['level']] = dict(r, order=n, site_weight=int(r['site_weight']),
                                     exclude_grades=list(r.get('exclude_grades') or []))
        _LADDER.update(stamp=stamp, rungs=rungs,
                       tissues=[t['tissue'] for t in fm.get('tissue_modifiers') or ()])
    return _LADDER


def modes():
    return list(rules()['modes'])


PROFILE_FIELDS = ('care', 'severity', 'recency', 'tissue', 'red_flag', 'load_pain_picture')


def profile(value=None, site=None):
    """Validate facts interpreted by the agent, never infer them from prose."""
    site = CS.canonical(site)
    value = {} if value is None else value
    if not isinstance(value, dict) or set(value) - set(PROFILE_FIELDS):
        raise ValueError('care profile must contain only typed profile fields')
    out = dict(care=[], severity=None, recency=None, tissue=None,
               red_flag=False, load_pain_picture=None)
    out.update(value)
    if (not isinstance(out['care'], list)
            or any(m not in modes() for m in out['care'])):
        raise ValueError('invalid care modes')
    if out['severity'] not in (None, UNKNOWN, 'mild', 'history', 'current'):
        raise ValueError('invalid severity')
    if out['recency'] not in (None, UNKNOWN, 'recent', 'old'):
        raise ValueError('invalid recency')
    if type(out['red_flag']) is not bool:
        raise ValueError('red_flag must be boolean')
    tissues = set(rules()['tissue_cues']) | set(rules().get('load_pain_site_tissues', {}))
    if out['tissue'] is not None and out['tissue'] not in tissues:
        raise ValueError('invalid tissue')
    if out['load_pain_picture'] is not None and out['load_pain_picture'] not in rules().get('load_pain_site_tissues', {}):
        raise ValueError('invalid load pain picture')
    picture = out['load_pain_picture']
    if picture and site is not None and site not in rules()['load_pain_site_tissues'][picture]['sites']:
        raise ValueError('load pain picture is not valid for this site')
    if out['severity'] != 'history':
        out['recency'] = None
    return out


def recorded(db, key, query=None):
    """Structured care facts written through the kit config writer by interpret."""
    import contextlib
    import json
    import sqlite3
    if not db:
        return profile()
    try:
        row = None
        for stored in CS.key_variants(key):
            if query is not None:
                rows = query(db, 'SELECT value FROM config WHERE key=?', ('health_care.' + stored,))
                row = rows[0] if rows else None
            else:
                with contextlib.closing(sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True)) as conn:
                    row = conn.execute('SELECT value FROM config WHERE key=?', ('health_care.' + stored,)).fetchone()
            if row:
                break
        from ui_labels import parse_site_key
        site, _side = parse_site_key(key)
        return profile(json.loads(row[0]), site) if row else profile()
    except (sqlite3.Error, ValueError, TypeError):
        return profile()


def recorded_drills(db, key, query=None):
    import contextlib
    import json
    import sqlite3
    import movement_catalog
    if not db:
        return []
    try:
        def read(sql, args):
            if query is not None:
                rows = query(db, sql, args)
                return rows[0] if rows else None
            with contextlib.closing(sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True)) as conn:
                return conn.execute(sql, args).fetchone()
        row = next((row for stored in CS.key_variants(key)
                    if (row := read('SELECT value FROM config WHERE key=?',
                                    ('health_drills.' + stored,)))), None)
        if row:
            drills = json.loads(row[0])
        else:
            row = next((row for stored in CS.key_variants(key)
                        if (row := read("SELECT care FROM ledger_constraint WHERE key=? AND class='safety' AND status='active' ORDER BY id DESC LIMIT 1", (stored,)))), None)
            drills = [it.get('drill') for it in json.loads(row[0] or '[]')] if row else []
        return [d for d in drills if d in movement_catalog.MOVEMENTS] if isinstance(drills,list) else []
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        return []


def facts_for(site_modes, care_facts):
    """{fact: factor} a site's modes score in the split (split_model
    care_facts): the largest factor any of its modes gives; an empty or
    unknown mode list scores as `unknown`."""
    out = {}
    for m in (site_modes or [UNKNOWN]):
        for fact, f in (care_facts.get(m) or {}).items():
            out[fact] = max(out.get(fact, 0), f)
    return out


def level_of(profile):
    """The ladder rung (kimwog 056) the profile stands on. Present pain is
    two rungs: a familiar ache at a tendon or the plantar fascia (tissue from
    the agent's typed assessment, never from the site), or the knee's patellofemoral /
    named-OA joint pain (load_pain_site_tissues), stays loadable; any other or
    unnamed tissue, or a red flag, closes the site pending triage."""
    severity = profile.get('severity') or UNKNOWN
    if severity == 'history':
        return 'history-' + (profile.get('recency') or UNKNOWN)
    if severity == 'current':
        if profile.get('red_flag'):
            return 'red-flag'
        if profile.get('tissue') in rules()['load_pain_tissues']:
            return 'current-load-pain'
        if profile.get('tissue') and profile.get('load_pain_picture') == profile['tissue']:
            return 'current-load-pain'
        return 'current-other'
    return severity


_INTENSITY = []
_INTENSITY_AT = [0.0]


def intensity_view(profile):
    """intensity() for READ-ONLY hot paths: the shared row, found by profile
    equality in a short list. The ladder file is re-stat'ed at most every
    0.5 s, but a different ladder PATH (DOGANY_KIMWOG_DIR) always misses.
    Callers must not mutate the row."""
    import time
    path = ladder_path()
    now = time.monotonic()
    if _INTENSITY and (_INTENSITY[0][2][0] != path or now - _INTENSITY_AT[0] > 0.5):
        stamp = (path, os.stat(path).st_mtime_ns)
        if _INTENSITY[0][2] != stamp:
            del _INTENSITY[:]
        _INTENSITY_AT[0] = now
    for snap, row, _stamp in _INTENSITY:
        if snap == profile:
            return row
    row = _intensity(profile)
    if len(_INTENSITY) >= 16:
        del _INTENSITY[:]
    _INTENSITY.append((copy.deepcopy(profile), row, (path, os.stat(path).st_mtime_ns)))
    _INTENSITY_AT[0] = now
    return row


def intensity(profile):
    return copy.deepcopy(intensity_view(profile))


def _intensity(profile):
    """The rung's row: factor / prep / blocked grades / spread / route from
    the installed ladder item; substitutions and the care override from the
    rules table (product rows). Factors are score weights, never kilograms.
    `strengthen`: a rung that weighs the site and keeps prep adds the site's
    targeted strengthening (056 note 'add, don't only subtract'); mild stays
    prep only."""
    key = level_of(profile)
    product = rules()['intensity'][key]
    rung = ladder()['rungs'].get(key)
    row = dict(product, level=key)
    if rung:
        row.update(factor=rung['site_weight'], prep=bool(rung['prep']),
                   blocked_grades=rung['exclude_grades'],
                   spread=bool(rung['spread_load']), exposure=rung['exposure_days'],
                   triage=str(rung['route']).startswith('pain-triage'),
                   pain_limit=str(rung['route']).startswith('pain-monitoring'),
                   basis_grade=rung['basis_grade'])
    row.setdefault('spread', False)
    row.setdefault('pain_limit', False)
    row['strengthen'] = bool(row['prep'] and row['factor'] and not row['triage'])
    severity = profile.get('severity') or UNKNOWN
    suggested = rules()['suggested_modes']
    care = list(profile.get('care') or suggested.get(key) or suggested[severity])
    # spread before cut (056 note 3): the site's heavy days are kept apart
    # (fatigue scores back-to-back days); its exposure days are not cut
    if row['spread'] and 'fatigue' not in care:
        care = [m for m in care if m != UNKNOWN] + ['fatigue']
    row['care'] = list(row.get('care_override', care))
    return row


def scored_facts(profile, care_facts):
    row = intensity(profile)
    return {k: v * row['factor'] for k, v in facts_for(row['care'], care_facts).items()
            if row['factor']}
