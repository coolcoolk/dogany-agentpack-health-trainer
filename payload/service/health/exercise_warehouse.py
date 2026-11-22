"""Read-only exact-name adapter for the knowledge warehouse exercise library.

The warehouse owns the records; this pack bundles an unmodified snapshot.
The adapter reads that snapshot without seeding the instance catalog.
A miss, ambiguous alias, or unsupported shape is left for agent resolution.
"""
import json
import os
import copy
from functools import lru_cache
from pathlib import Path
import unicodedata


def library_path():
    explicit = os.environ.get('HEALTH_EXERCISE_LIBRARY')
    if explicit:
        return Path(explicit)
    warehouse = os.environ.get('DOGANY_KNOWLEDGE_DIR')
    if warehouse:
        return Path(warehouse) / 'modules/exercise/library/exercises.json'
    root = Path(__file__).resolve().parents[2]
    # The installer delivers the declared warehouse under knowledge/kimwog/.
    paths = [root / 'knowledge/kimwog/exercise/library/exercises.json']
    # Repository siblings, including a dispatched linked worktree. Installed
    # instances use the bundled snapshot unless an explicit override is set.
    repo = root.parent if root.name == 'payload' else root
    gitfile = repo / '.git'
    if gitfile.is_file():
        value = gitfile.read_text().strip()
        if value.startswith('gitdir: '):
            gitdir = (repo / value[8:]).resolve()
            if gitdir.parent.name == 'worktrees':
                repo = gitdir.parents[2]
    paths.append(repo.parent / 'dogany-knowledge/modules/exercise/library/exercises.json')
    return next((path for path in paths if path.is_file()), paths[0])


def normalize(value):
    # Same exact-alias semantics as warehouse tools/exercise_library.py.
    return ''.join(c for c in unicodedata.normalize('NFKC', value).casefold()
                   if c.isalnum())


def prep_benefits(custom=None):
    """Read scores beside the resolved library, with a private user overlay.

    The pack never writes either file. Missing snapshots preserve the legacy
    candidate order; malformed overlays are refused instead of overriding a
    verified score. Caution facts stay in the kit, never in this file.
    """
    return copy.deepcopy(_prep_state(custom))


def _prep_state(custom=None):
    paths = (library_path().with_name('prep-benefits.json'),
             Path(custom) if custom else custom_library_path(), library_path())
    stamps = []
    for path in paths:
        try:
            stamp = path.stat()
            stamps.append((stamp.st_mtime_ns, stamp.st_size))
        except FileNotFoundError:
            stamps.append(None)
    return _cached_prep(paths, tuple(stamps))


def prep_equipment(code):
    return _prep_state()['drills'].get(code, {}).get('equipment')


def prep_notes():
    return copy.deepcopy(_prep_state().get('notes', []))


@lru_cache(maxsize=4)
def _cached_prep(paths, stamps):
    path, custom, library = paths
    try:
        stamp = path.stat()
    except FileNotFoundError:
        return dict(drills={}, notes=[])
    data = copy.deepcopy(_library(path, stamp.st_mtime_ns, stamp.st_size))
    if data.get('schema_version') != 1 or not isinstance(data.get('drills'), dict):
        raise ValueError('unsupported warehouse prep benefits')
    data['notes'] = []
    if not custom.is_file():
        return data
    envelope = json.loads(custom.read_text(encoding='utf-8'))
    local = envelope.get('prep_benefits') or {}
    if envelope.get('schema_version') != 1 or local.get('schema_version', 1) != 1:
        raise ValueError('unsupported custom exercise library')
    stamp = library.stat()
    verified_sources = _library(library, stamp.st_mtime_ns, stamp.st_size)['sources']
    sources = envelope.get('sources') or {}
    if any(key in verified_sources and value != verified_sources[key]
           for key, value in sources.items()):
        raise ValueError('custom source redefines a verified source')
    rows = local.get('drills') or {}
    if not isinstance(rows, dict) or set(rows) & set(data['drills']):
        raise ValueError('custom benefit codes collide with verified codes or are invalid')
    for code, row in rows.items():
        if (not isinstance(row, dict) or row.get('origin') != 'user_custom'
                or not all(k in row for k in ('role', 'equipment', 'sites', 'patterns', 'areas', 'library_id'))):
            raise ValueError('custom benefits require origin=user_custom')
        for axis in ('sites', 'patterns'):
            for key, claim in row.get(axis, {}).items():
                if (key not in data[axis] or type(claim.get('score')) is not int
                        or claim['score'] != 1 or not claim.get('basis')
                        or not claim.get('sources') or not claim.get('tie')
                        or any(sources.get(source, {}).get('type') != 'user_observation'
                               for source in claim.get('sources', []))
                        or claim.get('grade') not in ('A', 'B', 'C', 'D', 'E')):
                    raise ValueError('invalid custom benefit claim: ' + code)
    known = set(data['drills']) | set(rows) | set(data.get('gaps_only', []))
    notes = local.get('notes') or []
    for note in notes:
        if (not isinstance(note, dict) or note.get('drill') not in known
                or note.get('stance') not in ('prefer', 'avoid', 'note')
                or (note.get('site') is not None and note['site'] not in data['sites'])
                or not isinstance(note.get('text'), str) or not note['text'].strip()):
            raise ValueError('invalid custom prep note')
    data['drills'].update(rows)
    data['notes'] = notes
    return data


