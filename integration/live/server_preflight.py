#!/usr/bin/env python3
"""Read-only preflight for the corrected NDT live CORE/EMANE deployment.

Never stops processes, modifies simulations, or prints credentials.
"""
import argparse
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
HOME = Path.home()
OMNET = Path(os.environ.get("OMNET_ROOT", HOME / "omnet/NDT_journal/omnet/FiveG_network"))
NS3 = Path(os.environ.get("NS3_ROOT", HOME / "ns-3-dev"))
EXP = Path(os.environ.get("EXP_ROOT", HOME / "omnet/NDT_journal"))
DITTO = Path(os.environ.get("DITTO_ROOT", HOME / "ditto/FiveG_network"))
LAUNCHER = Path(os.environ.get("LAUNCHER", HOME / "run_ndt_bus_1h.sh"))


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def mapped(p):
    if p.startswith("omnet/FiveG_network/"):
        return OMNET / p[len("omnet/FiveG_network/"):]
    if p.startswith("ns3/"):
        return NS3 / p[len("ns3/"):]
    if p.startswith("ditto/"):
        return DITTO / p[len("ditto/"):]
    raise ValueError(p)


def processes():
    try:
        result = subprocess.run(["ps", "-eo", "pid=,user=,args="], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return []
    found = []
    for line in result.stdout.splitlines():
        fields = line.strip().split(None, 2)
        if len(fields) != 3:
            continue
        pid, user, cmd = fields
        if int(pid) == os.getpid():
            continue
        names = ["omnetpp_ditto_ingress.py", "ditto_ns3_adapter.py", "omnet_core_sender_dynamic.py",
                 "/FiveG_digital_twin", "/FiveG_network/FiveG_network"]
        # Do not echo process arguments; the ingress may have Ditto credentials in its environment.
        kind = next((name for name in names if name in cmd), None)
        if kind:
            found.append((pid, user, kind))
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--require-idle", action="store_true", help="block if old PT/DT/sender/bridge processes exist")
    ap.add_argument("--check-baseline", action="store_true", help="block if a guarded server file differs from baseline")
    args = ap.parse_args()
    problem = False
    print("\n== NDT live integration preflight ==")
    for name, path in [("OMNET_ROOT", OMNET), ("NS3_ROOT", NS3), ("EXP_ROOT", EXP),
                       ("DITTO_ROOT", DITTO), ("LAUNCHER", LAUNCHER)]:
        print(f"{name} = {path}  [{'OK' if path.exists() else 'MISSING'}]")
        if not path.exists():
            problem = True
    if LAUNCHER.exists():
        s = LAUNCHER.read_text(errors="replace")
        for name, key in [("CORE startup", "CORE_SCENARIO"), ("EMANE profile", "CORE_PROFILE"),
                          ("Ditto ingress", "omnetpp_ditto_ingress.py"),
                          ("Ditto -> DT adapter", "ditto_ns3_adapter.py"),
                          ("PT sender", "omnet_core_sender_dynamic.py"),
                          ("ns3 DT", "FiveG_digital_twin")]:
            ok = key in s
            print(f"Launcher {name}: {'OK' if ok else 'MISSING'}")
            if not ok:
                problem = True
    for p in EXP.glob("scenarios/SC0*/results_before_ndtfix_*"):
        print(f"Archived results preserved: {p}")
    if args.check_baseline:
        print("\nGuarded file SHA-256 compatibility:")
        for line in (PACKAGE / "baseline_sha256.txt").read_text().splitlines():
            h, rel = line.split(maxsplit=1)
            dst = mapped(rel)
            corrected = PACKAGE / "files" / rel
            if not dst.exists():
                print(f"  {rel}: missing original [installation may create file]")
                continue
            current = digest(dst)
            accepted = current in (h, digest(corrected))
            print(f"  {rel}: {'OK baseline/already corrected' if accepted else 'CONFLICT; cannot safely replace'}")
            if not accepted:
                problem = True
    print("\nNDT processes detected:")
    active = processes()
    for pid, user, kind in active:
        print(f"  PID {pid}, user {user}: {kind}")
    if not active:
        print("  None")
    if args.require_idle and active:
        problem = True
        print("BLOCKED: stop the identified stale NDT session gracefully first, not Docker/CORE services globally.")
    for label, path in [("C0", EXP / "core_profiles/C0_clean.py"),
                        ("C1", EXP / "core_profiles/C1_moderate.py"),
                        ("C2", EXP / "core_profiles/C2_strong.py")]:
        if path.exists():
            text = path.read_text(errors="replace")
            vals = {k: re.findall(rf'\["{k}"\]\.value\s*=\s*["\']([^"\']+)', text) for k in ("datarate", "delay", "jitter")}
            print(f"EMANE {label}: {vals}")
        else:
            print(f"EMANE {label}: profile file missing: {path}")
            problem = True
    print("\nPreflight: " + ("BLOCKED" if problem else "OK"))
    return 2 if problem else 0


if __name__ == "__main__":
    sys.exit(main())
