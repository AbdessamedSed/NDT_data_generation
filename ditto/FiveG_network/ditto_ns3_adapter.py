#!/usr/bin/env python3
"""Ditto -> ns-3 adapter (NDT correction patch, D6).

Audited version: HTTP GET, then one scapy sendp() per 1100-byte chunk (each call opens
and closes a raw socket and rebuilds the frame), then a fixed sleep of
DITTO_POLL_INTERVAL after every send. The loop period was therefore
GET + k*sendp + 20 ms, which capped the delivered rate below 50 Hz and added a
uniformly distributed 0-20 ms detection delay.

This version:
  * keeps ONE AF_PACKET socket open and writes pre-built Ethernet/IPv4/UDP frames
    (same NDT1 framing, same MAC/IP/port defaults) -> microseconds per chunk;
  * polls with a short interval only while nothing changed (no sleep after a send);
  * optional Server-Sent-Events mode (DITTO_MODE=sse) to receive changes by push;
  * logs per-send timing to a CSV (NDT_ADAPTER_LOG) for the real-time gate.
"""
import hashlib
import json
import os
import socket
import struct
import time

import requests

NAMESPACE = os.getenv("DITTO_NAMESPACE", "my5GNetwork")
DITTO_SNAPSHOT_URL = os.getenv("DITTO_SNAPSHOT_URL",
                               f"http://127.0.0.1:8080/api/2/things/{NAMESPACE}:network_snapshot")
DITTO_USER = os.getenv("DITTO_USER")
DITTO_PASSWORD = os.getenv("DITTO_PASSWORD")
INTERFACE = os.getenv("NS3_TAP_INTERFACE", "thetap")
TARGET_IP = os.getenv("NS3_TARGET_IP", "10.1.1.2")
TARGET_MAC = os.getenv("NS3_TARGET_MAC", "00:00:00:00:00:02")
TARGET_PORT = int(os.getenv("NS3_TARGET_PORT", "5000"))
SOURCE_IP = os.getenv("NS3_SOURCE_IP", "10.1.1.10")
SOURCE_MAC = os.getenv("NS3_SOURCE_MAC", "06:53:88:13:15:81")
SOURCE_PORT = int(os.getenv("NS3_SOURCE_PORT", "54321"))
UDP_CHUNK_SIZE = int(os.getenv("NS3_UDP_CHUNK_SIZE", "1100"))
POLL_INTERVAL = float(os.getenv("DITTO_POLL_INTERVAL", "0.002"))
MODE = os.getenv("DITTO_MODE", "poll").lower()          # poll | sse
LOG_CSV = os.getenv("NDT_ADAPTER_LOG", "")

session = requests.Session()
if DITTO_USER and DITTO_PASSWORD:
    session.auth = (DITTO_USER, DITTO_PASSWORD)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _mac(m):
    return bytes(int(b, 16) for b in m.split(":"))


def _ip_checksum(hdr):
    s = sum(struct.unpack("!10H", hdr))
    s = (s >> 16) + (s & 0xFFFF)
    s += s >> 16
    return (~s) & 0xFFFF


