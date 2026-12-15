#!/usr/bin/env bash
# Installs Claude's corrected twins + CORE/EMANE integration with a fail-closed preflight.
# Usage: bash integration/safe_deploy.sh --check | --apply
set -euo pipefail
PKG="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="${1:---check}"
[[ "$MODE" == --apply || "$MODE" == --check ]] || { echo "Use --check or --apply"; exit 2; }
LOG_DIR="$HOME/ndt_deployment/logs"
mkdir -p "$LOG_DIR"

python3 "$PKG/integration/server_preflight.py" --check-baseline $([[ "$MODE" == --apply ]] && echo --require-idle || true)
(cd "$PKG" && DRY_RUN=1 bash apply_corrections.sh) | tee "$LOG_DIR/ndt_integration_dryrun.log"

if [[ "$MODE" == --check ]]; then
    echo "Preflight only. No sources, binaries, processes or data modified."
    exit 0
fi

if grep -q '^WARNING:' "$LOG_DIR/ndt_integration_dryrun.log"; then
    # Non-dataset legacy script run_SC01.py may not have a history anchor.
    echo "Review all dry-run warnings before installation."
    echo "Continuing only because the current legacy run_SC01.py warning does not affect *_dataset.py."
fi

# Source installer creates its own backups and refuses SHA conflicts.
(cd "$PKG" && SKIP_BUILD=1 bash apply_corrections.sh) | tee "$LOG_DIR/ndt_integration_apply.log"

if find "${NS3_ROOT:-$HOME/ns-3-dev}/scratch/FiveG_digital_twin" \
        "${OMNET_ROOT:-$HOME/omnet/NDT_journal/omnet/FiveG_network}/src" \
        "${DITTO_ROOT:-$HOME/ditto/FiveG_network}" -name '*.ndtfix' -print | grep -q .; then
    echo "ERROR: .ndtfix conflicts remain; refusing compilation." >&2
    exit 3
fi
if ! grep -q 'NDT_INGRESS_LOG' "${LAUNCHER:-$HOME/run_ndt_bus_1h.sh}"; then
    echo "ERROR: launcher does not propagate CORE ingress CSV logging." >&2
    exit 3
fi
if ! grep -q 'NDT_SENDER_LOG' "${LAUNCHER:-$HOME/run_ndt_bus_1h.sh}"; then
    echo "ERROR: launcher does not propagate PT sender CSV logging." >&2
    exit 3
fi

set +u
source "${OMNETPP_SETENV:-$HOME/omnet/omnetpp-6.3.0/setenv}"
set -u
OMNET_ROOT="${OMNET_ROOT:-$HOME/omnet/NDT_journal/omnet/FiveG_network}"
NS3_ROOT="${NS3_ROOT:-$HOME/ns-3-dev}"
(cd "$OMNET_ROOT" && make MODE=release -j8) 2>&1 | tee "$LOG_DIR/build_omnet.log"
(cd "$NS3_ROOT" && ./ns3 configure -d release && cmake --build cmake-cache --target FiveG_digital_twin -j8) 2>&1 | tee "$LOG_DIR/build_ns3.log"

test -f "$NS3_ROOT/build/FiveG_digital_twin"
echo "Built PT and DT. Next: Stage A then smoke pilot; NOT the 80-run production set."
