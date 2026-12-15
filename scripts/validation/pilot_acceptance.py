#!/usr/bin/env python3
"""Stage-B pilot acceptance checks for LIVE runs (PT RT + CORE/EMANE + Ditto + DT RT).

Expected files per run directory (raw/ or run root):
  pt_state.jsonl, dt_state_history.jsonl, dt_received.jsonl, actions.jsonl,
  sender_log.csv, ingress_log.csv, adapter_log.csv
Gates (defaults; override on the command line):
  G1 DT real-time     : rt_lag_s p95 <= 0.10 s and max <= 0.50 s
  G2 PT real-time     : |(wall - wall0) - (t - t0)| p95 <= 0.10 s
  G3 completeness     : >= 98% of the expected decisions, PT/DT gaps < 1 s
  G4 sync delivery    : CORE-ingress unique received seq / sent >= 0.99 on C0; DT-applied may be fewer due to Ditto coalescing
  G5 latency stability: end-to-end AoI at application has no upward trend (enforced on C0; reported for C1/C2)
                        (slope of latency vs time < 1 ms/s) -> no queue build-up
  G6 association      : PT/DT serving gNB agreement >= 0.99 (UEs attached)
  G7 action coverage  : every one of the 21 actions present at least --min-per-action times
usage: pilot_acceptance.py RUN_DIR [RUN_DIR ...] [--clean-link] [--duration 480] [--json out.json]
                           [--delays-csv delays.csv]   (input of emulate_sync.py --delay empirical:)
"""
import argparse, bisect, csv, json, statistics, sys
from pathlib import Path

FREQS = [1, 2, 5, 10, 20, 30, 50]
MASKS = ["M", "T", "MT"]


def find(run, name):
    for p in (Path(run) / "raw" / name, Path(run) / name, Path(run) / "dt" / name):
        if p.exists():
            return p
    return None


def jsonl(p):
    out = []
    if p:
        with open(p) as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    return out


def pct(v, q):
    v = sorted(v)
    return v[int(q * (len(v) - 1))] if v else float("nan")


def slope(xs, ys):
    if len(xs) < 3:
        return 0.0
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den if den else 0.0


