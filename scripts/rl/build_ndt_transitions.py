#!/usr/bin/env python3
"""Offline-RL transition builder for the NDT synchronisation controller (D9, D12).

Builds (s_k, a_k, r_k, s_{k+1}) from the RAW histories of each run, never from
live collector samples:

  PT history   pt_state.jsonl          (DTConnector, cumulative counters, 10-20 ms grid)
  DT history   dt/dt_state_history.jsonl (ndt-dt-core, cumulative counters, 50 ms grid)
  actions      actions.jsonl           {"k","t0","t1","hz","mask"} on the common clock
  sync log     sender_log.csv          one line per sync datagram (sent/lost/applied)

Clock: the common clock is PT simulation time.  Virtual-time runs (emulate_sync.py
+ DT --syncTrace) already share it.  Live runs (--live) map DT wall_time and the
action wall times onto PT time through the PT (generated_wall_time, timestamp) pairs.

Decision k covers [t_k, t_{k+1}).  The action a_k is applied at t_k, so
  s_k     = features observable at t_k (computed on [t_k - W, t_k))
  r_k     = fidelity/cost measured on [t_k, t_{k+1})     <- interval FOLLOWING the action
  s_{k+1} = features at t_{k+1}
All windowed quantities are differences of cumulative counters on one clock
(no double integration, no Simu5G cumulative-mean throughput).

Outputs (OUT_DIR):
  transitions.jsonl   one record per transition (raw components, for audit)
  dataset_<split>.npz observations, actions, reward components, next_observations,
                      terminals (all False: continuing task), timeouts (last decision of a run), run_ids
  normalization.json  feature/reward statistics computed on the TRAIN split only
  coverage.json       per-split action counts (21 actions) and exclusion report

usage: build_ndt_transitions.py OUT_DIR RUN_DIR [RUN_DIR ...] [--live] [--decision 2]
         [--warmup 4] [--split-seed 7] [--val 0.2 --test 0.2] [--max-rt-lag-p95 0.1]
A RUN_DIR may contain run_meta.json {"scenario": .., "seed": ..}; runs are split
by (scenario, seed) groups, so no PT trajectory appears in two splits.
"""
import argparse, bisect, csv, hashlib, json, math, os, statistics, sys
from pathlib import Path

FREQS = [1, 2, 5, 10, 20, 30, 50]
MASKS = ["M", "T", "MT"]
ACTIONS = [(f, m) for f in FREQS for m in MASKS]  # canonical legacy IQL frequency-major order
FEATURES = ["e_pos_m", "e_sinr_db", "e_rlc_rel", "aoi_M_s", "aoi_T_s", "eff_rate_M_hz", "eff_rate_T_hz",
            "prev_hz_log", "prev_mask_M", "prev_mask_T", "ue_speed_mean", "pt_load_bps", "pt_load_change",
            "n_active_flows", "sinr_coverage"]


# ----------------------------------------------------------------------------- io
def load_hist(path, clock_from_wall=None):
    T, R = [], []
    op = open
    if str(path).endswith(".gz"):
        import gzip
        op = gzip.open
    with op(path, "rt") as f:
        for line in f:
            r = json.loads(line)
            if r.get("record", "state") != "state":
                continue
            t = float(r["timestamp"])
            if clock_from_wall is not None:
                t = clock_from_wall(float(r["wall_time"]))
                if t is None:
                    continue
            T.append(t)
            R.append(r)
    return T, R


def find_file(run, names):
    for n in names:
        p = Path(run) / n
        if p.exists():
            return p
    return None


def at(T, R, t):
    i = bisect.bisect_right(T, t + 1e-9) - 1
    return R[i] if i >= 0 else None


def ues(rec):
    return {n["id"]: n for n in rec["nodes"] if n.get("type") == "ue"}


def pt_positions(Tp, Rp, t):
    """PT UE (x, y) at time t, linearly interpolated between the bracketing PT records."""
    i = bisect.bisect_right(Tp, t + 1e-9) - 1
    if i < 0:
        return None
    a = {u: (n["x"], n["y"]) for u, n in ues(Rp[i]).items()}
    if i + 1 >= len(Tp) or Tp[i + 1] <= Tp[i]:
        return a
    b = {u: (n["x"], n["y"]) for u, n in ues(Rp[i + 1]).items()}
    w = (t - Tp[i]) / (Tp[i + 1] - Tp[i])
    return {u: (x + w * (b[u][0] - x), y + w * (b[u][1] - y)) if u in b else (x, y) for u, (x, y) in a.items()}


