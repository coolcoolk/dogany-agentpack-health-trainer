"""Portable gear facts and deferred first-need questions. No kit writes.

Unknown is distinct from absent. The consultation captures small tools;
unanswered tools form one numbered list at mat start, remembered per gym.
Constrained plate questions belong to workout wrap-up.
No equipment question appears in the evening retro.
"""
import contextlib
import copy
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile

import request_cache

HERE = Path(__file__).resolve().parent
ITEMS = json.loads((HERE / 'training_gear.json').read_text())['items']


# Owner-picked consultation picture A, 2026-10-28 08:00. Stable order.
CONSULT_TOOLS = ('foam_roller', 'band', 'belt', 'straps')

# Program consultation inventories; mat-start ordering stays unchanged.
GYM_TOOLS = ('foam_roller', 'ball', 'loop_band', 'thera_band', 'kettlebell', 'light_plates')
CARRY_TOOLS = ('belt', 'straps', 'loop_band', 'thera_band', 'light_plates')


def record_inventory(db, scope, tools, selected, day, none=False, source='consult_numbers'):
    """Replace this scope's current answers, without changing another scope.

    Number omissions stay unknown. An explicit 'none' covers the inventory;
    for carry it also clears previously carried tools outside the five picks.
    """
    selected_ids = {item(tool)['id'] for tool in selected}
    with _edit(db) as state:
        facts = state['facts'].setdefault(str(scope), {})
        # Free-text answers can name gear outside the numbered choices.
        # Re-answering must also replace those earlier positives in this scope.
        inventory = list(tools) + list(selected) + list(facts)
        if scope == 'carry' and none:
            inventory += [row['id'] for row in ITEMS]
        for tool in dict.fromkeys(item(value)['id'] for value in inventory):
            row = item(tool)
            present = tool in selected_ids
            fact = dict(answer=True if present else False if none else None,
                        asked_at=str(day), source='explicit_no' if none else source)
            if present and row['kind'] == 'load' and scope != 'carry' and source == 'consult_numbers':
                # The gym choice names 1.25kg plates; the carry choice names no size.
                fact['step_kg'] = 2 * 1.25
            if present and row['kind'] == 'load' and scope == 'carry':
                previous = facts.get(row['id'], {})
                for key in ('plate_inventory', 'step_kg'):
                    if previous.get('answer') is True and key in previous:
                        fact[key] = previous[key]
            facts[row['id']] = fact
        state['queue'] = [q for q in state['queue']
                          if known(db, q['place'], q['item'], state) is None]



def record_changes(db, location, changes, day):
    """Apply stated item changes atomically; unstated items keep their facts."""
    if not isinstance(changes, list) or not changes:
        raise ValueError('expected stated gear changes')
    prepared = []
    seen = set()
    for change in changes:
        if not isinstance(change, dict) or set(change) - {'scope', 'item', 'present', 'plates'}:
            raise ValueError('expected scope, item and present')
        scope, row = change.get('scope'), item(change.get('item'))
        if scope not in ('gym', 'carry') or not row or type(change.get('present')) is not bool:
            raise ValueError('expected gym|carry, known item and boolean present')
        key = (location if scope == 'gym' else 'carry', row['id'])
        if key in seen:
            raise ValueError('duplicate item change')
        seen.add(key)
        inventory = None
        if 'plates' in change:
            if scope != 'carry' or row['id'] != 'light_plates' or not change['present']:
                raise ValueError('plate counts require carried plates')
            inventory = parse_plate_inventory(change['plates'])
        prepared.append((key, change['present'], inventory))
    with _edit(db) as state:
        for (scope, name), present, inventory in prepared:
            facts = state['facts'].setdefault(scope, {})
            previous = facts.get(name, {})
            fact = dict(answer=present, asked_at=str(day), source='owner_statement')
            if name == 'light_plates' and present:
                if previous.get('answer') is True:
                    fact.update({k: previous[k] for k in ('plate_inventory', 'step_kg') if k in previous})
                if inventory is not None:
                    fact['plate_inventory'] = inventory
                    fact.pop('step_kg', None)
            facts[name] = fact
        state['queue'] = [q for q in state['queue']
                          if known(db, q['place'], q['item'], state) is None]


