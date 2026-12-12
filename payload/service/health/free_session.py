"""Session-local prescriptions for off-plan workouts; never edits consult data."""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import sys
from pathlib import Path
import sqlite3

CODE = "자유"
# session_type.code of a makeup session. The extra-session recover lineup
# (AHLT-139) is RECORDED under it: it shares the session-local prescription
# mechanics of a free session, never its tag.
SUPPLEMENT = "\ubcf4\ucda9"
# rx-calc defaults: three working sets, 6-10 reps, factored rest (no override).
# G19's compound-freeweight safety floor is 2 even without an owner card.
DEFAULT_SETS = 3
DEFAULT_REPS = [6, 10]
DEFAULT_RIR_FLOOR = 2
# The owner's region words -> the ranked regions (also what the header names).
REGION_ALIASES = {'shoulder': 'shoulders', '어깨': 'shoulders', '가슴': 'chest',
                  '삼두': 'triceps', 'arms': 'arms', '팔': 'arms', '등': 'back',
                  '하체': 'legs', '복근': 'core', 'abs': 'core', '코어': 'core'}
HERE = Path(__file__).resolve().parent


def module(filename):
    loader = importlib.machinery.SourceFileLoader('free_' + filename.replace('-', '_'), str(HERE / filename))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    loader.exec_module(mod)
    return mod


def is_free(db, sid):
    if sid is None:
        return False
    try:
        with sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True) as cx:
            row = cx.execute('SELECT st.code FROM workouts w JOIN session_type st '
                             'ON st.id=w.session_type_id WHERE w.id=?', (sid,)).fetchone()
        return bool(row and row[0] == CODE)
    except sqlite3.Error:
        return False


def is_recover(db, sid):
    """A makeup-tagged row carrying its own recover prescription."""
    if sid is None:
        return False
    try:
        with sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True) as cx:
            row = cx.execute('SELECT st.code FROM workouts w JOIN session_type st '
                             'ON st.id=w.session_type_id WHERE w.id=?', (sid,)).fetchone()
        if not row or row[0] != SUPPLEMENT:
            return False
        data = json.loads(path_for(db, sid).read_text())
        from session_state import matches
        return data.get('extra_purpose') == 'recover' and matches(data, db, sid)
    except (sqlite3.Error, OSError, ValueError):
        return False


def is_local(db, sid):
    """The session is served from its own prescription file, not program.yaml."""
    return is_free(db, sid) or is_recover(db, sid)


def code_of(data):
    """The day key of a session-local prescription (= its row's tag)."""
    return (data.get('rotation') or [CODE])[0]


def path_for(db, sid):
    root = Path(os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or HERE.parent.parent / 'files/program')
    key = hashlib.sha256(os.path.realpath(db).encode()).hexdigest()[:16]
    return root / '.free-sessions' / ('%s-%s.json' % (key, int(sid)))


def effective_path(program, db, sid):
    from session_state import matches
    if not is_local(db, sid):
        from session_day_trim import effective_path as planned_path
        return planned_path(program, db, sid)
    path = path_for(db, sid)
    if not path.exists() or not matches(json.loads(path.read_text()), db, sid):
        raise ValueError('Free session prescription missing: %s' % path)
    return str(path)


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    os.replace(tmp, path)


def context(db, venue=None):
    plan = module('program-plan')
    # A fresh in-memory context: no load/save of the paused consult state.
    cx = plan.Ctx.__new__(plan.Ctx)
    cx.db = db
    cx._facts = cx._mmap = cx._holds = None
    venue = venue or plan.venue_record(db)[0]
    if not venue:
        raise ValueError('운동할 장소와 쓸 수 있는 기구를 알려 주세요.')
    cx.st = {'place': {'venue': venue}, 'structure': {'rotation': [CODE]},
             'safety_items': [{'site': site, 'side': side} for site, side, _ in plan.safety_rows(db)]}
    return plan, cx


def _norm(text):
    return ''.join(str(text or '').split()).lower()


# A bare gym lift name (the clean) whose only catalog rows are implement-
# qualified siblings (the one-arm kettlebell clean): in a gym the bare name is
# the barbell lift. Rehearsal S2 (2026-10-11): the near-miss branch answered
# "ask the owner which one" with the kettlebell clean as the only candidate, so
# a bare clean was never registered (all 3 runs). Words / id prefixes that only name the implement:
IMPLEMENT_WORDS_KO = ('\ubc14\ubca8', '\ucf00\ud2c0\ubca8', '\ub364\ubca8',
                      '\uc6d0\uc554', '\uc2f1\uae00\uc554', '\ud55c\ud314')
IMPLEMENT_PREFIXES = ('barbell_', 'kettlebell_', 'dumbbell_', 'one_arm_',
                      'single_arm_')
BARBELL_KO = '\ubc14\ubca8'