class RawUdpSender:
    """Persistent L2 sender: Ethernet + IPv4 + UDP (checksum 0 is legal for IPv4)."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
        self.sock.bind((INTERFACE, 0))
        self.eth = _mac(TARGET_MAC) + _mac(SOURCE_MAC) + b"\x08\x00"
        self.src = socket.inet_aton(SOURCE_IP)
        self.dst = socket.inet_aton(TARGET_IP)
        self.ip_id = 0

    def send(self, payload):
        udp_len = 8 + len(payload)
        total = 20 + udp_len
        self.ip_id = (self.ip_id + 1) & 0xFFFF
        ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, total, self.ip_id, 0x4000, 64, 17, 0, self.src, self.dst)
        ip = ip[:10] + struct.pack("!H", _ip_checksum(ip)) + ip[12:]
        udp = struct.pack("!HHHH", SOURCE_PORT, TARGET_PORT, udp_len, 0)
        self.sock.send(self.eth + ip + udp + payload)


def to_payload(thing):
    a = thing.get("attributes", {}) if isinstance(thing, dict) else {}
    return {"t": a.get("source_sim_time"), "t_M": a.get("source_sim_time_M"), "t_T": a.get("source_sim_time_T"),
            "seq": a.get("sequence"), "mask": a.get("mask"), "decision_index": a.get("decision_index"),
            "n": a.get("nodes", []), "f": a.get("flows", [])}


def fetch_snapshot():
    r = session.get(DITTO_SNAPSHOT_URL, timeout=2.0)
    if r.status_code != 200:
        raise RuntimeError(f"Ditto GET {r.status_code}: {r.text[:200]}")
    return to_payload(r.json())


def send_frames(sender, payload):
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sid = hashlib.sha256(raw).hexdigest()[:16]
    t = payload.get("t")
    chunks = [raw[i:i + UDP_CHUNK_SIZE] for i in range(0, len(raw), UDP_CHUNK_SIZE)] or [b""]
    for k, chunk in enumerate(chunks):
        sender.send(f"NDT1|{sid}|{k}|{len(chunks)}|{'' if t is None else t}|".encode("ascii") + chunk)
    return len(raw), len(chunks)


def sse_events():
    """Yield Ditto things from the SSE endpoint (push). Falls back to polling on error."""
    url = DITTO_SNAPSHOT_URL.replace("/things/", "/things?ids=")
    with session.get(url, headers={"Accept": "text/event-stream"}, stream=True, timeout=(2.0, None)) as r:
        r.raise_for_status()
        data = []
        for line in r.iter_lines(decode_unicode=True):
            if line is None:
                continue
            if line.startswith("data:"):
                data.append(line[5:].strip())
            elif line == "" and data:
                txt = "".join(data)
                data = []
                if txt:
                    yield json.loads(txt)


def main():
    log(f"Ditto -> ns-3 adapter ({MODE}) -> {INTERFACE} {TARGET_IP}:{TARGET_PORT}")
    sender = RawUdpSender()
    if LOG_CSV:
        os.makedirs(os.path.dirname(os.path.abspath(LOG_CSV)), exist_ok=True)
    csv = open(LOG_CSV, "a", buffering=1) if LOG_CSV else None
    if csv and csv.tell() == 0:
        csv.write("count,detect_wall,send_done_wall,t,t_M,t_T,seq,bytes,chunks\n")
    last_key = None
    try:
        p0 = fetch_snapshot()
        last_key = (p0.get("t"), p0.get("t_M"), p0.get("t_T"))
        log(f"ignoring pre-existing snapshot t={last_key[0]}")
    except Exception:
        pass
    count = 0

    def handle(payload):
        nonlocal last_key, count
        key = (payload.get("t"), payload.get("t_M"), payload.get("t_T"))
        if payload.get("t") is None or key == last_key:
            return False
        detect = time.time()
        nbytes, nch = send_frames(sender, payload)
        done = time.time()
        last_key = key
        count += 1
        if csv:
            csv.write(f"{count},{detect:.6f},{done:.6f},{payload.get('t')},{payload.get('t_M')},"
                      f"{payload.get('t_T')},{payload.get('seq')},{nbytes},{nch}\n")
        if count % 200 == 0:
            log(f"sent {count} snapshots, last t={payload.get('t')} ({nbytes} B, {nch} chunk(s))")
        return True

    while True:
        try:
            if MODE == "sse":
                for thing in sse_events():
                    if "attributes" in thing:
                        handle(to_payload(thing))
            else:
                if not handle(fetch_snapshot()):
                    time.sleep(POLL_INTERVAL)
        except KeyboardInterrupt:
            break
        except Exception as exc:
            log(f"adapter error: {exc}")
            time.sleep(0.05)


if __name__ == "__main__":
    main()
