#!/usr/bin/env python3
"""
HOME STOCK -- the foods the owner keeps at home, read and kept through the
kit's pantry verbs. No schema of its own: the list IS the kit's consumable
`food_pantry` owned items (shop-owned-add / shop-owned-list, quantity through
shop-stock-set / -use / -empty), so the kit's own cooking and meal-add
(--from-stock) paths see the same list.

Verbs (stdout is one JSON object):
  home_stock.py list                       what is at home now
  home_stock.py record "a, b, c"           these are at home (stock unknown)
  home_stock.py bought "a, b"              restocked (same as record; adds a
                                           lot again when the item was used up)
  home_stock.py out "NAME"                 ran out / ate it all
  home_stock.py use "NAME" 2 --key MEAL_ID decrement a known quantity
  home_stock.py asked                      the "what do you keep" question was
                                           asked (config home_stock_asked)

An unknown quantity stays "in stock" (quantity null); a decrement only happens
when the caller knows the quantity. Nothing here guesses a number.
"""
import datetime
import json
import os
import re
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
CATEGORY = 'food_pantry'
ASKED_KEY = 'home_stock_asked'


def kit_path():
    mod = sys.modules.get('kit_life')
    f = getattr(mod, '__file__', None)
    return f or os.path.join(_PROJECT_ROOT, 'database', 'kit_life.py')


def kit(*args):
    """One kit verb -> (stdout lines, exit code)."""
    p = subprocess.run([sys.executable, kit_path()] + [str(a) for a in args],
                       capture_output=True, text=True, env=dict(os.environ))
    return [l for l in p.stdout.splitlines() if l.strip()], p.returncode


def compact(s):
    return re.sub(r'[\s\W_]+', '', str(s or '')).lower()


def stock():
    """[{owned_id, item_id, name, aliases, quantity, unit}] -- food at home,
    in_use only (the kit's lots() already drops used-up lots)."""
    lines, rc = kit('shop-owned-list', '--category', CATEGORY)
    out = []
    for l in lines:
        if not l.startswith('STOCK\t'):
            continue
        try:
            r = json.loads(l.split('\t', 1)[1])
        except ValueError:
            continue
        try:
            r['aliases'] = json.loads(r.get('aliases') or '[]')
        except ValueError:
            r['aliases'] = []
        out.append(r)
    return out


def match(items, words):
    """Items whose name/alias contains `words` (or the reverse), compacted."""
    key = compact(words)
    if not key:
        return []
    hit = []
    for it in items:
        for n in [it['name']] + list(it.get('aliases') or ()):
            c = compact(n)
            if c and (key in c or (len(c) >= 2 and c in key)):
                hit.append(it)
                break
    return hit


def split_names(text):
    return [n.strip() for n in re.split(r'[,\n/\u3001]|\s*\ubc0f\s*', str(text or '')) if n.strip()]


def record(names, on=None):
    """Add each name as owned food unless it is already in stock. -> {added, already}."""
    have = stock()
    on = on or datetime.date.today().isoformat()
    added, already = [], []
    for n in names:
        if match(have, n):
            already.append(n)
            continue
        lines, rc = kit('shop-owned-add', '--name', n, '--category', CATEGORY,
                        '--new', '--new-confirmed', '--on', on)
        (added if rc == 0 else already).append(n)
    return {'added': added, 'already': already}


def out(words):
    """Mark every home item matching `words` used up (shop-stock-empty)."""
    words = re.sub(r'\s*(\ub2e4\s*)?(\uba39\uc5c8|\ub5a8\uc5b4\uc84c|\uc5c6\uc5b4|\ub05d\ub0ac).*$', '', str(words or ''))
    stamp = datetime.datetime.now().strftime('%Y%m%dT%H%M%S%f')
    emptied = []
    for it in match(stock(), words):
        lines, rc = kit('shop-stock-empty', it['item_id'], '--key',
                        'home-out:%s:%s' % (it['item_id'], stamp))
        if rc == 0:
            emptied.append(it['name'])
    return {'emptied': emptied}


def use(words, quantity, key, unit='pack'):
    """Decrement a KNOWN quantity (meal-add --from-stock does the same through
    the kit). -> {used: [(name, state)]}."""
    used = []
    for it in match(stock(), words)[:1]:
        lines, rc = kit('shop-stock-use', it['item_id'], quantity, '--unit',
                        unit, '--key', key)
        used.append({'name': it['name'], 'state': (lines[0].split('\t')[-1]
                                                   if lines else 'error')})
    return {'used': used}


def was_asked():
    lines, rc = kit('config-get', ASKED_KEY)
    return rc == 0 and bool(lines)


def mark_asked(day=None):
    kit('config-set', '%s=%s' % (ASKED_KEY, day or datetime.date.today().isoformat()))


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    verb, rest = argv[0], argv[1:]
    if verb == 'list':
        res = {'home': [{k: s.get(k) for k in ('name', 'quantity', 'unit')}
                        for s in stock()]}
    elif verb in ('record', 'bought'):
        res = record(split_names(' '.join(rest)))
    elif verb == 'out':
        res = out(' '.join(rest))
    elif verb == 'use' and len(rest) >= 4 and rest[-2] == '--key':
        res = use(' '.join(rest[:-3]), rest[-3], rest[-1])
    elif verb == 'asked':
        mark_asked()
        res = {'asked': True}
    else:
        print(__doc__)
        return 2
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