class NeedsRegister(ValueError):
    """An owner-named bare lift with no barbell row: register `spec`."""

    def __init__(self, raw, spec):
        self.raw, self.spec = raw, spec
        super().__init__(
            'NOT_IN_CATALOG %s -- the bare gym lift is the barbell one and is not '
            'catalogued yet. Run EXACTLY: session-open --free --register "%s" '
            '(or exercise-enter <sid> %s mid-session: it registers it). Never '
            'tell the owner it cannot be recorded.' % (raw, spec, raw))


def _base_id(name):
    changed = True
    while changed:
        changed = False
        for pre in IMPLEMENT_PREFIXES:
            if name.startswith(pre):
                name, changed = name[len(pre):], True
    return name


def bare_lift(raw, shown, catalog):
    """('name', catalog id) | ('register', spec) | None for an owner's bare
    lift name: every catalog row whose display is <implement words> + the
    name shares ONE base id -> its barbell row when catalogued, else the
    spec registering barbell_<base> modelled on the sibling."""
    words = str(raw or '').split()
    if not words or any(w in IMPLEMENT_WORDS_KO for w in words):
        return None
    want = _norm(raw)
    if not want or want.isascii():
        return None
    hits = {}
    for name, disp in shown.items():
        d = _norm(disp)
        if not d.endswith(want) or d == want:
            continue
        prefix = str(disp).split()
        tail = len(words)
        if len(prefix) <= tail or [_norm(w) for w in prefix[-tail:]] != [_norm(w) for w in words]:
            continue
        if all(w in IMPLEMENT_WORDS_KO for w in prefix[:-tail]):
            hits[name] = _base_id(name)
    if len(set(hits.values())) != 1:
        return None
    base = next(iter(hits.values()))
    target = 'barbell_' + base
    if target in catalog:
        return ('name', target)
    like = sorted(hits)[0]
    return ('register', '%s=%s@barbell:%s %s' % (target, like, BARBELL_KO,
                                                 ' '.join(words)))


def ensure_names(db, kit_life, names, dry_run=False):
    """Owner-named lifts -> catalog ids, registering a bare gym lift's
    barbell row (bare_lift) through the kit's exercise-add in this same call.
    Prints the REGISTERED line; any other name passes through unchanged
    (choices() resolves / refuses it)."""
    try:
        with sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True) as c:
            catalog = {r[0] for r in c.execute('SELECT exercise_name FROM ax_exercise')}
    except sqlite3.Error:
        return list(names)
    out = []
    for raw in names:
        try:
            out.append(resolve_name(raw, catalog))
        except NeedsRegister as need:
            name = parse_register(need.spec)[0]
            if dry_run or not kit_life:
                print('DRYRUN register=%s' % need.spec)
            else:
                print(register_lift(db, kit_life, need.spec))
                print('REGISTERED_FROM owner_word=%s as=%s -- the owner\'s bare "%s" '
                      'is the barbell lift; if they meant another implement, '
                      'exercise-enter that one instead' % (raw, name, raw))
            out.append(name)
        except ValueError:
            out.append(raw)
    return out


def resolve_name(raw, catalog):
    """An owner/agent-given lift name -> its catalog name.

    Rehearsal S2 (2026-10-10): `--exercises <Korean deadlift name>` failed on the
    display name, and a run then GUESSED a catalog id (registering a duplicate
    barbell_deadlift aliased to sumo). A catalog name passes through; a display
    name (the registered display, else the Korean name) resolves when exactly
    one catalog lift carries it; more than one is an error that lists the
    candidates; a near miss lists the close ones. Never a guess."""
    if raw in catalog:
        return raw
    from ui_labels import exercise_ko
    want = _norm(raw)
    shown = {}
    for name in catalog:
        disp = registered_display(name) or exercise_ko(name)
        if disp and disp != exercise_ko(None):
            shown[name] = disp
    exact = sorted(n for n, d in shown.items() if _norm(d) == want or _norm(n) == want)
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise ValueError('AMBIGUOUS_NAME %s -- several catalog lifts carry this name: %s. '
                         'Ask the owner which one; never pick a catalog id yourself.'
                         % (raw, ', '.join('%s(%s)' % (n, shown[n]) for n in exact)))
    bare = bare_lift(raw, shown, catalog)
    if bare is not None and bare[0] == 'name':
        return bare[1]
    if bare is not None:
        raise NeedsRegister(raw, bare[1])
    near = sorted(n for n, d in shown.items()
                  if want and (want in _norm(d) or _norm(d) in want))
    if near:
        raise ValueError('NOT_IN_CATALOG %s -- no lift is named exactly that. Close catalog '
                         'lifts: %s. Ask the owner which one they mean (pass its catalog name); '
                         'never guess a catalog id or register a duplicate.'
                         % (raw, ', '.join('%s(%s)' % (n, shown[n]) for n in near[:8])))
    return raw


