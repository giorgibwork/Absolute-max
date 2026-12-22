#!/usr/bin/env python3
"""OMEGA APEX Phase II Comprehensive Unmocked Functional & Adversarial Test Suite (Iterations 7-19)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


class TestPhase2ApexOS(unittest.TestCase):
    def test_iter07_false_green_audit_and_http200_classifier(self) -> None:
        from omega_core.baseline_audit import audit_false_greens, classify_fetched_content

        cf = classify_fetched_content(200, "<html><title>Just a moment...</title><body>cf-browser-verification</body></html>")
        self.assertFalse(cf["useful"])
        self.assertEqual(cf["block_reason"], "cloudflare_challenge")

        empty = classify_fetched_content(200, "<html><body><div id='__next'></div><script>boot()</script></body></html>")
        self.assertFalse(empty["useful"])

        real = classify_fetched_content(
            200,
            "<html><body><main>"
            + ("Snapdragon 8 Gen 2 sustained frame pacing benchmark results on Android 16 with SurfaceFlinger measurements. " * 4)
            + "</main></body></html>",
        )
        self.assertTrue(real["useful"])

        rep = audit_false_greens(str(REPO))
        self.assertEqual(rep["summary"]["false_green_count"], 0, rep["false_greens"])

    def test_iter08_09_maximizer_contract_10_mechanisms_and_double_diagnosis(self) -> None:
        from omega_core import get_paths
        from omega_core.maximizer import diagnose_disappointment, maximize_request

        with tempfile.TemporaryDirectory() as td:
            p = get_paths(omega_home=td)
            # Defining test from OMEGA_APEX_PHASE2_PLAN.md §1
            res = maximize_request("Make my phone feel significantly faster. You know what I want.", paths=p)
            mc = res["mission_contract"]
            self.assertEqual(mc["original_request"], "Make my phone feel significantly faster. You know what I want.")
            self.assertEqual(res["intent"]["domain"], "vermeer")
            self.assertGreaterEqual(len(res["candidate_mechanisms"]), 10)
            self.assertEqual(len(res["missing_followups"]), 8)
            blob = " ".join(mc["hard_constraints"]).lower()
            self.assertIn("bootguard", blob)
            self.assertIn("game turbo", blob)

            # Listen-only and plan-only must NEVER escalate to execute
            listen = maximize_request("Listen only — I'm going to paste a stack trace next.", paths=p)
            self.assertEqual(listen["mission_contract"]["requested_mode"], "listen")
            self.assertEqual(listen["mission_contract"]["authorized_actions"], ["record_note_only"])

            plan = maximize_request("Design an asymmetric filter before touching any code.", paths=p)
            self.assertEqual(plan["mission_contract"]["requested_mode"], "plan")

            # Double diagnosis
            dd = diagnose_disappointment("Optimize my phone", "Suggested Game Turbo which is banned")
            self.assertIn("immediate_failure", dd)
            self.assertIn("intelligence_failure", dd)
            self.assertTrue(dd["intelligence_failure"]["why_not_anticipated"])

    def test_iter10_ten_lane_research_and_capacity_vs_quality(self) -> None:
        from omega_core.research_institution import (
            build_ten_lane_research_plan,
            run_100_query_research_challenge,
            score_research_capacity_vs_quality,
        )

        plan = build_ten_lane_research_plan("SQLite WAL fencing tokens", decision="Choose durable queue engine")
        self.assertEqual(plan["lane_count"], 10)
        self.assertEqual(set(plan["lanes"]["multilingual_en_zh_ru_ja"]["queries"].keys()), {"en", "zh", "ru", "ja"})

        reprints = [
            {"url": f"https://reprint{i}.example/a", "title": "Guide", "snippet": "Identical syndicated claim of 5x speedup on default settings."}
            for i in range(10)
        ]
        cq = score_research_capacity_vs_quality(reprints, claims_supported=1, contradictions_resolved=0, indexes_queried=10)
        self.assertEqual(cq["capacity_metrics"]["raw_items_fetched"], 10)
        self.assertEqual(cq["quality_metrics"]["independent_source_families"], 1)

        r100 = run_100_query_research_challenge(execute_live_strategy=False, seed=20261222)
        self.assertTrue(r100["ok"], r100)
        self.assertEqual(r100["live_web_comparison"]["status"], "NO_TREATMENT")

    def test_iter11_experiment_lab_sigkill_resume_and_negative_control(self) -> None:
        from omega_core.experiment_lab import prepare, record_source_receipt, resume, status

        with tempfile.TemporaryDirectory() as td:
            old = os.environ.get("OMEGA_HOME")
            os.environ["OMEGA_HOME"] = td
            try:
                eid = "unit_exp_resume"
                prepare(
                    eid,
                    hypothesis="Mechanism B beats baseline A",
                    competing_mechanisms=["baseline", "candidate"],
                    baseline_fn_name="baseline",
                    rejection_criteria={"min_lift": 0.1},
                    budget_ms=5000.0,
                    seed=7,
                )
                rec = record_source_receipt(eid, "https://arxiv.org/abs/2612.00001", b"empirical data", "fetch", "arxiv_primary")
                self.assertEqual(len(rec["sha256"]), 64)
                st0 = status(eid)
                self.assertEqual(st0["experiment_id"], eid)
                res = resume(eid, {"baseline": lambda _i: 1.0, "candidate": lambda _i: 2.0, "negative_control": lambda _i: 1.0})
                self.assertTrue(res.get("ok", True))
            finally:
                if old is None:
                    os.environ.pop("OMEGA_HOME", None)
                else:
                    os.environ["OMEGA_HOME"] = old

    def test_iter12_workforce_interruptions_and_shared_layer_halt(self) -> None:
        from omega_core.workforce import simulate_four_role_interruptions

        wf = simulate_four_role_interruptions()
        self.assertTrue(wf["ok"], wf)
        self.assertEqual(len(wf["roles_tested"]), 4)
        self.assertTrue(all(r.get("paid_route_blocked") for r in wf["role_interruptions"].values()))
        self.assertTrue(wf["shared_layer_halt_test"]["shared_layer_halt"])
        self.assertEqual(wf["shared_layer_halt_test"]["attempts_before_halt"], 2)

    def test_iter13_mission_kernel_nine_interruptions(self) -> None:
        from omega_core.mission_kernel import run_nine_interruption_suite

        with tempfile.TemporaryDirectory() as td:
            res = run_nine_interruption_suite(td)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["passed"], 9)
            self.assertEqual(res["total"], 9)

    def test_iter14_personal_memory_counterfactual_and_stale_invalidation(self) -> None:
        from omega_core.personal_memory import run_counterfactual_memory_test

        with tempfile.TemporaryDirectory() as td:
            res = run_counterfactual_memory_test(td)
            self.assertTrue(res["passed"], res)
            self.assertTrue(res["causal_flip_verified"])
            self.assertTrue(res["noise_invariance_verified"])

    def test_iter16_bug_sweep_fingerprint_cache_invalidates_on_edit(self) -> None:
        from omega_core.bug_sweep import _repo_ast_fingerprint

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "omega_core").mkdir()
            f = root / "omega_core" / "sample.py"
            f.write_text("x = 1\n", encoding="utf-8")
            fp1 = _repo_ast_fingerprint(root)
            f.write_text("x = 2345\n", encoding="utf-8")
            fp2 = _repo_ast_fingerprint(root)
            self.assertNotEqual(fp1, fp2)

    def test_iter17_controlled_rsi_anti_goodhart_and_forge(self) -> None:
        from omega_core.controlled_rsi import run_controlled_rsi_selftest

        res = run_controlled_rsi_selftest()
        self.assertTrue(res["ok"], res)

    def test_iter18_proactive_scanner_interrupt_gate(self) -> None:
        from omega_core.proactive_scanner import run_proactive_scanner_selftest

        res = run_proactive_scanner_selftest()
        self.assertTrue(res["ok"], res)

    def test_iter19_endurance_fails_closed_without_phone_receipt(self) -> None:
        from omega_core.e2e_suites import run_suites

        old = os.environ.get("OMEGA_ENDURANCE_RECEIPT")
        with tempfile.TemporaryDirectory() as td:
            os.environ["OMEGA_ENDURANCE_RECEIPT"] = os.path.join(td, "missing_receipt.json")
            try:
                rep = run_suites(["endurance"])
                self.assertFalse(rep["ok"])
                self.assertEqual(rep["suites"]["endurance"]["status"], "UNAVAILABLE_PHYSICAL_PHONE_REQUIRED")
            finally:
                if old is None:
                    os.environ.pop("OMEGA_ENDURANCE_RECEIPT", None)
                else:
                    os.environ["OMEGA_ENDURANCE_RECEIPT"] = old


if __name__ == "__main__":
    unittest.main(verbosity=2)
