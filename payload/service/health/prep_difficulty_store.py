"""prep_difficulty_store.py -- each mat drill's difficulty, rated once per user.

Owner 2026-11-17: the order is easy -> hard by how hard the drill is to PERFORM
(segmental spine control, balance, limb coordination), not by joint load; the
rating is stored and reused; the owner's own correction wins; no drill is
named in code or data here. The store is a per-user sidecar next to prep.yaml
(files/program/prep_difficulty.json, outside the pack payload):

    {"ratings": {<drill code>: {"difficulty": int, "basis": str,
                                "source": "model" | "owner", "words": str?}}}

The model rates a drill only while it has no entry; an owner entry is never
replaced by a model rating. Effective value = the stored entry.
"""
import json
import os

NAME = 'prep_difficulty.json'

# The one statement of the rating criteria: the consult move and the
# one-time rating of an existing program both hand it to the model.
CRITERIA = ('Rate how hard each listed drill is TO PERFORM, on one scale for all '
            'sessions, easiest lowest. Performance demand, not joint load: segmental spine control '
            '(moving the spine joint by joint) is harder; balance (holding position on a small base, '
            'one leg, travelling) is harder; coordinating limbs together or crosswise is harder; '
            'larger range and braced trunk add demand. Caution sites decide WHICH drills are listed, '
            'never how hard a drill is rated: do not lower or raise a rating for a joint load.')


def path_for(program):
    return os.path.join(os.path.dirname(os.path.abspath(program)), NAME)


def load(program):
    try:
        with open(path_for(program), encoding='utf-8') as fh:
            doc = json.load(fh)
        ratings = doc.get('ratings')
        return {k: v for k, v in ratings.items()
                if isinstance(v, dict) and type(v.get('difficulty')) is int and v['difficulty'] > 0
                and isinstance(v.get('basis'), str) and v['basis'].strip()} if isinstance(ratings, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def _save(program, ratings):
    path = path_for(program)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump({'ratings': ratings}, fh, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def judgment(entry):
    """The fields a prep row carries."""
    return {'difficulty': entry['difficulty'], 'difficulty_basis': entry['basis']} if entry else {}


def record_model(program, rated):
    """rated: {code: (difficulty, basis)}. Never replaces an existing entry."""
    ratings = load(program)
    for code, (value, basis) in rated.items():
        if code not in ratings:
            ratings[code] = {'difficulty': value, 'basis': ' '.join(basis.split()), 'source': 'model'}
    _save(program, ratings)
    return ratings


def owner_override(program, code, words, difficulty=None, direction=None):
    """Owner correction. Either an explicit rating, or `direction`
    ('harder' | 'easier'): move past the nearest drill on that side."""
    ratings = load(program)
    if code not in ratings:
        raise ValueError('no stored rating for %s' % code)
    words = ' '.join(str(words or '').split())
    if not words:
        raise ValueError('owner words required')
    if difficulty is None:
        here = ratings[code]['difficulty']
        if direction == 'harder':
            above = sorted(v['difficulty'] for k, v in ratings.items() if k != code and v['difficulty'] > here)
            difficulty = (above[0] + 1) if above else here + 1
        elif direction == 'easier':
            below = sorted((v['difficulty'] for k, v in ratings.items() if k != code and v['difficulty'] < here),
                           reverse=True)
            difficulty = (below[0] - 1) if below else here - 1
            if difficulty < 1:
                shift = 1 - difficulty
                for v in ratings.values():
                    v['difficulty'] += shift
                difficulty = 1
        else:
            raise ValueError('difficulty or direction (harder|easier) required')
    if type(difficulty) is not int or difficulty < 1:
        raise ValueError('difficulty must be a positive integer')
    ratings[code] = dict(ratings[code], difficulty=difficulty, basis=words, source='owner', words=words)
    _save(program, ratings)
    return ratings[code]


def overlay(prep, program):
    """Serve-time view of a loaded prep document: every general mat row that
    has a stored rating carries it (it beats the value written in the file),
    and the day's mat rows ascend by it. The stored file is never rewritten.
    A day with any unrated mat row keeps its saved order.

    `unrated(prep)` lists the codes still to rate."""
    ratings = load(program)
    if not ratings or not isinstance(prep, dict):
        return prep
    from prep_sequence import ranked_mat_item, order_mat_items
    catalog = prep.get('drills')
    for blocks in (prep.get('days') or {}).values():
        rows = blocks if isinstance(blocks, list) else (blocks.get('prep') if isinstance(blocks, dict) else None)
        if not isinstance(rows, list):
            continue
        ranked = [i for i in rows if ranked_mat_item(i, catalog)]
        if not ranked or any(i.get('code') not in ratings for i in ranked):
            continue  # one scale per day: a partly rated day keeps its saved order
        for item in ranked:
            item.update(judgment(ratings[item['code']]))
        rows[:] = order_mat_items(rows, catalog)
    return prep


def unrated(prep, program):
    """General mat drill codes of this prep document without a stored rating."""
    from prep_sequence import ranked_mat_item
    ratings, out = load(program), []
    for blocks in (prep.get('days') or {}).values():
        rows = blocks if isinstance(blocks, list) else (blocks.get('prep') if isinstance(blocks, dict) else None)
        for item in rows or []:
            if (ranked_mat_item(item, prep.get('drills')) and item['code'] not in ratings
                    and item['code'] not in out):
                out.append(item['code'])
    return out
