#!/usr/bin/env python3
"""
IQL closed-loop action scheduler.
No model training or weight updates.

Uses the original dataset builder's feature calculations.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import torch

ROOT = Path.home() / "omnet/NDT_journal"
sys.path.insert(0, str(ROOT / "scripts/rl"))

import build_iql_dataset as builder
from iql_networks import PolicyNetwork

FREQS = [1, 2, 5, 10, 20, 30, 50]
MASKS = ["M", "T", "MT"]
ACTIONS = [(f, m) for f in FREQS for m in MASKS]


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def last_jsonl(path):
    path = Path(path)
    if not path.exists():
        return None
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            pos = f.tell()
            buf = bytearray()
            while pos > 0:
                pos -= 1
                f.seek(pos)
                ch = f.read(1)
                if ch == b"\n" and buf:
                    break
                if ch != b"\n":
                    buf.extend(ch)
            if not buf:
                return None
            return json.loads(bytes(reversed(buf)))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def atomic_write(path, content):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content)
    os.replace(tmp, path)


def log_jsonl(path, item):
    with Path(path).open("a") as f:
        f.write(json.dumps(item, separators=(",", ":")) + "\n")


def build_state(obs, scales, prev_action, prev_D, prev_A):
    raw = builder.raw_observation(obs)

    def norm(key):
        return builder.scale_nonnegative(raw.get(key), scales[key])

    d_pos = norm("d_pos_raw")
    d_sinr = norm("d_sinr_raw")
    d_thr = norm("d_thr_raw")

    aoi_M = norm("aoi_M")
    aoi_T = norm("aoi_T")
    rtt = norm("rtt_ms")
    loss = norm("loss_pct")

    D = (
        builder.W_POS * d_pos ** 2
        + builder.W_SINR * d_sinr ** 2
        + builder.W_THR * d_thr ** 2
    ) ** 0.5

    A = builder.W_AOI_M * aoi_M + builder.W_AOI_T * aoi_T

    if prev_action is None:
        prev_freq = 0.0
        prev_mask = 0.0
    else:
        prev_freq = float(prev_action["frequency_hz"]) / 50.0
        prev_mask = builder.mask_encoding(prev_action["mask"])

    delta_D = 0.0 if prev_D is None else D - prev_D
    delta_A = 0.0 if prev_A is None else A - prev_A

    state = np.array([
        d_pos,
        d_sinr,
        d_thr,
        float(raw["sinr_valid_ratio"]),
        aoi_M,
        aoi_T,
        rtt,
        loss,
        prev_freq,
        prev_mask,
        delta_D,
        delta_A,
    ], dtype=np.float32)

    if state.shape != (12,) or not np.isfinite(state).all():
        raise ValueError(f"Invalid IQL state: {state}")

    return state, D, A


def main():
    ap = argparse.ArgumentParser()

    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--observations", required=True)
    ap.add_argument(
        "--normalization",
        default=str(ROOT / "rl_data/dataset_sc01_sc06/normalization.json")
    )
    ap.add_argument("--duration", type=float, default=120)
    ap.add_argument("--interval", type=float, default=2)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--actions-log", required=True)
    ap.add_argument(
        "--control-file",
        default="/tmp/ndt_action_control.json"
    )
    ap.add_argument(
        "--pt-hz-file",
        default="/tmp/ndt_pt_sampling_hz"
    )
    ap.add_argument("--max-age", type=float, default=4.0)
    ap.add_argument("--dry-run", action="store_true")

    args = ap.parse_args()

    torch.set_num_threads(1)

    ck = torch.load(
        args.checkpoint,
        map_location="cpu",
        weights_only=True
    )

    policy = PolicyNetwork(state_dim=12, num_actions=21)
    policy.load_state_dict(ck["policy_state"])
    policy.eval()

    with open(args.normalization) as f:
        scales = json.load(f)["scales_used_p95"]

    print("IQL checkpoint:", args.checkpoint, flush=True)
    print("Q/V epoch:", ck.get("qv_epoch"), flush=True)
    print("Policy epoch:", ck.get("policy_epoch"), flush=True)

    prev_action = None
    prev_D = None
    prev_A = None
    last_obs_index = None
    decision = 0

    # Load the initial action actually requested by the launcher.
    control = read_json(args.control_file)
    if control:
        freq = control.get("frequency_hz")
        mask = str(control.get("mask", "")).upper()
        if (freq, mask) in ACTIONS:
            prev_action = {
                "frequency_hz": freq,
                "mask": mask,
            }

    def process(obs, d, check_freshness=True):
        nonlocal prev_action, prev_D, prev_A, last_obs_index

        if obs is None:
            print("[skip] no observation available", flush=True)
            return False

        obs_index = obs.get("decision_index")
        obs_wall = obs.get("wall_time")

        if check_freshness:
            if obs_wall is None:
                print("[skip] missing observation timestamp", flush=True)
                return False
            age = time.time() - float(obs_wall)
            if age < -0.5 or age > args.max_age:
                print(f"[skip] stale observation, age={age:.2f}s", flush=True)
                return False
            if obs_index is None or obs_index == last_obs_index:
                print("[skip] observation not updated", flush=True)
                return False

        state, D, A = build_state(
            obs, scales, prev_action, prev_D, prev_A
        )

        with torch.no_grad():
            logits = policy(torch.from_numpy(state).unsqueeze(0))
            probabilities = torch.softmax(logits, dim=1)[0].numpy()

        action_id = int(np.argmax(probabilities))
        freq, mask = ACTIONS[action_id]

        row = {
            "wall_time": time.time(),
            "decision_index": d,
            "sequence": d,
            "frequency_hz": freq,
            "mask": mask,
            "pt_sampling_hz": max(10, freq),
            "behavior_policy": "offline_iql_greedy",
            "seed": args.seed,
            "observation_index_used": obs_index,
            "observation_wall_time_used": obs_wall,
            "action_id": action_id,
            "action_probability": float(probabilities[action_id]),
        }

        if not args.dry_run:
            atomic_write(
                args.control_file,
                json.dumps(row, separators=(",", ":")) + "\n"
            )
            atomic_write(args.pt_hz_file, f"{max(10, freq)}\n")
            log_jsonl(args.actions_log, row)

        print(
            f"[IQL] d={d:03d} obs={obs_index} "
            f"action={action_id:02d} {freq}Hz/{mask} "
            f"p={probabilities[action_id]:.4f} "
            f"Dstate={D:.4f}",
            flush=True
        )

        prev_action = {"frequency_hz": freq, "mask": mask}
        prev_D, prev_A = D, A
        last_obs_index = obs_index
        return True

    if args.dry_run:
        obs = last_jsonl(args.observations)
        if not process(obs, 0, check_freshness=False):
            raise SystemExit("Dry-run failed: no valid observation")
        print("DRY-RUN OK: no action file modified")
        return

    start = time.monotonic()
    next_tick = 0.0

    while time.monotonic() - start < args.duration:
        elapsed = time.monotonic() - start

        if elapsed < next_tick:
            time.sleep(min(0.05, next_tick - elapsed))
            continue

        obs = last_jsonl(args.observations)

        try:
            process(obs, decision)
        except Exception as exc:
            print(f"[ERROR] decision={decision}: {exc}", flush=True)

        decision += 1
        next_tick += args.interval

    print("[IQL] scheduler completed", flush=True)


if __name__ == "__main__":
    main()