def numbered_selection(value, tools):
    """Strict, atomic list answer; an invalid number never records absence."""
    import re
    if isinstance(value, (list, tuple)):
        tokens = list(value)
    elif isinstance(value, str) and re.fullmatch('\\s*\\d+(?:[\\s,\xb7]+\\d+)*\\s*', value):
        tokens = re.findall(r'\d+', value)
    else:
        raise ValueError('expected equipment numbers')
    try:
        numbers = [int(n) for n in tokens]
    except (TypeError, ValueError):
        raise ValueError('expected equipment numbers')
    if not numbers or any(n < 1 or n > len(tools) for n in numbers):
        raise ValueError('equipment number out of range')
    return [tool for n, tool in enumerate(tools, 1) if n in numbers]


def named_selection(said):
    """Canonical gear in a positive inventory reply, in spoken order.

    Match longer aliases first so the \ubc34\ub4dc inside \ub8e8\ud504\ubc34\ub4dc does not also
    claim a therapy band. Separate mentions still each contribute an item.
    Mixed negative answers need interpretation; never turn them into positives.
    """
    import re
    if not isinstance(said, str) or not said.strip():
        raise ValueError('expected the verbatim gear reply')
    if re.search("\uc5c6|\uc544\ub2c8|\uc54a|\ub9d0\uace0|\\b(?:no|not|none|without)\\b|n[\u2019\\']t\\b", said, re.I):
        raise ValueError('expected a positive gear list or explicit none')
    matches = []
    for row in ITEMS:
        for alias in set([row['id']] + row['aliases']):
            pattern = re.escape(alias).replace(r'\ ', r'\s+')
            if alias.isascii():
                pattern = r'(?<![a-z0-9_])' + pattern + r'(?![a-z0-9_])'
            for match in re.finditer(pattern, said, re.I):
                matches.append((match.start(), match.end(), row['id']))
    accepted = []
    for start, end, tool in sorted(matches, key=lambda m: (m[0] - m[1], m[0])):
        if not any(start < b and a < end for a, b, _ in accepted):
            accepted.append((start, end, tool))
    selected = list(dict.fromkeys(tool for _, _, tool in sorted(accepted)))
    if not selected:
        raise ValueError('no recognized gear in the owner reply')
    return selected


def record_list(db, question, numbers=None, day=None):
    tools = question['items']
    selected = numbered_selection(numbers, tools) if numbers is not None else []
    stamp = str(day or datetime.date.today())
    with _edit(db) as state:
        for tool in tools:
            row = item(tool)
            if numbers is not None and tool not in selected:
                state['facts'].setdefault(question['place'], {}).setdefault(
                    row['id'], dict(answer=None, asked_at=stamp, source='mat_unselected'))
                continue  # An omission is UNKNOWN, including at mat start.
            present = tool in selected
            state['facts'].setdefault(question['place'], {})[row['id']] = dict(
                answer=present, asked_at=stamp, source='mat_numbers' if present else 'explicit_no')
            if not present:
                carried = state['facts'].setdefault('carry', {})
                if carried.get(row['id'], {}).get('answer') is not True:
                    carried[row['id']] = dict(answer=False, asked_at=stamp, source='explicit_no')
        state.setdefault('recorded_places', {})[question['place']] = stamp
        state['queue'] = [q for q in state['queue'] if known(db, q['place'], q['item'], state) is None]
    return selected


def item(value):
    return next((r for r in ITEMS if value == r['id'] or value in r['aliases']), None)


_KEYS = {}


def _path(db):
    root = Path(os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or HERE.parents[1] / 'files/program')
    key = _KEYS.get(db)
    if key is None:
        key = hashlib.sha256(os.path.realpath(db).encode()).hexdigest()
        if isinstance(db, (str, bytes, os.PathLike)):
            _KEYS[db] = key
    return root / '.training-gear' / (key + '.json')


_READ = {}


def read(db):
    """The gear state, parsed once per file version (stat-keyed); each caller
    gets its own copy because _edit mutates it."""
    path = _path(db)
    try:
        st = os.stat(path)
        stamp = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return _read(db)
    hit = _READ.get(stamp)
    if hit is None:
        _READ.clear()
        hit = _READ[stamp] = _read(db)
    return copy.deepcopy(hit)


