#!/usr/bin/env python3
"""loading_side_refresh.py -- a loaded-hand choice reaches the live card.

The owner said which hand holds the dumbbell while a single-leg lift was in
progress. The preference file alone changes nothing on screen: the cue is
posted once per lift. This re-serves the lift's current card by code, its tip
being the saved sentence (cue.take_side_tip), so the model never has to
re-send anything. Never raises; no session in progress means nothing to do.
"""
import glob
import os
import re


def run(exercise):
    """-> list of session ids whose card was re-served."""
    served = []
    try:
        import cue
        import flow_adapter
        import session_flow as F
        for path in sorted(glob.glob(os.path.join(F.flow_dir(), '*.json'))):
            stem = os.path.basename(path)[:-5]
            if not re.fullmatch(r'\d+', stem):
                continue
            st = F.load(int(stem)) or F.load(stem)
            if not st or st.get('state') not in F.ACTIVE or not st.get('lift'):
                continue
            name = st['lift']
            cue_name = (st['plan'].get(name) or {}).get('cue_name') or name
            if exercise not in (name, cue_name):
                continue
            if not cue.note_side_change(stem, cue_name):
                continue
            receipt = flow_adapter._step_and_post(stem, 'refresh', {}, return_receipt=True)
            if receipt and receipt.get('posted'):
                served.append(stem)
    except Exception:  # noqa: BLE001 -- the preference is already saved
        pass
    return served