def _remember_registration(db, name, like, equipment, display):
    """Retain the declared model's metadata for new and pre-update lifts."""
    import exercise_catalog as catalog
    import exercise_warehouse
    model = dict(exercise_warehouse.catalog_entry(like) or {})
    model.update(catalog.CATALOG.get(like) or catalog.CLOSE_GAPS.get(like) or
                 catalog.cached_identity(like) or {})
    record = {key: model[key] for key in ('movement', 'pattern', 'muscles',
              'subregions', 'fatigue', 'rep_class') if key in model}
    record.update(catalog.kit_identity(db, name) or {})
    record.update(code=name, ko=record.get('ko') or display,
                  equipment=record.get('equipment') or equipment, source='registered')
    record.setdefault('knowledge_source', dict(model=like, registration='free-session --register'))
    if record.get('ko'):
        cache = catalog._read_cache_copy()
        if cache.get(name) != record:
            cache[name] = record
            catalog._write_cache(cache)


def choices(db, regions=(), names=(), venue=None):
    import compose_rank
    # Older /update installations already have these explicit model bindings,
    # but predate the complete catalog cache. Rehydrate their missing metadata
    # without re-registering or changing the kit's stored exercise facts.
    try:
        registered = json.loads(names_path().read_text())
    except (OSError, ValueError):
        registered = {}
    for name, record in registered.items():
        if record.get('like'):
            _remember_registration(db, name, record['like'],
                                   record.get('equipment'), record.get('display'))
    plan, cx = context(db, venue)
    pool = plan.candidates(cx)
    # Both the explicit lift lane and proposals use compose's caution filter.
    allowed = {c['name']: c for c in pool if not plan.loads_caution_area(cx, c['name'])}
    if names:
        known = {c['name'] for c in pool}
        names = [resolve_name(n, known | set(cx.facts())) for n in names]
        for name in names:
            if name not in known and name not in cx.facts():
                raise ValueError(
                    'NOT_IN_CATALOG %s -- register it in this same call: '
                    'session-open --free --register %s=<catalogued sibling>@<implement>:<display> '
                    '(e.g. barbell_clean=kettlebell_clean@barbell:<owner-facing name>). Never tell the '
                    'owner it cannot be recorded.' % (name, name))
            if name not in allowed:
                raise ValueError('Unavailable or caution-loaded exercise: ' + name)
        return [compose_rank.enrich(allowed[n]) for n in dict.fromkeys(names)]
    asked = list(dict.fromkeys(REGION_ALIASES.get(r, r) for r in regions))
    if {'full_body', '전신'} & set(asked):
        asked = ['legs', 'chest', 'back', 'shoulders', 'core']
    wanted = set(asked)
    if not wanted:
        return []
    ranked = compose_rank.for_context(cx, list(allowed.values()), vars(plan))
    selected = {}
    mapping = dict(plan.MUSCLE_REGION)
    for slot in ranked['sessions'][CODE]:
        for c in slot['shortlist']:
            muscles = set(c['primary'])
            if wanted & (muscles | {mapping.get(m) for m in muscles}):
                selected[c['name']] = c
    ordered = sorted(selected.values(), key=lambda c: (-c['score'], c['name']))
    # Every asked region gets a lift before any gets its second one: a plain
    # top-5 could fill a full-body (or arms + abs) session from one region.
    queues = [[c for c in ordered
               if r in set(c['primary']) | {mapping.get(m) for m in c['primary']}]
              for r in asked]
    out = []
    while len(out) < 5 and any(queues):
        for queue in queues:
            while queue and queue[0] in out:
                queue.pop(0)
            if queue and len(out) < 5:
                out.append(queue.pop(0))
    return out + [c for c in ordered if c not in out][:5 - len(out)]


# ---------------------------------------------------------------------------
# an owner-named lift that is not in the catalog (owner 2026-10-10 12:19:
# The agent answered that the barbell clean "is not in the list, so it cannot be
# recorded or prescribed"). Never refused:
# it is registered in the same turn through the kit's own exercise-add verb
# (movement / load_type / measure / pattern + muscle map, so fatigue and
# volume accounting work), modelled on a catalogued sibling, with the
# implement the owner named. Spec: NAME=LIKE[@EQUIPMENT][:DISPLAY], e.g.
# barbell_clean=kettlebell_clean@barbell:<owner-facing name>.
# ---------------------------------------------------------------------------
FREEWEIGHT_EQUIPMENT = ('barbell', 'dumbbell', 'kettlebell', 'ez_bar', 'trap_bar',
                        'smith_machine')


def names_path():
    root = Path(os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or HERE.parent.parent / 'files/program')
    return root / '.registered-exercises.json'


def registered_display(name):
    try:
        return (json.loads(names_path().read_text()).get(name) or {}).get('display')
    except (OSError, ValueError, AttributeError):
        return None


def parse_register(spec):
    import re
    m = re.match(r'^([a-z0-9_]+)=([a-z0-9_]+)(?:@([a-z_]+))?(?::(.+))?$', spec.strip())
    if not m:
        raise ValueError('register spec is NAME=LIKE[@EQUIPMENT][:DISPLAY]: %r' % spec)
    return m.group(1), m.group(2), m.group(3), (m.group(4) or '').strip() or None