def _read(db):
    try:
        state = json.loads(_path(db).read_text())
        # Old list answers stored False for every omission without provenance.
        # They cannot be distinguished from old explicit no answers. Preserve
        # positives; only a sourced negative is safe to call absent.
        repaired = set()
        for scope, facts in state['facts'].items():
            for key, fact in facts.items():
                row = item(key)
                if row and row['kind'] != 'load' and fact.get('answer') is False and not fact.get('source'):
                    fact['answer'] = None
                    repaired.add(scope)
        if repaired:
            for location in list(state.get('recorded_places', {})):
                if (location in repaired or 'carry' in repaired) and any(
                        known(db, location, tool, state) is None for tool in CONSULT_TOOLS):
                    state['recorded_places'].pop(location)
        return state
    except (OSError, ValueError):
        return {'facts': {}, 'queue': [], 'offered': {}, 'recorded_places': {}}


def recorded(db, location, state=None):
    """Whether this gym has completed the one-time small-gear question."""
    return bool((state or read(db)).get('recorded_places', {}).get(str(location)))


@contextlib.contextmanager
def _edit(db):
    path = _path(db)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read(db)
        before = json.dumps(state, ensure_ascii=False, sort_keys=True) if path.exists() else None
        yield state
        # A no-change edit leaves the file (and its stat stamp) untouched:
        # the live session's stored prescription is keyed on that stamp
        # (AHLT-175), and a rewrite per tap would recompute it every set.
        if before is not None and json.dumps(state, ensure_ascii=False, sort_keys=True) == before:
            return
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix='.gear-')
        try:
            with os.fdopen(fd, 'w') as fh:
                json.dump(state, fh, ensure_ascii=False)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


def _query(db, sql, args=()):
    import db_memo

    def run():
        try:
            with contextlib.closing(sqlite3.connect('file:%s?mode=ro' % db, uri=True)) as conn:
                return conn.execute(sql, args).fetchall()
        except sqlite3.Error:
            return []
    return db_memo.get('tg_query', db, [sql, list(args)], run)


def _setup(program_path=None):
    from session_preferences import read as preferences
    root = Path(os.environ.get('WARG_DATA_DIR') or HERE.parents[1] / 'files/program')
    return preferences(program_path or str(root / 'program.yaml'))


@request_cache.memoized
def place_setting(program_path=None):
    """Just the program's `place` block. `machine_capture.session_gym` asks once per
    exercise and lift (190+ times in one tap); each ask deep-copied the whole plan
    state (`session_preferences.read`) for a two-field read, ~0.5 s of every set tap."""
    return _setup(program_path).get('place') or {}


def place(db, sid=None, stated=None, program_path=None):
    if stated:
        return str(stated)
    rows = _query(db, 'SELECT place_id FROM workouts WHERE id=?', (sid,)) if sid else []
    if rows and rows[0][0] is not None:
        names = _query(db, 'SELECT name FROM place WHERE id=?', (rows[0][0],))
        return str(names[0][0] if names else rows[0][0])
    # The program's place is the fallback for kits without workout.place_id.
    p = _setup(program_path).get('place') or {}
    value = p.get('name') or p.get('label') or p.get('venue')
    if value:
        return str(value)
    rows = _query(db, 'SELECT DISTINCT p.name FROM place p JOIN ax_machine m ON m.gym_id=p.id '
                  "WHERE m.status='active'")
    return str(rows[0][0]) if len(rows) == 1 else ''


def known(db, location, value, state=None):
    row = item(value)
    if row is None:
        return None
    facts = (state or read(db))['facts']
    home = facts.get(str(location), {}).get(row['id'], {})
    carry = facts.get('carry', {}).get(row['id'], {})
    if home.get('answer') is True or carry.get('answer') is True:
        return True
    if home.get('answer') is False and carry.get('answer') is False:
        return False
    return None


def need(db, location, value, context):
    """Called only when a training decision is constrained, never an inventory sweep."""
    row = item(value)
    if not row or not location:
        return
    if row['id'] == 'light_plates':
        from plates_from_sets import derive
        derive(db, location)
    with _edit(db) as state:
        if known(db, location, value, state) is not None:
            return
        for q in state['queue']:
            if q['item'] == row['id'] and q['place'] == str(location):
                q['context'] = context
                return
        state['queue'].append(dict(item=row['id'], place=str(location), context=context))


