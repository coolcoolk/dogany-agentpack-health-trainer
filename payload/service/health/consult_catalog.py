"""Consultation adapter for the installed kit's existing exercise verbs.

The kit owns writes and draft confirmation. Connections always use the
consultation's explicit database, including scratch rehearsals.
"""
import contextlib
import io
import json
import sqlite3
import copy
from types import SimpleNamespace


def register_runtime(db, shaped, machine_ref=None):
    """The workout add/swap lane uses the same kit registration as consult."""
    import importlib.util
    import os
    import sys
    import ax_engine
    shaped = runtime_shape(shaped, machine_ref)
    path = os.path.join(os.path.dirname(ax_engine.kit_life_path()), 'muscle_fatigue.py')
    parent = os.path.dirname(path)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    spec = importlib.util.spec_from_file_location('health_catalog_muscle_fatigue', path)
    mf = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mf
    spec.loader.exec_module(mf)
    return register(SimpleNamespace(db=db, st={}, _facts=None, _mmap=None), mf, shaped)


def runtime_shape(shaped, machine_ref=None):
    """Apply the same creation defaults to workout and consult identities."""
    import exercise_catalog as catalog
    if not isinstance(shaped, dict):
        raise ValueError('identity must be a shaped exercise object')
    shaped = dict(shaped)
    if shaped.get('equipment'):
        shaped.setdefault('load_type', catalog._load_type(shaped))
    shaped.setdefault('laterality', 'unilateral' if shaped.get('unilateral') else 'bilateral')
    shaped.setdefault('knowledge_source', 'agent supplied shaped identity')
    if machine_ref:
        shaped['machine_ref'] = machine_ref
    if shaped.get('equipment') == 'cable':
        shaped.setdefault('loading_method', 'cable')
    return shaped


class ResolutionNeeded(ValueError):
    """An agent task, never a request for the owner's taxonomy knowledge."""
    def __init__(self, names):
        self.needs = [dict(kind='exercise_resolution', exercise=name,
            lookup_order=['knowledge_warehouse', 'exercise_knowledge'],
            fields=['code', 'ko', 'muscles', 'equipment', 'pattern', 'movement',
                    'laterality', 'load_type', 'loading_method'],
            owner_question='only_if_name_unknown_or_ambiguous', max_questions=1,
            resolve_command='ax-jit resolve-exercise --name <exercise>',
            retry='program-plan answer --stage sessions --json <edit> --identity <shaped-json>')
            for name in names]
        super().__init__('agent exercise resolution required: ' + ', '.join(names)
            + '; run ax-jit resolve-exercise, then retry with --identity <shaped-json>')


