"""Confirmed bridge photo notices; admission alone is pending delivery.

The framework's push-notice path snapshots the attachment, deduplicates its
stable event id and records the Telegram receipt before reporting delivered.
Resolve it beside the configured push rail so isolated senders stay isolated.
"""
import json
import os
import subprocess
import sys


def deliver(sender, path, event_id, state_dir):
    import inplace_delivery as D
    root = os.path.abspath(os.path.join(os.path.dirname(sender), '..'))
    bridge = os.path.join(root, 'bridge', 'live_surface.py')
    receipt_path = os.path.join(state_dir, '.inplace', event_id + '.photo.json')
    try:
        with open(receipt_path) as fh:
            saved = json.load(fh)
        if saved.get('delivered') is True and saved.get('notice_id') == event_id:
            return True, 'already'
    except (OSError, ValueError):
        pass
    try:
        python = os.path.join(root, 'bridge', 'venv', 'bin', 'python')
        if not os.access(python, os.X_OK):
            python = sys.executable
        p = None
        if os.path.isfile(bridge):
            p = subprocess.run([python, '-B', bridge, 'push-notice', '--root', root,
                '--producer', 'pack-health-finish', '--event-id', event_id, '--photo', path],
                capture_output=True, text=True, timeout=45, cwd=root)
        # An inactive coordinator returns 90 with NO stdout. This is the
        # framework's explicit legacy handoff, not malformed receipt JSON.
        # Never fall back after admission, uncertainty or another bridge error.
        if p is None or p.returncode == 90:
            p = subprocess.run([sender, '--notice-id', event_id,
                '--photo', path], capture_output=True, text=True, timeout=45,
                cwd=root)
            # The non-strict photo rail confirms delivery by exit status;
            # it does not provide a strict JSON message/chat receipt.
            if p.returncode != 0:
                raise ValueError('photo_sender_failed rc=%s stderr=%s' % (
                    p.returncode, (p.stderr or '').strip()[:500]))
            result = dict(ok=True, accepted=True, delivered=True, notice_id=event_id)
        else:
            if p.returncode:
                raise ValueError('photo_bridge_failed rc=%s stderr=%s' % (
                    p.returncode, (getattr(p, 'stderr', '') or '').strip()[:500]))
            try:
                result = json.loads(p.stdout)
            except ValueError:
                raise ValueError('photo_bridge_invalid_receipt rc=0 stdout=%s stderr=%s' % (
                    (p.stdout or '')[:200], (getattr(p, 'stderr', '') or '')[:500]))
        if not isinstance(result, dict):
            raise ValueError('photo_bridge_invalid_receipt_type')
        if (p.returncode or result.get('ok') is not True
                or result.get('accepted') is not True or result.get('delivered') is not True
                or result.get('notice_id') != event_id):
            raise ValueError('photo_delivery_pending_or_failed')
        os.makedirs(os.path.dirname(receipt_path), exist_ok=True)
        temp = receipt_path + '.tmp'
        with open(temp, 'w') as fh:
            json.dump(result, fh)
        os.replace(temp, receipt_path)
        return True, 'delivered'
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        D.record_defect(state_dir, event_id, str(exc))
        return False, str(exc)