def register_lift(db, kit_life, spec):
    """Register one uncatalogued lift through `kit_life.sh exercise-add`.
    Returns the machine line; an already-catalogued name is a no-op."""
    import subprocess
    name, like, equipment, display = parse_register(spec)
    with sqlite3.connect('file:%s?mode=ro' % os.path.abspath(db), uri=True) as c:
        if c.execute('SELECT 1 FROM ax_exercise WHERE exercise_name=?', (name,)).fetchone():
            return 'REGISTERED %s existing=yes' % name
        base = c.execute('SELECT movement, measure, load_type FROM ax_exercise '
                         'WHERE exercise_name=?', (like,)).fetchone()
        if base is None:
            raise ValueError('register: the model lift %s is not in the catalog' % like)
        pattern = c.execute('SELECT pattern FROM exercise_pattern WHERE exercise_name=?',
                            (like,)).fetchone()
        muscles = c.execute('SELECT muscle, role FROM exercise_muscle_map '
                            'WHERE exercise_name=?', (like,)).fetchall()
        grip = c.execute('SELECT movement, equipment, grip FROM exercise_movement_grip '
                         'WHERE exercise_name=?', (like,)).fetchone()
        cost = c.execute('SELECT cost FROM exercise_fatigue_cost WHERE exercise_name=?',
                         (like,)).fetchone()
    movement, measure, load_type = base
    if equipment in FREEWEIGHT_EQUIPMENT:
        load_type = 'freeweight'
    if load_type in ('machine', 'cable'):
        raise ValueError('register: a machine/cable lift names its machine '
                         '(machine-register first)')
    if not muscles or not pattern:
        raise ValueError('register: %s has no muscle map / pattern to model on' % like)
    argv = [kit_life, 'exercise-add', '--name', name, '--movement', movement,
            '--measure', measure or 'reps', '--load-type', load_type,
            '--pattern', pattern[0], '--new-confirmed']
    for muscle, role in muscles:
        argv += ['--muscle', '%s:%s' % (muscle, role)]
    if cost:
        argv += ['--cost', cost[0]]
    r = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise ValueError('register: exercise-add refused %s: %s'
                         % (name, (r.stderr or r.stdout).strip()[-300:]))
    # The pack-owned facts row: which implement (candidates() filters the
    # venue's equipment on it) and the movement key the e1RM ratios read.
    with sqlite3.connect(db) as c:
        c.execute('INSERT OR REPLACE INTO exercise_movement_grip(exercise_name, movement, '
                  'equipment, grip) VALUES(?,?,?,?)',
                  (name, grip[0] if grip else movement, equipment or (grip[1] if grip else None),
                   grip[2] if grip else None))
    try:
        data = json.loads(names_path().read_text())
    except (OSError, ValueError):
        data = {}
    _remember_registration(db, name, like, equipment, display)
    data[name] = {'like': like, 'equipment': equipment, 'display': display}
    save(names_path(), data)
    return ('REGISTERED %s like=%s equipment=%s map=%s -- confirm in ONE line that '
            'the lift (%s) is now on record and is prescribed and recorded as usual, '
            'then prescribe and record it normally'
            % (name, like, equipment or '-', ','.join('%s:%s' % m for m in muscles),
               display or name))


def slot(db, candidate, number, sid=None):
    import compose_rank
    c = compose_rank.enrich(candidate)
    name = c['name']
    with sqlite3.connect(db) as cx:
        from session_history import actual_predicate, working_predicate, exact_variant_predicate
        eligible = working_predicate(cx,'ws') + ' AND ' + actual_predicate(cx,'ws') + ' AND ' + exact_variant_predicate(cx,name,'ws')
        row = cx.execute('SELECT ws.weight_kg FROM workout_sets ws JOIN workouts w '
                         'ON w.id=ws.session_id WHERE ws.exercise_name=? AND ' + eligible + ' '
                         'AND ws.weight_kg IS NOT NULL AND (? IS NULL OR w.id!=?) '
                         'ORDER BY w.date DESC,w.id DESC,ws.set_seq DESC LIMIT 1',
                         (name, sid, sid)).fetchone()
    from ui_labels import exercise_ko
    out = dict(slot=number, name=name, display=registered_display(name) or exercise_ko(name),
               sets=DEFAULT_SETS, rep_range=list(DEFAULT_REPS),
               weight_kg=row[0] if row else None, progression='double')
    if 'free_compound' in c['tags']:
        out['rir_floor'] = DEFAULT_RIR_FLOOR
    if fixed_implement(name):
        # owner 2026-10-10 13:58: kettlebell swing 12kg x 40 x 3. The bell is
        # the load and the reps are the dose: a high band, no calibration
        # ramp (a 40-rep set is not a "too light" warm-up rung).
        out['rep_range'] = list(FIXED_IMPLEMENT_REPS)
        out['fixed_implement'] = True
        out.pop('rir_floor', None)
    return out


# Reps band of a lift whose implement IS the load (compose_rank_rules
# muscle_credit: loaded == bodyweight > 0 -- swing, kettlebell clean, slams):
# owner-named in a free session it is dosed by reps, not by load.
FIXED_IMPLEMENT_REPS = (10, 40)


