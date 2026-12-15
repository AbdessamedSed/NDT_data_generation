#!/usr/bin/env python3
"""Parse the OMNeT++ NED generator expressions exported by DTConnector
(interval_expr / size_expr) into the family descriptors understood by the ns-3
NdtTrafficApp.  Statistical modelling only: the DT draws its own realisations.

Families (parameters in SI units: seconds / bytes):
  det     [v]                    constant
  exp     [shift, mean]          shift + exponential(mean)
  uniform [a, b]                 uniform(a, b)
  pareto  [shape, scale, shift]  pareto_shifted(shape, scale, shift) = scale/u^(1/shape) - shift
  normal  [mu, sigma, lo, hi]    min(hi, max(lo, int(normal(mu, sigma))))
"""
import math
import re

_UNIT = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "B": 1.0, "KiB": 1024.0, "kB": 1000.0, "b": 0.125}
_NUM = r"([0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)"
_U = r"\s*(s|ms|us|ns|B|KiB|kB)?"


def _q(num, unit):
    return float(num) * _UNIT.get(unit or "", 1.0)


def _strip(expr):
    e = " ".join(str(expr).replace("\\\n", " ").split())
    while e.startswith("(") and e.endswith(")") and _balanced(e[1:-1]):
        e = e[1:-1].strip()
    return e


def _balanced(e):
    d = 0
    for c in e:
        d += c == "("
        d -= c == ")"
        if d < 0:
            return False
    return d == 0


def resolve_conditional(expr, t):
    """'simTime() < 100s ? A : simTime() < 200s ? B : C' evaluated at PT time t."""
    e = _strip(expr)
    pat = re.compile(r"^simTime\(\)\s*<\s*" + _NUM + _U + r"\s*\?\s*(.+?)\s*:\s*(.+)$")
    while True:
        m = pat.match(e)
        if not m:
            return e
        bound = _q(m.group(1), m.group(2))
        e = _strip(m.group(3) if t < bound else m.group(4))


def parse_interval(expr, t=0.0):
    e = resolve_conditional(expr, t).replace(" ", "")
    m = re.fullmatch(_NUM + r"(s|ms|us)", e)
    if m:
        return {"kind": "det", "p": [_q(*m.groups())]}
    m = re.fullmatch(r"\(?" + _NUM + r"(s|ms|us)\+exponential\(" + _NUM + r"(s|ms|us)\)\)?", e)
    if m:
        return {"kind": "exp", "p": [_q(m.group(1), m.group(2)), _q(m.group(3), m.group(4))]}
    m = re.fullmatch(r"exponential\(" + _NUM + r"(s|ms|us)\)", e)
    if m:
        return {"kind": "exp", "p": [0.0, _q(*m.groups())]}
    m = re.fullmatch(r"uniform\(" + _NUM + r"(s|ms|us)," + _NUM + r"(s|ms|us)\)", e)
    if m:
        return {"kind": "uniform", "p": [_q(m.group(1), m.group(2)), _q(m.group(3), m.group(4))]}
    m = re.fullmatch(r"pareto_shifted\(" + _NUM + r"," + _NUM + r"(s|ms|us)," + _NUM + r"(s|ms|us)\)", e)
    if m:
        return {"kind": "pareto", "p": [float(m.group(1)), _q(m.group(2), m.group(3)), _q(m.group(4), m.group(5))]}
    return None


def parse_size(expr, t=0.0):
    e = resolve_conditional(expr, t).replace(" ", "")
    m = re.fullmatch(_NUM + r"(B|KiB|kB)", e)
    if m:
        return {"kind": "det", "p": [_q(*m.groups())]}
    m = re.search(r"normal\(" + _NUM + r"," + _NUM + r"\)", e)
    if m:
        lo = re.search(r"max\(" + _NUM + r",", e)
        hi = re.search(r"min\(" + _NUM + r",", e)
        return {"kind": "normal", "p": [float(m.group(1)), float(m.group(2)),
                                        float(lo.group(1)) if lo else 12.0,
                                        float(hi.group(1)) if hi else 65000.0]}
    m = re.fullmatch(r"uniform\(" + _NUM + r"B?," + _NUM + r"B?\)", e)
    if m:
        return {"kind": "uniform", "p": [float(m.group(1)), float(m.group(2))]}
    return None


def mean_of(fam):
    if fam is None:
        return float("nan")
    k, p = fam["kind"], fam["p"]
    if k == "det":
        return p[0]
    if k == "exp":
        return p[0] + p[1]
    if k == "uniform":
        return 0.5 * (p[0] + p[1])
    if k == "pareto":
        a, b, c = p
        return a * b / (a - 1.0) - c if a > 1 else float("inf")
    if k == "normal":
        return p[0]
    return float("nan")


def flow_model(flow, t):
    """Descriptor sent with the T domain for one PT flow (DTConnector snapshot entry)."""
    it = parse_interval(flow.get("interval_expr", ""), t)
    st = parse_size(flow.get("size_expr", ""), t)
    model = {"it": None, "ip": None, "st": None, "sp": None, "ph": -1.0}
    if it is None or st is None:
        # Unknown expression: fall back to the MEASURED window mean (flagged, never a fresh draw).
        mi, ms = flow.get("mean_iat_win"), flow.get("mean_size_win")
        it = it or ({"kind": "det", "p": [float(mi)]} if mi else None)
        st = st or ({"kind": "det", "p": [float(ms)]} if ms else None)
        model["fallback"] = "measured_window_mean"
        if it is None or st is None:
            return None
    model.update({"it": it["kind"], "ip": it["p"], "st": st["kind"], "sp": st["p"]})
    if it["kind"] == "det":
        period = it["p"][0]
        last = flow.get("last_tx_t", -1.0)
        if last is not None and last >= 0 and period > 0:
            model["ph"] = (last + period - t) % period   # time until the next PT departure
    return model


if __name__ == "__main__":   # self-test on the expressions used by SC01-SC06
    cases = [("0.250s", 0), ("(0.020s + exponential(0.180s))", 0), ("uniform(0.140s, 0.260s)", 0),
             ("pareto_shifted(1.5, 0.080s, 0.020s)", 0),
             ("simTime() < 100s ? 0.160s : simTime() < 200s ? 0.080s : 0.160s", 150),
             ("simTime() < 100s ? (0.008s + exponential(0.092s)) : (0.004s + exponential(0.044s))", 50)]
    for e, t in cases:
        print(f"{e!r:90} t={t:<4} -> {parse_interval(e, t)}")
    for e in ["200B", "int(min(1200, max(100, normal(700,150)))) * 1B", "min(1200, max(100, int(normal(700, 150)))) * 1B"]:
        print(f"{e!r:90} -> {parse_size(e)}")