def custom_library_path():
    explicit = os.environ.get('HEALTH_EXERCISE_CUSTOM')
    if explicit:
        return Path(explicit)
    return Path(__file__).resolve().parents[2] / 'data/exercise-library/custom.json'


def localized(values, locale=None):
    """Warehouse copy in the user's locale, falling back to Korean."""
    if locale is None:
        from ui_labels import lang
        locale = lang()
    if not isinstance(values, dict):
        return None
    value = values.get(locale) or values.get('ko')
    return value if isinstance(value, str) and value.strip() else None


def prep_catalog_gaps(locale=None):
    """Report missing prescription copy; never infer it from a drill name."""
    benefits = prep_benefits()
    if not benefits.get('catalog', {}).get('new_codes'):
        return {}
    path = library_path()
    stamp = path.stat()
    rows = {r['id']: r for r in _library(path, stamp.st_mtime_ns, stamp.st_size)['exercises']}
    gaps = {}
    for code in benefits.get('catalog', {}).get('new_codes', []):
        row = rows.get(code, {})
        missing = [field for field in ('dose', 'cue')
                   if not localized(row.get(field), locale)]
        if missing:
            gaps[code] = missing
    return gaps


def lookup(name):
    return _read(name,require_loading=True)


def catalog_entry(name, locale=None):
    """Read identity metadata without choosing an unrecorded machine kind.

    A catalog can explicitly offer plates and stack. That does not erase
    its name, anatomy or repetition class; registration still requires the
    actual mechanism through lookup().
    """
    return _read(name,require_loading=False,locale=locale)


def _read(name, require_loading, locale=None):
    path = library_path()
    try:
        stamp = path.stat()
        found = copy.deepcopy(_lookup(str(name),path,stamp.st_mtime_ns,stamp.st_size,require_loading))
        if found:
            # ko/en remain registration names; display is only card copy.
            names = dict(ko=found['ko'], en=found['en'])
            if locale is None:
                from ui_labels import lang
                locale = lang()
            display = found.pop('display', {})
            found['display'] = (display.get(locale) or names.get(locale)
                                or display.get('ko') or names['ko'])
            for field in ('dose', 'cue', 'fault'):
                if field in found:
                    found[field] = localized(found[field], locale)
        return found
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # An absent or incompatible library must not disable agent knowledge.
        return None


@lru_cache(maxsize=4)
def _library(path, mtime, size):
    return json.loads(path.read_text(encoding='utf-8'))


@lru_cache(maxsize=2048)
def _lookup(name, path, mtime, size, require_loading):
    return _shape(_library(path,mtime,size),name,path,require_loading=require_loading)


def _shape(data, name, path, require_loading=True):
    if data.get('schema_version') != 1:
        return None
    key = normalize(name)
    rows = data.get('exercises', [])
    exact = [r for r in rows if normalize(r['id']) == key]
    hits = exact or [r for r in rows if key in {
        normalize(n) for n in [*r['names'].values(),
                               *r.get('display', {}).values(), *r['aliases']]}]
    if len(hits) != 1:
        return None
    row = hits[0]
    kit, gear = row['kit'], row['equipment']
    if kit['status'] != 'active' or row['laterality'] not in ('bilateral', 'unilateral', 'diagonal', 'alternating'):
        return None
    from exercise_catalog import EQUIPMENT
    equipment = gear['kind']
    if equipment not in EQUIPMENT:
        equipment = {'machine': 'machine', 'cable': 'cable',
                     'bodyweight': 'bodyweight'}.get(kit['load_type'])
    if not equipment:
        return None
    loading = gear['loading']
    method = ('cable' if kit['load_type'] == 'cable' else
              'plate_loaded' if loading == ['plates'] else
              'stack' if loading == ['stack'] else None)
    if require_loading and kit['load_type'] in ('machine', 'cable') and not method:
        return None
    movement = row.get('movement_grip') or {}
    shaped = dict(code=row['id'], ko=row['names']['ko'], en=row['names']['en'],
        aliases=list(dict.fromkeys([row['names']['en'], *row['aliases'],
                                    *row.get('display', {}).values()])),
        equipment=equipment, equipment_label=row['names']['ko'],
        movement=movement.get('movement') or row['pattern'], pattern=row['pattern'],
        muscles={m['muscle']: m['role'] for m in row['muscles']},
        laterality=row['laterality'], load_type=kit['load_type'],
        rep_class=kit['movement'], fatigue=row['fatigue']['cost'],
        subregions=([(r['subregion'],r['weight'],r['grade']) for r in row['subregions']]
                    if 'subregions' in row else None),
        stabilizers=row.get('stabilizes'),
        knowledge_source=dict(library=str(path), id=row['id'], grade=row['grade'],
            basis=row['basis'], sources={s: data['sources'][s] for s in row['sources']}),
        cues=[])
    for field in ('display', 'dose', 'cue', 'fault'):
        if field in row:
            shaped[field] = row[field]
    if method:
        shaped['loading_method'] = method
    stations = [s for s in gear.get('required', []) if s.endswith('_bench')]
    if len(stations) == 1:
        shaped['support_station'] = stations[0]
    if row.get('posture'):
        shaped['posture'] = row['posture']
    for field in ('measure', 'tempo', 'hold_sec'):
        if kit.get(field) is not None:
            shaped[field] = kit[field]
    return shaped
