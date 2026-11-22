"""Daily intake presentation. The kit alone selects/calibrates exercise.

All pack surfaces read this result; carry and G6 apply once, to both base and
exercise-inclusive totals. No watch/step ingestion or new storage lives here.
"""
import importlib.util
import os
import sys
from functools import lru_cache


@lru_cache(maxsize=1)
def calorie_rules():
    """Load the same invariant the consult uses, in pack/installed layouts."""
    root = os.path.dirname(__file__)
    while True:
        path = os.path.join(root, 'service', 'health', 'calorie_band.py')
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location('diet_calorie_rules', path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
        parent = os.path.dirname(root)
        if parent == root:
            raise ImportError('calorie invariant missing')
        root = parent


def render_invariant(t, *, where='formula render'):
    rules = calorie_rules()
    bal = t.get('deficit') or 0
    terms = dict(bmr=t.get('bmr'), neat=t.get('neat'), deficit=max(0, bal),
                 surplus=max(0, -bal), exercise=t.get('burn_ref_kcal', t.get('burn_kcal', 0)),
                 carry=t.get('carry_kcal', 0), target=t.get('eff_goal'),
                 other_neat=t.get('other_neat_kcal'), maintenance=t.get('maintenance_mid'))
    if 'step_basis' in t:
        terms['steps_known'] = t['step_basis'].get('steps') is not None
    errors = rules.invariant(terms, t.get('chosen_deficit_kcal'), where=where)
    if errors and t.get('_forward_formula'):
        t.update(t['_forward_formula'])
    return errors


def _skill(name):
    path = os.path.join(os.path.dirname(__file__), name + '.py')
    if os.path.isfile(path):
        spec = importlib.util.spec_from_file_location('daily_' + name, path)
        mod = importlib.util.module_from_spec(spec)
        previous = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            spec.loader.exec_module(mod)
        finally:
            sys.dont_write_bytecode = previous
        return mod
    return None


@lru_cache(maxsize=1)
def _labels():
    # Both pack and installed skill layouts share service/health/ui_labels.py.
    root = os.path.dirname(__file__)
    while True:
        path = os.path.join(root, 'service', 'health', 'ui_labels.py')
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location('diet_owner_labels', path)
            mod = importlib.util.module_from_spec(spec)
            previous = sys.dont_write_bytecode
            sys.dont_write_bytecode = True
            try:
                spec.loader.exec_module(mod)
            finally:
                sys.dont_write_bytecode = previous
            return mod
        parent = os.path.dirname(root)
        if parent == root:
            raise ImportError('health i18n bundle missing')
        root = parent


def copy(key, **kw):
    return _labels().i18n('health.diet.' + key, **kw)


def safety_notices(gate_report, gate):
    return _safety_notices(gate_report, gate)


def _safety_notices(gate_report, gate):
    """Owner copy shared by the image and the kit target provider.

    Unknown/missing input names use a generic label, never a raw field name.
    The gate's verdict remains the sole authority for whether a notice fires.
    """
    v = (gate_report or {}).get('verdict')
    hoist = (gate_report or {}).get('hoist') or 0
    if gate is None:
        return [copy('safety_unavailable')]
    if v is None:
        return [copy('safety_failed')]
    if v.get('verdict') == 'unverifiable':
        names = {'max_deficit_cap': 'limit_cap', 'calorie_floor': 'limit_floor'}
        missing = [copy(names.get(key, 'limit_input'))
                   for key in v.get('limits_missing') or []]
        return [copy('safety_unverifiable', limits=', '.join(dict.fromkeys(missing))
                     or copy('limit_input'))]
    if v.get('verdict') == 'refuse':
        line = gate.why_line(v)
        if hoist:
            line = '%s (%+d kcal)' % (line, hoist)
        return [copy('safety_refused', reason=line)]
    return []


def read(conn, life, day, stats=None, carry=None):
    if stats is None:
        # The kit's measurement-aware reader (shared with the macro kernel):
        # a logged weight_kg beats the config profile value. Older kits
        # without it keep the config-only read.
        reader = getattr(life, 'body_stats_for_conn', None)
        stats = reader(conn) if reader else life.load_body_stats()
    iso = day.isoformat() if hasattr(day, 'isoformat') else str(day)
    t = dict(life.targets_for_date(iso, stats=stats, conn=conn))
    rules = calorie_rules()
    cfg = dict(conn.execute('SELECT key, value FROM config'))
    def number(key, default=None):
        import math
        try:
            value = float(cfg[key])
            return value if math.isfinite(value) else default
        except (KeyError, TypeError, ValueError):
            return default
    bmr = number('calorie_bmr', t['bmr'])
    forward = rules.forward_terms(conn, iso, stats, bmr)
    chosen, surplus = forward['deficit'], forward['surplus']
    activity = forward['activity']
    m = dict(middle=forward['maintenance'], neat=dict(neat=forward['neat'],
                 other_neat_kcal=forward['other_neat']))
    # Stored corruption is a product diagnostic. Readers remain read-only;
    # the update hook repairs the mirror atomically with an archive.
    raw = dict(bmr=bmr, neat=t['neat'], deficit=stats.get('deficit_kcal', 0),
               surplus=stats.get('surplus_kcal', 0), exercise=0, carry=0,
               target=t['base_goal'], other_neat=number('other_neat_kcal'),
               maintenance=number('maintenance_mid'))
    rules.invariant(raw, chosen, where='stored mirror render')
    # The kit supplies exercise selection/calibration only. A stale settled
    # target can never select a deficit or NEAT term on this surface.
    burn = round(t['eff_goal'] - t['base_goal'])
    balance = chosen - surplus
    component_base = m['middle'] - balance
    stored_base = number('maintenance_mid', m['middle']) - balance
    if number('calorie_target_kcal') is not None and abs(stored_base - number('calorie_target_kcal')) > 1:
        rules.report_failure(['stored target differs from forward terms'], raw, 'stored target render')
    t.update(bmr=round(bmr), neat=m['neat']['neat'], deficit=balance,
             other_neat_kcal=m['neat']['other_neat_kcal'], chosen_deficit_kcal=chosen,
             maintenance_mid=m['middle'], base_goal=component_base,
             eff_goal=component_base + burn, step_basis=activity)
    if carry is None:
        carry = 0
        mod = _skill('carryover')
        if mod:
            import datetime
            try:
                r = mod.compute(conn, life, datetime.date.fromisoformat(iso))
            except Exception:
                r = {}  # same fail-closed carry contract as the brief
            if r.get('applicable'):
                carry = r.get('cut_kcal') or 0
    carry = max(0, round(carry or 0))
    burn = round(t['eff_goal'] - t['base_goal'])
    base = max(0, t['base_goal'] - carry)
    gate = _skill('calorie_gate')
    verdict, hoist = None, 0
    if gate:
        db = conn.execute('PRAGMA database_list').fetchone()[2]
        verdict = gate.evaluate(t.get('deficit'), base, t.get('bmr'),
                                stats.get('sex'), db_path=db)
        permitted = gate.permitted_base(verdict, base, t.get('deficit'))
        hoist = max(0, permitted - base)
        base += hoist
    t.update(base_goal=round(base), eff_goal=round(base + burn),
             carry_kcal=carry, gate_report={'verdict': verdict, 'hoist': hoist})
    t['adjustment'] = 0
    remember_formula(t)
    render_invariant(t, where='daily card/workbench')
    # Preserve the existing card attribution copy; actual provenance remains
    # structured in step_basis. No unapproved step-source sentences.
    t['source_note'] = source_note(conn, iso, dict(stats, avg_steps=activity['steps']))
    try:
        t['macros'] = life.compute_macro_goals(t['eff_goal'], stats)
    except Exception:
        t['macros'] = {}
    return t


def remember_formula(t):
    t['_forward_formula'] = {key: t[key] for key in (
        'bmr', 'neat', 'deficit', 'other_neat_kcal', 'chosen_deficit_kcal',
        'maintenance_mid', 'base_goal', 'eff_goal', 'carry_kcal',
        'burn_ref_kcal', 'burn_kcal') if key in t}


def source_note(conn, iso, stats):
    # Actual-step settlement is deferred until Health supplies daily steps.
    row = conn.execute("SELECT value FROM metric_log WHERE date=? AND metric='steps' "
                       "AND value IS NOT NULL ORDER BY id DESC LIMIT 1", (iso,)).fetchone()
    # targets_for_date currently uses the baseline, even if a step row exists.
    # Only suppress attribution when the target really used those steps.
    if row and float(row[0]) == float(stats.get('avg_steps') or 0):
        return ''
    steps = round(stats.get('avg_steps') or 0)
    if steps:
        return copy('neat_steps', steps=format(steps, ','),
                    status=copy('steps_unused' if row else 'steps_missing'))
    return copy('neat_pattern')


def formula_lines(t, eff_goal=None, carry=None):
    """The two formula lines under the calorie bar. The first term follows the
    goal direction (cut -> reduction, gain -> increase, maintain -> omitted); exercise only
    when above zero; carry and adjustment ride on the second line."""
    if eff_goal is not None:
        t = dict(t, eff_goal=eff_goal)
    if carry is not None:
        t = dict(t, carry_kcal=carry)
    render_invariant(t)
    bal = round(t.get('deficit') or 0)
    first = '\u2514 \uae30\ucd08 {:,}'.format(round(t['bmr']))
    if bal > 0:
        first += ' \u2212 \uac10\ub7c9 {:,}'.format(bal)
    elif bal < 0:
        first += ' + \uc99d\ub7c9 {:,}'.format(-bal)
    second = '\u2514 NEAT {:,}'.format(round(t['neat']))
    burn = round(t.get('burn_ref_kcal') or t.get('burn_kcal') or 0)
    if burn > 0:
        second += ' + \uc6b4\ub3d9 {:,}'.format(burn)
    cut = t.get('carry_kcal', 0) if carry is None else carry
    if cut:
        second += ' \u2212 \uc774\uc6d4 {:,}'.format(round(cut))
    lines = [' ' + first, ' ' + second]
    return lines
