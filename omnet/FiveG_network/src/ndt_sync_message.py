"""Single definition of the NDT synchronisation messages (shared code).

Used by
  * omnet_core_sender_dynamic.py  (live PT -> CORE/EMANE sender),
  * emulate_sync.py               (virtual-time sync emulation for the DT),
so that the live pipeline and the emulated one produce byte-identical message
content.  DomainCache reproduces the per-domain merge of
omnetpp_ditto_ingress.py and the payload built by ditto_ns3_adapter.py, i.e.
what DittoControllerApp::ProcessJson() finally receives.
"""
from ndt_traffic_model import flow_model, mean_of


def compact_node(n):
    out = {"id": n.get("id"), "x": n.get("x", 0.0), "y": n.get("y", 0.0),
           "z": n.get("z", 0.0), "speed": n.get("speed", 0.0)}
    if n.get("type") == "ue":
        out["g"] = n.get("serving_gnb_index", -1)
    return out


def compact_flow(f, t):
    m = flow_model(f, t)
    if m is None:
        return None
    mean_i = mean_of({"kind": m["it"], "p": m["ip"]})
    mean_s = mean_of({"kind": m["st"], "p": m["sp"]})
    return {"s": f.get("src"), "d": f.get("dst"), "k": f.get("app", ""), "m": m,
            "sz": mean_s, "i": mean_i,
            "or": (mean_s * 8.0 / mean_i) if mean_i and mean_i > 0 and mean_i != float("inf") else None}


def build_sender_payload(state, seq, mask, hz, decision_index, send_wall=None):
    """Datagram sent by the PT side for one sync slot (domain-masked)."""
    state_t = float(state["timestamp"])
    effective_mask = "MT" if seq == 0 else mask
    payload = {"seq": seq, "sequence": seq, "t": state_t,
               "pt_generated_wall_time": state.get("generated_wall_time"),
               "sender_send_wall_time": send_wall, "decision_index": decision_index,
               "frequency_hz": hz, "mask": effective_mask, "n": [], "f": []}
    if "M" in effective_mask:
        payload["n"] = [compact_node(n) for n in state.get("nodes", [])]
    if "T" in effective_mask:
        flows = [compact_flow(f, state_t) for f in state.get("flows", []) if f.get("active", True)]
        payload["f"] = [f for f in flows if f is not None]
    return payload


def _clean_id(value):
    """Same as omnetpp_ditto_ingress.clean_id(): 'ue[3]' -> 'ue3'."""
    return str(value).replace("[", "").replace("]", "")


class DomainCache:
    """Per-domain latest-state merge (ingress) + payload seen by ns-3 (adapter)."""

    def __init__(self):
        self.nodes, self.flows = [], []
        self.t_M = self.t_T = None

    def merge(self, packet):
        t = packet.get("t")
        mask = str(packet.get("mask", "MT")).upper()
        if "M" in mask and (self.t_M is None or t >= self.t_M):
            self.nodes, self.t_M = packet.get("n", []), t
        if "T" in mask and (self.t_T is None or t >= self.t_T):
            self.flows, self.t_T = packet.get("f", []), t

    def dt_message(self, packet):
        self.merge(packet)
        nodes = []
        for n in self.nodes:
            e = {"id": _clean_id(n["id"]), "x": float(n["x"]), "y": float(n["y"]), "z": float(n["z"]),
                 "speed": float(n["speed"])}
            if "g" in n:
                e["g"] = int(n["g"])
            nodes.append(e)
        flows = []
        for f in self.flows:
            if not f.get("s") or not f.get("d"):
                continue
            e = {"s": _clean_id(f["s"]), "d": _clean_id(f["d"]), "sz": int(round(float(f.get("sz") or 0))),
                 "i": float(f.get("i") or 0.0)}
            if isinstance(f.get("m"), dict):
                e["m"] = f["m"]
            if f.get("k"):
                e["k"] = f["k"]
            flows.append(e)
        return {"t": packet.get("t"), "t_M": self.t_M, "t_T": self.t_T, "seq": packet.get("sequence"),
                "mask": packet.get("mask"), "decision_index": packet.get("decision_index"),
                "n": nodes, "f": flows}