def fixed_implement(name):
    try:
        import compose_rank
        ex = (compose_rank.shared_rules().get('muscle_credit') or {}).get('exercises') or {}
        row = ex.get(name) or {}
        return bool(row) and row.get('loaded') == row.get('bodyweight') and (row.get('loaded') or 0) > 0
    except Exception:  # noqa: BLE001
        return False


def swap_slot(program, db, sid, old, new, ent, keep_old):
    """A swap in a free session: its file is the lineup every set table reads,
    so the substitute takes the old lift's place there. A lift with logged
    sets keeps its own row (it was performed)."""
    if not is_free(db, sid):
        return
    from session_day_trim import entry_slot
    path = effective_path(program, db, sid)
    data = json.loads(Path(path).read_text())
    slots = data['days'][CODE]['exercises']
    originals = {s['name']: s for s in slots}
    row = entry_slot(originals, new, ent)
    names = [s['name'] for s in slots]
    if new in names:
        slots[names.index(new)] = row
        if old != new and old in names and not keep_old:
            slots.remove(originals[old])
    elif old in names:
        at = names.index(old)
        slots[at + 1 if keep_old else at:at + 1] = [row]
    else:
        slots.append(row)
    from session_day_trim import number_slots
    number_slots(slots)
    # The ledger entry names the same place as the lineup row it just took.
    ent['slot'] = next(s['slot'] for s in slots if s['name'] == new)
    save(path, data)


def enter(program, db, sid, name):
    return enter_named(program, db, sid, name)[0]


def enter_named(program, db, sid, name, kit_life=None):
    """(effective program path, catalog name). A free session appends an
    owner-named lift (display name resolved; a bare gym lift's barbell row
    registered when kit_life is given)."""
    path = effective_path(program, db, sid)
    if not is_local(db, sid):
        return path, name
    data = json.loads(Path(path).read_text())
    if kit_life:
        name = ensure_names(db, kit_life, [name])[0]
    # Recheck active safety on every entry, including a previously chosen lift.
    candidate = choices(db, names=[name], venue=data.get('free_venue'))[0]
    name = candidate['name']
    slots = data['days'][code_of(data)]['exercises']
    if not any(s['name'] == name for s in slots):
        from session_day_trim import number_slots
        number_slots(slots)
        slots.append(slot(db, candidate, max((int(s['slot']) for s in slots), default=0) + 1,
                          sid))
        refresh_prep(data, db, data.get('_source') or program)
        save(path, data)
    return path, name


GYM_STANDARD_LOADED = ('machine', 'cable', 'dumbbell', 'barbell',
                       'kettlebell_or_dumbbell')


def owner_prep(program, load_yaml=None):
    """The owner's prep.yaml beside the program card ({} when absent)."""
    path = Path(program).parent / 'prep.yaml'
    if not path.is_file():
        return {}
    try:
        data = (load_yaml or module('rx-calc').load_yaml)(str(path))
    except Exception:  # noqa: BLE001 -- a bad edit degrades to the pack doses
        return {}
    return data if isinstance(data, dict) else {}


def _dose(plan, code, owned):
    """The day-item dose: the owner's own (first prep.yaml day that lists
    the drill), else the pack's first-plan dose -- prep_file_text's rule."""
    for day in (owned.get('days') or {}).values():
        for block in ('prep', 'cooldown'):
            for it in ((day or {}).get(block) or []) if isinstance(day, dict) else []:
                if isinstance(it, dict) and it.get('code') == code:
                    return {k: it[k] for k in ('target_reps', 'target_unit', 'hold_sec')
                            if it.get(k) is not None}
    import re
    dose = plan.MC.MOVEMENTS[code]['dose']
    number = int(re.search(r'\d+', dose).group())
    if '\ucd08' in dose:            # seconds
        return {'target_reps': 1, 'target_unit': 'hold_sets', 'hold_sec': number}
    return {'target_reps': number,
            'target_unit': 'per_side' if '\uc88c\uc6b0' in dose else 'reps'}  # per side


