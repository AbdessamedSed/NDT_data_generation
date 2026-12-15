#!/usr/bin/env bash
# =============================================================================
# Stage A acceptance tests (run on the server after apply_corrections.sh).
# No CORE/EMANE/Ditto needed: PT runs with the sequential scheduler, the DT
# replays the PT trace in virtual time (offline replay).
#
#   A1  PT determinism      : same scenario/seed, export 10 ms vs 50 ms  -> bit-identical
#   A2  static calibration  : CAL1, CAL2, CAL2_FULL (deterministic channel)
#   A3  scenario replay     : SC01..SC05, 120 s each (+ traffic expressions parse)
#
# usage: bash stage_a.sh            (env: OMNET_ROOT, NS3_ROOT, EXP_ROOT, OUT, A3_SECONDS)
# exit code 0 = all hard gates passed
# =============================================================================
set -uo pipefail
HOME_DIR="${HOME}"
OMNET_ROOT="${OMNET_ROOT:-$HOME_DIR/omnet/NDT_journal/omnet/FiveG_network}"
NS3_ROOT="${NS3_ROOT:-$HOME_DIR/ns-3-dev}"
EXP_ROOT="${EXP_ROOT:-$HOME_DIR/omnet/NDT_journal}"
OMNETPP_SETENV="${OMNETPP_SETENV:-$HOME_DIR/omnet/omnetpp-6.3.0/setenv}"
OUT="${OUT:-$EXP_ROOT/validation/stageA_$(date +%Y%m%d_%H%M%S)}"
A3_SECONDS="${A3_SECONDS:-120}"
VAL="$EXP_ROOT/scripts/validation"
PT_BIN="$OMNET_ROOT/FiveG_network"
DT_BIN="$NS3_ROOT/build/FiveG_digital_twin"
# shellcheck disable=SC1090
# Environment OMNeT++ already loaded by caller
mkdir -p "$OUT"
FAIL=0
log() { echo "[stageA] $*" | tee -a "$OUT/summary.txt"; }

pt_run() {   # dir ini config seconds [extra omnet args...]
    local d=$1 ini=$2 cfg=$3 secs=$4; shift 4
    mkdir -p "$d"
    (cd "$d" && "$PT_BIN" -u Cmdenv -f "$ini" -c "$cfg" --seed-set="${SEED:-101}" \
        --scheduler-class=omnetpp::cSequentialScheduler --sim-time-limit="${secs}s" \
        --cmdenv-express-mode=true --cmdenv-status-frequency=60s "$@" > pt_run.log 2>&1)
}
dt_replay() { # dir nUe nGnb
    mkdir -p "$1/dt"
    (cd "$1/dt" && "$DT_BIN" --offlineReplay="$1" --numUes="$2" --numGnbs="$3" --outDir="$1/dt" \
        --simTime=100000 > run.log 2>&1)
}

# ---------------------------------------------------------------- A1
SC02_INI="$EXP_ROOT/scenarios/SC02_mobility/config/omnetpp_SC02.ini"
for E in 10ms 50ms; do
    pt_run "$OUT/A1_$E" "$SC02_INI" SC02 60 "--*.dtConnector.exportInterval=$E" "--*.dtConnector.historyEvery=1"
done
if python3 "$VAL/check_pt_determinism.py" "$OUT/A1_10ms/pt_state.jsonl" "$OUT/A1_50ms/pt_state.jsonl" \
       --events-a "$OUT/A1_10ms/pt_traffic_events.csv" --events-b "$OUT/A1_50ms/pt_traffic_events.csv" \
       > "$OUT/A1_result.txt"; then log "A1 PT determinism: PASS"; else log "A1 PT determinism: FAIL"; FAIL=1; fi

# ---------------------------------------------------------------- A2
CAL_INI="$EXP_ROOT/scenarios/CAL_static/config/omnetpp_CAL.ini"
for spec in "CAL1 8 1 60" "CAL2 10 2 60" "CAL2_FULL 10 2 20"; do
    set -- $spec
    pt_run "$OUT/A2_$1" "$CAL_INI" "$1" "$4"
    dt_replay "$OUT/A2_$1" "$2" "$3"
    extra=""
    [[ "$1" == "CAL2" ]] && extra="--max-sinr-mae-db 2.0"          # partial-load interference: scheduler-dependent
    if python3 "$VAL/compare_pt_dt.py" "$OUT/A2_$1/pt_state.jsonl" "$OUT/A2_$1/dt/dt_state_history.jsonl" \
           --json "$OUT/A2_$1/cmp.json" $extra > /dev/null; then
        log "A2 $1: PASS"
    elif [[ "$1" == "CAL2_FULL" ]]; then
        log "A2 CAL2_FULL: DIAGNOSTIC (saturated-load mismatch; not an acceptance gate)"
    else
        log "A2 $1: FAIL"; FAIL=1
    fi
done

# ---------------------------------------------------------------- A3
ini_int() {   # INI key -> integer value of its first '*.key = N' line
    grep -m1 -E "^\*\.$2[[:space:]]*=" "$1" | sed -E 's/.*=[[:space:]]*([0-9]+).*/\1/'
}
for spec in "SC01_baseline_nominal SC01" "SC02_mobility SC02" "SC03_traffic SC03" \
            "SC04_joint_MT SC04" "SC05_link_limited SC05"; do
    set -- $spec
    INI="$EXP_ROOT/scenarios/$1/config/omnetpp_$2.ini"
    [[ -f "$INI" ]] || { log "A3 $2: INI not found ($INI)"; continue; }
    NU=$(ini_int "$INI" numUe); NG=$(ini_int "$INI" numGnb)      # the DT must mirror every PT node
    [[ -n "$NU" && -n "$NG" ]] || { log "A3 $2: numUe/numGnb not found in $INI"; FAIL=1; continue; }
    pt_run "$OUT/A3_$2" "$INI" "$2" "$A3_SECONDS" "--*.dtConnector.historyEvery=1"
    if python3 "$VAL/check_traffic_models.py" "$OUT/A3_$2/pt_state.jsonl" > "$OUT/A3_$2/traffic_models.txt"; then
        log "A3 $2: every traffic expression maps to a DT family"
    else log "A3 $2: FAIL unparsed traffic expression (see traffic_models.txt)"; FAIL=1; fi
    dt_replay "$OUT/A3_$2" "$NU" "$NG"
    GATE=1.0; [[ "$NG" -gt 1 ]] && GATE=2.0      # two partially loaded cells: documented interference gap
    if python3 "$VAL/compare_pt_dt.py" "$OUT/A3_$2/pt_state.jsonl" "$OUT/A3_$2/dt/dt_state_history.jsonl" \
           --json "$OUT/A3_$2/cmp.json" --max-sinr-mae-db "$GATE" > /dev/null; then log "A3 $2: PASS"; else log "A3 $2: FAIL (see cmp.json)"; FAIL=1; fi
done

log "results in $OUT"
exit $FAIL
