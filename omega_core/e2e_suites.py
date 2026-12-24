#!/usr/bin/env python3
"""OMEGA APEX Unified Multi-Suite `omega e2e` Runner (Wired Modules Only).

Supports:
  --suite core|gates|research|anti_template|endurance
  --all

Fail-closed rules:
- Unavailable mandatory suites (`endurance` requiring a signed 72h physical phone receipt)
  return `ok=False, status="UNAVAILABLE_PHYSICAL_PHONE_REQUIRED"` and block full `--all` release pass.
- Never runs unwired standalone bloat or fabricates live LLM scores.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
SUITES: tuple[str, ...] = (
    "core",
    "gates",
    "research",
    "anti_template",
    "endurance",
)


def _run_suite_core() -> dict[str, Any]:
    t0 = time.perf_counter()
    gate = REPO / "tests" / "test_omega_e2e_gate.py"
    p = subprocess.run([sys.executable, str(gate)], cwd=str(REPO), capture_output=True, text=True, timeout=180)

    from omega_core.baseline_audit import audit_false_greens
    from omega_core.wiring_audit import audit_wiring

    fg = audit_false_greens(str(REPO))
    wa = audit_wiring(str(REPO))
    ok = (p.returncode == 0) and (fg.get("summary", {}).get("false_green_count", 1) == 0) and bool(wa.get("ok"))
    return {
        "suite": "core",
        "ok": ok,
        "status": "PASS" if ok else "FAIL",
        "e2e_gate_rc": p.returncode,
        "false_green_count": fg.get("summary", {}).get("false_green_count"),
        "wiring_ok": bool(wa.get("ok")),
        "unwired_new_modules": wa.get("unwired_new_modules", []),
        "files_scanned": wa.get("files_scanned"),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_gates() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core.phase2_benchmarks import run_phase2_benchmark_suite

    res = run_phase2_benchmark_suite()
    det = res["deterministic_gate_score"]
    live = res["live_intelligence_score"]
    ok = bool(det["ok"]) and live["status"] == "UNRUN_NO_LIVE_MODEL"
    return {
        "suite": "gates",
        "ok": ok,
        "status": "PASS_DETERMINISTIC_ONLY" if ok else "FAIL",
        "deterministic_gate_score": det,
        "live_intelligence_status": live["status"],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_research() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core.baseline_audit import classify_fetched_content
    from omega_core.research_institution import run_100_query_research_challenge

    r100 = run_100_query_research_challenge(execute_live_strategy=False, seed=20261222)
    cf_block = classify_fetched_content(200, "<html><title>Just a moment...</title><body>cf-browser-verification</body></html>")
    real_ok = classify_fetched_content(
        200,
        "<html><body><article>" + ("Verified primary benchmark analysis on Snapdragon 8 Gen 2. " * 6) + "</article></body></html>",
    )
    ok = bool(r100.get("ok")) and (not cf_block["useful"]) and bool(real_ok["useful"]) and r100["live_web_comparison"]["status"] == "NO_TREATMENT"
    return {
        "suite": "research",
        "ok": ok,
        "status": "PASS_FROZEN_NO_LIVE_TREATMENT" if ok else "FAIL",
        "queries_total": r100.get("queries_total"),
        "frozen_comparison": r100.get("frozen_comparison"),
        "live_web_status": r100["live_web_comparison"]["status"],
        "cloudflare_200_rejected": not cf_block["useful"],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_anti_template() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core.anti_template_gate import run_anti_template_gate

    res = run_anti_template_gate(REPO)
    return {
        "suite": "anti_template",
        "ok": bool(res["ok"]),
        "status": "PASS" if res["ok"] else "FAIL",
        "checks": res["checks"],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_endurance() -> dict[str, Any]:
    """Fail-closed mandatory 72-hour physical phone endurance suite (never faked on Linux VM)."""
    receipt_path = Path(
        os.environ.get("OMEGA_ENDURANCE_RECEIPT")
        or os.path.join(os.path.expanduser("~"), "omega_72h_endurance_receipt.json")
    )
    if not receipt_path.is_file():
        return {
            "suite": "endurance",
            "ok": False,
            "status": "UNAVAILABLE_PHYSICAL_PHONE_REQUIRED",
            "reason": f"Signed 72-hour physical phone endurance receipt not found at {receipt_path}.",
        }
    try:
        data = json.loads(receipt_path.read_text(encoding="utf-8"))
        hours = float(data.get("duration_hours", 0.0))
        ok = (
            hours >= 72.0
            and int(data.get("idle_wake_locks", 1)) == 0
            and int(data.get("lost_committed_results", 1)) == 0
            and int(data.get("duplicate_commits", 1)) == 0
            and int(data.get("unrecovered_crashes", 1)) == 0
        )
        return {"suite": "endurance", "ok": ok, "status": "PASS" if ok else "FAIL", "duration_hours": hours}
    except Exception as exc:
        return {"suite": "endurance", "ok": False, "status": "FAIL", "error": f"{type(exc).__name__}: {exc}"}


def rehearse_complete_rollback() -> dict[str, Any]:
    """Rehearse rollback to Phase I / origin baseline commits in throwaway worktrees."""
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as td:
        for ref in ("1b415c7", "ec2ab6b"):
            wt = os.path.join(td, f"wt_{ref}")
            p_add = subprocess.run(
                ["git", "worktree", "add", "--detach", wt, ref],
                cwd=str(REPO),
                capture_output=True,
                text=True,
                timeout=30,
            )
            if p_add.returncode != 0:
                results[ref] = {"ok": False, "error": p_add.stderr.strip()}
                continue
            try:
                sha = subprocess.check_output(
                    ["git", "rev-parse", "--short", "HEAD"],
                    cwd=wt,
                    text=True,
                    timeout=10,
                ).strip()
                py_ok = (
                    subprocess.run(
                        [sys.executable, "-m", "py_compile", "omega_core/cli.py"],
                        cwd=wt,
                        capture_output=True,
                        timeout=30,
                    ).returncode
                    == 0
                )
                results[ref] = {"ok": py_ok, "sha": sha, "py_compile_cli_ok": py_ok}
            finally:
                subprocess.run(
                    ["git", "worktree", "remove", "--force", wt],
                    cwd=str(REPO),
                    capture_output=True,
                    timeout=30,
                )
    return {"ok": all(v.get("ok") for v in results.values()) and len(results) == 2, "rehearsed_refs": results}


def run_suites(selected: list[str], *, include_rollback: bool = False) -> dict[str, Any]:
    runners = {
        "core": _run_suite_core,
        "gates": _run_suite_gates,
        "research": _run_suite_research,
        "anti_template": _run_suite_anti_template,
        "endurance": _run_suite_endurance,
    }
    out_suites: dict[str, Any] = {}
    for name in selected:
        out_suites[name] = runners[name]() if name in runners else {"suite": name, "ok": False, "status": "UNKNOWN_SUITE"}

    extra: dict[str, Any] = {}
    if include_rollback:
        extra["rollback_rehearsal"] = rehearse_complete_rollback()

    all_ok = all(v.get("ok") for v in out_suites.values()) and all(v.get("ok") for v in extra.values())
    runnable_ok = all(v.get("ok") for k, v in out_suites.items() if k != "endurance") and all(v.get("ok") for v in extra.values())
    return {
        "ok": all_ok,
        "runnable_linux_suites_ok": runnable_ok,
        "blocked_suites": [k for k, v in out_suites.items() if not v.get("ok")],
        "suites": out_suites,
        **extra,
    }


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="OMEGA APEX unified multi-suite E2E runner")
    ap.add_argument("--suite", choices=list(SUITES), action="append", default=[])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    ns = ap.parse_args()
    sel = list(SUITES) if ns.all else (ns.suite or ["core"])
    report = run_suites(sel, include_rollback=bool(ns.all or ns.rollback))
    print(json.dumps(report, indent=2, ensure_ascii=False))
    sys.exit(0 if report["ok"] else 1)
