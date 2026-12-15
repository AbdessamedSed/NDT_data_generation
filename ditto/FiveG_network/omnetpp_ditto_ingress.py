#!/usr/bin/env python3

import json
import os
import socket
import csv
import os
import time
import requests

UDP_RECV_IP = os.getenv("NDT_INGRESS_IP", "0.0.0.0")
UDP_RECV_PORT = int(os.getenv("NDT_INGRESS_PORT", "9999"))

DITTO_BASE_URL = os.getenv(
    "DITTO_BASE_URL",
    "http://127.0.0.1:8080/api/2/things"
)

DITTO_USER = os.getenv("DITTO_USER")
DITTO_PASSWORD = os.getenv("DITTO_PASSWORD")

NAMESPACE = os.getenv("DITTO_NAMESPACE", "my5GNetwork")
POLICY_ID = os.getenv(
    "DITTO_POLICY_ID",
    f"{NAMESPACE}:ndt-policy"
)

SNAPSHOT_THING_ID = os.getenv(
    "DITTO_SNAPSHOT_THING_ID",
    f"{NAMESPACE}:network_snapshot"
)

session = requests.Session()

if DITTO_USER and DITTO_PASSWORD:
    session.auth = (DITTO_USER, DITTO_PASSWORD)


def log(message):
    print(
        f"[{time.strftime('%H:%M:%S')}] {message}",
        flush=True
    )


def clean_id(value):
    return (
        str(value)
        .replace("[", "")
        .replace("]", "")
    )


def upsert_thing(thing_id, attributes):
    """
    Create or replace a Ditto Thing using the shared NDT policy.

    The synchronized attributes represent the complete PT state
    required by the Digital Twin.
    """

    url = f"{DITTO_BASE_URL}/{thing_id}"

    payload = {
        "policyId": POLICY_ID,
        "attributes": attributes
    }

    try:
        response = session.put(
            url,
            json=payload,
            headers={
                "Content-Type": "application/json"
            },
            timeout=2.0
        )
    except requests.RequestException as exc:
        log(
            f"Ditto request failed for {thing_id}: {exc}"
        )
        return False

    if response.status_code in (200, 201, 204):
        return True

    log(
        f"Ditto PUT failed for {thing_id}: "
        f"{response.status_code} "
        f"{response.text[:200]}"
    )

    return False


def build_node_attributes(node, sim_time, arrival_wall_time):
    attrs = {
        "x": float(node.get("x", 0.0)),
        "y": float(node.get("y", 0.0)),
        "z": float(node.get("z", 0.0)),
        "speed": float(node.get("speed", 0.0)),
        "source_sim_time": sim_time,
        "ingress_wall_time": arrival_wall_time
    }

    return attrs


def build_flow_attributes(flow, sim_time, arrival_wall_time):
    packet_size = int(
        flow.get(
            "sz",
            flow.get("packet_size", 0)
        )
    )

    interval = float(
        flow.get(
            "i",
            flow.get("interval", 0.0)
        )
    )

    src = clean_id(
        flow.get(
            "s",
            flow.get("src", "")
        )
    )

    dst = clean_id(
        flow.get(
            "d",
            flow.get("dst", "")
        )
    )

    offered_rate_bps = (
        packet_size * 8.0 / interval
        if interval > 0.0
        else 0.0
    )

    return {
        "src": src,
        "dst": dst,
        "packet_size": packet_size,
        "interval": interval,
        "offered_rate_bps": offered_rate_bps,
        "source_sim_time": sim_time,
        "ingress_wall_time": arrival_wall_time
    }



def build_snapshot_attributes(
    packet,
    sim_time,
    arrival_wall_time,
    nodes,
    flows
):
    """
    Build one atomic PT synchronization snapshot.

    Only synchronizable M+T state is stored here.
    SINR and measured throughput are intentionally excluded because
    they are independently computed by PT and DT.
    """

    compact_nodes = []

    for node in nodes:
        node_id = clean_id(
            node.get("id", "")
        )

        if not node_id:
            continue

        entry = {
            "id": node_id,
            "x": float(node.get("x", 0.0)),
            "y": float(node.get("y", 0.0)),
            "z": float(node.get("z", 0.0)),
            "speed": float(node.get("speed", 0.0)),
        }
        if "g" in node:                      # PT serving gNB index (DT attach, D7)
            entry["g"] = int(node["g"])
        compact_nodes.append(entry)

    compact_flows = []

    for flow in flows:
        src = clean_id(
            flow.get(
                "s",
                flow.get("src", "")
            )
        )

        dst = clean_id(
            flow.get(
                "d",
                flow.get("dst", "")
            )
        )

        if not src or not dst:
            continue

        packet_size = int(round(float(flow.get("sz", flow.get("packet_size", 0)) or 0)))
        interval = float(flow.get("i", flow.get("interval", 0.0)) or 0.0)
        entry = {"s": src, "d": dst, "sz": packet_size, "i": interval}
        if isinstance(flow.get("m"), dict):  # generator model of the PT regime (D4)
            entry["m"] = flow["m"]
        if flow.get("k"):
            entry["k"] = flow["k"]
        compact_flows.append(entry)

    return {
        "schema_version": packet.get(
            "schema_version",
            1
        ),
        "sequence": packet.get("sequence"),
        "source_sim_time": sim_time,
        "generated_wall_time": packet.get(
            "generated_wall_time"
        ),
        "ingress_wall_time": arrival_wall_time,
        "nodes": compact_nodes,
        "flows": compact_flows,
        "source_sim_time_M": last_source_time_M,
        "source_sim_time_T": last_source_time_T,
        "mask": packet.get("mask"),
        "decision_index": packet.get("decision_index"),
        "coalesced": packet.get("_coalesced", 1),
    }