def prep_day(db, slots, venue=None, program=None):
    """{'prep': [...], 'cooldown': [...], 'drills': {...}} for a free session:
    the SAME composer the planned program's prep.yaml was written by
    (program-plan prep_for_lifts + compose_draft.cooldown_for_lifts), on
    today's lifts. Owner 2026-10-10: a free session gets the mat prep and the
    cooldown stretch a planned session gets.

      * every generated drill is session prep (phase mat_prep, no live_slot),
        while its zone still records where it is performed;
      * `drills` = catalog rows for codes the owner's prep.yaml lacks (the
        owner's own rows always win)."""
    names = [s['name'] for s in slots]
    if not names:
        return {'prep': [], 'cooldown': [], 'drills': {}}
    plan, cx = context(db, venue)
    import compose_draft
    owned = owner_prep(program) if program else {}
    gloss = owned.get('drills') if isinstance(owned.get('drills'), dict) else {}
    lifts = [{'name': n} for n in names]
    prep, drills = [], {}
    for code in plan.prep_for_lifts(cx, lifts):
        item = {'code': code}
        if plan.drill_class(code) in GYM_STANDARD_LOADED:
            item['zone'] = 'equipment'
        item.update(_dose(plan, code, owned))
        prep.append(item)
        drills[code] = code
    cooldown = []
    for code in compose_draft.cooldown_for_lifts(plan, cx, lifts):
        item = {'code': code}
        item.update(_dose(plan, code, owned))
        cooldown.append(item)
        drills[code] = code
    extra = {}
    for code in drills:
        if code in gloss or code not in plan.MC.MOVEMENTS:
            continue
        mv = plan.MC.MOVEMENTS[code]
        extra[code] = {'name': code, 'display': mv['ko'], 'zone': plan.drill_zone(code),
                       'howto': mv['how']}
        if mv['category'] == 'stretch':
            extra[code]['timing'] = 'cooldown'
    return {'prep': prep, 'cooldown': cooldown, 'drills': extra}


def refresh_prep(data, db, program):
    """Recompose the free day's prep for its current lineup (best-effort:
    a prep miss never blocks the session)."""
    try:
        data['prep_day'] = prep_day(db, data['days'][code_of(data)]['exercises'],
                                    data.get('free_venue'), program)
    except Exception as exc:  # noqa: BLE001
        print('WARN free prep unavailable (session unaffected): %s' % exc)
    data['_source'] = str(program)
    return data


def free_prep(program_path, load_yaml=None):
    """load_prep's view of a free-session file: the owner's prep.yaml with
    the free day composed in, or None when `program_path` is not one."""
    p = Path(program_path)
    if p.parent.name != '.free-sessions' or not p.is_file():
        return None
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    if isinstance(data.get('_session_prep'), dict):
        return data['_session_prep']
    pd = data.get('prep_day')
    if not isinstance(pd, dict):
        return None
    src = data.get('_source')
    owned = owner_prep(src, load_yaml) if src else {}
    out = dict(owned)
    drills = dict(pd.get('drills') or {})
    drills.update(owned.get('drills') or {})
    out['drills'] = drills
    days = dict(owned.get('days') or {})
    days[code_of(data)] = {'prep': pd.get('prep') or [], 'cooldown': pd.get('cooldown') or []}
    out['days'] = days
    return out


def register(db):
    """Insert registry DATA only; existing kit schema, no migration/retirement."""
    with sqlite3.connect(db) as cx:
        row = cx.execute('SELECT id FROM routine WHERE name=? AND status=?',
                         ('free-session', 'off-plan')).fetchone()
        rid = row[0] if row else cx.execute(
            'INSERT INTO routine(name,style,status,note) VALUES(?,?,?,?)',
            ('free-session', 'free', 'off-plan', 'Off-plan sessions; excluded from rotation')).lastrowid
        cx.execute('INSERT OR IGNORE INTO session_type(routine_id,code,display_name,sort,note) '
                   'VALUES(?,?,?,?,?)', (rid, CODE, CODE, 99, 'Off-plan session'))
        cx.execute('INSERT OR IGNORE INTO workout_types(category,subtype,sort) VALUES(?,?,?)',
                   ('근력', CODE, 99))
        return cx.execute('SELECT id FROM session_type WHERE routine_id=? AND code=?', (rid, CODE)).fetchone()[0]


def register_supplement(db):
    """The makeup session type + workout type (existing rows win)."""
    with sqlite3.connect(db) as cx:
        row = cx.execute('SELECT id FROM session_type WHERE code=? ORDER BY id DESC',
                         (SUPPLEMENT,)).fetchone()
    tid = module('rx-calc').resolve_session_type_id(db, SUPPLEMENT) if row else None
    if tid is not None:
        return tid
    register(db)
    with sqlite3.connect(db) as cx:
        rid = cx.execute('SELECT id FROM routine WHERE name=? AND status=?',
                         ('free-session', 'off-plan')).fetchone()[0]
        cx.execute('INSERT OR IGNORE INTO session_type(routine_id,code,display_name,sort) '
                   'VALUES(?,?,?,?)', (rid, SUPPLEMENT, SUPPLEMENT, 99))
        cx.execute('INSERT OR IGNORE INTO workout_types(category,subtype,sort) VALUES(?,?,?)',
                   ('\uadfc\ub825', SUPPLEMENT, 99))
        return cx.execute('SELECT id FROM session_type WHERE routine_id=? AND code=?',
                          (rid, SUPPLEMENT)).fetchone()[0]