def clean(x):
    return str(x).replace("[", "").replace("]", "")


# ------------------------------------------------------------------------ metrics
def interval_metrics(Tp, Rp, Td, Rd, a, b):
    """Fidelity of the DT w.r.t. the PT on [a, b)."""
    p0, p1, d0, d1 = at(Tp, Rp, a), at(Tp, Rp, b), at(Td, Rd, a), at(Td, Rd, b)
    if not (p0 and p1 and d0 and d1):
        return None
    # position error: mean over DT snapshots in [a,b) and UEs
    pe = []
    i0, i1 = bisect.bisect_left(Td, a - 1e-9), bisect.bisect_left(Td, b - 1e-9)
    for j in range(i0, i1):                      # Td holds common-clock times (live: mapped via wall)
        P = pt_positions(Tp, Rp, Td[j])          # PT ground truth interpolated to the DT snapshot time
        if P is None:
            continue
        D = ues(Rd[j])
        pe += [math.hypot(P[u][0] - D[u]["x"], P[u][1] - D[u]["y"]) for u in P if u in D]
    P0, P1, D0, D1 = ues(p0), ues(p1), ues(d0), ues(d1)
    se, cov, n_ue = [], 0, 0
    bp_sum = bd_sum = abs_sum = 0.0
    for u in P1:
        if u not in D1 or u not in P0 or u not in D0:
            continue
        n_ue += 1
        dcp = P1[u]["sinr_dl_cnt"] - P0[u]["sinr_dl_cnt"]
        dcd = D1[u]["sinr_dl_cnt"] - D0[u]["sinr_dl_cnt"]
        if dcp > 0 and dcd > 0:
            sp = 10 * math.log10(max(1e-12, (P1[u]["sinr_dl_lin_sum"] - P0[u]["sinr_dl_lin_sum"]) / dcp))
            sd = 10 * math.log10(max(1e-12, (D1[u]["sinr_dl_lin_sum"] - D0[u]["sinr_dl_lin_sum"]) / dcd))
            se.append(abs(sd - sp))
            cov += 1
        bp = (P1[u].get("rlc_sdu_rx_bytes_cum") or 0) - (P0[u].get("rlc_sdu_rx_bytes_cum") or 0)
        bd = (D1[u].get("rlc_sdu_rx_bytes_cum") or 0) - (D0[u].get("rlc_sdu_rx_bytes_cum") or 0)
        bp_sum += bp
        bd_sum += bd
        abs_sum += abs(bd - bp)
    W = b - a
    return {"e_pos_m": statistics.fmean(pe) if pe else float("nan"),
            "e_sinr_db": statistics.fmean(se) if se else float("nan"),
            "sinr_coverage": cov / n_ue if n_ue else 0.0,
            "e_rlc_rel": abs_sum / bp_sum if bp_sum > 0 else float("nan"),
            "rlc_pt_bps": 8 * bp_sum / W, "rlc_dt_bps": 8 * bd_sum / W,
            "e_rlc_abs_bps": 8 * abs_sum / W}


def context(Tp, Rp, a, b):
    p0, p1 = at(Tp, Rp, a), at(Tp, Rp, b)
    if not (p0 and p1):
        return None
    sp = [n.get("speed", 0.0) for n in p1["nodes"] if n.get("type") == "ue"]
    f0 = {f["flow"]: f for f in p0.get("flows", [])}
    load = sum((f["tx_bytes"] - f0.get(f["flow"], {}).get("tx_bytes", 0)) for f in p1.get("flows", []))
    return {"ue_speed_mean": statistics.fmean(sp) if sp else 0.0,
            "pt_load_bps": 8 * load / (b - a),
            "n_active_flows": sum(1 for f in p1.get("flows", []) if f.get("active", True))}


def aoi(Td, Rd, t):
    d = at(Td, Rd, t)
    if not d:
        return float("nan"), float("nan")
    tm, tt = d.get("source_sim_time_M", -1), d.get("source_sim_time_T", -1)
    return (t - tm if tm is not None and tm >= 0 else float("nan"),
            t - tt if tt is not None and tt >= 0 else float("nan"))


def sync_stats(log, a, b):
    """messages applied in [a,b) per domain and bytes (communication cost)."""
    nM = nT = 0
    for r in log:
        ap = r.get("apply_t")
        if ap is None or not (a <= ap < b):
            continue
        nM += "M" in r["mask"]
        nT += "T" in r["mask"]
    return nM / (b - a), nT / (b - a)


