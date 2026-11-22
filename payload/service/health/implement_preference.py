"""One-time session implement choice, independent of gear wrap/retro state."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile

HERE = Path(__file__).resolve().parent
HALO_PREFERENCE = 'dumbbell_or_kettlebell'
HALO_CHOICES = ('dumbbell', 'kettlebell')


def _path(db):
    root = Path(os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or HERE.parents[1] / 'files/program')
    key = hashlib.sha256(os.path.realpath(db).encode()).hexdigest()
    return root / '.implement-preferences' / (key + '.json')


def read(db):
    try:
        return json.loads(_path(db).read_text())
    except (OSError, ValueError):
        return {'preferences': {}}


def implement_preference(db):
    """The owner's one-time choice for drills that accept either implement."""
    value = (read(db).get('preferences') or {}).get(HALO_PREFERENCE)
    return value if value in HALO_CHOICES else None


def record_implement_preference(db, value):
    """Store the session choice without touching deferred gear answers."""
    if value not in HALO_CHOICES:
        raise ValueError('implement preference requires dumbbell|kettlebell')
    with _edit(db) as state:
        state.setdefault('preferences', {})[HALO_PREFERENCE] = value


def halo_question(db, drills):
    """Return the pre-mat one-time question only when today's plan needs it."""
    if implement_preference(db) is not None:
        return None
    if not any((d or {}).get('code') == 'dumbbell_halo' for d in drills or ()):
        return None
    return {'say': '\ud5e4\uc77c\ub85c\ub294 \uc5b4\ub5a4 \ub3c4\uad6c\ub85c \ud560\uae4c\uc694?',
            'choices': [('dumbbell', '\ub364\ubca8'), ('kettlebell', '\ucf00\ud2c0\ubca8')]}


def apply_implement_preference(db, drill, lang='ko'):
    """Render a halo with one implement; unknown stays neutral, never either/or."""
    out = dict(drill or {})
    if out.get('code') != 'dumbbell_halo':
        return out
    choice = implement_preference(db)
    labels = {'ko': {'dumbbell': '\ub364\ubca8', 'kettlebell': '\ucf00\ud2c0\ubca8'},
              'en': {'dumbbell': 'Dumbbell', 'kettlebell': 'Kettlebell'}}
    if choice:
        label = labels.get(lang, labels['ko'])[choice]
        out['display'] = '%s %s' % (label, 'Halo' if lang == 'en' else '\ud5e4\uc77c\ub85c')
        out['implement'] = label.lower() if lang == 'en' else label
    else:
        out['display'] = 'Halo' if lang == 'en' else '\ud5e4\uc77c\ub85c'
        out.pop('implement', None)
    return out


@contextlib.contextmanager
def _edit(db):
    path = _path(db)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read(db)
        yield state
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix='.implement-')
        try:
            with os.fdopen(fd, 'w') as fh:
                json.dump(state, fh, ensure_ascii=False)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