def parse_plate_inventory(text):
    """Read every weight/count pair atomically; never infer a missing count."""
    import decimal
    import re
    if not isinstance(text, str):
        raise ValueError('expected plate weights and counts')
    # This parser is reached only from the kg plate-inventory question.  The
    # owner may therefore omit the repeated unit and use the ordinary Korean
    # count words (for example, ``1.25<two><count>``).  Keep the vocabulary
    # escaped here: visible copy belongs to the i18n bundles.
    count_words = {'\ud55c': 1, '\ub450': 2, '\uc138': 3, '\ub124': 4,
                   '\ub2e4\uc12f': 5, '\uc5ec\uc12f': 6, '\uc77c\uacf1': 7,
                   '\uc5ec\ub35f': 8, '\uc544\ud649': 9, '\uc5f4': 10}
    word_pattern = '|'.join(map(re.escape, count_words))
    entry = r'(\d+(?:\.\d+)?)\s*(?:kg|킬로그램|키로그램|킬로|키로)?\s*(\d+|%s)\s*\uac1c' % word_pattern
    inventory = {}
    rest = text.strip()
    while rest:
        match = re.match(entry, rest, re.IGNORECASE)
        if not match:
            raise ValueError('expected weight kg and count \uac1c for every plate')
        weight = decimal.Decimal(match[1])
        count = int(match[2]) if match[2].isdigit() else count_words[match[2]]
        if weight <= 0 or count <= 0:
            raise ValueError('plate weights and counts must be positive')
        key = format(weight.normalize(), 'f')
        inventory[key] = inventory.get(key, 0) + count
        rest = rest[match.end():]
        if rest and not re.match('[\\s,;\xb7\\n]+', rest):
            raise ValueError('expected a separator between plates')
        rest = re.sub('^[\\s,;\xb7\\n]+', '', rest)
    if not inventory:
        raise ValueError('expected plate weights and counts')
    return inventory


def record(db, location, value, answer, day=None, step_kg=None, plates=None):
    row = item(value)
    if row is None or answer not in ('place', 'carry', 'no') or not location:
        raise ValueError('gear answer requires item, place and place|carry|no')
    if step_kg is not None and (row['kind'] != 'load' or not 0 < float(step_kg) <= 2.5):
        raise ValueError('step_kg is the total bar increment, greater than 0 and at most 2.5')
    inventory = None
    if plates is not None:
        if row['id'] != 'light_plates' or answer != 'carry' or step_kg is not None:
            raise ValueError('plate inventory requires carried light_plates without step_kg')
        inventory = parse_plate_inventory(plates)
    stamp = str(day or datetime.date.today())
    with _edit(db) as state:
        scopes = ((str(location), 'carry') if answer == 'no' else
                  ('carry',) if answer == 'carry' else (str(location),))
        for scope in scopes:
            value = dict(answer=(answer != 'no'), asked_at=stamp, source='owner_statement')
            if value['answer'] and step_kg is not None:
                value['step_kg'] = float(step_kg)
            if inventory is not None:
                value['plate_inventory'] = inventory
            state['facts'].setdefault(scope, {})[row['id']] = value
        if all(known(db, location, tool, state) is not None for tool in CONSULT_TOOLS):
            state.setdefault('recorded_places', {})[str(location)] = stamp
        state['queue'] = [q for q in state['queue'] if known(db, q['place'], q['item'], state) is None]


def normalize_tools(tools):
    """Positive lists are partial inventories; only explicit absence is negative.

    Legacy consultation lists contain no answer provenance, so even an empty
    list is not evidence of absence. Expose UNKNOWN alongside those lists for
    readers of consultation facts as well as the training gear reader.
    """
    tools.setdefault('absent', {})
    unknown = tools.setdefault('unknown', {})
    carry = tools.get('carry')
    for location, gym in (tools.get('place') or {}).items():
        present = (gym if isinstance(gym, list) else []) + (carry if isinstance(carry, list) else [])
        absent = tools['absent'].get(location, [])
        unknown[location] = [tool for tool in CONSULT_TOOLS
                             if not any(item(value) == item(tool) for value in present + absent)]
    return tools


