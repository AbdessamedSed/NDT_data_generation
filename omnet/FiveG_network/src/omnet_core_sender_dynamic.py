#!/usr/bin/env python3
"""PT -> CORE/EMANE sync sender (NDT correction patch).

Changes w.r.t. the audited version:
  * Sends on a fixed wall-clock grid of period 1/f (no drift from poll latency); a send
    slot is skipped only if the PT has produced no new snapshot since the last send.
  * The PT exports on a fixed 10 ms simulation-time grid that does not depend on the
    action (the /tmp/ndt_pt_sampling_hz file is no longer read by the PT).
  * M domain carries the PT serving gNB index "g" (DT attaches to the same cell, D7).
  * T domain carries the generator MODEL of the PT's current regime ("m": family +
    parameters + phase for deterministic flows) instead of one random draw of the
    volatile parameters (D4). Legacy "sz"/"i" are kept (= model means) for old consumers.
  * Every send is appended to a local CSV log (exact action/send bookkeeping, D9).
"""
import json
import os
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, os.environ.get("NDT_COMMON_DIR", str(Path(__file__).resolve().parent)))
from ndt_sync_message import build_sender_payload  # noqa: E402  (shared with emulate_sync.py)

STATE_FILE = Path(os.environ.get(
    "NDT_STATE_FILE",
    str(Path(__file__).resolve().parent.parent / "simulations/network_state_latest.json")))
CONTROL_FILE = Path(os.environ.get("NDT_ACTION_CONTROL", "/tmp/ndt_action_control.json"))
SEND_LOG = os.environ.get("NDT_SENDER_LOG", "")

SRC_IP = os.environ.get("NDT_SOURCE_IP", "10.100.0.2")
DST_IP = os.environ.get("NDT_DEST_IP", "10.100.0.3")
DST_PORT = int(os.environ.get("NDT_DEST_PORT", "9999"))
POLL = float(os.environ.get("NDT_SENDER_POLL", "0.002"))
DEFAULT_HZ = float(os.environ.get("NDT_SYNC_HZ", "10"))
DEFAULT_MASK = os.environ.get("NDT_SYNC_MASK", "MT").upper()


def read_json(path):
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def read_control():
    x = read_json(CONTROL_FILE) or {}
    try:
        hz = float(x.get("frequency_hz", DEFAULT_HZ))
    except Exception:
        hz = DEFAULT_HZ
    mask = str(x.get("mask", DEFAULT_MASK)).upper()
    if mask not in {"M", "T", "MT"}:
        mask = DEFAULT_MASK
    return {**x, "frequency_hz": max(0.1, hz), "mask": mask,
            "decision_index": int(x.get("decision_index", -1))}


def main():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind((SRC_IP, 0))
    except OSError:
        pass
    if SEND_LOG:
        os.makedirs(os.path.dirname(os.path.abspath(SEND_LOG)), exist_ok=True)
    log = open(SEND_LOG, "a", buffering=1) if SEND_LOG else None
    if log and log.tell() == 0:
        log.write("seq,send_wall,state_t,state_wall,decision_index,frequency_hz,mask,bytes\n")

    seq = 0
    last_state_t = None
    next_send = time.time()
    cur_hz = None
    print(f"PT sender: {STATE_FILE} -> {DST_IP}:{DST_PORT}", flush=True)
    while True:
        ctrl = read_control()
        hz, mask = float(ctrl["frequency_hz"]), ctrl["mask"]
        period = 1.0 / hz
        now = time.time()
        if hz != cur_hz:                      # action changed: re-anchor the grid
            next_send = min(next_send, now + period) if cur_hz else now
            cur_hz = hz
        if now < next_send:
            time.sleep(min(POLL, next_send - now))
            continue
        state = read_json(STATE_FILE)
        if not isinstance(state, dict) or state.get("timestamp") is None or state.get("timestamp") == last_state_t:
            time.sleep(POLL)                  # no fresh PT state yet: keep the slot open
            continue
        state_t = float(state["timestamp"])
        payload = build_sender_payload(state, seq, mask, hz, ctrl.get("decision_index", -1), now)
        effective_mask = payload["mask"]
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        sock.sendto(raw, (DST_IP, DST_PORT))
        if log:
            log.write(f"{seq},{now:.6f},{state_t:.6f},{state.get('generated_wall_time')},"
                      f"{ctrl.get('decision_index', -1)},{hz:g},{effective_mask},{len(raw)}\n")
        last_state_t = state_t
        next_send += period
        if next_send < now - period:          # fell behind (e.g. CPU stall): no catch-up burst
            next_send = now + period
        if seq % max(1, int(hz * 10)) == 0:
            print(f"seq={seq} sim_time={state_t:.3f} bytes={len(raw)} action={hz:g}Hz/{effective_mask} "
                  f"nodes={len(payload['n'])} flows={len(payload['f'])}", flush=True)
        seq += 1


if __name__ == "__main__":
    main()
