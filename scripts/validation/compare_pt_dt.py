#!/usr/bin/env python3
"""PT vs DT comparison on a common simulation-time grid (Stage A / Stage B).

Inputs : PT history (DTConnector pt_state.jsonl) and DT history
         (dt_state_history.jsonl).  Both carry *cumulative* counters, so every
         windowed quantity is computed here by differencing on one clock:
           SINR_W(t)  = 10log10( (S(t)-S(t-W)) / (N(t)-N(t-W)) )   (linear mean)
           THR_W(t)   = 8 (B(t)-B(t-W)) / W                         [bit/s]
Outputs: per-UE / per-flow error statistics, a JSON summary and PASS/FAIL
         against the Stage-A thresholds (override on the command line).

usage: compare_pt_dt.py PT_HISTORY DT_HISTORY [--window 2] [--step 0.5]
                        [--t0 3] [--json out.json] [--mode replay|model]
"""
import argparse, bisect, json, math, statistics, sys


def load(path):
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
            T.append(float(r["timestamp"]))
            R.append(r)
    return T, R


def at(T, R, t, tol):
    """record with the largest timestamp <= t (within tol)."""
    i = bisect.bisect_right(T, t + 1e-9) - 1
    if i < 0 or t - T[i] > tol:
        return None
    return R[i]


def idx(rec):
    nodes = {n["id"]: n for n in rec["nodes"] if n.get("type") == "ue"}
    flows = {}
    for f in rec.get("flows", []):
        # PT exports "ue[3]", the DT receives ingress-cleaned ids ("ue3")
        flows[str(f["dst"]).replace("[", "").replace("]", "")] = f
    return nodes, flows


def pt_pos(Tp, Rp, t, tol, cache={}):
    """PT UE positions at time t, linearly interpolated between the two bracketing records."""
    i = bisect.bisect_right(Tp, t + 1e-9) - 1
    if i < 0 or t - Tp[i] > tol:
        return None
    a = cache.get(i)
    if a is None:
        a = cache[i] = {n["id"]: (n["x"], n["y"]) for n in Rp[i]["nodes"] if n.get("type") == "ue"}
    if i + 1 >= len(Tp) or Tp[i + 1] - Tp[i] <= 0:
        return a
    b = cache.get(i + 1)
    if b is None:
        b = cache[i + 1] = {n["id"]: (n["x"], n["y"]) for n in Rp[i + 1]["nodes"] if n.get("type") == "ue"}
    w = (t - Tp[i]) / (Tp[i + 1] - Tp[i])
    return {u: (xa + w * (b[u][0] - xa), ya + w * (b[u][1] - ya)) if u in b else (xa, ya)
            for u, (xa, ya) in a.items()}


def db(x):
    return 10 * math.log10(x) if x and x > 0 else None


def wmean(a, b, ks, kc):
    if a is None or b is None:
        return None
    dc = (b.get(kc) or 0) - (a.get(kc) or 0)
    ds = (b.get(ks) or 0) - (a.get(ks) or 0)
    return db(ds / dc) if dc > 0 else None


def rate(a, b, k, W):
    if a is None or b is None or a.get(k) is None or b.get(k) is None:
        return None
    return 8.0 * (b[k] - a[k]) / W