def import_tools(db, location, gym, carry, day, missing_only=False, absent=()):
    """Import positives and explicitly stated negatives, never list omissions."""
    with _edit(db) as state:
        for tool in CONSULT_TOOLS:
            state['facts'].setdefault(str(location), {}).setdefault(
                item(tool)['id'], dict(answer=None, source='consult_unknown'))
        for scope, values in ((str(location), gym), ('carry', carry)):
            if not isinstance(values, list):
                continue
            for value in values:
                row = item(value)
                if row is None or row['kind'] == 'load':
                    continue
                facts = state['facts'].setdefault(scope, {})
                if missing_only and facts.get(row['id'], {}).get('answer') is not None:
                    continue
                facts[row['id']] = dict(answer=True, asked_at=str(day), source='consult_present')
        for value in absent:
            row = item(value)
            if row is None:
                continue
            for scope in (str(location), 'carry'):
                facts = state['facts'].setdefault(scope, {})
                # A tool carried from another gym remains available.
                if scope == 'carry' and facts.get(row['id'], {}).get('answer') is True:
                    continue
                if missing_only and facts.get(row['id'], {}).get('answer') is not None:
                    continue
                facts[row['id']] = dict(answer=False, asked_at=str(day), source='explicit_no')
        if all(known(db, location, tool, state) is not None for tool in CONSULT_TOOLS):
            state.setdefault('recorded_places', {})[str(location)] = str(day)


def sync_tools(db, program_path):
    """Migrate actual setup answers, preserving later natural answers and UNKNOWN."""
    st = _setup(program_path)
    p, tools = st.get('place') or {}, st.get('tools') or {}
    location = p.get('name') or p.get('label') or p.get('venue')
    if location:
        gym = (tools.get('place') or {}).get(str(location))
        if isinstance(gym, list) or isinstance(tools.get('carry'), list):
            import_tools(db, location, gym, tools.get('carry'), 'legacy_setup', missing_only=True,
                         absent=(tools.get('absent') or {}).get(str(location), []))


def load_step(db, location):
    """Finest working increment registered or proved by this instance's sets."""
    from plates_from_sets import derive
    derive(db, location)
    row = next(r for r in ITEMS if r['kind'] == 'load')
    facts = read(db)['facts']
    records = [facts.get(scope, {}).get(row['id'], {}) for scope in (str(location), 'carry')]
    steps = [float(rec['step_kg']) for rec in records
             if rec.get('answer') is True and rec.get('step_kg') is not None]
    for rec in records:
        if rec.get('answer') is True:
            steps.extend(2 * float(weight) for weight, count in rec.get('plate_inventory', {}).items()
                         if count >= 2)
    return min(steps) if steps else None


def load_lattice(db, location, lattice):
    """Add bounded pairs of carried plates to the existing free-bar grid."""
    if lattice.get('type') != 'standard' or not lattice.get('step'):
        return lattice
    from load_space import plate_refine as refine
    from plates_from_sets import derive
    derive(db, location)
    if lattice.get('plate_offsets'):
        lattice = dict(lattice, step=lattice['plate_period'])
        lattice.pop('plate_period')
        lattice.pop('plate_offsets')
    fact = read(db)['facts'].get('carry', {}).get('light_plates', {})
    inventory = fact.get('plate_inventory') if fact.get('answer') is True else None
    if inventory is not None:
        # Explicit/observed gym increments remain usable underneath the carry.
        home = read(db)['facts'].get(str(location), {}).get('light_plates', {})
        if home.get('answer') is True and home.get('step_kg'):
            lattice = dict(lattice, step=min(lattice.get('step', home['step_kg']), home['step_kg']))
        return refine(lattice, inventory)
    step = load_step(db, location)
    if step and lattice.get('step') and step < lattice['step']:
        return dict(lattice, step=step)
    return lattice


def support_for(db, location, slot):
    """The optional support choices the next prescription can actually use."""
    from rep_roles import active_strength_slot
    if not active_strength_slot(slot):
        return []
    return [r['id'] for r in ITEMS if r['kind'] == 'support' and
            slot.get('name') in r['lifts'] and known(db, location, r['id']) is True]


