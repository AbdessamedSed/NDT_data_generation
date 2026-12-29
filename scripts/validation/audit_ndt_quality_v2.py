import os
import re
import csv
import json
import math
from pathlib import Path
from collections import defaultdict
from statistics import mean

HOME = Path.home()

BASE = HOME / "ndt_collection_logs/ndt_final_20261215"

W = 2.0
MAX_STALE = 0.1

def num(x):
    return (
        isinstance(x, (int, float))
        and not isinstance(x, bool)
        and math.isfinite(x)
    )

def pick(d, *keys):
    for k in keys:
        v = d.get(k)
        if num(v):
            return float(v)
    return None

def rows(path):
    with path.open() as f:
        for line in f:
            if line.strip():
                yield json.loads(line)

def uid(x):
    m = re.fullmatch(
        r"ue[\[_-]?(\d+)\]?",
        str(x).lower()
    )
    return int(m.group(1)) if m else None

def nodes(row):
    result = {}
    for n in row.get("nodes", []):
        u = uid(n.get("id", n.get("name")))
        if u is not None:
            result[u] = n
    return result

def position(n):
    for obj in [
        n.get("position"),
        n.get("pos"),
        n
    ]:
        if isinstance(obj, dict):
            x, y = obj.get("x"), obj.get("y")
        elif isinstance(obj, (tuple, list)) and len(obj) >= 2:
            x, y = obj[:2]
        else:
            continue
        if num(x) and num(y):
            return x, y
    return None

def dl_ues(row):
    result = set()
    for f in row.get("flows", []):
        direction = str(
            f.get("type", f.get("direction", ""))
        ).upper()

        if direction == "DL":
            u = uid(f.get("dst"))
            if u is not None:
                result.add(u)
    return result

def sim_time(row, side):
    keys = (
        ("pt_sim_time", "sim_time", "timestamp", "t")
        if side == "PT"
        else ("ns3_sim_time", "sim_time", "timestamp", "t")
    )
    for k in keys:
        v = row.get(k)
        if num(v) and 0 <= v < 1e6:
            return float(v)
    return None

def wall_time(row, side):
    if side == "PT":
        return pick(row, "generated_wall_time", "wall_time")
    return pick(row, "wall_time", "generated_wall_time")

def sample(path, targets, side):
    """
    Causal wall-clock alignment.
    Select last snapshot at or before each target.
    Never use a future snapshot.
    """
    output = [None] * len(targets)

    previous = None
    previous_wall = None
    i = 0
    count = 0

    skipped = 0

    for line_no, r in enumerate(rows(path), 1):

        record_type = r.get("record")

        if record_type != "state" and not isinstance(r.get("nodes"), list):
            skipped += 1

            if skipped <= 3:
                print(
                    f"{side}: skipping non-state record "
                    f"line={line_no} type={record_type} "
                    f"keys={list(r.keys())}",
                    flush=True
                )

            continue

        count += 1
        t = wall_time(r, side)

        if t is None:
            raise ValueError(
                f"{side}: missing wall timestamp in STATE "
                f"line={line_no}, keys={list(r.keys())}, "
                f"generated_wall_time={r.get('generated_wall_time')}, "
                f"wall_time={r.get('wall_time')}"
            )

        if previous_wall is not None and t < previous_wall:
            raise ValueError(f"{side}: non-monotonic wall time")

        while i < len(targets) and targets[i] < t:
            if (
                previous is not None
                and 0 <= targets[i] - previous_wall <= MAX_STALE
            ):
                output[i] = previous
            i += 1

        previous = r
        previous_wall = t

    while i < len(targets):
        if (
            previous is not None
            and 0 <= targets[i] - previous_wall <= MAX_STALE
        ):
            output[i] = previous
        i += 1

    print(
        f"{side}: state_records={count}, "
        f"non_state_records_skipped={skipped}, "
        f"aligned_targets={sum(x is not None for x in output)}"
        f"/{len(targets)}",
        flush=True
    )

    return output, count

