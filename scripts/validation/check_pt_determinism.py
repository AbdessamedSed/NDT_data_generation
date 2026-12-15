#!/usr/bin/env python3
"""Stage-A test A1: the PT must not depend on the exporter / sync action.

Compares two PT runs of the same scenario and seed that differ only in the
DTConnector export interval (or in the sync action schedule).  Every record of
the coarser history must be bit-identical (positions, serving cell, cumulative
counters, SINR sums) to the record with the same timestamp in the finer one,
and the packet-event traces must be byte-identical.

usage: check_pt_determinism.py RUN_A_pt_state.jsonl RUN_B_pt_state.jsonl \
           [--events-a A_events.csv --events-b B_events.csv]
exit code 0 = PASS
"""
import argparse, filecmp, json, sys

UE_KEYS = ["serving_gnb_index", "x", "y", "z", "vx", "vy", "sinr_dl_lin_sum", "sinr_dl_cnt",
           "sinr_wb_dl_lin_sum", "sinr_wb_dl_cnt", "rlc_rx_bytes_cum", "rlc_rx_pkts_cum"]
FLOW_KEYS = ["tx_pkts", "tx_bytes", "rx_pkts", "rx_bytes", "rx_dup", "delay_sum",
             "last_tx_t", "last_tx_seq"]


def load(path):
    hdr, recs = None, {}
    with open(path) as f:
        for line in f:
            r = json.loads(line)
            if r.get("record") == "header":
                hdr = r
            elif r.get("record") == "state":
                recs[round(r["timestamp"], 6)] = r
    return hdr, recs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("a")
    ap.add_argument("b")
    ap.add_argument("--events-a")
    ap.add_argument("--events-b")
    args = ap.parse_args()

    ha, ra = load(args.a)
    hb, rb = load(args.b)
    common = sorted(set(ra) & set(rb))
    if not common:
        print("FAIL: no common timestamps")
        return 1
    bad = 0
    first_bad = None
    for t in common:
        A, B = ra[t], rb[t]
        na = {n["id"]: n for n in A["nodes"]}
        nb = {n["id"]: n for n in B["nodes"]}
        for nid in na:
            for k in (UE_KEYS if na[nid].get("type") == "ue" else ["x", "y", "z"]):
                if na[nid].get(k) != nb.get(nid, {}).get(k):
                    bad += 1
                    first_bad = first_bad or (t, nid, k, na[nid].get(k), nb.get(nid, {}).get(k))
        fa = {f["flow"]: f for f in A.get("flows", [])}
        fb = {f["flow"]: f for f in B.get("flows", [])}
        for fid in fa:
            for k in FLOW_KEYS:
                if fa[fid].get(k) != fb.get(fid, {}).get(k):
                    bad += 1
                    first_bad = first_bad or (t, "flow%s" % fid, k, fa[fid].get(k), fb.get(fid, {}).get(k))
    print("common timestamps: %d (%.3f .. %.3f s)" % (len(common), common[0], common[-1]))
    print("mismatching fields: %d" % bad)
    if first_bad:
        print("first mismatch: t=%s %s.%s  A=%r  B=%r" % first_bad)
    ok = bad == 0
    if args.events_a and args.events_b:
        same = filecmp.cmp(args.events_a, args.events_b, shallow=False)
        print("packet-event traces identical: %s" % same)
        ok = ok and same
    print("RESULT: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