def question(db, day, phase, location=None, session_id=None, lift_name=None):
    """Offer constrained plates once at wrap-up; never during a lift."""
    if phase not in ('mat', 'consult', 'wrap'):
        return None
    from ui_labels import i18n as t
    day = str(day)
    if phase == 'mat' and location:
        with _edit(db) as state:
            if recorded(db, location, state):
                return None
            tools = [tool for tool in CONSULT_TOOLS if known(db, location, tool, state) is None]
            previous = state['offered'].get(day)
            if previous and previous.get('items') == tools and previous['place'] == str(location):
                return previous
            if not tools:
                return None
            labels = [t('health.gear.item.foam_roller') if tool == 'foam_roller'
                      else t('health.gear.list.' + tool) for tool in tools]
            q = dict(item='small_tools', items=tools, place=str(location), phase='mat',
                     context={}, asked_at=day,
                     say=t('health.gear.ask_list', items='\n'.join(
                         '%d. %s' % (n, label) for n, label in enumerate(labels, 1))),
                     choices=[dict(pick='no', label=t('health.gear.none_here'))])
            state['offered'][day] = q
            return q
    if phase == 'mat' or not location:
        return None
    from plates_from_sets import derive
    derive(db, location)
    key = ':'.join((day, phase, str(location), lift_name or ''))
    with _edit(db) as state:
        q = state['offered'].get(key)
        if q and q.get('delivered'):
            return None
        if q and known(db, location, q['item'], state) is not None:
            return None
        if not q:
            q = next((q for q in state['queue'] if q['item'] == 'light_plates'
                      and q['place'] == str(location) and not q.get('asked_at')
                      and known(db, location, q['item'], state) is None
                      and (phase == 'consult' or
                           (q['context'].get('session') == session_id
                            and (lift_name is None or q['context'].get('name') == lift_name)))), None)
            if q is None:
                return None
            q.update(asked_at=day, phase=phase)
            # The mat answer lookup remains keyed by day. Load answers carry
            # their explicit item/place; neither offer can overwrite the other.
            state['offered'][key] = dict(q)
            state['facts'].setdefault(q['place'], {}).setdefault(q['item'],
                dict(answer=None)).update(asked_at=day)
        context = q['context']
        say = t('health.gear.ask', item=t('health.gear.item.' + q['item']),
                place=_place_label(q['place'], t), reason='')
        if phase == 'wrap':
            from ui_labels import exercise_parts
            say = t('health.gear.ask_load',
                    lift=exercise_parts(context['name'])['name'],
                    load='%g' % context['base_load'], step='%g' % context['step_kg'])
        return dict(item=q['item'], place=q['place'], phase=phase, context=context,
                    say=say,
                    choices=[dict(pick=p, label=t('health.gear.' + p)) for p in ('place', 'carry', 'no')],
                    answer=dict(command='service/health/training-gear answer',
                                item=q['item'], place=q['place']))


def mark_delivered(db, question):
    """Retire a wrap offer after closeout put it on an owner-visible surface."""
    if not question or question.get('phase') != 'wrap':
        return
    with _edit(db) as state:
        for offered in state['offered'].values():
            if (offered.get('phase') == 'wrap'
                    and offered.get('item') == question.get('item')
                    and offered.get('place') == question.get('place')
                    and offered.get('context') == question.get('context')):
                offered['delivered'] = True


def plate_bar(db, slot):
    """Only a total-load, bilateral free bar can use these plate facts."""
    import implement
    from exercise_identity import resolve
    identity = resolve(slot['name'], slot=slot,
                       equipment=implement.taxonomy_equipment(db, slot['name']))
    return (identity.get('equipment') in ('barbell', 'ez_bar', 'trap_bar')
            and not identity.get('machine_ref')
            and identity.get('load_form') == 'external'
            and identity.get('load_basis') == 'total'
            and identity.get('loading_method') not in ('fixed', 'stack', 'assisted')
            and identity.get('laterality') != 'unilateral')


def consult_question(db, day, location, slots):
    if not location or not any(plate_bar(db, slot) for slot in slots):
        return None
    need(db, location, 'light_plates', dict(consult=True))
    return question(db, day, 'consult', location)


def _blocked_context(db, sid, slot):
    if (not slot.get('last_set_max') or not plate_bar(db, slot)
            or slot.get('execution_changed')
            or (slot.get('projection_override') or {}).get('by') == 'owner'):
        return None
    envelope = slot.get('load_envelope') or {}
    base = envelope.get('previous_load') or slot.get('kg') or slot.get('weight_kg')
    candidate = envelope.get('candidate_load')
    if not base or not candidate or candidate <= base or envelope.get('feasible') is not False:
        return None
    return dict(name=slot['name'], session=sid, base_load=base,
                step_kg=round(candidate - base, 4))


def queue_blocked(db, sid, slot, program_path=None):
    """Persist the served hold, without displaying a mid-session question."""
    context = _blocked_context(db, sid, slot)
    location = place(db, sid, program_path=program_path)
    if not context or not location:
        return
    episode = plate_stall(db, location, slot['name'], sid)
    if episode:
        context['stall_episode'] = episode['start_session']
    need(db, location, 'light_plates', context)