def register(cx, mf, shaped):
    """Register resolved knowledge through exercise-add and the catalog adapter.

    The agent supplies exercise knowledge, not physical measurements. A machine
    is provisional until its local load lattice is measured; no bar, starting
    resistance, brand, gym or plate inventory is inferred.
    """
    import ax_engine
    import exercise_catalog as catalog
    if not isinstance(shaped, dict):
        raise ValueError('resolved exercise must be an object')
    if not isinstance(shaped.get('aliases', []), list):
        raise ValueError('exercise aliases must be a list')
    bad = catalog.validate_shaped(shaped, cx.db)
    if shaped.get('laterality') not in ('bilateral', 'unilateral', 'diagonal', 'alternating'):
        bad.append('laterality')
    if not bad and shaped.get('load_type') != catalog._load_type(shaped):
        bad.append('load_type')
    if not shaped.get('knowledge_source'):
        bad.append('knowledge_source')
    if 'new_confirmed' in shaped and not isinstance(shaped['new_confirmed'], bool):
        bad.append('new_confirmed')
    labels = [shaped.get('ko'), shaped.get('equipment_label', shaped.get('ko')),
              *shaped.get('aliases', [])]
    if any(not isinstance(label, str) or not label.strip() or '\n' in label or '\r' in label
           for label in labels):
        bad.append('names')
    if bad:
        raise ValueError('unresolved exercise facts: ' + ', '.join(bad))
    shaped = dict(shaped)
    existing = catalog.kit_identity(cx.db, shaped['code'])
    if existing and existing['code'] != shaped['code']:
        shaped['aliases'] = sorted(set(shaped.get('aliases', [])) | {shaped['code']})
        shaped['code'] = existing['code']
    labels = {catalog._name_key(n) for n in [shaped['ko'], shaped['code'],
                                            *shaped.get('aliases', [])]}
    old_ids = [old for old, record in (cx.st.get('owner_exercises') or {}).items()
               if catalog._name_key(record['name']) in labels]
    if len(old_ids) == 1 and not existing:
        # Upgrade the old identity in place: all recorded set keys, receipts,
        # machine scopes and history predicates remain exactly as recorded.
        shaped['aliases'] = list(set(shaped.get('aliases', [])) | {shaped['code']})
        shaped['code'] = old_ids[0]
    code = shaped['code']
    machine = shaped.get('machine_ref')
    if shaped['load_type'] in ('machine', 'cable'):
        if machine:
            with sqlite3.connect(cx.db) as conn:
                row = conn.execute('SELECT loading_method FROM ax_machine WHERE ulid=?', (machine,)).fetchone()
            if row and row[0]:
                shaped['loading_method'] = row[0]
        if shaped.get('loading_method') not in ('plate_loaded', 'stack', 'cable'):
            raise ValueError('unresolved loading_method')
        # Preserve an existing physical machine binding when correcting facts.
        with sqlite3.connect(cx.db) as conn:
            old = conn.execute('SELECT machine_ref FROM ax_exercise WHERE exercise_name=?', (code,)).fetchone()
        machine = machine or (old[0] if old else None)
        if not machine:
            with sqlite3.connect(cx.db) as conn:
                conn.row_factory = sqlite3.Row
                machine = ax_engine.jit_register_machine(conn, dict(
                    label=shaped.get('equipment_label') or shaped['ko'],
                    loading_method=shaped['loading_method']))
    rep_class = shaped.get('rep_class') or ('isolation' if shaped['pattern'] in ('isolation', 'core') else 'compound')
    metadata = dict(name=code, movement='compound' if rep_class == 'compound' else 'isolation', load_type=shaped['load_type'],
        pattern=shaped['pattern'], muscle=[m + ':' + role for m, role in shaped['muscles'].items()],
        cost=shaped.get('fatigue') or ('low' if rep_class == 'isolation' else 'med'),
        unilateral=shaped['laterality'] == 'unilateral')
    if machine:
        metadata['machine'] = machine
    for field in ('measure', 'tempo', 'hold_sec'):
        if field in shaped:
            metadata[field] = shaped[field]
    # Do not pass --motion: older kits omit equipment when inserting that row.
    # register_shaped below fills that taxonomy row using the existing adapter.
    if shaped.get('update'):
        metadata['update'] = True
    if shaped.get('new_confirmed'):
        metadata['new_confirmed'] = True
    result = run(cx, mf, 'exercise-add', metadata)
    if result['status'] not in ('recorded', 'exists'):
        raise ValueError(result['diagnostics'])
    registration = catalog.register_shaped(cx.db, shaped, machine_ref=machine)
    if registration['pending']:
        raise ValueError('incomplete catalog registration: ' + ', '.join(registration['pending']))
    if machine:
        import equipment_registry
        equipment_registry.link(cx.db, machine, code)
    cx._facts = cx._mmap = None
    cx.resolved_exercises = list(dict.fromkeys(getattr(cx, 'resolved_exercises', []) + [code]))
    return code