def send_cost(log, a, b):
    n = sum(1 for r in log if a <= r["send_t"] < b)
    return n / (b - a)


# ------------------------------------------------------------------------- runs
def load_run(run, live, decision_s=2.0):
    run = Path(run)
    ptp = find_file(run, ["pt_state.jsonl", "pt_state.jsonl.gz"])
    dtp = find_file(run, ["dt/dt_state_history.jsonl", "dt/dt_state_history.jsonl.gz",
                          "dt_state_history.jsonl", "dt_state_history.jsonl.gz"])
    acp = find_file(run, ["actions.jsonl"])
    if not (ptp and dtp and acp):
        return None, "missing pt/dt/actions"
    Tp, Rp = load_hist(ptp)
    wall2pt = None
    if live:
        W = [(float(r["generated_wall_time"]), float(r["timestamp"])) for r in Rp if r.get("generated_wall_time")]
        Ws = [w for w, _ in W]

        def wall2pt(w, W=W, Ws=Ws):
            i = bisect.bisect_right(Ws, w) - 1
            if i < 0 or i + 1 >= len(W):
                return None
            (w0, t0), (w1, t1) = W[i], W[i + 1]
            return t0 + (w - w0) * (t1 - t0) / max(1e-9, (w1 - w0))
    Td, Rd = load_hist(dtp, wall2pt)
    actions = [json.loads(l) for l in open(acp) if l.strip()]
    if actions and "frequency_hz" in actions[0] and "wall_time" in actions[0]:
        # balanced_action_scheduler.py / IQL scheduler rows: {"wall_time","decision_index","frequency_hz","mask"}
        actions.sort(key=lambda r: r["wall_time"])
        conv = []
        for i, r in enumerate(actions):
            nxt = actions[i + 1]["wall_time"] if i + 1 < len(actions) else r["wall_time"] + decision_s
            conv.append({"k": r.get("decision_index", i), "t0_wall": r["wall_time"], "t1_wall": nxt,
                         "hz": float(r["frequency_hz"]), "mask": str(r["mask"]).upper(),
                         "t0": None, "t1": None})
        actions = conv
    if live:
        for a in actions:
            if "t0_wall" in a:
                a["t0"], a["t1"] = wall2pt(a["t0_wall"]), wall2pt(a["t1_wall"])
    log = []
    slp = find_file(run, ["sender_log.csv"])
    rx_by_seq = {}
    if live:
        rxp = find_file(run, ["dt/dt_received.jsonl", "dt_received.jsonl"])
        if rxp:
            with open(rxp) as f:
                for line in f:
                    x = json.loads(line)
                    if x.get("seq") is None or x.get("recv_wall") is None:
                        continue
                    k = int(x["seq"])
                    t_ap = wall2pt(float(x["recv_wall"])) if wall2pt else None
                    if t_ap is not None:
                        rx_by_seq[k] = t_ap
    if slp:
        with open(slp) as f:
            for row in csv.DictReader(f):
                if live:
                    if row.get("seq") is None or not row.get("send_wall"):
                        continue
                    t_sent = wall2pt(float(row["send_wall"])) if wall2pt else None
                    if t_sent is None:
                        continue
                    k = int(row["seq"])
                    log.append({"send_t": t_sent, "mask": row.get("mask", ""),
                                "apply_t": rx_by_seq.get(k), "seq": k})
                elif row.get("send_t"):
                    log.append({"send_t": float(row["send_t"]), "mask": row.get("mask", ""),
                                "apply_t": float(row["apply_t"]) if row.get("apply_t") else None,
                                "seq": int(row["seq"]) if row.get("seq") else None})
    if live and not log:
        return None, "no usable live sender log (check sender_log.csv and clock mapping)"
    meta = {}
    mp = find_file(run, ["run_meta.json"])
    if mp:
        meta = json.loads(mp.read_text())
    lag = [r.get("rt_lag_s") for r in Rd if r.get("rt_lag_s") is not None]
    return {"run": str(run), "Tp": Tp, "Rp": Rp, "Td": Td, "Rd": Rd, "actions": actions, "log": log,
            "meta": meta, "rt_lag": lag}, None


