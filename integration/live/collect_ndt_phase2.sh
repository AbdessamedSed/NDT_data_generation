#!/usr/bin/env bash
set -euo pipefail

ROOT="$HOME/omnet/NDT_journal"
INTEGRATION="$HOME/ndt_deployment/core_integrated/ndt-corrections/integration"

BATCH="ndt_final_20261215"
DURATION=600
FLOWS=8

SEEDS=(101 202 303 404 505 606 707 808 909 1010)

LOGDIR="$HOME/ndt_collection_logs/$BATCH"
mkdir -p "$LOGDIR/completed"

MANIFEST="$LOGDIR/manifest_phase2.csv"

declare -A FOLDERS=(
    [SC01]="SC01_baseline_nominal"
    [SC03]="SC03_traffic"
    [SC04]="SC04_joint_MT"
    [SC06]="SC06_compute_limited"
)

SCENARIOS=(SC01 SC03 SC04 SC06)

# ============================================================
# WAIT FOR PHASE 1
# ============================================================

echo "=========================================="
echo "NDT COLLECTION - PHASE 2"
echo "=========================================="
echo "SC01, SC03, SC04, SC06"
echo "10 seeds per scenario"
echo "SC06: $FLOWS flows"
echo "Duration: $DURATION seconds"
echo "Waiting for phase 1 to finish..."

exec 9>"$LOGDIR/collection.lock"

# Blocking lock: no concurrent NDT simulations.
flock -x 9

echo "Collection lock acquired."

# Ensure phase 1 completed successfully.

for SEED in "${SEEDS[@]}"; do

    for PROF in C0 C1 C2; do

        MARKER="$LOGDIR/completed/${BATCH}_SC05_${PROF}_s${SEED}.done"

        [[ -f "$MARKER" ]] || {
            echo "Phase 1 incomplete: SC05 $PROF seed=$SEED"
            exit 1
        }

    done

    MARKER="$LOGDIR/completed/${BATCH}_SC02_C0_s${SEED}.done"

    [[ -f "$MARKER" ]] || {
        echo "Phase 1 incomplete: SC02 seed=$SEED"
        exit 1
    }

done

echo "All 40 phase-1 runs completed."

python3 "$INTEGRATION/server_preflight.py" --require-idle

# ============================================================
# PREPARE SC06 DATASET RUNNER
# ============================================================

SC06="$ROOT/scenarios/SC06_compute_limited"

grep -Eq '^\[Config[[:space:]]+SC06_F8\]' \
    "$SC06/config/omnetpp_SC06.ini" || {
    echo "SC06_F8 configuration not found."
    exit 1
}

python3 - "$SC06" <<'PY'
import sys
import ast
from pathlib import Path

folder = Path(sys.argv[1])

src = folder / "run_SC06_calibration.py"
dst = folder / "run_SC06_dataset.py"

code = src.read_text()

old = '''    out=SC/"results"/"calibration"/f"F{a.flows}_seed_{a.seed}"
    if out.exists():
        shutil.rmtree(out)'''

new = '''    out=SC/("results_"+os.environ.get("NDT_RESULTS_TAG","ndtfix"))/f"seed_{a.seed}"
    if out.exists():
        raise SystemExit(f"Refusing to overwrite existing run: {out}")'''

if code.count(old) != 1:
    raise SystemExit("Unexpected SC06 runner structure")

code = code.replace(old, new)

code = code.replace(
    '"scenario":"SC06",',
    '"scenario":"SC06",\n        "flows":a.flows,'
)

ast.parse(code)

if dst.exists() and dst.read_text() != code:
    raise SystemExit(
        f"Different SC06 dataset runner already exists: {dst}"
    )

dst.write_text(code)
dst.chmod(0o755)

print("SC06 dataset runner prepared:", dst)
PY

if [[ ! -f "$MANIFEST" ]]; then
    echo "timestamp,scenario,profile,seed,status,directory" \
        > "$MANIFEST"
fi

INDEX=0

# ============================================================
# RUN ONE SIMULATION
# ============================================================