def summarise(errs):
    if not errs:
        return {"n": 0}
    return {"n": len(errs), "mae": statistics.fmean(abs(e) for e in errs),
            "bias": statistics.fmean(errs),
            "p95_abs": sorted(abs(e) for e in errs)[int(0.95 * (len(errs) - 1))]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pt")
    ap.add_argument("dt")
    ap.add_argument("--window", type=float, default=2.0)
    ap.add_argument("--step", type=float, default=0.5)
    ap.add_argument("--t0", type=float, default=3.0, help="ignore warm-up before t0 + window")
    ap.add_argument("--t1", type=float, default=None)
    ap.add_argument("--json")
    ap.add_argument("--mode", default="replay", choices=["replay", "model"])
    ap.add_argument("--max-sinr-mae-db", type=float, default=1.0)
    ap.add_argument("--max-sinr-bias-db", type=float, default=0.5)
    ap.add_argument("--max-thr-rel-err", type=float, default=0.05,
                    help="|sum DT - sum PT| / sum PT of RLC-SDU bytes (replay)")
    ap.add_argument("--min-serving-agreement", type=float, default=1.0)
    args = ap.parse_args()

    Tp, Rp = load(args.pt)
    Td, Rd = load(args.dt)
    W = args.window
    t_end = min(Tp[-1], Td[-1]) if args.t1 is None else args.t1
    # tolerance = 1.1 x the median record spacing (PT history may be written every 10 or 20 ms)
    gaps_p = sorted(b - a for a, b in zip(Tp[:2000], Tp[1:2001]) if b > a)
    gaps_d = sorted(b - a for a, b in zip(Td[:2000], Td[1:2001]) if b > a)
    tol_p = max(0.011, 1.1 * gaps_p[len(gaps_p) // 2]) if gaps_p else 0.011
    tol_d = max(0.051, 1.1 * gaps_d[len(gaps_d) // 2]) if gaps_d else 0.051
    grid = []
    t = args.t0 + W
    while t <= t_end + 1e-9:
        grid.append(round(t, 6))
        t += args.step

    sinr_err, wb_err, thr_err, pos_err, delay_err, app_err = [], [], [], [], [], []
    serving_ok = serving_n = 0
    sum_thr_pt = sum_thr_dt = 0.0
    per_ue = {}
    for t in grid:
        p1, p0 = at(Tp, Rp, t, tol_p), at(Tp, Rp, t - W, tol_p)
        d1, d0 = at(Td, Rd, t, tol_d), at(Td, Rd, t - W, tol_d)
        if not (p1 and p0 and d1 and d0):
            continue
        P1, PF1 = idx(p1); P0, PF0 = idx(p0)
        D1, DF1 = idx(d1); D0, DF0 = idx(d0)
        for ue in P1:
            if ue not in D1:
                continue
            a, b, c, d = P0.get(ue), P1[ue], D0.get(ue), D1[ue]
            serving_n += 1
            serving_ok += int(b.get("serving_gnb_index") == d.get("serving_gnb_index"))
            sp, sd = wmean(a, b, "sinr_dl_lin_sum", "sinr_dl_cnt"), wmean(c, d, "sinr_dl_lin_sum", "sinr_dl_cnt")
            if sp is not None and sd is not None:
                sinr_err.append(sd - sp)
                per_ue.setdefault(ue, []).append(sd - sp)
            wp, wd = wmean(a, b, "sinr_wb_dl_lin_sum", "sinr_wb_dl_cnt"), wmean(c, d, "sinr_wb_dl_lin_sum", "sinr_wb_dl_cnt")
            if wp is not None and wd is not None:
                wb_err.append(wd - wp)
            rp, rd = rate(a, b, "rlc_sdu_rx_bytes_cum", W), rate(c, d, "rlc_sdu_rx_bytes_cum", W)
            if rp is not None and rd is not None:
                sum_thr_pt += rp
                sum_thr_dt += rd
                if rp > 0:
                    thr_err.append((rd - rp) / rp)
        for dst, fp in PF1.items():
            fd = DF1.get(dst)
            fp0, fd0 = PF0.get(dst), DF0.get(dst)
            if not (fd and fp0 and fd0):
                continue
            np_ = fp["rx_pkts"] - fp0["rx_pkts"]
            nd_ = fd["rx_pkts"] - fd0["rx_pkts"]
            if np_ > 0 and nd_ > 0:
                delay_err.append((fd["delay_sum"] - fd0["delay_sum"]) / nd_ - (fp["delay_sum"] - fp0["delay_sum"]) / np_)
            gp, gd = rate(fp0, fp, "rx_bytes", W), rate(fd0, fd, "rx_bytes", W)
            if gp and gd is not None:
                app_err.append((gd - gp) / gp)

    # Position error on EVERY DT snapshot (50 ms) against the PT position at the same instant.
    # A 0.5 s grid is phase-locked to the sync send schedule (decision boundaries every 2 s), which
    # always samples the worst phase at 1-2 Hz; the time average over all snapshots does not.
    j0 = bisect.bisect_left(Td, args.t0 + W - 1e-9)
    for j in range(j0, len(Td)):
        if Td[j] > t_end + 1e-9:
            break
        P = pt_pos(Tp, Rp, Td[j], tol_p)
        if P is None:
            continue
        for n in Rd[j]["nodes"]:
            if n.get("type") == "ue" and n["id"] in P:
                pos_err.append(math.hypot(P[n["id"]][0] - n["x"], P[n["id"]][1] - n["y"]))

    res = {
        "grid_points": len(grid), "window_s": W,
        "serving_agreement": serving_ok / serving_n if serving_n else None,
        "position_err_m": summarise(pos_err),
        "sinr_data_err_db": summarise(sinr_err),
        "sinr_wideband_err_db": summarise(wb_err),
        "rlc_sdu_thr_rel_err": summarise(thr_err),
        "rlc_sdu_thr_total_ratio_dt_over_pt": (sum_thr_dt / sum_thr_pt) if sum_thr_pt else None,
        "app_goodput_rel_err": summarise(app_err),
        "delay_err_s": summarise(delay_err),
        "per_ue_sinr_bias_db": {k: round(statistics.fmean(v), 3) for k, v in sorted(per_ue.items())},
    }
    checks = []
    if res["serving_agreement"] is not None:
        checks.append(("serving agreement", res["serving_agreement"] >= args.min_serving_agreement))
    if sinr_err:
        checks.append(("data-SINR MAE", res["sinr_data_err_db"]["mae"] <= args.max_sinr_mae_db))
        checks.append(("data-SINR bias", abs(res["sinr_data_err_db"]["bias"]) <= args.max_sinr_bias_db))
    if res["rlc_sdu_thr_total_ratio_dt_over_pt"] is not None and args.mode == "replay":
        checks.append(("RLC-SDU volume", abs(res["rlc_sdu_thr_total_ratio_dt_over_pt"] - 1) <= args.max_thr_rel_err))
    res["checks"] = {k: v for k, v in checks}
    res["result"] = "PASS" if checks and all(v for _, v in checks) else "FAIL"
    print(json.dumps(res, indent=1, default=lambda x: round(x, 4) if isinstance(x, float) else x))
    if args.json:
        with open(args.json, "w") as f:
            json.dump(res, f, indent=1)
    return 0 if res["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
