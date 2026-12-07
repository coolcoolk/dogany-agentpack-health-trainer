"""Confirmed prep diff screens and one action bound to the immutable preview."""
import hashlib
import os
from html import escape
import inplace_delivery as D
import row_keyboard
from ui_labels import i18n


def deliver(cx, preview, sa):
    token = preview['id']
    scope = hashlib.sha256(os.path.realpath(cx.program).encode()).hexdigest()[:12]
    key = 'prep-review:%s:%s' % (scope, token)
    # Every byte of the review reaches the owner before the apply action.
    diff = preview['diff'] or i18n('health.prep.review_no_diff')
    for i in range(0, len(diff), 1400):
        text = '<pre>' + escape(diff[i:i+1400]) + '</pre>'
        ok, detail, _ = D.deliver(key + ':diff:%s' % i, text, sa.PUSH,
                                 sa.STATE_DIR, buttons=[])
        if not ok:
            return dict(status='delivery_failed', reason=detail, id=token)
    arm_id = hashlib.sha256(key.encode()).hexdigest()[:8]
    text = i18n('health.prep.review', id=token[:12])
    rows = []
    if preview['applicable']:
        payload = dict(session_id=0, exercise_name='__prep_review__',
            step_buttons={'1': [[i18n('health.prep.review_apply'), 'apply']]},
            step_text={'1': text}, step_validate={'1': '^apply$'}, step_final='1',
            cmd=[os.path.join(os.path.dirname(__file__), 'program-plan'),
                 'prep-apply', '--prep-confirm', token, '--db', cx.db,
                 '--program', cx.program, '--state', cx.state_path],
            confirm_fmt=i18n('health.prep.review_applied'))
        sa.write_callback_file(arm_id, payload, False, [])
        if not os.path.exists(os.path.join(sa.IDRILL_ARM_DIR, arm_id)):
            return dict(status='delivery_failed', reason='arm_not_written', id=token)
        rows, _ = row_keyboard.idrill_rows(arm_id, payload)
    else:
        text = i18n('health.prep.review_edited')
    ok, detail, _ = D.deliver(key + ':action', text, sa.PUSH, sa.STATE_DIR, buttons=rows)
    return dict(status='review_posted' if ok else 'delivery_failed', id=token,
                applicable=preview['applicable'], arm=arm_id if rows else None,
                reason=None if ok else detail)