def p95(x):
    if not x:
        return None
    a = sorted(x)
    k = 0.95 * (len(a) - 1)
    lo = int(k)
    hi = min(lo + 1, len(a) - 1)
    return a[lo] + (a[hi] - a[lo]) * (k - lo)

def fmt(x, digits=3):
    return f"{x:.{digits}f}" if num(x) else "NA"

def error_stats(x):
    if not x:
        return "N=0 MAE=NA RMSE=NA P95=NA"

    absolute = [abs(v) for v in x]

    return (
        f"N={len(x)} "
        f"MAE={mean(absolute):.3f} "
        f"RMSE={math.sqrt(mean([v*v for v in x])):.3f} "
        f"P95={p95(absolute):.3f}"
    )

def common_sinr(p, d):
    # Compare like-for-like fields only.
    for k in ("sinr_dl",):
        a, b = p.get(k), d.get(k)
        if num(a) and num(b):
            return float(a), float(b)
    return None

def counter(n):
    return pick(n, "rlc_sdu_rx_bytes_cum")

def mean_field(data, key):
    v = [r[key] for r in data if num(r.get(key))]
    return mean(v) if v else None

# Read a snapshot of completed runs only.
runs = {}

for filename in ("manifest_live.csv", "manifest_phase2.csv"):
    path = BASE / filename
    if not path.exists():
        continue

    with path.open() as f:
        for r in csv.DictReader(f):
            if r.get("status") != "VALID":
                continue

            if not r.get("directory"):
                continue

            key = (
                r["scenario"],
                r["profile"],
                int(r["seed"])
            )

            runs[key] = Path(r["directory"])

# Optional quick mode: one seed per scenario/profile.
if os.environ.get("AUDIT_SAMPLE") == "1":
    selected = {}
    for k, path in sorted(runs.items()):
        selected.setdefault(k[:2], (k, path))
    runs = dict(selected.values())

print(f"COMPLETED RUNS SELECTED: {len(runs)}", flush=True)

groups = defaultdict(list)
costs = defaultdict(list)

