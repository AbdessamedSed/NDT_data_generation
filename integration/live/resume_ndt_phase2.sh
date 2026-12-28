#!/usr/bin/env bash
set -euo pipefail

ROOT="$HOME/omnet/NDT_journal"
LOGDIR="$HOME/ndt_collection_logs/ndt_final_20261215"
WORKDIR="$HOME/ndt_deployment/core_integrated/ndt-corrections"
SC01="$ROOT/scenarios/SC01_baseline_nominal"

echo "========== AUTHENTICATION SUDO =========="
sudo -v
sudo -n true

# Refresh sudo authorization throughout the campaign.
(
    while true; do
        if ! sudo -n -v; then
            echo "WARNING: sudo authorization expired" >&2
            exit 1
        fi
        sleep 30
    done
) &

KEEPALIVE_PID=$!

trap 'kill "$KEEPALIVE_PID" 2>/dev/null || true' EXIT

echo "Sudo keepalive PID: $KEEPALIVE_PID"

echo "========== PREFLIGHT =========="
cd "$WORKDIR"
python3 integration/server_preflight.py --require-idle

echo "========== PHASE 1 VERIFICATION =========="

N=$(awk -F, '$5=="VALID"{n++} END{print n+0}' \
    "$LOGDIR/manifest_live.csv")

if [[ "$N" -ne 40 ]]; then
    echo "ERROR: Expected 40 valid phase-1 runs, found $N"
    exit 1
fi

echo "Phase 1: 40/40 VALID"

echo "========== ARCHIVE FAILED RUN =========="

FAILED="$SC01/results_ndt_final_20261215_SC01_C0_s101"

if [[ -d "$FAILED" ]]; then

    if [[ -f "$LOGDIR/completed/ndt_final_20261215_SC01_C0_s101.done" ]]; then
        echo "ERROR: Run already completed. Do not archive."
        exit 1
    fi

    if ! grep -q 'sudo credentials are not available' \
        "$FAILED/SC01_seed_101/logs/pipeline.log"; then
        echo "ERROR: Unexpected failure log. Archive refused."
        exit 1
    fi

    mkdir -p "$SC01/failed_runs_archive"

    ARCHIVE="$SC01/failed_runs_archive/SC01_s101_sudo_$(date +%Y%m%d_%H%M%S)"

    mv -- "$FAILED" "$ARCHIVE"

    echo "Failed run preserved at:"
    echo "$ARCHIVE"
fi

echo "========== RESUME PHASE 2 =========="

bash "$HOME/collect_ndt_phase2.sh"

echo "========== PHASE 2 FINISHED =========="
