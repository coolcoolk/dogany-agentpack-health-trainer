"""Post-block display helpers. Owner intent is supplied as typed flow events."""
import re


def finish_answer(st):
    import post_blocks as PB
    env = (st or {}).get('env') or {}
    code = (st or {}).get('split')
    blocks = PB.plan(env.get('program'), code, db_path=env.get('db'))
    names = ' → '.join(PB.block_say(b) for b in blocks) or PB.t('health.post.finish_none')
    bike = any(re.search(r'자전거|사이클|싸이클|bike|cycle', b.get('name', ''), re.I) for b in blocks)
    offer = PB.t('health.post.start_offer' if bike else 'health.post.bike_offer')
    return PB.t('health.post.finish_answer', day=code or '', blocks=names, offer=offer)



def parse(st, raw):
    """Retired text router; callers must supply an explicit flow event."""
    return None
