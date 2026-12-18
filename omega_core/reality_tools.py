"""OMEGA Reality Tools — Adversarially-Surviving Deterministic CLI Primitives ($0.00 stdlib).

Built from the intersection of 2024-2026 decoding research (Verbalized Sampling, BlackSwan
conjecture-refutation) and mobile red-teaming (zero JSON bloat, zero nested LLM calls,
<=4-line plain-text output):
1. `omega-probe`: Executable falsification runner (return code + regex match/not-match + timeout).
2. `omega-ab`: Head-to-head Consensus (A) vs. Contrarian (B) latency & exit-code benchmark.
3. `omega-diffstat`: Radical Subtraction counter (+added/-deleted net LOC) + modified-line stub scan.
"""
from __future__ import annotations

import argparse
import os
import re
import statistics
import subprocess
import sys
import time
from typing import Any

_STUB_RX = re.compile(r"\b(?:TODO|FIXME|XXX|NotImplementedError)\b|^\s*(?:pass|\.\.\.)\s*$")


def run_probe(
    cmd: str,
    *,
    expect_rc: int = 0,
    match: str | None = None,
    not_match: str | None = None,
    timeout: float = 10.0,
    cwd: str | None = None,
) -> dict[str, Any]:
    """Execute a falsification probe and return a compact 1-line verdict."""
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        combined = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
    except subprocess.TimeoutExpired:
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {"ok": False, "rc": 124, "ms": ms, "line": f"FAIL (timeout {timeout}s, {ms}ms)"}

    reasons: list[str] = []
    if proc.returncode != expect_rc:
        reasons.append(f"rc={proc.returncode}!=expect({expect_rc})")
    matched_txt = ""
    if match:
        m = re.search(match, combined, re.MULTILINE)
        if not m:
            reasons.append(f"missing /{match}/")
        else:
            matched_txt = m.group(0)[:60].replace("\n", " ")
    if not_match and re.search(not_match, combined, re.MULTILINE):
        reasons.append(f"forbidden /{not_match}/ matched")

    if not reasons:
        tail = f" | matched: {matched_txt}" if matched_txt else ""
        return {"ok": True, "rc": proc.returncode, "ms": ms, "line": f"PASS ({ms}ms){tail}"}

    err_tail = " / ".join(line.strip() for line in combined.splitlines()[-2:] if line.strip())[:100]
    suffix = f" | out: {err_tail}" if err_tail else ""
    return {
        "ok": False,
        "rc": proc.returncode,
        "ms": ms,
        "line": f"FAIL ({', '.join(reasons)}, {ms}ms){suffix}",
    }


def run_ab_bench(
    cmd_a: str,
    cmd_b: str,
    *,
    runs: int = 3,
    timeout: float = 15.0,
    cwd: str | None = None,
) -> dict[str, Any]:
    """Benchmark baseline (A) vs. contrarian alternative (B) on real device wall time."""
    n = max(1, runs)

    # Interleaved pairs (A,B,A,B,...): sequential blocks let load drift during
    # one side's block unfairly decide the winner on a saturated device.
    times_a: list[float] = []
    times_b: list[float] = []
    rc_a = 0
    rc_b = 0
    for _ in range(n):
        t0 = time.perf_counter()
        try:
            p = subprocess.run(cmd_a, shell=True, cwd=cwd, capture_output=True, text=True, timeout=timeout)
            rc_a = p.returncode
        except subprocess.TimeoutExpired:
            rc_a = 124
        times_a.append((time.perf_counter() - t0) * 1000.0)
        t0 = time.perf_counter()
        try:
            p = subprocess.run(cmd_b, shell=True, cwd=cwd, capture_output=True, text=True, timeout=timeout)
            rc_b = p.returncode
        except subprocess.TimeoutExpired:
            rc_b = 124
        times_b.append((time.perf_counter() - t0) * 1000.0)
    med_a = round(statistics.median(times_a), 2)
    med_b = round(statistics.median(times_b), 2)

    if rc_a == 0 and rc_b != 0:
        winner = "A (B failed)"
        delta_str = f"B failed rc={rc_b}"
    elif rc_b == 0 and rc_a != 0:
        winner = "B (A failed)"
        delta_str = f"A failed rc={rc_a}"
    elif med_b > 0 and med_a > 0:
        pct = round(((med_b - med_a) / med_a) * 100.0, 1)
        ratio = round(med_a / med_b, 2) if med_b <= med_a else round(med_b / med_a, 2)
        if med_b < med_a:
            winner = "B"
            delta_str = f"B is {ratio}x faster ({pct:+.1f}% time)"
        elif med_a < med_b:
            winner = "A"
            delta_str = f"A is {ratio}x faster ({pct:+.1f}% time)"
        else:
            winner = "TIE"
            delta_str = "0.0% diff"
    else:
        winner = "TIE"
        delta_str = "n/a"

    lines = [
        f"A (median/{n}): {med_a}ms | rc={rc_a}",
        f"B (median/{n}): {med_b}ms | rc={rc_b}",
        f"DELTA: {delta_str} -> WINNER: {winner}",
    ]
    return {
        "ok": (rc_a == 0 or rc_b == 0),
        "med_a_ms": med_a,
        "med_b_ms": med_b,
        "rc_a": rc_a,
        "rc_b": rc_b,
        "winner": winner,
        "text": "\n".join(lines),
    }