def _collect_plate_stall(db, sid, location, slot, rows):
    """Track a lift episode only at wrap, using the served plan and actual sets.

    A non-stalled prescription, missed workout or deload cannot end an episode.
    A heavier working set reaching the prescription's rep floor can.
    """
    if not slot or not plate_bar(db, slot):
        return
    context = _blocked_context(db, sid, slot)
    floor = (slot.get('rep_range') or [slot.get('reps') or 1])[0]
    with _edit(db) as state:
        lifts = state.setdefault('plate_stalls', {}).setdefault(str(location), {})
        episode = lifts.get(slot['name'])
        if episode and sid < episode['last_session']:
            return  # Replaying an old closeout must not reopen a resolved stall.
        if episode and any(kg is not None and kg > episode['base_load']
                           and reps is not None and reps >= floor for kg, reps in rows):
            episode['resolved'] = True
        if context and any(kg is not None and kg >= context['base_load']
                           and reps is not None and reps > 0 for kg, reps in rows):
            if not episode or episode.get('resolved'):
                episode = dict(start_session=sid, base_load=context['base_load'])
                lifts[slot['name']] = episode
            context['stall_episode'] = episode['start_session']
            episode['context'] = context
        if episode:
            episode['last_session'] = sid


def plate_stall(db, location, name, session_id):
    episode = read(db).get('plate_stalls', {}).get(str(location), {}).get(name)
    if (episode and not episode.get('resolved')
            and episode['context']['session'] == session_id):
        return episode
    return None


def plate_buy_candidates(db, location, session_id):
    """Known absence needs the existing buy card, never another availability ask."""
    if known(db, location, 'light_plates') is not False:
        return []
    return [dict(item='light_plates', place=str(location), context=episode['context'])
            for name in read(db).get('plate_stalls', {}).get(str(location), {})
            if (episode := plate_stall(db, location, name, session_id))]


def entry_question(db, sid, slot, rx, day):
    """Compatibility for older callers: queue the need, never ask here."""
    queue_blocked(db, sid, slot)
    return None


def buy_line(value, answer):
    """Approved plate recommendation, rendered by the wrap-up answer command."""
    from ui_labels import i18n
    return i18n('health.gear.buy_light_plates') if value == 'light_plates' and answer == 'no' else None


def _place_label(place, t):
    """The owner's word for the generic gym row ("gym" -> \ud5ec\uc2a4\uc7a5); a named place stays as named."""
    return t('health.gear.place_gym') if str(place).strip().lower() == 'gym' else place


def render(q):
    if not q:
        return []
    return [q['say'], '[[OPTIONS: ' + ' | '.join(c['label'] for c in q['choices']) + ']]']


# Cross-repo contract (kit retro-sections `ask` row, kit_life retro-walk card 2026-10-30):
# a kit that sets KIT_RETRO_ASK_SPLIT=1 takes the question as a structured `ask` row in
# attach mode, posts it as its own message with a code-posted keyboard, and runs the
# chosen choice's `cmd` (provider dir as cwd) when the owner answers. Without the
# variable the question stays inline in section text, exactly as before.
ASK_SPLIT_ENV = 'KIT_RETRO_ASK_SPLIT'


def ask_split():
    return os.environ.get(ASK_SPLIT_ENV) == '1'


def ask_row(q, day):
    """One `ask<TAB>json` attach row for the offered question, or None."""
    if not q:
        return None
    import shlex
    base = 'training-gear answer --date %s --item %s --place %s --answer ' % (
        shlex.quote(str(day)), shlex.quote(q['item']), shlex.quote(q['place']))
    return 'ask\t' + json.dumps(dict(
        id='gear:%s:%s' % (q['item'], hashlib.sha256(q['place'].encode()).hexdigest()[:8]),
        text=q['say'],
        choices=[dict(label=c['label'], cmd=base + c['pick']) for c in q['choices']]),
        ensure_ascii=False)


def buttons(q):
    from row_keyboard import opt_rows
    return [opt_rows(c['label'])[0] for c in q['choices']] if q else []


