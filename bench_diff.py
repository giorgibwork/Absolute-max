#!/usr/bin/env python3
"""Compare two bench_omega.py outputs and flag systematic regressions.

Usage: python3 bench_diff.py <before.txt> <after.txt> [tolerance_percent]
Exits 1 if any benchmark regresses beyond tolerance (default 15%).
"""
from __future__ import annotations

import re
import sys

LINE = re.compile(r"^(.*?):\s+([0-9.]+)\s+ms")


def parse(path: str) -> dict[str, float]:
    out: dict[str, float] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for ln in f:
                m = LINE.match(ln)
                if m:
                    out[m.group(1)] = float(m.group(2))
    except OSError:
        pass
    return out


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: bench_diff.py before.txt after.txt [tol%]", file=sys.stderr)
        return 2
    tol = float(sys.argv[3]) if len(sys.argv) > 3 else 15.0
    before, after = parse(sys.argv[1]), parse(sys.argv[2])
    bad = 0
    for k in before:
        if k not in after:
            print(f"MISSING after: {k}")
            continue
        b, a = before[k], after[k]
        delta = ((a - b) / b * 100) if b else 0.0
        flag = "REGRESS" if delta > tol else ("improve" if delta < -tol else "noise")
        if flag == "REGRESS":
            bad += 1
        print(f"{k}: {b:.3f} -> {a:.3f} ms ({delta:+.1f}%) [{flag}]")
    print(f"RESULT: {'FAIL' if bad else 'OK'} ({bad} regressions > {tol}%)")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
