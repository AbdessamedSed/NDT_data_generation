#!/usr/bin/env python3
"""Stage-A test A4 - message equivalence of the live chain and the emulator.

usage: test_sync_equivalence.py PT_HISTORY WORKDIR [--sender ..] [--ingress ..] [--adapter ..] [--common ..]
Runs the real sender, ingress and adapter against a mock Ditto on localhost and
checks that every payload the adapter would put on the TAP equals the message
built by ndt_sync_message.DomainCache (used by emulate_sync.py).

Equivalence test: live chain (sender -> UDP -> ingress -> Ditto(mock) -> adapter)
vs the virtual-time emulator (ndt_sync_message.DomainCache)."""
import json, os, subprocess, sys, threading, time, importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import argparse
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("pt_history"); ap.add_argument("workdir")
H = Path.home()
ap.add_argument("--sender", default=str(H / "omnet/NDT_journal/omnet/FiveG_network/src/omnet_core_sender_dynamic.py"))
ap.add_argument("--ingress", default=str(H / "ditto/FiveG_network/omnetpp_ditto_ingress.py"))
ap.add_argument("--adapter", default=str(H / "ditto/FiveG_network/ditto_ns3_adapter.py"))
ap.add_argument("--common", default=str(H / "omnet/NDT_journal/scripts/common"))
A = ap.parse_args()
PT_HIST, WORK = A.pt_history, Path(A.workdir)
WORK.mkdir(parents=True, exist_ok=True)
STORE = {}

class Ditto(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_PUT(self):
        n = int(self.headers.get("Content-Length", 0)); STORE[self.path] = self.rfile.read(n)
        self.send_response(204); self.end_headers()
    def do_GET(self):
        b = STORE.get(self.path)
        if b is None:
            self.send_response(404); self.end_headers(); return
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

srv = ThreadingHTTPServer(("127.0.0.1", 18080), Ditto)
threading.Thread(target=srv.serve_forever, daemon=True).start()

recs = []
with open(PT_HIST) as f:
    for line in f:
        r = json.loads(line)
        if r.get("record") == "state" and 4.0 <= r["timestamp"] <= 16.0:
            recs.append(r)
latest = WORK / "latest.json"; ctrl = WORK / "control.json"
def write_atomic(p, obj):
    tmp = p.with_suffix(".tmp"); tmp.write_text(json.dumps(obj)); os.replace(tmp, p)
write_atomic(ctrl, {"frequency_hz": 10, "mask": "MT", "decision_index": 0})
env = dict(os.environ, DITTO_BASE_URL="http://127.0.0.1:18080/api/2/things", NDT_INGRESS_IP="127.0.0.1",
           NDT_INGRESS_PORT="19999", NDT_STATE_FILE=str(latest), NDT_ACTION_CONTROL=str(ctrl),
           NDT_DEST_IP="127.0.0.1", NDT_DEST_PORT="19999", NDT_SOURCE_IP="127.0.0.1",
           NDT_SENDER_LOG=str(WORK / "sender_log.csv"), NDT_COMMON_DIR=A.common,
           DITTO_SNAPSHOT_URL="http://127.0.0.1:18080/api/2/things/my5GNetwork:network_snapshot",
           NDT_ADAPTER_LOG=str(WORK / "adapter_log.csv"), DITTO_POLL_INTERVAL="0.002")
for k in ("sender_log.csv", "adapter_log.csv"):
    (WORK / k).unlink(missing_ok=True)
ing = subprocess.Popen([sys.executable, "-u", A.ingress], env=env,
                       stdout=open(WORK / "ingress.log", "w"), stderr=subprocess.STDOUT)
time.sleep(0.5)
# adapter in-process with a capturing sender (no raw socket needed)
os.environ.update(env)
spec = importlib.util.spec_from_file_location("adapter", A.adapter)
ad = importlib.util.module_from_spec(spec); spec.loader.exec_module(ad)
captured, parts = [], {}
class Cap:
    def send(self, payload):
        hdr, _, chunk = payload.partition(b"|")[2], None, None
        fields = payload.split(b"|", 5)
        sid, k, cnt, chunk = fields[1], int(fields[2]), int(fields[3]), fields[5]
        parts.setdefault(sid, {})[k] = chunk
        if len(parts[sid]) == cnt:
            captured.append(json.loads(b"".join(parts[sid][i] for i in range(cnt))))
            del parts[sid]
ad.RawUdpSender = Cap
threading.Thread(target=ad.main, daemon=True).start()
snd = subprocess.Popen([sys.executable, "-u", A.sender],
                       env=env, stdout=open(WORK / "sender.log", "w"), stderr=subprocess.STDOUT)
plan = [(10, "MT"), (5, "M"), (20, "T"), (50, "MT"), (2, "T"), (30, "M")]
t0 = time.time(); k = 0
for i, r in enumerate(recs):                     # PT export at real-time pace (10 ms grid)
    target = t0 + (r["timestamp"] - recs[0]["timestamp"])
    while time.time() < target:
        time.sleep(0.0005)
    write_atomic(latest, r)
    kk = int((time.time() - t0) // 2.0)
    if kk != k and kk < len(plan):
        k = kk
        write_atomic(ctrl, {"frequency_hz": plan[k][0], "mask": plan[k][1], "decision_index": k})
time.sleep(1.0)
snd.terminate(); ing.terminate(); time.sleep(0.3)
json.dump(captured, open(WORK / "captured.json", "w"))
print("captured", len(captured), "payloads")
srv.shutdown()


def check(PT_HIST, WORK):
    import csv
    sys.path.insert(0, A.common)
    from ndt_sync_message import DomainCache, build_sender_payload
    recs = {}
    with open(PT_HIST) as f:
        for line in f:
            r = json.loads(line)
            if r.get("record") == "state" and 4.0 <= r["timestamp"] <= 16.0:
                recs[round(r["timestamp"], 6)] = r
    cache, expected = DomainCache(), {}
    rows = list(csv.DictReader(open(f"{WORK}/sender_log.csv")))
    for row in rows:
        st = recs[round(float(row["state_t"]), 6)]
        p = build_sender_payload(st, int(row["seq"]), row["mask"] if int(row["seq"]) else "MT",
                                 float(row["frequency_hz"]), int(row["decision_index"]))
        expected[int(row["seq"])] = json.loads(json.dumps(cache.dt_message(p)))
    cap = json.load(open(f"{WORK}/captured.json"))
    ok = bad = 0
    for c in cap:
        e = expected.get(c["seq"])
        if e is None:
            continue
        same = all(c[k] == e[k] for k in ("t", "t_M", "t_T", "n", "f", "mask"))
        ok += same; bad += (not same)
        if not same and bad <= 3:
            for k in ("t", "t_M", "t_T", "mask", "n", "f"):
                if c[k] != e[k]:
                    print("mismatch seq", c["seq"], k, str(c[k])[:200], "|", str(e[k])[:200])
    masks = {}
    for r in rows:
        masks[r["mask"]] = masks.get(r["mask"], 0) + 1
    print(f"sender datagrams {len(rows)} (by mask {masks}); adapter payloads {len(cap)}; identical {ok}; different {bad}")

    return bad == 0 and ok > 0


sys.exit(0 if check(PT_HIST, str(WORK)) else 1)
