"""One wrap-up plate offer, bound to its native option callback.

The bridge opens the model turn and consumes option menus once. The prompt
hook additionally claims the persisted offer before using the kit's management
verb. When delivered, skill activation follows dogany-lifekit-setup. Off-domain
kit installs omit shopping-session; their plate-only adapter uses the installed
kit verbs and renderer directly. Explicit manage-set consent overrides BUNDLE_*.
"""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
import unicodedata

import training_gear as G
from ui_labels import i18n

PREFIX = 'opt:plate-buy:'
MAX_AGE = 6 * 3600
STALE_CONTEXT = (
    '[plate product search / pack_health] This plate-search callback is stale '
    'or already consumed. Do not treat its button label as a new shopping '
    'request. Do not enable shopping, run shopping-session, search, or ask '
    'another question. This turn must remain silent.')


def state_dir(root):
    return Path(os.environ.get('LIFEKIT_HEALTH_STATE_DIR') or root / 'files/program')


@contextlib.contextmanager
def ledger(root):
    path = state_dir(root) / '.plate-shopping.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            data = {}
        yield data
        fd, tmp = tempfile.mkstemp(prefix='.plate-shopping-', dir=path.parent)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(data, stream, ensure_ascii=False)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


def offer(root, db, question, day):
    """Return the same card on answer retries; old offers cannot target a new one."""
    context = question.get('context') or {}
    identity = [os.path.realpath(db), question['place'], str(day), question.get('context')]
    if context.get('stall_episode') is not None:
        identity = [identity[0], question['place'], context['name'], context['stall_episode']]
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    with ledger(root) as data:
        row = next((r for r in data.values() if r['key'] == key), None)
        if row is None:
            for old in data.values():
                if (old['db'] == identity[0] and old['status'] == 'offered'
                        and old.get('name') == context.get('name')):
                    old['status'] = 'superseded'
            token = secrets.token_hex(12)
            row = dict(key=key, db=identity[0], place=question['place'],
                       name=context.get('name'), session=context.get('session'),
                       callback=PREFIX + token, created=time.time(), status='offered',
                       text=i18n('health.gear.buy_light_plates'),
                       label=i18n('health.gear.find_plate_products'),
                       query=i18n('health.gear.plate_search_query'))
            data[token] = row
        return dict(row)


def post_wrap(root, db, location, session_id, day):
    """Deliver once per lift stall; retries of its first wrap reuse the same card."""
    results = []
    for question in G.plate_buy_candidates(db, location, session_id):
        row = offer(root, db, question, day)
        if row['session'] == session_id:
            results.append(post(root, row))
    return results


def buttons(row):
    return [[dict(text=row['label'], callback_data=row['callback'])]]


def post(root, row):
    import inplace_delivery
    if row['status'] != 'offered' or time.time() - row['created'] > MAX_AGE:
        return True, 'already_handled', None
    push = os.environ.get('WARG_PUSH') or str(root / 'routines/push.sh')
    return inplace_delivery.deliver('plate-buy:' + row['key'], row['text'],
        push, str(state_dir(root)), buttons=buttons(row))


def norm_sha(text, keep_space=False):
    text = unicodedata.normalize('NFC', text)
    if not keep_space:
        text = ''.join(text.split())
    return hashlib.sha256(text.encode()).hexdigest()


