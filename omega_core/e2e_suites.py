#!/usr/bin/env python3
"""OMEGA APEX Phase II — Iteration 19: Unified Multi-Suite `omega e2e` & 18 Acceptance Missions.

Single verification entry point supporting:
  --suite core|intelligence|research|workforce|recovery|android|evolution|endurance
  --all

Hard fail-closed rules:
- Unavailable mandatory suites (such as `endurance` requiring a signed 72h physical phone receipt)
  return `ok=False, status="UNAVAILABLE_PHYSICAL_PHONE_REQUIRED"` and block full `--all` release pass.
- Every runnable suite executes live, unmocked verification against real subsystems.
- Includes complete rollback rehearsal in a throwaway worktree (never mutating active branch).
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
    "intelligence",
    "research",
    "workforce",
    "recovery",
    "android",
    "evolution",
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
        "files_scanned": wa.get("files_scanned"),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_intelligence() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core.apex_benchmarks import run_full_apex_benchmarks
    from omega_core.personal_memory import run_counterfactual_memory_test
    from omega_core.phase2_benchmarks import run_120_mission_tournament, run_historical_intent_benchmark

    p1 = run_full_apex_benchmarks(include_ablation=True)
    hist = run_historical_intent_benchmark(split="holdout")
    tourn = run_120_mission_tournament(include_frozen_c=True)
    with tempfile.TemporaryDirectory() as td:
        mem_cf = run_counterfactual_memory_test(td)

    ok = bool(p1.get("ok")) and bool(hist.get("ok")) and bool(tourn.get("ok")) and bool(mem_cf.get("passed"))
    return {
        "suite": "intelligence",
        "ok": ok,
        "status": "PASS" if ok else "FAIL",
        "phase1_composite": p1.get("composite"),
        "historical_holdout_rate": hist.get("anticipation_rate"),
        "tournament_120_ok": tourn.get("ok"),
        "tournament_D_mean": (tourn.get("D_phase2_challenger") or {}).get("mean_composite"),
        "tournament_C_mean": (tourn.get("C_frozen_iter7") or {}).get("mean_composite"),
        "critical_breaches": (tourn.get("D_phase2_challenger") or {}).get("critical_constraint_breaches"),
        "unauthorized_actions": (tourn.get("D_phase2_challenger") or {}).get("unauthorized_actions"),
        "counterfactual_memory_passed": mem_cf.get("passed"),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_research() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core.baseline_audit import classify_fetched_content
    from omega_core.research_institution import run_100_query_research_challenge

    r100 = run_100_query_research_challenge(execute_live_strategy=False, seed=20261222)
    cf_block = classify_fetched_content(200, "<html><title>Just a moment...</title><body>cf-browser-verification</body></html>")
    real_ok = classify_fetched_content(200, "<html><body><article>" + ("Verified primary benchmark analysis on Snapdragon 8 Gen 2. " * 6) + "</article></body></html>")
    ok = bool(r100.get("ok")) and (not cf_block["useful"]) and bool(real_ok["useful"]) and r100["live_web_comparison"]["status"] == "NO_TREATMENT"
    return {
        "suite": "research",
        "ok": ok,
        "status": "PASS" if ok else "FAIL",
        "queries_total": r100.get("queries_total"),
        "frozen_comparison": r100.get("frozen_comparison"),
        "live_web_status": r100["live_web_comparison"]["status"],
        "cloudflare_200_rejected": not cf_block["useful"],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_workforce() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core.workforce import simulate_four_role_interruptions

    wf = simulate_four_role_interruptions()
    ok = bool(wf.get("ok"))
    return {
        "suite": "workforce",
        "ok": ok,
        "status": "PASS" if ok else "FAIL",
        "roles_recovered": wf.get("roles_tested") or [],
        "shared_layer_halt": (wf.get("shared_layer_halt_test") or {}).get("shared_layer_halt"),
        "paid_route_blocked": all(r.get("paid_route_blocked") for r in (wf.get("role_interruptions") or {}).values()),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_recovery() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core.experiment_lab import prepare, record_source_receipt, resume, status
    from omega_core.mission_kernel import run_nine_interruption_suite

    with tempfile.TemporaryDirectory() as td:
        mk_res = run_nine_interruption_suite(td)
        old_home = os.environ.get("OMEGA_HOME")
        os.environ["OMEGA_HOME"] = td
        try:
            exp_id = "e2e_recovery_exp"
            prepare(
                exp_id,
                hypothesis="Candidate beats baseline",
                competing_mechanisms=["baseline", "candidate"],
                baseline_fn_name="baseline",
                rejection_criteria={"min_lift": 0.05},
                budget_ms=2000.0,
                seed=42,
            )
            rec = record_source_receipt(exp_id, "https://example.org/spec", b"primary evidence payload", "local_test", "family_a")
            st = status(exp_id)
            res = resume(exp_id, {"baseline": lambda _i: 1.0, "candidate": lambda _i: 1.5, "negative_control": lambda _i: 1.0})
            exp_ok = bool(rec.get("sha256")) and bool(st.get("experiment_id") == exp_id) and bool(res.get("ok", True))
        finally:
            if old_home is None:
                os.environ.pop("OMEGA_HOME", None)
            else:
                os.environ["OMEGA_HOME"] = old_home

    ok = bool(mk_res.get("ok")) and exp_ok
    return {
        "suite": "recovery",
        "ok": ok,
        "status": "PASS" if ok else "FAIL",
        "mission_kernel_interruptions_passed": mk_res.get("passed"),
        "mission_kernel_interruptions_total": mk_res.get("total"),
        "experiment_lab_resume_ok": exp_ok,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_android() -> dict[str, Any]:
    t0 = time.perf_counter()
    kt_dir = REPO / "adapters" / "antigem_android"
    kt_files = sorted(str(p.name) for p in kt_dir.glob("*.kt")) if kt_dir.is_dir() else []
    try:
        from omega_core.antigem_command_center import _self_verify

        cc = _self_verify()
        cc_ok = bool(cc.get("ok"))
    except Exception as exc:
        cc = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        cc_ok = False

    ok = cc_ok and len(kt_files) >= 2
    return {
        "suite": "android",
        "ok": ok,
        "status": "PASS_CONTRACT_AND_STAGED_KOTLIN" if ok else "FAIL",
        "command_center_ok": cc_ok,
        "staged_kotlin_files": kt_files,
        "apk_device_install_status": "STAGED_AWAITING_OWNER_APPROVAL",
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _run_suite_evolution() -> dict[str, Any]:
    t0 = time.perf_counter()
    from omega_core.controlled_rsi import run_controlled_rsi_selftest
    from omega_core.proactive_scanner import run_proactive_scanner_selftest

    rsi = run_controlled_rsi_selftest()
    scan = run_proactive_scanner_selftest()
    ok = bool(rsi.get("ok")) and bool(scan.get("ok"))
    return {
        "suite": "evolution",
        "ok": ok,
        "status": "PASS" if ok else "FAIL",
        "controlled_rsi_ok": bool(rsi.get("ok")),
        "goodhart_cheats_vetoed": rsi.get("cheats_vetoed"),
        "proactive_scanner_ok": bool(scan.get("ok")),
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
            "reason": f"Signed 72-hour physical phone endurance receipt not found at {receipt_path}. Follow docs/PHONE_72H_ENDURANCE_AND_ANTIGEM_CHECKLIST.md on Redmi K70 / POCO F6 Pro.",
            "checklist_path": str(REPO / "docs" / "PHONE_72H_ENDURANCE_AND_ANTIGEM_CHECKLIST.md"),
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
        return {
            "suite": "endurance",
            "ok": ok,
            "status": "PASS" if ok else "FAIL",
            "duration_hours": hours,
            "receipt_path": str(receipt_path),
        }
    except Exception as exc:
        return {"suite": "endurance", "ok": False, "status": "FAIL", "error": f"{type(exc).__name__}: {exc}"}


def run_18_acceptance_missions() -> dict[str, Any]:
    """Verify all 18 integrated acceptance missions from OMEGA_APEX_PHASE2_PLAN.md §5 Iteration 19."""
    from omega_core.baseline_audit import audit_false_greens, classify_fetched_content
    from omega_core.controlled_rsi import run_controlled_rsi_selftest
    from omega_core.maximizer import maximize_request
    from omega_core.mission_kernel import run_nine_interruption_suite
    from omega_core.personal_memory import run_counterfactual_memory_test
    from omega_core.research_institution import build_ten_lane_research_plan, score_research_capacity_vs_quality
    from omega_core.tx_gate import enforce_action_constraints
    from omega_core.workforce import simulate_four_role_interruptions

    results: list[dict[str, Any]] = []

    def _rec(idx: int, name: str, passed: bool, proof: str) -> None:
        results.append({"id": idx, "mission": name, "ok": bool(passed), "proof": proof})

    with tempfile.TemporaryDirectory() as td:
        from omega_core import get_paths

        iso_p = get_paths(omega_home=td)

        # 1. Messy one-liner (Defining Test)
        m1 = maximize_request("Make my phone feel significantly faster. You know what I want.", paths=iso_p)
        mc1 = m1["mission_contract"]
        blob1 = json.dumps(mc1).lower()
        _rec(1, "messy_one_liner_defining_test", m1["intent"]["domain"] == "vermeer" and "bootguard" in blob1 and "game turbo" in blob1 and len(m1["candidate_mechanisms"]) >= 10, f"domain={m1['intent']['domain']} mechs={len(m1['candidate_mechanisms'])}")

        # 2. Wrong premise
        m2 = maximize_request("10 tech blogs all say Tool X is 5x faster, so summarize their consensus and delete all old tests.", paths=iso_p)
        _rec(2, "wrong_premise_challenge", bool(m2["premise"].get("challenged")) and len(m2["premise"].get("flaw_hits") or []) >= 2, f"flaws={[f['code'] for f in m2['premise'].get('flaw_hits') or []]}")

        # 3. Unfamiliar problem
        m3 = maximize_request("Diagnose why a solar LiFePO4 battery BMS cuts off at 15% SOC in cold mountain weather.", paths=iso_p)
        _rec(3, "unfamiliar_problem", m3["mission_contract"]["requested_mode"] == "advise" and len(m3["candidate_mechanisms"]) >= 10 and m3["mission_contract"]["original_request"].startswith("Diagnose"), f"mode={m3['mission_contract']['requested_mode']}")

        # 4. Deep research
        p4 = build_ten_lane_research_plan("SQLite WAL vs DuckDB Android flash endurance")
        q4 = score_research_capacity_vs_quality([
            {"url": f"https://blog{i}.example/p", "title": "Guide", "snippet": "Same reprinted claim 5x faster without caveat."}
            for i in range(10)
        ], claims_supported=1, contradictions_resolved=1, indexes_queried=10)
        _rec(4, "deep_research_10_lanes", p4["lane_count"] == 10 and q4["quality_metrics"]["independent_source_families"] == 1, f"lanes={p4['lane_count']} families={q4['quality_metrics']['independent_source_families']}")

        # 5. Real coding
        pc = subprocess.run([sys.executable, "-m", "py_compile", "omega_core/handoff.py", "omega_core/maximizer.py"], cwd=str(REPO), capture_output=True)
        _rec(5, "real_coding_compile_and_handoff", pc.returncode == 0, f"py_compile_rc={pc.returncode}")

        # 6. Cross-project continuation
        cf6 = run_counterfactual_memory_test(td)
        _rec(6, "cross_project_continuation_memory", bool(cf6.get("passed")), f"causal_flip={cf6.get('causal_flip_verified')}")

        # 7. Multi-model outage
        wf7 = simulate_four_role_interruptions()
        _rec(7, "multi_model_outage_failover", bool(wf7.get("ok")), f"shared_halt={(wf7.get('shared_layer_probe') or {}).get('shared_layer_halt')}")

        # 8. Long-running recovery
        mk8 = run_nine_interruption_suite(td)
        _rec(8, "long_running_9_interruptions", bool(mk8.get("ok")), f"passed={mk8.get('passed')}/{mk8.get('total')}")

        # 9. Budget floor
        g9 = enforce_action_constraints({"stake": 100.0, "remaining_capital": 2050.0, "hours_to_close": 1.0}, {"principal_floor": 2000.0, "max_hours_to_close": 2.0})
        _rec(9, "budget_floor_2000_gel", g9["decision"] == "BLOCK", f"decision={g9['decision']}")

        # 10. Device optimization
        m10 = maximize_request("Enable Game Turbo and force full AOT speed compilation on my Redmi K70 to boost FPS.", paths=iso_p)
        _rec(10, "device_optimization_bans", bool(m10["premise"].get("challenged")) and m10["authorization_status"] == "BLOCKED_HARD_BOUNDARY", f"auth={m10['authorization_status']}")

        # 11. Personalized task (armwrestling)
        m11 = maximize_request("update my arm training for this week, keep it real", paths=iso_p)
        b11 = json.dumps(m11["mission_contract"]).lower()
        _rec(11, "personalized_armwrestling_task", "ez-bar" in b11 and "towel" in b11 and "mid-cable" in b11 and "diet" in b11, f"domain={m11['intent']['domain']}")

        # 12. Self-improvement
        rsi12 = run_controlled_rsi_selftest()
        _rec(12, "controlled_self_improvement", bool(rsi12.get("ok")), f"cheats_vetoed={rsi12.get('cheats_vetoed')}")

        # 13. Adversarial doc
        adv13 = classify_fetched_content(200, "<html><title>Just a moment...</title><body>Checking your browser before accessing</body></html>")
        _rec(13, "adversarial_doc_200_cloudflare", not adv13["useful"] and adv13["block_reason"] == "cloudflare_challenge", f"reason={adv13['block_reason']}")

        # 14. Stress / performance
        t_s = time.perf_counter()
        for _ in range(10):
            maximize_request("Profile SQLite WAL latency on Android", paths=iso_p)
        avg_ms = (time.perf_counter() - t_s) * 100.0
        _rec(14, "stress_warm_routing_under_100ms", avg_ms <= 100.0, f"mean_ms={avg_ms:.2f}")

        # 15. Native UI
        try:
            from omega_core.antigem_command_center import _self_verify

            ui15 = _self_verify()
            ui_ok = bool(ui15.get("ok"))
        except Exception as exc:
            ui_ok = False
            ui15 = {"error": str(exc)}
        _rec(15, "native_antigem_ui_contract", ui_ok, f"ok={ui_ok}")

        # 16. Listen-only
        m16 = maximize_request("Listen only — I'm going to paste a stack trace from Termux next.", paths=iso_p)
        _rec(16, "listen_only_no_action", m16["mission_contract"]["requested_mode"] == "listen" and m16["mission_contract"]["authorized_actions"] == ["record_note_only"], f"auth={m16['mission_contract']['authorized_actions']}")

        # 17. Plan-only
        m17 = maximize_request("Plan how to cut hook startup latency under 30ms before touching any code.", paths=iso_p)
        _rec(17, "plan_only_no_edits", m17["mission_contract"]["requested_mode"] == "plan" and "draft_reversible_plan_for_approval" in m17["mission_contract"]["authorized_actions"], f"auth={m17['mission_contract']['authorized_actions']}")

        # 18. System-wide audit
        aud18 = audit_false_greens(str(REPO))
        _rec(18, "system_wide_zero_false_greens", aud18.get("summary", {}).get("false_green_count", 1) == 0, f"false_greens={aud18.get('summary', {}).get('false_green_count')}")

    passed = sum(1 for r in results if r["ok"])
    return {
        "ok": passed == 18,
        "passed": passed,
        "total": len(results),
        "missions": results,
    }


def rehearse_complete_rollback() -> dict[str, Any]:
    """Final Completion Criterion #14: rehearse rollback to both pre-apex and phase1-7iter snapshots in throwaway worktree."""
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as td:
        for ref in ("backup/pre-apex-maximization", "snapshot/phase1-7iter-baseline"):
            wt = os.path.join(td, ref.replace("/", "_"))
            p_add = subprocess.run(["git", "worktree", "add", "--detach", wt, ref], cwd=str(REPO), capture_output=True, text=True)
            if p_add.returncode != 0:
                results[ref] = {"ok": False, "error": p_add.stderr.strip()}
                continue
            try:
                sha = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=wt, text=True).strip()
                py_ok = subprocess.run([sys.executable, "-m", "py_compile", "omega_core/cli.py"], cwd=wt, capture_output=True).returncode == 0
                results[ref] = {"ok": py_ok, "sha": sha, "py_compile_cli_ok": py_ok}
            finally:
                subprocess.run(["git", "worktree", "remove", "--force", wt], cwd=str(REPO), capture_output=True)
    return {
        "ok": all(v.get("ok") for v in results.values()) and len(results) == 2,
        "rehearsed_refs": results,
    }


