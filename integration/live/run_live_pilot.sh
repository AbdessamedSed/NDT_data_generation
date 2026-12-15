#!/usr/bin/env bash
# Launch ONE actual CORE/EMANE -> Ditto -> ns3 dataset pilot via the existing NDT launcher.
# Takes --scenario SC02|SC05, --profile C0|C1|C2, --duration 60|480, --seed N,
#       --tag unique-string, --variant SC02R|SC02 (SC02 only).
set -euo pipefail
ROOT="${EXP_ROOT:-$HOME/omnet/NDT_journal}"
SC=SC02; PROF=C0; DUR=60; SEED=101
TAG="pilot_$(date +%Y%m%d_%H%M%S)"
VARIANT=SC02
while (( $# )); do
  case "$1" in
    --scenario) SC="$2"; shift 2;;
    --profile) PROF="$2"; shift 2;;
    --duration) DUR="$2"; shift 2;;
    --seed) SEED="$2"; shift 2;;
    --tag) TAG="$2"; shift 2;;
    --variant) VARIANT="$2"; shift 2;;
    *) echo "Unsupported argument: $1" >&2; exit 2;;
  esac
done
[[ "$SC" == SC02 || "$SC" == SC05 ]] || { echo "Only SC02 and SC05 are supported by this pilot wrapper"; exit 2; }
[[ "$PROF" == C0 || "$PROF" == C1 || "$PROF" == C2 ]] || { echo "Invalid profile"; exit 2; }
[[ "$TAG" =~ ^[a-zA-Z0-9_-]+$ ]] || { echo "Invalid tag"; exit 2; }
[[ "$DUR" =~ ^[0-9]+$ && "$SEED" =~ ^[0-9]+$ ]] || { echo "Duration/seed must be positive integers"; exit 2; }

python3 "$(dirname "$0")/server_preflight.py" --require-idle
export NDT_RESULTS_TAG="$TAG"
export NDT_OMNET_CONFIG="$VARIANT"
mkdir -p "$HOME/ndt_deployment/logs"
if [[ "$SC" == SC02 ]]; then
    [[ "$PROF" == C0 ]] || { echo "For SC02 use C0; to test C1/C2 use SC05"; exit 2; }
    [[ "$VARIANT" == SC02 || "$VARIANT" == SC02R ]] || exit 2
    RUNNER="$ROOT/scenarios/SC02_mobility/run_SC02_dataset.py"
    RUN="$ROOT/scenarios/SC02_mobility/results_${TAG}/${VARIANT}_seed_${SEED}"
    CMD=(python3 -u "$RUNNER" --seed "$SEED" --duration "$DUR")
else
    unset NDT_OMNET_CONFIG
    RUNNER="$ROOT/scenarios/SC05_link_limited/run_SC05_dataset.py"
    RUN="$ROOT/scenarios/SC05_link_limited/results_${TAG}/seed_${SEED}"
    case "$PROF" in
      C0) SUFFIX=clean;;
      C1) SUFFIX=moderate;;
      C2) SUFFIX=strong;;
    esac
    CMD=(python3 -u "$RUNNER" --seed "$SEED" --duration "$DUR"
      --core-scenario "$ROOT/core_profiles/${PROF}_${SUFFIX}.py"
      --core-profile "$ROOT/core_profiles/${PROF}_${SUFFIX}_profile.py"
      --link-label "$PROF")
fi
[[ -f "$RUNNER" ]] || { echo "Missing runner $RUNNER"; exit 2; }
[[ ! -e "$RUN" ]] || { echo "Refusing to overwrite $RUN"; exit 2; }
echo "LIVE PILOT: $SC $PROF seed=$SEED duration=$DUR tag=$TAG"
echo "Expected results directory: $RUN"
"${CMD[@]}" 2>&1 | tee "$HOME/ndt_deployment/logs/${SC}_${PROF}_${SEED}_${TAG}.log"


# NDT_WAIT_FOR_SCOPED_CLEANUP_V1
# Runners return after collecting the requested window; PT and ns-3 have
# separate guard periods. Do not evaluate mutable logs or start another run
# until the background supervisor has closed this run and flushed its logs.
EXP_DIR=$(sed -n 's#^/home/[^ ]*/ndt_experiments/bus_1h_[0-9_]*$#&#p' "$RUN/logs/pipeline.log" | head -n 1)
[[ -n "$EXP_DIR" && -d "$EXP_DIR" ]] || { echo 'Cannot identify experiment directory' >&2; exit 2; }
# Freeze this run's sender at the dataset collection boundary, not at PT +15 s.
: > "$EXP_DIR/COLLECTION_DONE.txt"
WAIT_MAX=240
for (( _i=0; _i<WAIT_MAX; _i++ )); do
    if [[ -f "$EXP_DIR/AUTO_CLEANUP_DONE.json" ]]; then
        echo "Scoped cleanup complete: $EXP_DIR/AUTO_CLEANUP_DONE.json"
        break
    fi
    if [[ -f "$EXP_DIR/AUTO_CLEANUP_ERROR.txt" ]]; then
        cat "$EXP_DIR/AUTO_CLEANUP_ERROR.txt" >&2
        exit 2
    fi
    sleep 1
done
[[ -f "$EXP_DIR/AUTO_CLEANUP_DONE.json" ]] || {
    echo "Timed out waiting for scoped cleanup: $EXP_DIR/ndt_auto_cleanup.log" >&2
    exit 2
}
python3 "$(dirname "$0")/server_preflight.py" --require-idle
python3 "$(dirname "$0")/check_live_chain.py" "$RUN"

# 60-s smoke is only a connectivity check; it cannot provide 8 samples x 21 actions.
if (( DUR < 480 )); then
    echo "Smoke run completed. Inspect raw histories and CORE ingress sender files."
    find "$RUN/raw" -maxdepth 1 -type f -printf '%f %s bytes\n' | sort
    python3 "$(dirname "$0")/check_live_chain.py" "$RUN"
    exit 0
fi
python3 "$(dirname "$0")/check_live_chain.py" "$RUN"
mkdir -p "$RUN/summary"
ARGS=("$RUN" --duration "$DUR" --json "$RUN/summary/pilot_gates.json" --delays-csv "$RUN/summary/delays.csv")
[[ "$PROF" == C0 ]] && ARGS+=(--clean-link)
python3 "$ROOT/scripts/validation/pilot_acceptance.py" "${ARGS[@]}"