def kit_state(cli, root, verb, *args):
    result = subprocess.run([str(cli), verb, 'shopping', *args, '--json'],
        cwd=root, env=dict(os.environ, KIT_LIFE_AGENT_ROOT=str(root)),
        capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise ValueError('shopping management verb failed: ' + verb)
    rows = json.loads(result.stdout)
    if (not isinstance(rows, list) or len(rows) != 1
            or rows[0].get('module') != 'module_shopping'
            or rows[0].get('state') not in ('on', 'off')):
        raise ValueError('invalid shopping management receipt')
    return rows[0]['state']


def start(root, prompt):
    """UPS context for a current, delivered offer. Never classify owner prose."""
    try:
        inbound = json.loads((root / '.telegram_bot/inbound-context.json').read_text())
    except FileNotFoundError:
        return None
    callback = inbound.get('callback_data', '')
    age = time.time() - inbound.get('ts', 0)
    if (inbound.get('source') != 'callback' or not callback.startswith(PREFIX)
            or not 0 <= age <= 120 or inbound.get('forwarded')
            or inbound.get('text_sha') != norm_sha(prompt, keep_space=True)):
        return None
    token = callback[len(PREFIX):]
    with ledger(root) as data:
        row = data.get(token)
        if (not row or row['callback'] != callback or row['status'] != 'offered'
                or time.time() - row['created'] > MAX_AGE
                or inbound.get('keyboard') != [row['label']]
                or inbound.get('option_index') != 1
                or inbound.get('bubble_text_sha') != norm_sha(row['text'])
                or G.known(row['db'], row['place'], 'light_plates') is not False):
            return STALE_CONTEXT
        # A valid tap must also identify the actual code-delivered bubble.
        import inplace_delivery
        delivery = inplace_delivery.read_record(str(state_dir(root)), 'plate-buy:' + row['key'])
        if (not delivery or delivery.get('message_id') != inbound.get('message_id')
                or delivery.get('chat_id') != inbound.get('chat_id')):
            return STALE_CONTEXT
        row['status'] = 'claimed'
        row['request_id'] = inbound['request_id']
        query = row['query']
    # Resolve the installed engine with the framework's existing stem resolver.
    import sys
    sys.path.insert(0, str(root / 'routines/lib'))
    from life_engine import stem_in_dir, pinned_stem
    stem = stem_in_dir(str(root / 'database'), exts=('sh',), pin=pinned_stem(str(root)))
    if not stem:
        raise ValueError('shopping kit engine unavailable')
    cli = root / 'database' / (stem + '.sh')
    body = root / '.claude/skills-bundle/shopping-session'
    has_skill = (body / 'SKILL.md').is_file()
    if has_skill:
        # dogany-lifekit-setup's skill-on path; no installer or scheduler.
        link = root / '.claude/skills/shopping-session'
        if link.is_symlink() and link.resolve() != body.resolve():
            raise ValueError('shopping-session link has a different target')
        if not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to('../skills-bundle/shopping-session')
        search = ('Load .claude/skills-bundle/shopping-session/SKILL.md and run the '
                  'shopping-session skill in THIS model turn for ' + json.dumps(query, ensure_ascii=False) + '. ')
    else:
        # A domain subset deliberately has no shopping skill body. Do not fetch
        # publisher files, forge kit ownership receipts or change LIFEKIT/BUNDLE.
        # This pack owns only the plate request; the kit still owns every write,
        # acceptance gate and result card. Load before toggling management so a
        # broken pack delivery cannot enable shopping and then fail to hand off.
        recipe = Path(__file__).with_name('plate_product_search.md').read_text()
        search = ('Use the plate-only kit adapter below in THIS model turn for '
                  + json.dumps(query, ensure_ascii=False) + '. The kit executable is '
                  + json.dumps(str(cli)) + '.\n' + recipe + '\n')
    previous = kit_state(cli, root, 'manage-state')
    if previous == 'off':
        if kit_state(cli, root, 'manage-set', 'on') != 'on':
            raise ValueError('shopping module did not turn on')
    with ledger(root) as data:
        data[token]['status'] = 'started'
        data[token]['previous_module'] = previous
    return ('[plate product search / pack_health] The owner tapped the delivered '
            'plate search button. This tap authorizes enabling shopping and searching '
            'now; shopping management is ON (previously ' + previous.upper() + '). '
            + search +
            'Start the product search immediately, using the kit shop-* verbs and '
            'verified product pages. Do not ask another enable/search confirmation, '
            'budget or preference question before searching. Do not repeat the '
            'workout wrap-up or the buy offer. The kit owns the product results.')