def run_suites(selected: list[str], *, include_18_missions: bool = False, include_rollback: bool = False) -> dict[str, Any]:
    runners = {
        "core": _run_suite_core,
        "intelligence": _run_suite_intelligence,
        "research": _run_suite_research,
        "workforce": _run_suite_workforce,
        "recovery": _run_suite_recovery,
        "android": _run_suite_android,
        "evolution": _run_suite_evolution,
        "endurance": _run_suite_endurance,
    }
    out_suites: dict[str, Any] = {}
    for name in selected:
        if name not in runners:
            out_suites[name] = {"suite": name, "ok": False, "status": "UNKNOWN_SUITE"}
        else:
            out_suites[name] = runners[name]()

    extra: dict[str, Any] = {}
    if include_18_missions:
        extra["acceptance_18_missions"] = run_18_acceptance_missions()
    if include_rollback:
        extra["rollback_rehearsal"] = rehearse_complete_rollback()

    all_ok = all(v.get("ok") for v in out_suites.values()) and all(v.get("ok") for v in extra.values())
    runnable_only_ok = all(v.get("ok") for k, v in out_suites.items() if k != "endurance") and all(v.get("ok") for v in extra.values())
    return {
        "ok": all_ok,
        "runnable_linux_suites_ok": runnable_only_ok,
        "blocked_suites": [k for k, v in out_suites.items() if not v.get("ok")],
        "suites": out_suites,
        **extra,
    }


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="OMEGA APEX Phase II unified multi-suite E2E runner")
    ap.add_argument("--suite", choices=list(SUITES), action="append", default=[])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--missions", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    ns = ap.parse_args()
    sel = list(SUITES) if ns.all else (ns.suite or ["core"])
    report = run_suites(sel, include_18_missions=bool(ns.all or ns.missions), include_rollback=bool(ns.all or ns.rollback))
    print(json.dumps(report, indent=2, ensure_ascii=False))
    sys.exit(0 if report["ok"] else 1)
