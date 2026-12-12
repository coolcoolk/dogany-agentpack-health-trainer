"""Load the diet-status daily target carrier (one implementation)."""
import importlib.util
import os
import sys
_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
for _base in ('skills-bundle', '.claude/skills', '.claude/skills-bundle'):
    _path = os.path.join(_root, _base, 'diet-status', 'daily_target.py')
    if os.path.isfile(_path):
        _spec = importlib.util.spec_from_file_location('diet_daily_target', _path)
        _mod = importlib.util.module_from_spec(_spec)
        sys.modules[_spec.name] = _mod
        _previous = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            _spec.loader.exec_module(_mod)
        finally:
            sys.dont_write_bytecode = _previous
        read, formula_lines = _mod.read, _mod.formula_lines
        safety_notices = _mod.safety_notices
        render_invariant = _mod.render_invariant
        break
else:
    raise ImportError('diet-status/daily_target.py missing')
