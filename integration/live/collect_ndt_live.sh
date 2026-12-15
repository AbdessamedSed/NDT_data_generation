#!/usr/bin/env bash

set -euo pipefail

# ============================================================
# CONFIGURATION
# ============================================================

ROOT="$HOME/omnet/NDT_journal"

WORKDIR="$HOME/ndt_deployment/core_integrated/ndt-corrections"

LAUNCHER="$WORKDIR/integration/run_live_pilot.sh"

BATCH="ndt_final_20261215"

DURATION=600

SEEDS=(101 202 303 404 505 606 707 808 909 1010)

LOGDIR="$HOME/ndt_collection_logs/$BATCH"

mkdir -p "$LOGDIR/completed"

MANIFEST="$LOGDIR/manifest_live.csv"

# Prevent two collections from running simultaneously.

exec 9>"$LOGDIR/collection.lock"

flock -n 9 || {
    echo "Another collection is already running."
    exit 1
}

cd "$WORKDIR"

[[ -f "$LAUNCHER" ]] || {
    echo "Missing launcher: $LAUNCHER"
    exit 1
}

if [[ ! -f "$MANIFEST" ]]; then
    echo "timestamp,scenario,profile,seed,status,directory" \
        > "$MANIFEST"
fi

TOTAL=40
INDEX=0

echo "=========================================="
echo "NDT LIVE DATASET COLLECTION"
echo "=========================================="
echo "Batch: $BATCH"
echo "Duration: $DURATION seconds"
echo "Seeds: ${SEEDS[*]}"
echo "Simulations: $TOTAL"
echo "Logs: $LOGDIR"
echo "=========================================="

# ============================================================
# INITIAL PREFLIGHT
# ============================================================

python3 integration/server_preflight.py --require-idle

# ============================================================
# RUN ONE SIMULATION
# ============================================================

run_one() {

    local SC="$1"
    local PROF="$2"
    local SEED="$3"

    INDEX=$((INDEX + 1))

    local TAG="${BATCH}_${SC}_${PROF}_s${SEED}"

    local MARKER="$LOGDIR/completed/${TAG}.done"

    local LOG="$LOGDIR/${TAG}.log"

    local RUN

    if [[ "$SC" == "SC02" ]]; then

        RUN="$ROOT/scenarios/SC02_mobility/results_${TAG}/SC02_seed_${SEED}"

    elif [[ "$SC" == "SC05" ]]; then

        RUN="$ROOT/scenarios/SC05_link_limited/results_${TAG}/seed_${SEED}"

    else

        echo "Unsupported scenario: $SC"
        return 1

    fi

    echo
    echo "=========================================="
    echo "[$INDEX/$TOTAL] $SC $PROF seed=$SEED"
    echo "Start: $(date)"
    echo "=========================================="

    if [[ -f "$MARKER" && -f "$RUN/summary/run_summary.json" ]]; then
        echo "SKIP: already completed"
        return 0
    fi

    if [[ -e "$RUN" ]]; then
        echo "Existing incomplete run: $RUN"
        echo "Preserving all existing data. Stop."
        return 1
    fi

    local FREE_GB

    FREE_GB=$(df -BG --output=avail "$ROOT" \
        | tail -1 | tr -dc '0-9')

    echo "Disk available: ${FREE_GB} GB"

    if (( FREE_GB < 20 )); then
        echo "STOP: insufficient disk space"
        return 1
    fi

    local CMD=(
        bash "$LAUNCHER"
        --scenario "$SC"
        --profile "$PROF"
        --duration "$DURATION"
        --seed "$SEED"
        --tag "$TAG"
    )

    if [[ "$SC" == "SC02" ]]; then
        CMD+=(--variant SC02)
    fi

    printf 'Command: '
    printf '%q ' "${CMD[@]}"
    printf '\n'

    if ! "${CMD[@]}" 2>&1 | tee -a "$LOG"; then

        echo "$(date -Iseconds),$SC,$PROF,$SEED,FAILED,$RUN" \
            >> "$MANIFEST"

        echo "FAILED: inspect $LOG"
        return 1
    fi

    # ========================================================
    # CHECK RAW DATA AND VALIDATION
    # ========================================================

    if ! python3 - "$RUN" "$DURATION" <<'PY'
import sys
import json
from pathlib import Path

run = Path(sys.argv[1])
duration = int(sys.argv[2])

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
    if not p.is_file() or p.stat().st_size == 0:
        raise SystemExit(f"Missing/empty file: {p}")

summary = json.loads(
    (run / "summary/run_summary.json").read_text()
)

if summary.get("valid") is not True:
    raise SystemExit("Run summary is not VALID")

expected = duration // 2

decisions = summary.get("counts", {}).get("decisions")

if decisions != expected:
    raise SystemExit(
        f"Expected {expected} decisions, got {decisions}"
    )

gates = json.loads(
    (run / "summary/pilot_gates.json").read_text()
)

if isinstance(gates, dict):
    gates = [gates]

if not isinstance(gates, list) or not gates:
    raise SystemExit("Missing gate results")

for item in gates:
    if item.get("result") != "PASS":
        raise SystemExit(f"Gate failure: {item}")

    checks = item.get("gates", {})

    if len(checks) < 7 or not all(
        v is True for v in checks.values()
    ):
        raise SystemExit(f"Invalid gates: {checks}")

# Verify availability of raw RLC counters.
# Legacy throughput null values are not a rejection criterion.

for filename in [
    "pt_state.jsonl",
    "dt_state_history.jsonl"
]:
    path = run / "raw" / filename
    found = False

    with path.open() as f:
        for i, line in enumerate(f):
            row = json.loads(line)

            for node in row.get("nodes", []):
                if node.get("type") == "ue":
                    value = node.get("rlc_sdu_rx_bytes_cum")

                    if isinstance(value, (int, float)):
                        found = True
                        break

            if found or i >= 1000:
                break

    if not found:
        raise SystemExit(f"Missing RLC counters: {filename}")

print("PASS: raw data, decisions, RLC counters and gates")
PY
    then

        echo "$(date -Iseconds),$SC,$PROF,$SEED,INVALID,$RUN" \
            >> "$MANIFEST"

        return 1
    fi

    touch "$MARKER"

    echo "$(date -Iseconds),$SC,$PROF,$SEED,VALID,$RUN" \
        >> "$MANIFEST"

    echo "COMPLETED: $RUN"
    echo "End: $(date)"

    du -sh "$RUN"

}

# ============================================================
# COLLECTION
# ============================================================

# Validate the impaired profiles early.
# All simulations are sequential.

for SEED in "${SEEDS[@]}"; do

    run_one SC05 C1 "$SEED"
    run_one SC05 C2 "$SEED"
    run_one SC05 C0 "$SEED"
    run_one SC02 C0 "$SEED"

done

echo
echo "=========================================="
echo "COLLECTION SC02 + SC05 COMPLETED"
echo "=========================================="

cat "$MANIFEST"