def audit(key, run):

    scenario, profile, seed = key
    raw = run / "raw"

    summary = json.loads(
        (run / "summary/run_summary.json").read_text()
    )

    gates = json.loads(
        (run / "summary/pilot_gates.json").read_text()
    )
    if isinstance(gates, list):
        gates = gates[0]

    actions = sorted(
        rows(raw / "actions.jsonl"),
        key=lambda r: int(r["decision_index"])
    )

    comm = list(rows(raw / "communication_metrics.jsonl"))

    frequencies = [1, 2, 5, 10, 20, 30, 50]
    masks = ["M", "T", "MT"]

    action_count = {
        (f, m): 0
        for f in frequencies
        for m in masks
    }

    action_map = {}

    for a in actions:
        i = int(a["decision_index"])
        f = float(a["frequency_hz"])
        m = a["mask"]

        action_count[(f, m)] = action_count.get((f, m), 0) + 1

        if i in action_map:
            raise ValueError(f"Duplicate action index: {i}")

        action_map[i] = (f, m)

    starts = [float(a["wall_time"]) for a in actions]

    targets = sorted(set(
        starts + [t + W for t in starts]
    ))

    pt, npt = sample(
        raw / "pt_state.jsonl", targets, "PT"
    )

    dt, ndt = sample(
        raw / "dt_state_history.jsonl", targets, "DT"
    )

    pmap = dict(zip(targets, pt))
    dmap = dict(zip(targets, dt))

    ep, es, et = [], [], []

    pt_rates, dt_rates = [], []

    expected_pos = 0
    expected_sinr = 0
    expected_thr = 0

    windows = 0
    aligned = 0
    resets = 0

    for t in starts:

        p0, p1 = pmap[t], pmap[t + W]
        d0, d1 = dmap[t], dmap[t + W]

        if not all(r is not None for r in [p0, p1, d0, d1]):
            continue

        aligned += 1

        pn0, pn1 = nodes(p0), nodes(p1)
        dn0, dn1 = nodes(d0), nodes(d1)

        # Position and SINR at window end.
        for u, p in pn1.items():

            d = dn1.get(u, {})
            pp, dp = position(p), position(d)

            if pp is not None:
                expected_pos += 1

            if pp is not None and dp is not None:
                ep.append(math.dist(pp, dp))

            if num(p.get("sinr_dl")):
                expected_sinr += 1

            pair = common_sinr(p, d)

            if pair is not None:
                es.append(pair[1] - pair[0])

        # Reconstruct throughput with actual simulated durations.
        times = [
            sim_time(p0, "PT"), sim_time(p1, "PT"),
            sim_time(d0, "DT"), sim_time(d1, "DT")
        ]

        if any(v is None for v in times):
            continue

        wp = times[1] - times[0]
        wd = times[3] - times[2]

        if not (1.8 <= wp <= 2.2 and 1.8 <= wd <= 2.2):
            continue

        windows += 1

        active = dl_ues(p0) | dl_ues(p1)

        for u in active:

            expected_thr += 1

            b = [
                counter(pn0.get(u, {})),
                counter(pn1.get(u, {})),
                counter(dn0.get(u, {})),
                counter(dn1.get(u, {}))
            ]

            if any(v is None for v in b):
                continue

            bp = b[1] - b[0]
            bd = b[3] - b[2]

            if bp < 0 or bd < 0:
                resets += 1
                continue

            rp = 8.0 * bp / wp / 1000.0
            rd = 8.0 * bd / wd / 1000.0

            pt_rates.append(rp)
            dt_rates.append(rd)
            et.append(rd - rp)

    # Real synchronization cost by decision index.
    sent = defaultdict(lambda: [0, 0])

    mismatches = 0

    with (raw / "sender_log.csv").open() as f:
        for r in csv.DictReader(f):

            i = int(r["decision_index"])

            if i not in action_map:
                continue

            f_actual = float(r["frequency_hz"])
            m_actual = r["mask"]

            if (f_actual, m_actual) != action_map[i]:
                mismatches += 1

            sent[i][0] += 1
            sent[i][1] += int(r["bytes"])

    for i, (f, m) in action_map.items():
        costs[(scenario, profile, f, m)].append(
            tuple(sent[i])
        )

    ratio = (
        sum(dt_rates) / sum(pt_rates)
        if sum(pt_rates) > 0 else None
    )

    aoi = list(rows(
        run / "fidelity/fidelity_timeseries.jsonl"
    ))

    print(
        f"\n===== {scenario} {profile} SEED {seed} =====",
        flush=True
    )

    print(
        f"VALID={summary.get('valid')} "
        f"GATES={gates.get('result')} "
        f"PT={npt} DT={ndt}"
    )

    print(
        f"ACTIONS={len(actions)} "
        f"COMM={len(comm)} "
        f"FIDELITY={len(aoi)} "
        f"UNIQUE_ACTIONS={sum(v>0 for v in action_count.values())}"
    )

    print(
        f"ACTION_COUNT_MIN={min(action_count.values())} "
        f"ACTION_COUNT_MAX={max(action_count.values())}"
    )

    print(f"ALIGNED_WINDOWS={aligned}/{len(actions)}")
    print(f"RLC_VALID_WINDOWS={windows}/{len(actions)}")

    print("POSITION_M:", error_stats(ep))
    print("SINR_DB:", error_stats(es))
    print("THROUGHPUT_KBPS:", error_stats(et))

    print(
        f"COVERAGE_POS={len(ep)}/{expected_pos} "
        f"COVERAGE_SINR={len(es)}/{expected_sinr} "
        f"COVERAGE_THR={len(et)}/{expected_thr}"
    )

    print(
        f"PT_THR_KBPS={fmt(mean(pt_rates) if pt_rates else None)} "
        f"DT_THR_KBPS={fmt(mean(dt_rates) if dt_rates else None)} "
        f"DT_PT_RATIO={fmt(ratio, 6)}"
    )

    print(
        f"ZERO_PT={sum(v == 0 for v in pt_rates)} "
        f"ZERO_DT={sum(v == 0 for v in dt_rates)} "
        f"RLC_COUNTER_RESETS={resets}"
    )

    print(
        f"TRANSPORT_MEDIAN_MS="
        f"{1000*gates['transport_delay_median_s']:.3f} "
        f"TRANSPORT_P95_MS="
        f"{1000*gates['transport_delay_p95_s']:.3f} "
        f"E2E_P95_MS="
        f"{1000*gates['e2e_latency_p95_s']:.3f}"
    )

    print(
        f"DELIVERY={gates.get('delivery_ratio')} "
        f"APPLY_FRACTION={gates.get('application_apply_fraction')} "
        f"ASSOCIATION={gates.get('serving_agreement')}"
    )

    print(
        f"MEAN_RTT_MS={fmt(mean_field(comm,'rtt_avg_ms'))} "
        f"MEAN_JITTER_MS={fmt(mean_field(comm,'jitter_rtt_mdev_ms'))} "
        f"LOSS_PCT={fmt(mean_field(comm,'packet_loss_pct'))} "
        f"TX_MBPS={fmt(mean_field(comm,'pt_iface_tx_mbps'))}"
    )

    print(
        f"SENT_ACTION_BYTES={sum(v[1] for v in sent.values())} "
        f"MISSING_SENDER_DECISIONS={len(actions)-len(sent)} "
        f"SENDER_ACTION_MISMATCH={mismatches}"
    )

    groups[(scenario, profile)].append({
        "position": ep,
        "sinr": es,
        "throughput": et,
        "pt_rates": pt_rates,
        "dt_rates": dt_rates,
        "transport_ms": 1000*gates["transport_delay_median_s"],
        "e2e_p95_ms": 1000*gates["e2e_latency_p95_s"]
    })

    for field in ("aoi_M_s", "aoi_T_s"):
        values = [
            float(r[field])
            for r in aoi
            if num(r.get(field))
        ]

        print(
            f"{field}: "
            f"N={len(values)}/{len(aoi)} "
            f"MEAN={fmt(mean(values) if values else None)} "
            f"P95={fmt(p95(values))} "
            f"MAX={fmt(max(values) if values else None)} "
            f"NEGATIVE={sum(v < 0 for v in values)}"
        )

    if aoi:
        print("FIDELITY_FIELDS:", list(aoi[0].keys()))

    if comm:
        print("COMMUNICATION_FIELDS:", list(comm[0].keys()))

    print("AUDIT_COMPLETED", flush=True)

