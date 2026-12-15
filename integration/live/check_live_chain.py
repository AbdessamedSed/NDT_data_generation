#!/usr/bin/env python3
"""Read-only summary of an actual CORE/EMANE + Ditto + 5G-LENA pilot.

Checks send/CORE-ingress/ns3-applied sequence sets. Coalescing is reported, not mislabeled loss.
"""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path


def rows_csv(p):
    if not p.exists():
        return []
    with p.open() as f:
        return list(csv.DictReader(f))


def rows_jsonl(p):
    if not p.exists():
        return []
    with p.open() as f:
        return [json.loads(l) for l in f if l.strip()]


def ids(rows):
    ans = set()
    for r in rows:
        try:
            ans.add(int(r['seq']))
        except (KeyError, ValueError, TypeError):
            pass
    return ans


def main():
    a = argparse.ArgumentParser()
    a.add_argument('run_dir')
    args = a.parse_args()
    root = Path(args.run_dir)
    raw = root / 'raw'
    sent = rows_csv(raw/'sender_log.csv')
    core = rows_csv(raw/'ingress_log.csv')
    applied = rows_jsonl(raw/'dt_received.jsonl')
    actions = rows_jsonl(raw/'actions.jsonl')
    send_ids, core_ids, applied_ids = ids(sent), ids(core), ids(applied)
    print(f'Run: {root}')
    print(f'Action decisions: {len(actions)}; unique freq/mask: {len(set((str(x.get("frequency_hz")), x.get("mask")) for x in actions))}')
    print(f'PT datagrams sent: {len(send_ids)}')
    print(f'CORE ingress received: {len(core_ids)}')
    print(f'ns-3 state messages applied (post Ditto coalescing): {len(applied_ids)}')
    print(f'Transport delivery at CORE ingress: {len(core_ids & send_ids) / len(send_ids):.2%}' if send_ids else 'No sender datagrams')
    print(f'DT applied / CORE ingress: {len(applied_ids & core_ids) / len(core_ids):.2%}' if core_ids else 'No CORE ingress datagrams')
    print('Not all sent messages must be applied: Ditto ingress intentionally coalesces snapshots.')
    masks = Counter(x.get('mask') for x in sent)
    freqs = Counter(x.get('frequency_hz') for x in sent)
    print(f'Masks on wire: {dict(masks)}')
    print(f'Frequencies on wire: {dict(freqs)}')
    for label, fn in [('PT states','pt_state.jsonl'),('DT states','dt_state_history.jsonl'),
                      ('Sender','sender_log.csv'),('CORE ingress','ingress_log.csv'),
                      ('DT received','dt_received.jsonl')]:
        p = raw / fn
        print(f'{label}: {"PRESENT" if p.is_file() and p.stat().st_size else "MISSING/EMPTY"} ({p})')
    if not send_ids or not core_ids or not applied_ids:
        raise SystemExit('FAIL: missing end-to-end records')
    if not (core_ids & send_ids):
        raise SystemExit('FAIL: no common packet sequence across sender and CORE ingress')
    if not (applied_ids & core_ids):
        raise SystemExit('FAIL: no common packet sequence across CORE ingress and ns-3')
    print('PASS: end-to-end observed sender -> CORE/EMANE -> Ditto -> 5G-LENA')

if __name__ == '__main__':
    main()