# ---------------------------------------------------------------------------
# Latest synchronized state per domain.
#
# A synchronization mask indicates which domain is refreshed by the current
# packet. A missing domain must therefore retain its last synchronized value,
# not be erased from the atomic Ditto snapshot.
# ---------------------------------------------------------------------------
latest_nodes = []
latest_flows = []

# Last PT source timestamp actually received for each domain.
last_source_time_M = None
last_source_time_T = None


def _merge_domains(packet):
    """Per-domain freshness rule of the main loop, applied to a coalesced datagram."""
    global latest_nodes, latest_flows, last_source_time_M, last_source_time_T
    sim_time = packet.get("t", packet.get("sim_time"))
    if not isinstance(sim_time, (int, float)):
        return
    mask = str(packet.get("mask", "MT")).upper()
    if "M" in mask and (last_source_time_M is None or sim_time >= last_source_time_M):
        latest_nodes = packet.get("n", packet.get("nodes", []))
        last_source_time_M = sim_time
    if "T" in mask and (last_source_time_T is None or sim_time >= last_source_time_T):
        latest_flows = packet.get("f", packet.get("flows", []))
        last_source_time_T = sim_time


def main():
    global latest_nodes, latest_flows
    global last_source_time_M, last_source_time_T

    sock = socket.socket(
        socket.AF_INET,
        socket.SOCK_DGRAM
    )

    sock.bind(
        (UDP_RECV_IP, UDP_RECV_PORT)
    )

    log(
        f"NDT ingress listening on "
        f"{UDP_RECV_IP}:{UDP_RECV_PORT}"
    )

    log(
        "Role: OMNeT -> Ditto only. "
        "No direct forwarding to ns-3."
    )

    # Log each CORE/EMANE ingress datagram BEFORE domain coalescing.
    # This measures transport reception, not how many state versions Ditto/ns-3 applied.
    ingress_log_path = os.environ.get("NDT_INGRESS_LOG", "")
    ingress_log = None
    if ingress_log_path:
        os.makedirs(os.path.dirname(os.path.abspath(ingress_log_path)), exist_ok=True)
        ingress_log = open(ingress_log_path, "a", newline="", buffering=1)
        ingress_writer = csv.writer(ingress_log)
        if ingress_log.tell() == 0:
            ingress_writer.writerow(["seq", "recv_wall", "state_t", "mask", "bytes"])

    while True:
        try:
            # Coalescing (D6): one synchronous PUT per datagram queues datagrams without
            # bound when the PUT latency exceeds 1/f (AoI grew during a run). Drain the
            # socket, merge per domain, and PUT once with the freshest M and T.
            sock.setblocking(True)
            data, addr = sock.recvfrom(65535)
            arrival_wall_time = time.time()
            batch = [json.loads(data.decode("utf-8"))]
            sock.setblocking(False)
            while True:
                try:
                    more, _ = sock.recvfrom(65535)
                    batch.append(json.loads(more.decode("utf-8")))
                except BlockingIOError:
                    break
            if ingress_log:
                for pkt in batch:
                    ingress_writer.writerow([pkt.get("seq", pkt.get("sequence", "")),
                                            arrival_wall_time, pkt.get("t", ""),
                                            pkt.get("mask", ""),
                                            len(json.dumps(pkt, separators=(",", ":")).encode("utf-8"))])
            for earlier in batch[:-1]:
                _merge_domains(earlier)
            packet = batch[-1]
            packet["_coalesced"] = len(batch)

            sim_time = packet.get(
                "t",
                packet.get("sim_time")
            )

            nodes = packet.get(
                "n",
                packet.get("nodes", [])
            )

            flows = packet.get(
                "f",
                packet.get("flows", [])
            )

            mask = str(packet.get("mask", "MT")).upper()

            # Preserve the last synchronized content and its
            # original PT source time independently per domain.
            if not isinstance(sim_time, (int, float)):
                continue

            if "M" in mask:
                if (last_source_time_M is None or
                        sim_time >= last_source_time_M):
                    latest_nodes = nodes
                    last_source_time_M = sim_time

            if "T" in mask:
                if (last_source_time_T is None or
                        sim_time >= last_source_time_T):
                    latest_flows = flows
                    last_source_time_T = sim_time

            snapshot_attributes = build_snapshot_attributes(
                packet,
                sim_time,
                arrival_wall_time,
                latest_nodes,
                latest_flows
            )

            snapshot_ok = upsert_thing(
                SNAPSHOT_THING_ID,
                snapshot_attributes
            )

            if (packet.get("sequence") or 0) % 50 == 0:
                log(
                f"sim_t={sim_time} | "
                f"snapshot={1 if snapshot_ok else 0}/1 | "
                f"nodes={len(snapshot_attributes['nodes'])} | "
                f"flows={len(snapshot_attributes['flows'])}"
            )

        except KeyboardInterrupt:
            log("Ingress stopped.")
            break

        except Exception as exc:
            log(f"Ingress error: {exc}")

    sock.close()
    if ingress_log is not None:
        ingress_log.close()


if __name__ == "__main__":
    main()
