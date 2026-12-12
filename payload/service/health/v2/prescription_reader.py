"""Isolated v2 reader process; legacy calculation remains unchanged on disk."""
import json
import os
from pathlib import Path
import sys
import tempfile

# Importing the hook locates its retained, pinned legacy service readers.
from v1_prescription import bridge
from start_loads import captured_anchor, anchored_prescription, estimated_prescription


def calculate(context, request, directory):
    result = bridge.calculate(context, request, directory)
    if request['reason'] == 'start':
        slot = context['slots'][request['slot_id']]['source']
        anchor = captured_anchor(context, request['member_id'], slot)
        if anchor:
            result = anchored_prescription(result, anchor, slot, Path(directory)/'v1.db')
        else:
            result = estimated_prescription(result, context, request['member_id'], slot,
                                            Path(directory)/'v1.db', request['session_id'])
    return result


if __name__ == '__main__':
    data = json.load(sys.stdin)
    with tempfile.TemporaryDirectory(prefix='v2-prescription-') as scratch:
        os.environ['LIFEKIT_HEALTH_STATE_DIR'] = scratch
        os.environ['WARG_DATA_DIR'] = scratch
        print(json.dumps(calculate(data['context'], data['request'], scratch), ensure_ascii=True))