def ensure_install():
    """The install-completion lane the planned path reaches through
    session-ensure.sh (taxonomy, program registry, set-keyboard flag). The
    free path never ran it, so a fresh state dir opened with keyboards OFF
    (2026-10-08, 2026-10-10). Best-effort: it never gates the open."""
    if os.environ.get('WARG_HEALTH_INSTALL_CHAIN'):
        return 'chained'
    script = HERE.parent.parent / 'routines' / 'bundle' / 'health-install-ensure.sh'
    if not os.access(str(script), os.X_OK):
        return 'absent'
    import subprocess
    env = dict(os.environ, WARG_HEALTH_INSTALL_CHAIN='1')
    try:
        r = subprocess.run([str(script), '--quiet'], capture_output=True,
                           text=True, timeout=60, env=env)
    except (OSError, subprocess.SubprocessError):
        return 'error'
    for line in r.stdout.splitlines():
        if (line.startswith(('KEYBOARD\t', 'TAXONOMY\t'))
                and '\tskipped' not in line):
            print('INSTALL_ENSURE ' + line.replace('\t', ' '))
    return 'ran'


def open_free(opener, args, db, program, date):
    for spec in getattr(args, 'register', None) or ():
        if args.dry_run:
            print('DRYRUN register=%s' % spec)
            continue
        print(register_lift(db, args.kit_life, spec))
    regions = [r.strip() for r in (args.regions or '').split(',') if r.strip()]
    names = [n.strip() for n in (args.exercises or '').split(',') if n.strip()]
    # The extra-session recover lineup (extra_session.py) arrives as finished
    # program slots; every other free open builds its slots from the catalog.
    prebuilt = getattr(args, 'recover_slots', None)
    picked = []
    if prebuilt:
        slots = [dict(s) for s in prebuilt]
    else:
        names = ensure_names(db, args.kit_life, names, dry_run=args.dry_run)
        picked = choices(db, regions, names, args.venue) if regions or names else []
        if regions and not picked:
            raise ValueError('No safe catalog proposals for these regions')
        slots = [slot(db, c, i + 1) for i, c in enumerate(picked)]
    code = SUPPLEMENT if prebuilt else CODE
    data = {'session_mode': 'free', 'rotation': [code], 'free_venue': args.venue,
            'days': {code: {'exercises': slots}}}
    if prebuilt:
        data['extra_purpose'] = 'recover'
    if regions and not prebuilt:
        data['free_regions'] = regions
    refresh_prep(data, db, program)
    care = _program_care(program)
    if care:
        data['care'] = care
    if args.dry_run:
        print('DRYRUN session_class=%s rotation_day=NONE'
              % ('makeup' if prebuilt else 'free'))
        print(json.dumps(data, ensure_ascii=False))
        return 0
    ensure_install()
    # Idempotent while active. Never reconcile a free open into a planned row.
    cursor = module('session-cursor')
    active = cursor.marker_read(args.marker)
    # AHLT-145: a different lineup asked while the live free session still
    # holds nothing of the owner's is another session, not a retry of this one.
    replace = False
    from session_state import holds_input
    if (active and is_free(db, active) and (regions or names)
            and not holds_input(db, active, opener.STATE_DIR)):
        try:
            held = json.loads(path_for(db, active).read_text())
            replace = ({s['name'] for s in held['days'][CODE]['exercises']}
                       != {c['name'] for c in picked})
        except (OSError, ValueError, KeyError):
            pass
    if active and is_local(db, active) and not replace:
        with sqlite3.connect(db) as cx:
            same_date = cx.execute('SELECT date FROM workouts WHERE id=?', (active,)).fetchone()[0] == date
        if same_date and module('session-closeout').read_closed_tombstone(args.tombstone) != active:
            if opener.pending_start_intro(active):
                # Renew a delayed/expired lease and await this current render;
                # ordinary resumes never enter this unfinished-birth branch.
                card = []
                pin = opener.write_start_pin(str(path_for(db, active)),
                    {'session_class': 'free',
                     'rotation_day': SUPPLEMENT if is_recover(db, active) else CODE},
                    db_path=db, session_id=active, card_out=card)
                intro = opener.deliver_start_intro(card, None, active, pin, is_resume=True)
                if intro is None:
                    return 1
                opener.start_flow_ledger(active, db, program, free=True)
                care, care_result = intro
                opener.emit_start_lines(care, 'sent', active, care_result=care_result)
            print('OPENED session_id=%s created=existing session_class=%s rotation_day=NONE'
                  % (active, 'makeup' if is_recover(db, active) else 'free'))
            return 0
    type_id = register_supplement(db) if prebuilt else register(db)
    sid, created, err = opener.open_workout_row(args.kit_life, date, code, args.minutes,
                                               args.kcal, args.note, force_new=True)
    if sid is None:
        raise ValueError(err)
    # The tag is mandatory: an untagged free row would contaminate rotation.
    with sqlite3.connect(db) as cx:
        cx.execute('UPDATE workouts SET session_type_id=? WHERE id=?', (type_id, sid))
    import rx_snapshot
    rx_snapshot.bump_history(sid)   # AHLT-175: history stamp
    from session_state import bind, bound
    bind(db, sid, new=created == 'yes', sd=opener.STATE_DIR)
    path = path_for(db, sid)
    save(path, bound(data, db, sid))
    # The open moment, as the planned open stamps it: without it the
    # close-out's minutes ran from the FIRST RECORDED SET (owner 2026-10-10:
    # 22 minutes for a ~100-minute session).
    try:
        import session_clock
        session_clock.stamp_open(sid, sd=opener.STATE_DIR, db=db)
    except Exception:  # noqa: BLE001 -- the first row stands in for it
        pass
    opener.set_marker(args.marker, sid, args.tombstone)
    opener.retire_empty_session(db, active, sid, args.tombstone)
    opener.clear_pending_markers(sid)
    # The planned open's steps 6-7, through the SAME functions: the table-3 pin
    # switches from the workbench to the session card, which is itself the
    # single chat copy of the lineup (owner 2026-10-10: the free session left
    # the workbench pinned and rendered no exercise card).
    # 'free' here only tells the pin writer this lineup is confirmed.
    verdict = {'session_class': 'free', 'rotation_day': code}
    care = opener.care_lines(str(path), code)
    start_card_lines = []
    pin = opener.write_start_pin(str(path), verdict, db_path=db, session_id=sid,
                                 card_out=start_card_lines)
    intro = opener.deliver_start_intro(start_card_lines, care, sid, pin)
    if intro is None:
        return 1
    care, care_result = intro
    # DGN-2262's session pin is itself the single chat copy. Preserve the
    # START_CARD receipt contract without pushing the same render a second time.
    card_result = 'sent' if pin == 'written' else pin
    opener.start_flow_ledger(sid, db, program, free=True)
    print('OPENED session_id=%s created=%s session_class=%s rotation_day=NONE tag=applied '
          'start_pin=%s start_card=%s'
          % (sid, created, 'makeup' if prebuilt else 'free', pin, card_result))
    print(json.dumps(data, ensure_ascii=False))
    print(lineup_line(sid, data))
    opener.emit_start_lines(care, card_result, sid, care_result=care_result)
    return 0


