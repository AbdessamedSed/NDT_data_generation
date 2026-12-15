#!/usr/bin/env python3
"""Clean up one detached NDT run, never with an unrestricted pkill.

Launched once as root by run_ndt_bus_1h.sh while sudo is still authorized.
Waits for the run's completion marker, allows the ns-3 guard, then terminates
only recognized PT/DT/bridge processes tagged by this run's environment.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

LEAF_SCRIPTS = {
    'omnetpp_ditto_ingress.py',
    'ditto_ns3_adapter.py',
    'omnet_core_sender_dynamic.py',
}
EXECUTABLES = {'FiveG_network', 'FiveG_digital_twin'}


def describe(pid: int):
    try:
        argv = [x.decode('utf-8', 'replace') for x in Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\x00') if x]
        if not argv:
            return None
        exe = Path(argv[0]).name
        kind = None
        if exe in EXECUTABLES:
            kind = exe
        elif exe.startswith('python') or exe == 'env':
            for a in argv[1:6]:
                b = Path(a).name
                if b in LEAF_SCRIPTS:
                    kind = b
                    break
        if kind is None:
            return None
        env = {}
        for entry in Path(f'/proc/{pid}/environ').read_bytes().split(b'\x00'):
            if b'=' in entry:
                k, v = entry.split(b'=', 1)
                if k in {b'NDT_RUN_DIR', b'NDT_SENDER_LOG', b'NDT_INGRESS_LOG', b'NDT_ADAPTER_LOG'}:
                    env[k.decode()] = v.decode('utf-8', 'replace')
        # Identity guard prevents accidental signaling of a recycled PID.
        start = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[-1].split()[19]
        return {'pid': pid, 'kind': kind, 'env': env, 'start': start}
    except (OSError, ValueError, IndexError, PermissionError):
        return None


def candidates(run: Path):
    raw = run / 'raw'
    expected = {
        'NDT_RUN_DIR': str(run),
        'NDT_SENDER_LOG': str(raw / 'sender_log.csv'),
        'NDT_INGRESS_LOG': str(raw / 'ingress_log.csv'),
        'NDT_ADAPTER_LOG': str(raw / 'adapter_log.csv'),
    }
    found = []
    for path in Path('/proc').iterdir():
        if path.name.isdecimal():
            info = describe(int(path.name))
            if info and any(info['env'].get(k) == v for k, v in expected.items()):
                found.append(info)
    return found


def signal_run(run: Path, sig: int, expected=None):
    items = candidates(run)
    signaled = []
    for item in items:
        if expected is not None and (item['pid'], item['start']) not in expected:
            continue
        # Reverify PID and exact environment immediately before signaling.
        now = describe(item['pid'])
        if now and now['start'] == item['start'] and now['env'] == item['env']:
            try:
                os.kill(item['pid'], sig)
                signaled.append(f"{item['kind']}:{item['pid']}")
            except ProcessLookupError:
                pass
    return signaled


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--experiment-dir', required=True)
    p.add_argument('--run-dir', required=True)
    p.add_argument('--core-session', required=True, type=int)
    p.add_argument('--max-wait', required=True, type=int)
    p.add_argument('--ns3-guard', required=True, type=int)
    a = p.parse_args()

    exp = Path(a.experiment_dir).resolve()
    run = Path(a.run_dir).resolve()
    if not exp.is_dir() or not run.is_dir() or exp == Path('/') or run == Path('/'):
        raise SystemExit('Invalid experiment or run directory')
    if a.core_session <= 0 or a.max_wait < 1 or a.ns3_guard < 0:
        raise SystemExit('Invalid session/duration')
    if os.geteuid() != 0:
        raise SystemExit('This supervisor requires root to terminate CORE-node subprocesses')

    done = exp / 'AUTO_CLEANUP_DONE.json'
    failed = exp / 'AUTO_CLEANUP_ERROR.txt'
    print(f'Watching completion marker for run {run} in {exp}', flush=True)
    t0 = time.monotonic()
    sender_stopped = False
    while not (exp / 'FINISHED.txt').exists():
        # The dataset collector can finish before the PT's +15 s guard.
        # Stop just this run's sender at the collection boundary, while
        # leaving ingress, adapter and DT alive to drain in-flight messages.
        if not sender_stopped and (exp / 'COLLECTION_DONE.txt').is_file():
            matches = [p for p in candidates(run) if p['kind'] == 'omnet_core_sender_dynamic.py']
            sender_stopped = True
            stopped = []
            for proc in matches:
                fresh = describe(proc['pid'])
                if fresh and fresh['start'] == proc['start'] and fresh['env'] == proc['env']:
                    try:
                        os.kill(proc['pid'], signal.SIGTERM)
                        stopped.append(proc['pid'])
                    except ProcessLookupError:
                        pass
            print('Collection ended; sent TERM to this run sender(s):', stopped, flush=True)
        if time.monotonic() - t0 >= a.max_wait:
            msg = f'Timeout: FINISHED.txt was not created after {a.max_wait}s; not killing a potentially running simulation.'
            failed.write_text(msg + '\n')
            print('ERROR:', msg, flush=True)
            return 3
        time.sleep(2)

    print('PT FINISHED marker observed; allowing ns-3 guard window.', flush=True)
    # ns-3 is explicitly launched for SIM_DURATION + NS3_GUARD. Never stop
    # it immediately when the PT completion marker appears.
    time.sleep(a.ns3_guard + 2)
    found = candidates(run)
    print('Tagged processes before cleanup:', [(p['kind'], p['pid']) for p in found], flush=True)
    to_signal = {(p['pid'], p['start']) for p in found}
    term = signal_run(run, signal.SIGTERM, to_signal)
    time.sleep(4)
    left = candidates(run)
    hard = signal_run(run, signal.SIGKILL, to_signal) if left else []
    print('TERM:', term, 'KILL:', hard, flush=True)

    # Only delete the session recorded as the active session by this launcher.
    # The wrapper should await AUTO_CLEANUP_DONE before starting another run.
    marker = Path('/tmp/ndt_core_session_id')
    observed = marker.read_text().strip() if marker.is_file() else ''
    delete = {'attempted': False, 'returncode': None}
    if observed == str(a.core_session):
        delete['attempted'] = True
        try:
            result = subprocess.run(['core-cli', 'session', '-i', str(a.core_session), 'delete'],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, timeout=30)
            delete['returncode'] = result.returncode
            print('CORE delete result:', result.returncode, result.stdout.strip(), result.stderr.strip(), flush=True)
        except (OSError, subprocess.TimeoutExpired) as e:
            delete['error'] = str(e)
    else:
        print(f'CORE session marker changed/missing; refusing to delete session {a.core_session}', flush=True)

    survivors = candidates(run)
    result = {
        'run_dir': str(run),
        'core_session': a.core_session,
        'core_delete': delete,
        'sender_stopped_at_collection': sender_stopped,
        'terminated': term,
        'killed': hard,
        'remaining_tagged_processes': [(v['kind'], v['pid']) for v in survivors],
    }
    if survivors or delete['returncode'] != 0:
        msg = 'Incomplete cleanup: see ndt_auto_cleanup.log / AUTO_CLEANUP_ERROR.txt'
        failed.write_text(msg + '\n' + json.dumps(result, indent=2) + '\n')
        print('ERROR:', msg, flush=True)
        return 2
    done.write_text(json.dumps(result, indent=2) + '\n')
    print('AUTO CLEANUP COMPLETE', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