def post_question(db, q, state_dir, push):
    """Separate from the fenced close-out table; buttons are explicit code rows."""
    import inplace_delivery
    try:
        return inplace_delivery.deliver('gear:%s:%s:%s' % (
            hashlib.sha256(os.path.realpath(db).encode()).hexdigest()[:12], q['place'], q['item']),
            q['say'], push, state_dir, buttons=buttons(q))
    except Exception as exc:  # The close-out is durable; stdout can relay the ask.
        return False, 'error:' + type(exc).__name__, None


def collect_session(db, sid, program_path, code, rx):
    """Collect served holds and optional gear needs at workout wrap-up."""
    sync_tools(db, program_path)
    location = place(db, sid, program_path=program_path)
    if not location:
        return
    program = rx.load_yaml(program_path)
    slots = ((program.get('days') or {}).get(code) or {}).get('exercises') or []
    import session_flow
    served = (session_flow.load(sid) or {}).get('plan') or {}
    if not served:
        day = _query(db, 'SELECT date FROM workouts WHERE id=?', (sid,))
        if day:
            prescribed = rx.calc_rx(program_path, day[0][0], db,
                exclude_session_id=sid, rotation_day_override=code)
            served = {ex['name']: ex for ex in prescribed['exercises']}
    from rep_roles import active_strength_slot
    for slot in slots:
        name = slot['name']
        rows = _query(db, 'SELECT weight_kg,reps FROM workout_sets WHERE session_id=? '
                      "AND exercise_name=? AND set_kind='working' AND set_seq>=1", (sid, name))
        if not rows:
            continue
        served_slot = served.get(name) or {}
        _collect_plate_stall(db, sid, location, served_slot, rows)
        queue_blocked(db, sid, served_slot, program_path)
        for row in ITEMS:
            if row['kind'] == 'support' and name in row['lifts'] and active_strength_slot(slot):
                need(db, location, row['id'], dict(reason=name, session=sid))
    prep = rx.load_prep(program_path)
    for phase in ('prep', 'cooldown'):
        for drill in ((prep.get('days') or {}).get(code) or {}).get(phase) or []:
            token = rx.drill_equipment(prep, drill['code'], drill).get('implement')
            for candidate in [token, drill.get('better_tool')] + rx.drill_requires(prep, drill['code'], drill):
                if item(candidate):
                    need(db, location, candidate, dict(reason=drill['code'], session=sid))


def resolve_prep(prep, db, location=None, program_path=None):
    """Select composed doses with today's facts; absence/unknown keep the base.

    Older files receive the composer's same alternatives on a copy. Reading
    gear after the plan cache lets later answers reach the next open without
    rewriting prep.yaml or asking for a rebuild.
    """
    import prep_band
    result = prep_band.annotate(prep)
    location = location or (place(db) if db else '')
    if db and program_path:
        # Migrate the setup's tool answers before they are read: the first
        # checklist card of a session otherwise resolves against empty facts
        # and the next card against the migrated ones (the list flips).
        try:
            sync_tools(db, program_path)
        except Exception:  # noqa: BLE001 -- absent facts keep the base drills
            pass
    state = read(db) if db else {'facts': {}}
    benefits = None
    for day in (result.get('days') or {}).values():
        if not isinstance(day, dict):
            continue
        for block in ('prep', 'cooldown'):
            entries = day.get(block) or []
            codes = {d.get('code') for d in entries if isinstance(d, dict)}
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                variant = entry.get('gear_variant') or {}
                automatic = variant.get('source') == 'catalog_band'
                if automatic and (entry.get('owner_added') or entry.get('gear_override')):
                    continue
                options = [variant] + (variant.get('alternatives') or [])
                for option in options:
                    if not option or known(db, location, option.get('tool'), state) is not True:
                        continue
                    selected = option.get('with_tool') or {}
                    code = selected.get('code')
                    if code not in (result.get('drills') or {}) or code in codes:
                        continue
                    if automatic:
                        if benefits is None:
                            from exercise_warehouse import prep_benefits_view
                            benefits = prep_benefits_view()
                        if not prep_band.allowed_choice(entry['code'], code, benefits):
                            continue
                    codes.discard(entry['code'])
                    codes.add(code)
                    entry['_gear_source_code'] = entry['code']
                    for key in ('display', 'hold_sec', 'target_reps', 'target_unit'):
                        entry.pop(key, None)
                    entry.update(selected)
                    entry.pop('gear_variant', None)
                    break
    return result