def header_label(program, db, sid):
    """What the free card's header names: the asked regions, else the regions
    the named lifts train; "free session" when neither says."""
    import split_choice
    import ui_labels
    try:
        data = json.loads(Path(effective_path(program, db, sid)).read_text())
        asked = [REGION_ALIASES.get(r, r) for r in data.get('free_regions') or []]
        if not asked:
            names = [s['name'] for s in data['days'][CODE]['exercises']]
            with sqlite3.connect(db) as cx:
                muscles = [m for n in names for (m,) in cx.execute(
                    "SELECT muscle FROM exercise_muscle_map WHERE exercise_name=? "
                    "AND role='primary'", (n,))]
            found = {split_choice.REGION_OF.get(m) for m in muscles}
            asked = [r for r in split_choice.REGION_ORDER if r in found]
            if {'legs', 'chest', 'back'} <= found:
                asked = ['full_body']
    except (OSError, ValueError, KeyError, sqlite3.Error):
        asked = []
    if {'full_body', '\uc804\uc2e0'} & set(asked):
        asked = ['full_body']
    words = []
    for region in dict.fromkeys(asked):
        key = 'health.split_choice.region.' + region
        word = ui_labels.i18n(key)
        if word:
            words.append(word)
    return '\u00b7'.join(words) or ui_labels.i18n('health.split_choice.fork_free')


def lineup_line(sid, data):
    """Rehearsal S2 (2026-10-11): the owner named a deadlift and a clean; the
    open carried the deadlift only and the clean was promised "later" and
    never registered (3/3). The open names its lineup and the exact verb for
    an owner-named lift that is not in it."""
    lifts = ['%s(%s)' % (s['name'], s.get('display') or s['name'])
             for s in data['days'][code_of(data)]['exercises']]
    return ('LINEUP %s -- today\'s lifts. EVERY lift the owner named must be '
            'here: one missing (any name, catalogued or not) -> run '
            '`service/health/exercise-enter %s <owner\'s word>` THIS turn, before '
            'the reply (it resolves the name or registers the lift). Never a '
            'memo, never "later".' % (', '.join(lifts) or 'none', sid))


def _program_care(program):
    """The program card's `care:` lines (what every session carries beyond
    the lifts), or None. A free session serves them too."""
    try:
        if not program or not Path(program).is_file():
            return None
        card = module('rx-calc').load_yaml(str(program))
        return (card or {}).get('care') if isinstance(card, dict) else None
    except Exception:  # noqa: BLE001
        return None


def history_result(db, name, sid):
    """Prior working history across plans; calibration stays unknown otherwise."""
    # AHLT-166: the lift's own latest top working set, not the newest set by set_seq.
    from session_history import own_latest
    own = own_latest(db, name, sid)
    if own:
        return own['top_reps'], own['kg']
    with sqlite3.connect(db) as cx:
        # The owner-reported calibration seeds this session, without progression.
        row = cx.execute('SELECT weight_kg FROM workout_sets WHERE session_id=? '
                         'AND exercise_name=? AND set_seq>0 AND weight_kg IS NOT NULL '
                         'ORDER BY set_seq LIMIT 1', (sid, name)).fetchone()
        return None, row[0] if row else None
