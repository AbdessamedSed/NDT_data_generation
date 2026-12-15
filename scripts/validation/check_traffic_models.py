#!/usr/bin/env python3
"""Stage A check: every PT traffic generator expression maps to a DT traffic family.

Reads the header record of a PT history (DTConnector pt_state.jsonl) and parses each
flow's interval_expr / size_expr with ndt_traffic_model.py at every piece of a
'simTime() < X ? A : B' schedule.  A flow that does not parse would be sent with the
measured-window fallback (flagged) instead of its declared generator, so the run must
not be used for mask-T experiments until the parser covers it.

usage: check_traffic_models.py PT_HISTORY [PT_HISTORY ...] [--common DIR]
exit 0 = every expression parses
"""
import argparse
import json
import re
import sys
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("histories", nargs="+")
    ap.add_argument("--common", default=str(Path(__file__).resolve().parent.parent / "common"))
    a = ap.parse_args()
    sys.path.insert(0, a.common)
    from ndt_traffic_model import parse_interval, parse_size, mean_of  # noqa: E402

    bad = 0
    for h in a.histories:
        with open(h) as f:
            header = json.loads(f.readline())
        if header.get("record") != "header":
            print(f"{h}: first line is not a header record")
            bad += 1
            continue
        for fl in header.get("flows", []):
            exprs = (fl.get("interval_expr", ""), fl.get("size_expr", ""))
            bounds = sorted({0.0} | {float(x) + 1e-6 for e in exprs
                                     for x in re.findall(r"simTime\(\)\s*<\s*([0-9.]+)\s*s", e)})
            for t in bounds:
                it, st = parse_interval(exprs[0], t), parse_size(exprs[1], t)
                ok = it is not None and st is not None
                bad += not ok
                print(f"{'ok ' if ok else 'BAD'} {Path(h).parent.name:>8s} {fl.get('app')} t>={t:7.1f}s "
                      f"interval={it['kind'] if it else exprs[0]!r} (mean {mean_of(it):.4g} s) "
                      f"size={st['kind'] if st else exprs[1]!r} (mean {mean_of(st):.4g} B)")
    print("RESULT:", "PASS" if bad == 0 else f"FAIL ({bad} unparsed)")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