def features(run, t, prev_action, W):
    m = interval_metrics(run["Tp"], run["Rp"], run["Td"], run["Rd"], max(0.0, t - W), t)
    c = context(run["Tp"], run["Rp"], max(0.0, t - W), t)
    c_prev = context(run["Tp"], run["Rp"], max(0.0, t - 2 * W), max(1e-3, t - W))
    if m is None or c is None:
        return None
    aM, aT = aoi(run["Td"], run["Rd"], t)
    rM, rT = sync_stats(run["log"], max(0.0, t - W), t) if run["log"] else (float("nan"), float("nan"))
    hz, mask = prev_action if prev_action else (0.0, "")
    return {"e_pos_m": m["e_pos_m"], "e_sinr_db": m["e_sinr_db"], "e_rlc_rel": m["e_rlc_rel"],
            "aoi_M_s": aM, "aoi_T_s": aT, "eff_rate_M_hz": rM, "eff_rate_T_hz": rT,
            "prev_hz_log": math.log10(hz) if hz > 0 else -1.0,
            "prev_mask_M": float("M" in mask), "prev_mask_T": float("T" in mask),
            "ue_speed_mean": c["ue_speed_mean"], "pt_load_bps": c["pt_load_bps"],
            "pt_load_change": c["pt_load_bps"] - (c_prev["pt_load_bps"] if c_prev else c["pt_load_bps"]),
            "n_active_flows": c["n_active_flows"], "sinr_coverage": m["sinr_coverage"]}