def resolve_payload(cx, mf, payload):
    """Resolve all named lifts before the typed edit validates or saves a slot.

    Speech interpretation and knowledge lookup belong to the agent; this lane
    consumes its complete catalog_exercises, regardless of the exercise name.
    Old custom plan records may resolve by their spoken name without rewriting
    recorded sets. No new owner-defined stub is created.
    """
    import exercise_catalog as catalog
    import exercise_warehouse
    if not isinstance(payload, dict):
        raise ValueError('consultation amendment must be an object')
    out = copy.deepcopy(payload)
    supplied_identity = out.pop('identity', None)
    for field in ('days', 'edits'):
        groups = out.get(field)
        if groups is not None and (not isinstance(groups, dict) or any(
                not isinstance(items, list) or any(not isinstance(item, dict) for item in items)
                for items in groups.values())):
            raise ValueError(field + ' must map each day to a list of objects')
    shapes = out.pop('catalog_exercises', []) or []
    if not isinstance(shapes, list) or any(not isinstance(shape, dict) for shape in shapes):
        raise ValueError('catalog_exercises must be resolved objects')
    if supplied_identity is not None:
        shapes.append(runtime_shape(supplied_identity))
    for shape in shapes:
        if 'code' in shape:
            if not shape.get('update'):
                warehouse = exercise_warehouse.lookup(shape.get('ko') or shape['code'])
                if warehouse:
                    # Owner confirmations and measured machine bindings are
                    # context, independent of warehouse movement knowledge.
                    shape = dict(warehouse, **{key: shape[key] for key in
                        ('new_confirmed', 'machine_ref') if key in shape})
            register(cx, mf, shape)
        else:  # Existing explicit exercise-add API remains supported.
            result = run(cx, mf, 'exercise-add', shape)
            if result['status'] not in ('recorded', 'exists'):
                raise ValueError(result['diagnostics'])
    missing = []
    def complete(code):
        if code is None:
            return False
        import ui_labels
        from exercise_identity import resolve
        identity = resolve(code)
        ko = (identity.get('names') or {}).get('ko') or ui_labels.registered_name_ko(code)
        equipment = identity.get('equipment') or cx.facts().get(code, {}).get('equipment')
        from exercise_catalog import qualify_display
        word = ui_labels._bundle('ko')['health.split_choice.lift_unknown']
        implement = ui_labels._bundle('ko').get('health.exercise.equipment.' + str(equipment))
        return (bool(ko) and ko not in (word, qualify_display(word, equipment, implement))
                and any(role == 'primary' for _, role in cx.muscle_map().get(code, [])))

    def resolve_slot(ex):
        custom = ex.get('custom_exercise') or {}
        if not isinstance(custom, dict):
            raise ValueError('legacy custom exercise must be an object')
        name = custom.get('name') or ex.get('name')
        if not isinstance(name, str) or not name.strip():
            raise ValueError('exercise name must be text')
        code = catalog.resolve_name(name, cx.db)
        if not complete(code):
            shaped = exercise_warehouse.lookup(name)
            if shaped:
                code = catalog.resolve_name(shaped['code'], cx.db)
                if not complete(code):
                    code = register(cx, mf, shaped)
        if not complete(code):
            missing.append(name)
            return
        old = ex.get('name')
        ex['name'] = code
        if custom:
            ex.pop('custom_exercise', None)
            ex['display'] = catalog.identity(code, cx.db)[1]
        return old, code
    for items in (out.get('days') or {}).values():
        for ex in items:
            resolve_slot(ex)
    for operations in (out.get('edits') or {}).values():
        for op in operations:
            if 'exercise' in op and not isinstance(op['exercise'], dict):
                raise ValueError('exercise must be an object')
            ex = op.get('exercise') or {}
            if ex.get('name') or ex.get('custom_exercise'):
                resolved = resolve_slot(ex)
                if resolved and op.get('op') == 'variant':
                    target = catalog.resolve_name(op.get('target'), cx.db)
                    legacy = (cx.st.get('owner_exercises') or {}).get(op.get('target')) or {}
                    target = target or catalog.resolve_name(legacy.get('name'), cx.db)
                    if target != resolved[1]:
                        raise ValueError('changing the exercise identity requires replace')
                    ex.pop('name', None)
            if op.get('op') == 'variant':
                legacy = (cx.st.get('owner_exercises') or {}).get(op.get('target'))
                if legacy and not catalog.resolve_name(legacy['name'], cx.db):
                    shaped = exercise_warehouse.lookup(legacy['name'])
                    if shaped:
                        register(cx, mf, shaped)
                    else:
                        missing.append(legacy['name'])
    # Reconcile saved custom entries too. Preserve their old IDs as history
    # aliases, never UPDATE workout_sets to relabel earlier training.
    for old, record in (cx.st.get('owner_exercises') or {}).items():
        code = catalog.resolve_name(record['name'], cx.db)
        if code:
            catalog.add_aliases(code, [old, record['name']])
            for items in (cx.st.get('compose') or {}).values():
                for ex in items:
                    if ex.get('name') == old:
                        ex.update(name=code, display=catalog.identity(code, cx.db)[1])
                        ex.pop('custom_exercise', None)
            for names in (cx.st.get('owner_session_picks') or {}).values():
                names[:] = [code if n == old else n for n in names]
    if missing:
        raise ResolutionNeeded(list(dict.fromkeys(missing)))
    return out


def run(cx, mf, command, payload):
    if mf is None:
        raise ValueError('kit exercise API unavailable')
    import ax_engine
    kit = ax_engine._lk()
    def connect():
        conn = sqlite3.connect(cx.db)
        kit._apply_pragmas(conn)
        return conn
    def error(message):
        raise ValueError(message)
    def agent():
        with contextlib.closing(connect()) as conn:
            return kit._health_agent(conn)
    ctx = SimpleNamespace(get_conn=connect, agent=agent,
        new_ulid=kit.new_ulid, err=error, lang='ko', i18n=lambda key, fallback: fallback)
    args = []
    fields = {'name', 'movement', 'measure', 'load_type', 'machine', 'pattern',
              'motion', 'grip', 'cost', 'tempo', 'hold_sec', 'muscle', 'stabilizes',
              'unilateral', 'update', 'new_confirmed'}
    if command == 'exercise-drafts':
        args = ['--json']
    else:
        allowed = fields if command == 'exercise-add' else {'name'}
        if not isinstance(payload, dict) or set(payload) - allowed:
            raise ValueError('invalid catalog fields')
        for key, value in payload.items():
            flag = '--' + key.replace('_', '-')
            if key in ('unilateral', 'update', 'new_confirmed'):
                if not isinstance(value, bool):
                    raise ValueError('invalid boolean: ' + key)
                if value:
                    args.append(flag)
            else:
                for item in value if isinstance(value, list) else [value]:
                    args.extend([flag, str(item)])
    output = io.StringIO()
    status = 0
    with contextlib.redirect_stdout(output):
        try:
            getattr(mf, 'cli_' + command.replace('-', '_'))(ctx, args)
        except SystemExit as exc:
            status = exc.code
    if status not in (0, 3):
        return dict(status='needs_identity', diagnostics=output.getvalue(), exit_code=status)
    cx._facts = cx._mmap = None
    return dict(status='exists' if status == 3 else 'recorded',
                exercise=(payload or {}).get('name'), diagnostics=output.getvalue())
