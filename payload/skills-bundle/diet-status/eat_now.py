#!/usr/bin/env python3
"""
"What do I eat now" -- the owner-picked answer shape, built in code.

    <slot> remaining: protein Ng . Nkcal (rounded, "about")
    home line     : food the owner keeps at home that fits the slot
    delivery line : food the owner orders repeatedly that fits the slot
    shake line    : a planned protein shake, its own line, never in a meal

Order: slot fit (the food's logged clock times / slot labels vs the slot
ahead) -> at home (home_stock.py, the kit pantry) -> repeat delivery
(normalized name, >= 2 distinct days, shared-plate event days excluded: >= 4
dishes in one slot that day, and only main dishes count). Numbers come from
suggest.py's plan (the same remainder the card draws, planned entries and the
per-meal protein ceiling already applied); this module only rounds and words
them. A line without data is omitted. Never says a once-eaten food is usual.

Empty home list: ONE question (config home_stock_asked marks it asked), no
combos. Planned shakes come in through --planned (name, optional "at" HH:MM).

Usage:
  eat_now.py [--date D] [--carry-kcal N] [--now HH:MM] [--no-mark]
             [--planned JSON]...
Prints one JSON object; `message` is the text to relay verbatim.
"""
import argparse
import datetime
import importlib.util
import json
import os
import re
import statistics
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
SLOT_FIT_MIN = 150               # a logged clock within this of the slot anchor fits
EVENT_DISHES = 4                 # >= this many rows in one slot-day = shared plate
MAIN_KCAL, MAIN_PROTEIN = 250, 15
DELIVERY_MIN_DAYS = 2
PROTEIN_SHARE_ENOUGH = 0.6
STAPLE_DENSITY = 3.0             # g protein per 100 kcal: below = a carb staple
SHAKE_WORDS = ('\uc250\uc774\ud06c', '\uc26c\uc774\ud06c', '\uc170\uc774\ud06c', '\ud504\ub85c\ud2f4', '\ub2e4\uc774\ub9c8\ud0c0\uc774\uc988', 'iso100',
               '\ud30c\uc6b0\ub354', 'whey', 'protein', 'shake')
ASK_HOME = '\uc9d1\uc5d0 \ub298 \ub450\uace0 \ub4dc\uc2dc\ub294 \uac83 \uc788\uc73c\uc138\uc694? (\uc608: \ub2ed\uac00\uc2b4\uc0b4, \ud587\ubc18) \ub9d0\uc500\ud574 \uc8fc\uc2dc\uba74 \uae30\uc5b5\ud574 \ub458\uac8c\uc694.'