def split_of(key, seed, val, test):
    h = int(hashlib.sha256(f"{seed}:{key}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return "test" if h < test else ("val" if h < test + val else "train")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--window", type=float, default=2.0, help="state look-back window W [s]")
    ap.add_argument("--warmup", type=float, default=4.0)
    ap.add_argument("--split-seed", type=int, default=7)
    ap.add_argument("--val", type=float, default=0.2)
    ap.add_argument("--test", type=float, default=0.2)
    ap.add_argument("--max-rt-lag-p95", type=float, default=0.1)
    ap.add_argument("--max-rt-lag-max", type=float, default=0.5)
    args = ap.parse_args()
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    report = {"runs": {}, "excluded_runs": {}, "excluded_transitions": 0}
    trans = []
    for rd in args.runs:
        run, err = load_run(rd, args.live, args.window)
        if err:
            report["excluded_runs"][rd] = err
            continue
        if args.live and not run["rt_lag"]:
            report["excluded_runs"][rd] = "missing DT real-time lag samples (cannot validate live reward alignment)"
            continue
        if run["rt_lag"]:
            lags = sorted(run["rt_lag"])
            p95, mx = lags[int(0.95 * (len(lags) - 1))], lags[-1]
            if p95 > args.max_rt_lag_p95 or mx > args.max_rt_lag_max:
                report["excluded_runs"][rd] = f"RT gate failed (p95 lag {p95:.3f} s, max {mx:.3f} s)"
                continue
        meta = run["meta"]
        # A seed can share parts of the SAME PT realisation across scenarios.
        # Keep identical seed identities in a single split regardless of scenario.
        group = f"pt_seed={meta.get('seed', meta.get('pt_seed_set', rd))}"
        split = split_of(group, args.split_seed, args.val, args.test)
        acts = sorted(run["actions"], key=lambda a: a["t0"])
        n_ok = 0
        for i, a in enumerate(acts):
            t0, t1 = a["t0"], a["t1"]
            if t0 is None or t1 is None or t0 < args.warmup or t1 - t0 < 0.5 * args.window:
                continue
            prev = (acts[i - 1]["hz"], acts[i - 1]["mask"]) if i > 0 else None
            s = features(run, t0, prev, args.window)
            s2 = features(run, t1, (a["hz"], a["mask"]), args.window)
            r = interval_metrics(run["Tp"], run["Rp"], run["Td"], run["Rd"], t0, t1)
            if s is None or s2 is None or r is None:
                report["excluded_transitions"] += 1
                continue
            # Never train three-metric offline RL on missing/NaN fidelity.
            # Absence of RLC or SINR observations is not equivalent to perfect fidelity.
            needed = (list(s.values()) + list(s2.values()) +
                      [r[k] for k in ("e_pos_m", "e_sinr_db", "e_rlc_rel")])
            if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in needed):
                report["excluded_transitions"] += 1
                continue
            hz, mask = float(a["hz"]), a["mask"]
            aidx = ACTIONS.index((int(hz), mask)) if (int(hz), mask) in ACTIONS else -1
            if aidx < 0:
                report["excluded_transitions"] += 1
                continue
            rM, rT = sync_stats(run["log"], t0, t1) if run["log"] else (float("nan"), float("nan"))
            if not (math.isfinite(rM) and math.isfinite(rT)):
                report["excluded_transitions"] += 1
                continue
            trans.append({"run": rd, "group": group, "split": split, "k": a.get("k", i), "t0": t0, "t1": t1,
                          "action_index": aidx, "hz": hz, "mask": mask, "s": s, "s_next": s2,
                          "r_components": {**r, "send_rate_hz": send_cost(run["log"], t0, t1) if run["log"] else hz,
                                           "applied_rate_M_hz": rM, "applied_rate_T_hz": rT},
                          # synchronisation is a continuing task: the end of a run is a time limit
                          # (timeout, bootstrap from s_next), never a terminal state
                          "terminal": False,
                          "timeout": i == len(acts) - 1})
            n_ok += 1
        report["runs"][rd] = {"split": split, "group": group, "transitions": n_ok}

    if not trans:
        raise SystemExit("No scientifically valid transitions after quality gates; inspect coverage/exclusion diagnostics")
    with open(out / "transitions.jsonl", "w") as f:
        for t in trans:
            f.write(json.dumps(t) + "\n")

    # normalisation from TRAIN only (feature mean/std ignoring NaN)
    norm = {}
    train = [t for t in trans if t["split"] == "train"]
    for k in FEATURES:
        v = [t["s"][k] for t in train if isinstance(t["s"][k], (int, float)) and math.isfinite(t["s"][k])]
        norm[k] = {"mean": statistics.fmean(v) if v else 0.0,
                   "std": (statistics.pstdev(v) if len(v) > 1 else 1.0) or 1.0, "n": len(v)}
    for k in ["e_pos_m", "e_sinr_db", "e_rlc_rel"]:
        v = [t["r_components"][k] for t in train if math.isfinite(t["r_components"][k])]
        norm["reward_" + k] = {"mean": statistics.fmean(v) if v else 0.0,
                               "std": (statistics.pstdev(v) if len(v) > 1 else 1.0) or 1.0, "n": len(v)}
    (out / "normalization.json").write_text(json.dumps(norm, indent=1))

    cov = {}
    for sp in ("train", "val", "test"):
        cnt = [0] * len(ACTIONS)
        for t in trans:
            if t["split"] == sp and t["action_index"] >= 0:
                cnt[t["action_index"]] += 1
        cov[sp] = {"counts": cnt, "missing_actions": [i for i, c in enumerate(cnt) if c == 0]}
    report["coverage"] = cov
    (out / "coverage.json").write_text(json.dumps(report, indent=1))

    try:
        import numpy as np

        def vec(s):
            return [((s[k] - norm[k]["mean"]) / norm[k]["std"]) if math.isfinite(s[k]) else 0.0 for k in FEATURES] + \
                   [0.0 if math.isfinite(s[k]) else 1.0 for k in ("e_sinr_db", "aoi_M_s", "aoi_T_s")]
        for sp in ("train", "val", "test"):
            S = [t for t in trans if t["split"] == sp]
            if not S:
                continue
            np.savez_compressed(out / f"dataset_{sp}.npz",
                                observations=np.array([vec(t["s"]) for t in S], dtype=np.float32),
                                next_observations=np.array([vec(t["s_next"]) for t in S], dtype=np.float32),
                                actions=np.array([t["action_index"] for t in S], dtype=np.int64),
                                e_pos=np.array([t["r_components"]["e_pos_m"] for t in S], dtype=np.float32),
                                e_sinr=np.array([t["r_components"]["e_sinr_db"] for t in S], dtype=np.float32),
                                e_rlc=np.array([t["r_components"]["e_rlc_rel"] for t in S], dtype=np.float32),
                                send_rate=np.array([t["r_components"]["send_rate_hz"] for t in S], dtype=np.float32),
                                terminals=np.array([t["terminal"] for t in S], dtype=np.bool_),
                                timeouts=np.array([t["timeout"] for t in S], dtype=np.bool_),
                                run_ids=np.array([t["run"] for t in S]),
                                feature_names=np.array(FEATURES + ["mask_e_sinr_nan", "mask_aoi_M_nan", "mask_aoi_T_nan"]))
    except ImportError:
        print("numpy not available: wrote transitions.jsonl only", file=sys.stderr)
    print(json.dumps({"transitions": len(trans), "excluded_runs": report["excluded_runs"],
                      "per_split": {sp: sum(1 for t in trans if t["split"] == sp) for sp in ("train", "val", "test")},
                      "missing_actions": {sp: cov[sp]["missing_actions"] for sp in cov}}, indent=1))


if __name__ == "__main__":
    main()
