#!/usr/bin/env python3
"""Synthetic test for the live sender/DT receipt schema and action indexing.

Does not require OMNeT++, CORE, Ditto or ns-3. It tests the builder's joins and finite
reward rules. It is not a substitute for Stage A or the live pilot.
"""
import csv
import importlib.util
import json
import math
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
MOD = PACKAGE / 'files/scripts/rl/build_ndt_transitions.py'
spec = importlib.util.spec_from_file_location('ndt_builder', MOD)
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)

assert b.ACTIONS[0] == (1, 'M')
assert b.ACTIONS[1] == (1, 'T')
assert b.ACTIONS[2] == (1, 'MT')
assert b.ACTIONS[3] == (2, 'M')
assert b.ACTIONS[-1] == (50, 'MT')

with tempfile.TemporaryDirectory() as td:
    run = Path(td)
    with (run / 'pt_state.jsonl').open('w') as fpt, (run / 'dt_state_history.jsonl').open('w') as fdt:
        for t in range(17):
            ue = dict(id='ue0', type='ue', x=10.0*t, y=0.0, speed=10.0,
                      sinr_dl_cnt=t+1, sinr_dl_lin_sum=10.0*(t+1),
                      rlc_sdu_rx_bytes_cum=200*t)
            pt = dict(record='state', timestamp=float(t), generated_wall_time=1000.0+t,
                      nodes=[ue], flows=[dict(flow='flow_0', tx_bytes=200*t, active=True)])
            dt = dict(record='state', timestamp=float(t), wall_time=1000.0+t,
                      source_sim_time_M=float(t), source_sim_time_T=float(t),
                      rt_lag_s=0.01, nodes=[dict(ue, rlc_sdu_rx_bytes_cum=199*t)], flows=[])
            fpt.write(json.dumps(pt)+'\n')
            fdt.write(json.dumps(dt)+'\n')
    with (run / 'actions.jsonl').open('w') as f:
        for k, (t, hz, mask) in enumerate([(4, 1, 'M'), (6, 2, 'MT'), (8, 5, 'T'), (10, 10, 'MT')]):
            f.write(json.dumps(dict(wall_time=1000.0+t, frequency_hz=hz,
                                    decision_index=k, mask=mask))+'\n')
    with (run / 'sender_log.csv').open('w', newline='') as f:
        w=csv.writer(f)
        w.writerow(['seq','send_wall','state_t','state_wall','decision_index','frequency_hz','mask','bytes'])
        for k,(t,hz,mask) in enumerate([(4.1,1,'M'),(6.1,2,'MT'),(8.1,5,'T'),(10.1,10,'MT')]):
            w.writerow([k, 1000+t, t, 1000+t, k, hz, mask, 300])
    with (run / 'dt_received.jsonl').open('w') as f:
        for k,(t,hz,mask) in enumerate([(4.1,1,'M'),(6.1,2,'MT'),(8.1,5,'T'),(10.1,10,'MT')]):
            f.write(json.dumps(dict(seq=k, recv_wall=1000+t+0.05, mask=mask))+'\n')
    (run/'run_meta.json').write_text(json.dumps(dict(scenario='SC02',seed=101)))

    r, err=b.load_run(run, live=True)
    assert err is None, err
    assert len(r['log'])==4
    assert all(v['send_t']>=4 and v['apply_t']-v['send_t'] > 0.04 for v in r['log'])
    assert r['actions'][0]['t0'] == 4.0
    assert b.send_cost(r['log'], 4, 6) == 0.5
    assert b.sync_stats(r['log'], 4, 6) == (0.5, 0.0)
    f=b.features(r, 6, (1,'M'), 2)
    assert f is not None and all(math.isfinite(x) for x in f.values())
    metric=b.interval_metrics(r['Tp'],r['Rp'],r['Td'],r['Rd'],6,8)
    assert metric and all(math.isfinite(metric[k]) for k in ('e_pos_m','e_sinr_db','e_rlc_rel'))
    print('PASS: live sender/DT receive join, timing, action indexing, finite features/rewards')