run_one() {

    local SC="$1"
    local SEED="$2"

    INDEX=$((INDEX + 1))

    local FOLDER="${FOLDERS[$SC]}"
    local TAG="${BATCH}_${SC}_C0_s${SEED}"

    local RUNNER="$ROOT/scenarios/$FOLDER/run_${SC}_dataset.py"

    local RUN
    local MARKER="$LOGDIR/completed/${TAG}.done"
    local LOG="$LOGDIR/${TAG}.log"

    local CMD=(
        python3 -u "$RUNNER"
        --seed "$SEED"
        --duration "$DURATION"
    )

    if [[ "$SC" == SC06 ]]; then

        RUN="$ROOT/scenarios/$FOLDER/results_${TAG}/seed_${SEED}"

        CMD+=(--flows "$FLOWS" --link-label C0)

    else

        RUN="$ROOT/scenarios/$FOLDER/results_${TAG}/${SC}_seed_${SEED}"

    fi

    echo
    echo "=========================================="
    echo "[$INDEX/40] $SC C0 seed=$SEED"
    echo "Start: $(date)"
    echo "=========================================="

    if [[ -f "$MARKER" && -f "$RUN/summary/run_summary.json" ]]; then
        echo "SKIP: already collected"
        return 0
    fi

    if [[ -e "$RUN" ]]; then
        echo "Existing incomplete run: $RUN"
        echo "Preserving all data. Stop."
        return 1
    fi

    [[ -f "$RUNNER" ]] || {
        echo "Missing runner: $RUNNER"
        return 1
    }

    python3 "$INTEGRATION/server_preflight.py" --require-idle

    FREE_GB=$(df -BG --output=avail "$ROOT" \
        | tail -1 | tr -dc '0-9')

    if (( FREE_GB < 20 )); then
        echo "Insufficient disk space"
        return 1
    fi

    # ========================================================
    # EXECUTION
    # ========================================================

    if [[ "$SC" == SC06 ]]; then

        env -u NDT_OMNET_CONFIG \
            NDT_RESULTS_TAG="$TAG" \
            "${CMD[@]}" 2>&1 | tee -a "$LOG"

    else

        env \
            NDT_RESULTS_TAG="$TAG" \
            NDT_OMNET_CONFIG="$SC" \
            "${CMD[@]}" 2>&1 | tee -a "$LOG"

    fi

    # ========================================================
    # SCOPED AUTOMATIC CLEANUP
    # ========================================================

    local EXP_DIR

    EXP_DIR=$(grep -m1 -E \
        '^/home/[^ ]*/ndt_experiments/bus_1h_[0-9_]*$' \
        "$RUN/logs/pipeline.log")

    [[ -n "$EXP_DIR" && -d "$EXP_DIR" ]] || {
        echo "Cannot identify experiment directory"
        return 1
    }

    [[ "$EXP_DIR" == "$HOME"/ndt_experiments/bus_1h_* ]] || {
        echo "Unexpected experiment directory"
        return 1
    }

    : > "$EXP_DIR/COLLECTION_DONE.txt"

    for ((i=0; i<240; i++)); do

        if [[ -f "$EXP_DIR/AUTO_CLEANUP_ERROR.txt" ]]; then
            cat "$EXP_DIR/AUTO_CLEANUP_ERROR.txt"
            return 1
        fi

        if [[ -f "$EXP_DIR/AUTO_CLEANUP_DONE.json" ]]; then
            echo "Scoped cleanup completed"
            break
        fi

        sleep 1

    done

    [[ -f "$EXP_DIR/AUTO_CLEANUP_DONE.json" ]] || {
        echo "Cleanup timeout"
        return 1
    }

    python3 "$INTEGRATION/server_preflight.py" --require-idle

    python3 "$INTEGRATION/check_live_chain.py" "$RUN"

    # ========================================================
    # VALIDATION
    # ========================================================

    local GATE_RC=0

    python3 "$ROOT/scripts/validation/pilot_acceptance.py" \
        "$RUN" \
        --duration "$DURATION" \
        --json "$RUN/summary/pilot_gates.json" \
        --delays-csv "$RUN/summary/delays.csv" \
        --clean-link || GATE_RC=$?

    local STATUS

    STATUS=$(python3 - \
        "$RUN" "$SC" "$SEED" "$DURATION" "$GATE_RC" <<'PY'
import sys
import json
from pathlib import Path

run = Path(sys.argv[1])
scenario = sys.argv[2]
seed = int(sys.argv[3])
duration = int(sys.argv[4])
gate_rc = int(sys.argv[5])

required = [
    "raw/pt_state.jsonl",
    "raw/dt_state_history.jsonl",
    "raw/actions.jsonl",
    "raw/communication_metrics.jsonl",
    "raw/sender_log.csv",
    "raw/ingress_log.csv",
    "raw/adapter_log.csv",
    "raw/dt_received.jsonl",
    "raw/sync_messages.jsonl",
    "raw/pt_traffic_events.csv",
    "fidelity/fidelity_timeseries.jsonl",
    "observations/decision_observations.jsonl",
    "summary/run_summary.json",
    "summary/pilot_gates.json",
]

for name in required:
    p = run / name
    assert p.is_file() and p.stat().st_size > 0, name

summary = json.loads(
    (run / "summary/run_summary.json").read_text()
)

assert summary["scenario"] == scenario
assert summary["seed"] == seed
assert summary["duration_s"] == duration
assert summary["decision_interval_s"] == 2.0
assert summary["valid"] is True

assert summary["counts"]["actions"] == duration // 2
assert summary["counts"]["decisions"] == duration // 2
assert summary["counts"]["fidelity"] == duration
assert summary["counts"]["communication"] == duration // 2

# Check raw throughput counters, not obsolete throughput columns.

for filename in [
    "pt_state.jsonl",
    "dt_state_history.jsonl"
]:

    found = False

    with (run / "raw" / filename).open() as f:

        for i, line in enumerate(f):

            row = json.loads(line)

            for node in row.get("nodes", []):

                value = node.get("rlc_sdu_rx_bytes_cum")

                if node.get("type") == "ue" and isinstance(
                    value, (int, float)
                ):
                    found = True
                    break

            if found or i >= 1000:
                break

    assert found, f"Missing RLC counters: {filename}"

gates = json.loads(
    (run / "summary/pilot_gates.json").read_text()
)

if isinstance(gates, list):
    assert len(gates) == 1
    gates = gates[0]

checks = gates["gates"]

expected_gates = {
    "G1_dt_realtime",
    "G2_pt_realtime",
    "G3_completeness",
    "G4_sync_delivery",
    "G5_latency_stable",
    "G6_association",
    "G7_action_coverage",
}

assert expected_gates.issubset(checks)

failed = {
    k for k, v in checks.items()
    if v is not True
}

status = "VALID"

if not failed:
    assert gate_rc == 0
    assert gates["result"] == "PASS"

elif scenario == "SC06" and failed.issubset({
    "G1_dt_realtime",
    "G5_latency_stable",
}):
    # Compute-constrained scenarios may intentionally fall
    # behind real time. Preserve and label those runs.
    status = "COLLECTED_COMPUTE_DIAGNOSTIC"

else:
    raise SystemExit(f"Unexpected gate failures: {failed}")

metadata = {
    "scenario": scenario,
    "seed": seed,
    "duration_s": duration,
    "link_profile": "C0",
    "link_capacity_bps": 2000000,
    "configured_delay_ms": 0,
    "configured_jitter_ms": 0,
    "flows": summary.get("flows"),
    "collection_status": status,
    "failed_gates": sorted(failed),
}

(run / "summary/campaign_metadata.json").write_text(
    json.dumps(metadata, indent=2) + "\n"
)

print(status)
PY
    )

    echo "$(date -Iseconds),$SC,C0,$SEED,$STATUS,$RUN" \
        >> "$MANIFEST"

    touch "$MARKER"

    echo "COMPLETED: $RUN"
    echo "STATUS: $STATUS"
    echo "End: $(date)"

    du -sh "$RUN"

}

# ============================================================
# SEQUENTIAL COLLECTION
# ============================================================

for SC in "${SCENARIOS[@]}"; do

    for SEED in "${SEEDS[@]}"; do

        run_one "$SC" "$SEED"

    done

done

echo "=========================================="
echo "ALL 80 SIMULATIONS COLLECTED"
echo "=========================================="
