"""One ordering for every detached publisher of the session pin (AHLT-114).

The flow follow-up (`tap_followup.apply`, under the flow lock) and the
post-block pin job (`session-post pin`, under the post lock) render the same
lineup and write the same pin lease, under different guards. Nothing ordered
them: the render that STARTED first could publish LAST and put an older row
back on the owner's screen after a newer one.

`begin` hands out a rising number when a render starts (every state change it
shows was committed before that call); `publish` writes the pin only while no
render that started later has already published. A render that fails to publish
leaves the mark where it was, so an older one can still land. Both calls take
one small leaf lock, never held while another lock is taken.
"""
import fcntl
import json
import os


def _path(state_dir):
    os.makedirs(state_dir, exist_ok=True)
    return os.path.join(state_dir, '.pin-order.json')


class _Marks:
    def __init__(self, state_dir):
        self.path = _path(state_dir)

    def __enter__(self):
        self.lock = open(self.path + '.lock', 'a')
        fcntl.flock(self.lock, fcntl.LOCK_EX)
        try:
            with open(self.path, encoding='utf-8') as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
        self.data = dict(started=int(data.get('started') or 0),
                         published=int(data.get('published') or 0))
        return self

    def save(self):
        tmp = '%s.%d.tmp' % (self.path, os.getpid())
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(self.data, fh)
        os.replace(tmp, self.path)

    def __exit__(self, *exc):
        fcntl.flock(self.lock, fcntl.LOCK_UN)
        self.lock.close()


def begin(state_dir):
    """Number of a render that is about to start (call after the state commit)."""
    with _Marks(state_dir) as marks:
        marks.data['started'] += 1
        marks.save()
        return marks.data['started']


PUBLISHED, SUPERSEDED, FAILED = 'published', 'superseded', 'failed'


def publish(state_dir, token, write):
    """Run `write()` (returns truthy when the pin went out) unless a later
    render already published: PUBLISHED, SUPERSEDED (nothing to retry) or FAILED."""
    with _Marks(state_dir) as marks:
        if token < marks.data['published']:
            return SUPERSEDED
        if not write():
            return FAILED
        marks.data['published'] = token
        marks.save()
        return PUBLISHED