errors = 0

for key, run in sorted(runs.items()):

    try:
        audit(key, run)

    except Exception as e:
        errors += 1
        print(f"AUDIT_ERROR {key}: {e}", flush=True)

print("\n========== GLOBAL RESULTS ==========")

for (scenario, profile), data in sorted(groups.items()):

    print(f"\n{scenario} {profile} RUNS={len(data)}")

    for name in ("position", "sinr", "throughput"):
        values = [
            v for r in data for v in r[name]
        ]
        print(name.upper(), error_stats(values))

    pt = [v for r in data for v in r["pt_rates"]]
    dt = [v for r in data for v in r["dt_rates"]]

    ratio = sum(dt)/sum(pt) if sum(pt)>0 else None

    print("DT_PT_RATIO:", fmt(ratio, 6))

    print(
        "MEAN_RUN_TRANSPORT_MEDIAN_MS:",
        fmt(mean([r["transport_ms"] for r in data]))
    )

    print(
        "MEAN_RUN_E2E_P95_MS:",
        fmt(mean([r["e2e_p95_ms"] for r in data]))
    )

print("\n========== REAL COST PER ACTION ==========")
print("Scenario Profile Freq Mask N Messages/2s Bytes/2s kbps")

for (sc, prof, f, m), values in sorted(costs.items()):
    n = mean([x[0] for x in values])
    b = mean([x[1] for x in values])

    print(
        sc, prof, f, m, len(values),
        fmt(n, 2), fmt(b, 2), fmt(b*8/W/1000)
    )

print("\nAUDIT_ERRORS:", errors)