def run_diffstat(repo_root: str | None = None) -> dict[str, Any]:
    """Compute net LOC delta (Radical Subtraction) and scan added lines for accidental stubs."""
    cwd = repo_root or os.getcwd()
    p = subprocess.run(["git", "-C", cwd, "diff", "-U0", "HEAD"], capture_output=True, text=True, timeout=5)
    if p.returncode != 0:
        return {"ok": False, "added": 0, "deleted": 0, "net": 0, "stubs": [], "line": "DIFF: not a git repo"}

    added = 0
    deleted = 0
    stubs: list[str] = []
    cur_file = ""
    cur_line = 0

    for raw in p.stdout.splitlines():
        if raw.startswith("+++ b/"):
            cur_file = raw[6:]
        elif raw.startswith("@@ "):
            m = re.search(r"\+(\d+)", raw)
            cur_line = int(m.group(1)) if m else 0
        elif raw.startswith("+") and not raw.startswith("+++"):
            added += 1
            body = raw[1:]
            if _STUB_RX.search(body):
                stubs.append(f"{cur_file}:{cur_line}")
            cur_line += 1
        elif raw.startswith("-") and not raw.startswith("---"):
            deleted += 1

    net = added - deleted
    tag = " [RADICAL SUBTRACTION]" if (deleted > 0 and net < 0) else ""
    stub_str = f"stubs: {len(stubs)} ({', '.join(stubs[:3])})" if stubs else "stubs: 0"
    line = f"DIFF: +{added}/-{deleted} (net {net:+d}){tag} | {stub_str}"
    return {"ok": len(stubs) == 0, "added": added, "deleted": deleted, "net": net, "stubs": stubs, "line": line}


def _cli() -> int:
    if len(sys.argv) < 2:
        print("Usage: reality_tools.py [probe|ab|diffstat] ...")
        return 2
    sub = sys.argv[1]
    rest = sys.argv[2:]

    if sub == "probe":
        ap = argparse.ArgumentParser(prog="omega-probe")
        ap.add_argument("--cmd", required=True)
        ap.add_argument("--rc", type=int, default=0)
        ap.add_argument("--match", default=None)
        ap.add_argument("--not-match", default=None)
        ap.add_argument("--timeout", type=float, default=10.0)
        ns = ap.parse_args(rest)
        r = run_probe(ns.cmd, expect_rc=ns.rc, match=ns.match, not_match=ns.not_match, timeout=ns.timeout)
        print(r["line"])
        return 0 if r["ok"] else 1

    if sub == "ab":
        ap = argparse.ArgumentParser(prog="omega-ab")
        ap.add_argument("--a", required=True)
        ap.add_argument("--b", required=True)
        ap.add_argument("--runs", type=int, default=3)
        ap.add_argument("--timeout", type=float, default=15.0)
        ns = ap.parse_args(rest)
        r = run_ab_bench(ns.a, ns.b, runs=ns.runs, timeout=ns.timeout)
        print(r["text"])
        return 0 if r["ok"] else 1

    if sub == "diffstat":
        if "--help" in rest:
            print("Usage: omega-diffstat [repo_root]")
            return 0
        repo = rest[0] if rest else os.getcwd()
        r = run_diffstat(repo)
        print(r["line"])
        return 0 if r["ok"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(_cli())
