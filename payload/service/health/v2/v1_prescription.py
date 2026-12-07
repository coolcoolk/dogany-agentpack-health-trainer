"""Pinned /2 start-prescription hooks, delegating to the original v1 readers.

The compiler bundle contains source-context.json. It holds source identities,
metadata, recipes and equipment assumptions, never a cached oracle result.
All actuals used in a prescription must arrive in the authorized request.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

CALCULATOR_VERSION = 'v1-preserve/1'
HERE = Path(__file__).resolve().parent
SERVICE = next((p/'service/health' for p in HERE.parents
                if (p/'service/health/v1_bridge.py').is_file()), HERE.parent)
# All legacy dependencies are independently pinned in the installed manifest.
sys.path.insert(0, str(SERVICE))
import v1_bridge as bridge
RULE_DIGEST = bridge.rule_digest()


def prescribed(request, context):
    """Data-only hook implementation; no current/live DB or state lookup."""
    slot_id = request['slot_id']
    source = context['slots'][slot_id]
    if request['rule_digest'] != RULE_DIGEST:
        raise ValueError('stale v1 rules')
    if request['template'] != source['working']:
        raise ValueError('request changed the preserved source template')
    if request['inputs']['calculator_phase'] not in ('progression_ref','ramp_ref'):
        raise ValueError('unknown v1 calculator phase')
    if request['inputs']['calculator_phase'] == 'ramp_ref':
        working = [deepcopy(r) for r in request['current_rows'] if r['set_kind'] != 'ramp']
        if not working:
            raise ValueError('ramp hook requires progression rows')
    else:
        working = None
    with tempfile.TemporaryDirectory(prefix='v1-hook-') as scratch:
        recorder = Path(scratch)/'push-recorder'
        recorder.write_text('#!' + sys.executable + '\n'
            'import json, os, sys\n'
            'with open(os.environ["WARG_CH2_LOG"] + ".calls", "a") as log:\n'
            '    log.write(json.dumps(sys.argv[1:]) + "\\n")\n', encoding='ascii')
        recorder.chmod(0o700)
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', LIFEKIT_HEALTH_STATE_DIR=scratch,
            WARG_DATA_DIR=scratch, WARG_PUSH=str(recorder), WARG_CH2_LOG=scratch+'/ch2',
            WARG_COUNTDOWN_DIR=scratch+'/countdown', WARG_DASHBOARD_FILE=scratch+'/dashboard')
        result = subprocess.run([sys.executable, '-B', str(HERE/'prescription_reader.py')],
            input=json.dumps(dict(context=context, request=request)), text=True,
            capture_output=True, env=env, timeout=90)
        if result.returncode:
            raise ValueError('v1 reader refused: ' + result.stderr[-2000:])
        actual = json.loads(result.stdout)
    rx = actual['prescription']
    template = request['template']
    basis = bridge.fingerprint(dict(rx=rx, ramp=actual['ramps']))
    def row(kind, index, load, count, rir, rest, mode='fixed'):
        unit = template['unit'] if kind != 'ramp' else 'reps'
        floor = template['rir_floor'] if unit=='reps' else None
        if kind=='ramp':
            floor = int(actual['ramp_rir'].removesuffix('+'))
        elif mode=='open_until_rir' and floor is None:
            floor = rx['rx_basis']['measure_rir'][0]
        source_decision = rx if kind!='ramp' else dict(actual['ramps'], rir=actual['ramp_rir'])
        if 'projection' in source:
            ramp_label = (actual['ramps']['rows'][index]['label'] if index<len(actual['ramps']['rows']) else 'r1') if kind=='ramp' else None
            seq = (0 if ramp_label=='bw' else -int(ramp_label.removeprefix('r'))) if kind=='ramp' else index+1
            source_decision = dict(source_decision=source_decision, v1_drill=source['source'],
                v1_probe_rir=kind=='ramp' and bool(actual['ramps']['rows'][index].get(
                    'check', actual['calibration_state']=='estimate')),
                v1_measure_cue=bridge.reader('set-table').measure_cue_line(rx.get('rx_basis'),[]) if mode=='open_until_rir' else None, v1_projection=dict(
                version='v1_occurrence_row/1', source_digest=context['source_digest'],
                slot_id=slot_id, source_identity=source['projection']['source_identity'], source_set_seq=seq))
        return dict(row_ref=slot_id+':'+kind+':'+str(index), source_ref=template['provenance_ref'],
            slot_id=slot_id, block_id=None, set_kind=kind, step_order=index, unit=unit,
            target_reps=count if unit=='reps' else None, target_count=count if unit!='reps' else None,
            target_hold_sec=count if unit=='seconds' else None,
            load_state=('known' if load is not None else template['load_state']), load_g=bridge.grams(load),
            load_basis=template['load_basis'], equipment_ref=source['equipment_ref'],
            rir_band=rir, rir_floor=floor,
            target_rest_ms=rest, target_mode=mode, laterality=deepcopy(template['laterality']),
            basis=dict(decision=rx['progression_applied'] if kind!='ramp' else actual['ramps']['decision'],
                       reason=json.dumps(source_decision, ensure_ascii=True, sort_keys=True), evidence_digest=basis))
    if working is None:
        count = rx.get('target_reps') or template['initial_target']
        working = [row('hold' if template['unit']=='seconds' else 'working', i, rx['weight_kg'],
            count, rx['target_rir'], rx['rest_sec']*1000,
            'open_until_rir' if i==0 and rx.get('rx_basis',{}).get('measure') else 'fixed')
            for i in range(rx['sets'])]
    ramps = []
    if request['inputs']['calculator_phase'] == 'ramp_ref':
        ramps = [row('ramp', i, r['weight_kg'], actual['ramp_reps'][i], None, 0)
                 for i,r in enumerate(actual['ramps']['rows'])]
    transition = actual.get('transition')
    if request['reason'] != 'start':
        originals = request['current_rows']
        actuals = {a['row_ref']:a for a in request['inputs'].get('command_args',{}).get('current_actuals',[])}
        ramps = [deepcopy(r) for r in originals if r['set_kind']=='ramp']
        if request['inputs']['calculator_phase']=='progression_ref':
            resolved = working
            working = [deepcopy(r) for r in originals if r['set_kind']!='ramp']
            classified = (transition or {}).get('classified')
            if classified:
                moved=next(r for r in working if r['row_ref']==classified['row_ref'])
                working.remove(moved); moved['set_kind']='ramp';moved['target_rest_ms']=0
                reason=json.loads(moved['basis']['reason'])
                reason['v1_projection']['source_set_seq']=classified['source_set_seq']
                moved['basis']['reason']=json.dumps(reason,ensure_ascii=True,sort_keys=True)
                ramps.append(moved)
            # Source count changes allocate fresh IDs; performed rows always stay.
            wanted=rx['sets']
            while len(working)<wanted:
                fresh=deepcopy(resolved[min(len(working),len(resolved)-1)])
                fresh['row_ref']=slot_id+':working:transition:'+bridge.fingerprint(request).split(':')[1]+':'+str(len(working))
                working.append(fresh)
            while len(working)>wanted:
                removable=next((r for r in reversed(working) if actuals.get(r['row_ref'],{}).get('row_status')!='logged'),None)
                if removable is None: raise ValueError('source cannot discard performed working rows')
                working.remove(removable)
            seq=0
            for i,r in enumerate(working):
                seq+=1
                if actuals.get(r['row_ref'],{}).get('row_status')=='logged':
                    continue
                r['basis']=deepcopy(resolved[min(i,len(resolved)-1)]['basis'])
                if 'projection' in source:
                    reason=json.loads(r['basis']['reason']);reason['v1_projection']['source_set_seq']=seq
                    r['basis']['reason']=json.dumps(reason,ensure_ascii=True,sort_keys=True)
                for field in ('target_mode','rir_band','rir_floor','target_rest_ms'):
                    r[field]=deepcopy(resolved[min(i,len(resolved)-1)][field])
                r['load_g']=bridge.grams(rx['weight_kg'])
                r['load_state']='known' if r['load_g'] is not None else template['load_state']
                if r['unit']=='reps':r['target_reps']=rx['target_reps']
                else:r['target_count']=r['target_hold_sec']=rx['target_reps']
            probe=(transition or {}).get('probe')
            if probe and probe[0]=='probe':
                index=next(i for i,r in enumerate(actual['ramps']['rows']) if r==transition['probe_prescription']['row'])
                fresh=row('ramp',index,probe[1],transition['probe_prescription']['reps'],None,0)
                fresh['row_ref']=slot_id+':probe:'+bridge.fingerprint(request).split(':')[1]
                reason=json.loads(fresh['basis']['reason']);reason['source_probe']=probe
                if 'projection' in source:
                    seqs=[json.loads(r['basis']['reason']).get('v1_projection',{}).get('source_set_seq',0) for r in ramps]
                    reason['v1_projection']['source_set_seq']=min([0]+seqs)-1
                fresh['basis']['reason']=json.dumps(reason,ensure_ascii=True,sort_keys=True)
                ramps.append(fresh)
            elif probe and probe[0]=='calibrated':
                ramps=[r for r in ramps if actuals.get(r['row_ref'],{}).get('row_status')=='logged']
        # The ramp phase retains the progression phase's explicit topology.
    rows = ramps + working
    for i,r in enumerate(rows):
        r['step_order'] = i
    response = dict(schema='prescription_response/1', request_digest=bridge.fingerprint(request),
        dependencies_digest=request['dependencies_digest'], calculator_ref=request['calculator_ref'],
        code_digest=request['code_digest'], rule_digest=RULE_DIGEST, rows=rows,
        ramp_decision=dict(decision='ramp' if ramps else 'none',
            reason='pinned_current_ramps' if request['reason']!='start' else
                   actual['ramps']['reason'] if request['inputs']['calculator_phase']=='ramp_ref'
                   else 'ramp_delegated_to_v1_ramps'))
    if request['reason'] != 'start' and transition:
        response['transition']=dict(schema='source_topology/1',rule_digest=RULE_DIGEST,
                                    working_sets=len(working),reason=json.dumps(transition,sort_keys=True))
    return response


def prescribe(request):
    context = json.loads((HERE/'source-context.json').read_text())
    return prescribed(request, context)