def check(run, a):
    res, gates = {"run": str(run)}, {}
    pt = [r for r in jsonl(find(run, "pt_state.jsonl")) if r.get("record") == "state"]
    dt = [r for r in jsonl(find(run, "dt_state_history.jsonl")) if r.get("record", "state") == "state"]
    rx = jsonl(find(run, "dt_received.jsonl"))
    acts = jsonl(find(run, "actions.jsonl"))
    if not pt or not dt:
        return {"run": str(run), "result": "FAIL", "reason": "missing PT or DT history"}
    lag = [r["rt_lag_s"] for r in dt if r.get("rt_lag_s") is not None]
    res["dt_rt_lag_p95"], res["dt_rt_lag_max"] = pct(lag, 0.95), max(lag) if lag else float("nan")
    gates["G1_dt_realtime"] = res["dt_rt_lag_p95"] <= a.max_lag_p95 and res["dt_rt_lag_max"] <= a.max_lag_max
    w0, t0 = pt[0]["generated_wall_time"], pt[0]["timestamp"]
    drift = [abs((r["generated_wall_time"] - w0) - (r["timestamp"] - t0)) for r in pt]
    res["pt_rt_drift_p95"] = pct(drift, 0.95)
    gates["G2_pt_realtime"] = res["pt_rt_drift_p95"] <= a.max_lag_p95
    ptT = [r["timestamp"] for r in pt]
    dtT = [r["timestamp"] for r in dt]
    gap_pt = max((b - x for x, b in zip(ptT, ptT[1:])), default=0)
    gap_dt = max((b - x for x, b in zip(dtT, dtT[1:])), default=0)
    exp_dec = int(a.duration / 2.0)
    res.update({"decisions": len(acts), "expected_decisions": exp_dec, "max_gap_pt_s": gap_pt, "max_gap_dt_s": gap_dt})
    gates["G3_completeness"] = len(acts) >= 0.98 * exp_dec and gap_pt < 1.0 and gap_dt < 1.0
    sent = 0
    sp = find(run, "sender_log.csv")
    if sp:
        with open(sp) as f:
            sent = sum(1 for _ in csv.DictReader(f))
    # Ingress coalesces snapshots and the adapter polls Ditto: 1:1 DT apply is NOT expected.
    # G4 is measured at the CORE/EMANE ingress, BEFORE coalescing.
    ing = find(run, "ingress_log.csv")
    ingress_seq = set()
    if ing:
        with open(ing) as f:
            for row in csv.DictReader(f):
                try:
                    ingress_seq.add(int(row["seq"]))
                except (KeyError, ValueError, TypeError):
                    pass
    res["sync_sent"], res["sync_applied"] = sent, len(rx)
    res["sync_core_received"] = len(ingress_seq)
    res["application_apply_fraction"] = len(rx) / sent if sent else float("nan")
    # transport delay sender -> DT application per sequence number (same host clock); these
    # samples feed emulate_sync.py --delay empirical:FILE:delay_s (virtual-time architecture)
    send_wall = {}
    if sp:
        with open(sp) as f:
            for r in csv.DictReader(f):
                try:
                    send_wall[int(r["seq"])] = float(r["send_wall"])
                except (KeyError, TypeError, ValueError):
                    pass
    res["delay_samples"] = [(int(x["seq"]), send_wall[int(x["seq"])], float(x["recv_wall"]),
                             float(x["recv_wall"]) - send_wall[int(x["seq"])])
                            for x in rx if x.get("seq") is not None and int(x["seq"]) in send_wall]
    d = [r[3] for r in res["delay_samples"]]
    res["transport_delay_median_s"], res["transport_delay_p95_s"] = pct(d, 0.5), pct(d, 0.95)
    res["delivery_ratio"] = len(ingress_seq) / sent if sent else float("nan")
    gates["G4_sync_delivery"] = ing is not None and sent > 0 and ((res["delivery_ratio"] >= 0.99) if a.clean_link else True)
    # end-to-end latency: DT application wall time - PT wall time of the carried state
    ptW = {round(r["timestamp"], 4): r["generated_wall_time"] for r in pt}
    lat, tt = [], []
    for x in rx:
        w = ptW.get(round(float(x.get("t", -1)), 4))
        if w is not None:
            lat.append(x["recv_wall"] - w)
            tt.append(x["recv_wall"])
    res["e2e_latency_median_s"], res["e2e_latency_p95_s"] = pct(lat, 0.5), pct(lat, 0.95)
    res["e2e_latency_slope_ms_per_s"] = 1000 * slope(tt, lat)
    # C1/C2 are rate-limited (500 / 200 kbit/s): high sync rates exceed the link and queues build by
    # design (that is the SC05 effect under study), so G5 is enforced on the clean profile only.
    gates["G5_latency_stable"] = (abs(res["e2e_latency_slope_ms_per_s"]) < 1.0) if a.clean_link else True
    agree = n = 0
    ptWall = [p["generated_wall_time"] for p in pt]
    for r in dt[::20]:
        i = bisect.bisect_right(ptT, r["timestamp"]) - 1      # live clocks differ: use wall when present
        if "wall_time" in r:
            j = bisect.bisect_right(ptWall, r["wall_time"]) - 1
            i = j if j >= 0 else i
        if i < 0:
            continue
        P = {u["id"]: u for u in pt[i]["nodes"] if u.get("type") == "ue"}
        for u in r["nodes"]:
            if u.get("type") == "ue" and u.get("drb_ready") and u["id"] in P:
                n += 1
                agree += int(P[u["id"]].get("serving_gnb_index") == u.get("serving_gnb_index"))
    res["serving_agreement"] = agree / n if n else float("nan")
    gates["G6_association"] = n > 0 and res["serving_agreement"] >= 0.99
    cnt = {}
    for x in acts:
        k = (int(float(x.get("frequency_hz", x.get("hz", 0)))), str(x.get("mask", "")).upper())
        cnt[k] = cnt.get(k, 0) + 1
    missing = [f"{f}Hz/{m}" for m in MASKS for f in FREQS if cnt.get((f, m), 0) < a.min_per_action]
    res["actions_below_min"] = missing
    gates["G7_action_coverage"] = not missing
    res["gates"] = gates
    res["result"] = "PASS" if all(gates.values()) else "FAIL"
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--duration", type=float, default=480)
    ap.add_argument("--clean-link", action="store_true", help="C0 profile: enforce delivery >= 99%%")
    ap.add_argument("--max-lag-p95", type=float, default=0.10)
    ap.add_argument("--max-lag-max", type=float, default=0.50)
    ap.add_argument("--min-per-action", type=int, default=8)
    ap.add_argument("--json")
    ap.add_argument("--delays-csv", help="write per-message transport delays (run,seq,send_wall,recv_wall,delay_s)")
    a = ap.parse_args()
    out = [check(r, a) for r in a.runs]
    if a.delays_csv:
        with open(a.delays_csv, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["run", "seq", "send_wall", "recv_wall", "delay_s"])
            for r in out:
                for row in r.get("delay_samples", []):
                    w.writerow([r["run"], *row])
    for r in out:
        r.pop("delay_samples", None)
    print(json.dumps(out, indent=1, default=str))
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1, default=str))
    return 0 if all(r.get("result") == "PASS" for r in out) else 1


if __name__ == "__main__":
    sys.exit(main())