def _sibling(name):
    mod = sys.modules.get('dietstatus_' + name)
    if mod is not None:
        return mod
    path = os.path.join(_HERE, name + '.py')
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location('dietstatus_' + name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules['dietstatus_' + name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = prev


def is_shake(name):
    n = str(name or '').lower()
    return any(w in n for w in SHAKE_WORDS)


def _offset_hours(life):
    raw = os.environ.get('AGENT_TZ_OFFSET_HOURS')
    if raw in (None, '') and life is not None:
        try:
            raw = life._card_tz_offset()
        except Exception:        # noqa: BLE001
            raw = None
    try:
        return float(raw) if raw not in (None, '') else 0.0
    except (TypeError, ValueError):
        return 0.0


def _clock_min(created_at, off):
    """Local minutes after midnight of a kit created_at (UTC ISO), or None."""
    try:
        t = datetime.datetime.strptime(str(created_at)[:19], '%Y-%m-%dT%H:%M:%S')
    except ValueError:
        return None
    t += datetime.timedelta(hours=off)
    return t.hour * 60 + t.minute


def _bare(name):
    """Display name: trailing "(...)" portions and the planned tag dropped."""
    n = str(name or '').strip()
    while True:
        m = re.sub(r'\s*\([^()]*\)\s*$', '', n)
        if m == n or not m:
            return m or n
        n = m


def logged(life, sg, today, window):
    """Eaten rows (planned skipped) of the window before today, with the
    local clock minute and the size of their slot-day."""
    lo = (today - datetime.timedelta(days=window)).isoformat()
    conn = life.get_conn()
    try:
        rows = conn.execute(
            'SELECT date, meal, name, kcal, protein, created_at FROM '
            + life.MEALS_V32 + ' WHERE date >= ? AND date < ? ORDER BY date, id;',
            (lo, today.isoformat())).fetchall()
    finally:
        conn.close()
    off = _offset_hours(life)
    out, size = [], {}
    for date, meal, name, kcal, protein, created in rows:
        if sg._strip_planned(name) is None or not kcal or float(kcal) <= 0:
            continue
        size[(date, meal)] = size.get((date, meal), 0) + 1
        out.append({'date': date, 'meal': meal or '', 'name': name,
                    'kcal': float(kcal), 'protein': float(protein or 0),
                    'min': _clock_min(created, off)})
    for r in out:
        r['dishes'] = size[(r['date'], r['meal'])]
    return out


def slot_fits(rows, slot, anchor):
    """Any logged row of the food sits in this slot (label) or within
    SLOT_FIT_MIN of a clock anchor (the slot's, and now)."""
    anchors = anchor if isinstance(anchor, (tuple, list)) else (anchor,)
    return any(r['meal'] == slot or (r['min'] is not None and any(
        abs(r['min'] - a) <= SLOT_FIT_MIN for a in anchors)) for r in rows)


def delivery_candidates(life, rows, slot, anchor, home_names):
    """Foods eaten as a main dish on >= 2 distinct days outside shared plates,
    fitting the slot, not at home, not a shake."""
    groups = {}
    for r in rows:
        if is_shake(r['name']):
            continue
        key = life.normalize_food_key(r['name']) or r['name']
        groups.setdefault(key, []).append(r)
    out = []
    for key, rs in groups.items():
        mains = [r for r in rs if r['dishes'] < EVENT_DISHES
                 and (r['kcal'] >= MAIN_KCAL or r['protein'] >= MAIN_PROTEIN)]
        days = {r['date'] for r in mains}
        if len(days) < DELIVERY_MIN_DAYS or not slot_fits(mains, slot, anchor):
            continue
        name = _bare(rs[-1]['name'])
        if any(h and (h in key or key in h) for h in home_names):
            continue
        out.append({'name': name, 'days': len(days),
                    'kcal': round(statistics.median(r['kcal'] for r in mains)),
                    'protein': round(statistics.median(r['protein'] for r in mains), 1)})
    return out


def home_candidates(card, hs, rows, stock, slot, anchor):
    """Home items fitting the slot, with numbers where the sources have them
    (food cache > the owner's logged serving); shakes excluded."""
    out = []
    for it in stock:
        if is_shake(it['name']):
            continue
        key = hs.compact(it['name'])
        seen = [r for r in rows if key and (key in hs.compact(r['name'])
                                            or hs.compact(_bare(r['name'])) in key
                                            and hs.compact(_bare(r['name'])))]
        if seen and not slot_fits(seen, slot, anchor):
            continue             # eaten only at other times of day
        rc = card.resolve_candidate({'name': it['name']})
        out.append({'name': it['name'], 'found': bool(rc.get('found')),
                    'kcal': float(rc.get('kcal') or 0),
                    'protein': float(rc.get('protein') or 0)})
    return out


def pick_home(cands, goal_p, budget_k, ceiling):
    """Up to two home items: the densest protein first, a second only to
    finish the protein (or a carb staple when the first already covers it)."""
    known = sorted((c for c in cands if c['found'] and 0 < c['kcal'] <= budget_k),
                   key=lambda c: -c['protein'])
    if not known:
        return [c['name'] for c in cands if not c['found']][:2]
    chosen = [known[0]]
    psum, ksum = known[0]['protein'], known[0]['kcal']
    for c in known[1:]:
        if ksum + c['kcal'] > budget_k:
            continue
        if psum < PROTEIN_SHARE_ENOUGH * goal_p and 0 < c['protein'] \
                and psum + c['protein'] <= ceiling:
            chosen.append(c)
            break
        if psum >= PROTEIN_SHARE_ENOUGH * goal_p and ksum < 0.7 * budget_k \
                and c['protein'] * 100.0 / c['kcal'] < STAPLE_DENSITY:
            chosen.append(c)
            break
    return [c['name'] for c in chosen]


def pick_delivery(cands, goal_p, budget_k, ceiling):
    ok = [c for c in cands if c['kcal'] <= budget_k and c['protein'] <= ceiling]
    ok.sort(key=lambda c: (-(min(c['protein'], goal_p) / float(goal_p or 1)),
                           -c['days'], c['kcal']))
    return ok[0]['name'] if ok else None


def shake_line(planned):
    for p in planned or ():
        p = p if isinstance(p, dict) else {'name': str(p)}
        if not is_shake(p.get('name')):
            continue
        at = re.match(r'^(\d{1,2}):\d{2}$', str(p.get('at') or ''))
        sc = re.search(r'(\d+(?:\.\d+)?)\s*\uc2a4\ucff1', str(p.get('name')))
        head = '%d\uc2dc ' % ((int(at.group(1)) % 12) or 12) if at else ''
        return '\U0001f964 %s\uc250\uc774\ud06c%s\uc740 \ub530\ub85c' % (head, (' %s\uc2a4\ucff1' % sc.group(1)) if sc else '')
    return None


def _round(v, step):
    return int(round(v / float(step))) * step


def answer(day, now=None, planned=(), card=None, window=60, suggestion=None):
    sg = _sibling('suggest')
    card = card or sg._card()
    life = card.life
    sl = suggestion if suggestion is not None else sg.shortlist(
        day, card=card, now=now, planned=planned, window=window)
    out = {'date': sl['date'], 'status': sl['status'], 'lines': [],
           'ask_home': False, 'message': ''}
    plan = sl.get('plan')
    if plan is None:
        out['message'] = '\uc624\ub298\uc740 \ub0a8\uc740 \uce7c\ub85c\ub9ac\uac00 \uc5c6\uc5b4\uc694.'
        return out
    if plan['meals']:
        m = plan['meals'][0]
        slot, prot, kcal = m['slot'], m['protein_g'], m['kcal']
    else:
        slot, prot, kcal = '\uc624\ub298', plan['remaining_protein_g'], plan['remaining_kcal']
    hh, mm = (int(x) for x in plan['now'].split(':'))
    anchor = (dict(sg.SLOT_CLOCK).get(slot, 18 * 60), hh * 60 + mm)
    out['slot'] = slot
    lines = ['%s \ub0a8\uc740 \uc591: \ub2e8\ubc31\uc9c8 %dg \u00b7 %dkcal \uc815\ub3c4' % (slot, _round(prot, 5),
                                                      _round(kcal, 50))]
    hs = _sibling('home_stock')
    today = datetime.date.fromisoformat(sl['date'])
    rows = logged(life, sg, today, window)
    stock = hs.stock()
    ceiling = plan['ceiling_g']
    cands = home_candidates(card, hs, rows, stock, slot, anchor)
    home = pick_home(cands, prot, kcal, ceiling) if prot > 0 and kcal > 0 else []
    if home:
        lines.append('\U0001f3e0 \uc9d1\uc5d0 \uc788\ub294 \uac78\ub85c: ' + ' + '.join(home))
    homekeys = [hs.compact(s['name']) for s in stock]
    dv = pick_delivery(delivery_candidates(life, rows, slot, anchor, homekeys),
                       prot, kcal, ceiling) if prot > 0 and kcal > 0 else None
    if dv:
        lines.append('\U0001f6f5 \uc2dc\ucf1c \uba39\ub294\ub2e4\uba74: ' + dv)
    sh = shake_line(planned)
    if sh:
        lines.append(sh)
    if not stock and not hs.was_asked():
        out['ask_home'] = True
        lines.append(ASK_HOME)
    out.update(lines=lines, home=home, delivery=dv, message='\n'.join(lines),
               remaining={'protein_g': prot, 'kcal': kcal})
    return out


def main(argv):
    ap = argparse.ArgumentParser(prog='eat_now.py')
    ap.add_argument('--date', default=None)
    ap.add_argument('--carry-kcal', type=int, default=0)
    ap.add_argument('--now', default=None)
    ap.add_argument('--planned', action='append', default=[])
    ap.add_argument('--no-mark', action='store_true',
                    help='do not record that the home-list question was asked')
    a = ap.parse_args(argv)
    sg = _sibling('suggest')
    now = None
    if a.now:
        hh, mm = (int(x) for x in a.now.split(':'))
        base = (datetime.date.fromisoformat(a.date) if a.date
                else sg.local_now().date())
        now = datetime.datetime.combine(base, datetime.time(hh, mm))
    planned = []
    for p in a.planned:
        try:
            planned.append(json.loads(p))
        except ValueError:
            planned.append({'name': p})
    day = {}
    if a.date:
        day['date'] = a.date
    if a.carry_kcal:
        day['carry_kcal'] = a.carry_kcal
    res = answer(day, now=now, planned=planned)
    if res.get('ask_home') and not a.no_mark:
        _sibling('home_stock').mark_asked(res['date'])
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
