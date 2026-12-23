#!/usr/bin/env python3
"""OMEGA APEX Phase II Functional & Honesty Regression Suite (Wired Modules Only)."""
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
    def test_01_false_green_audit_and_http200_classifier(self) -> None:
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

    def test_02_maximizer_no_template_fluff_real_scope_and_honest_memory(self) -> None:
        from omega_core import get_paths
        from omega_core.maximizer import diagnose_disappointment, maximize_request

        with tempfile.TemporaryDirectory() as td:
            p = get_paths(omega_home=td)
            res = maximize_request("Make my phone feel significantly faster. You know what I want.", paths=p)
            mc = res["mission_contract"]
            self.assertEqual(mc["original_request"], "Make my phone feel significantly faster. You know what I want.")
            self.assertEqual(res["intent"]["domain"], "vermeer")
            # Zero template spam when no live LLM is supplied
            self.assertEqual(res["candidate_mechanisms"], [])
            self.assertEqual(res["missing_followups"], [])
            self.assertTrue(res["live_model_required"])
            self.assertEqual(mc["mechanism_generation_status"], "live_model_required")
            # Honest memory status when vault DB is absent in isolated temp OMEGA_HOME
            self.assertEqual(res["memory_status"], "UNMOUNTED")
            self.assertEqual(mc["memory_status"], "UNMOUNTED")
            # Real entity scope, zero conversational stopwords
            self.assertIn("redmi_k70_vermeer", mc["project_scope"])
            for filler in ("You", "know", "what", "want", "significantly", "faster"):
                self.assertNotIn(filler, mc["project_scope"])
            blob = " ".join(mc["hard_constraints"]).lower()
            self.assertIn("bootguard", blob)
            self.assertIn("game turbo", blob)

            listen = maximize_request("Listen only — I'm going to paste a stack trace next.", paths=p)
            self.assertEqual(listen["mission_contract"]["requested_mode"], "listen")
            self.assertEqual(listen["mission_contract"]["authorized_actions"], ["record_note_only"])

            plan = maximize_request("Design an asymmetric filter before touching any code.", paths=p)
            self.assertEqual(plan["mission_contract"]["requested_mode"], "plan")

            dd = diagnose_disappointment("Optimize my phone", "Suggested Game Turbo which is banned")
            self.assertIn("immediate_failure", dd)
            self.assertIn("intelligence_failure", dd)

    def test_03_phase2_benchmarks_split_deterministic_vs_unrun_live(self) -> None:
        from omega_core.phase2_benchmarks import run_phase2_benchmark_suite

        rep = run_phase2_benchmark_suite()
        det = rep["deterministic_gate_score"]
        live = rep["live_intelligence_score"]
        self.assertTrue(det["ok"], det)
        self.assertFalse(det["claims_intelligence_lift"])
        self.assertEqual(live["status"], "UNRUN_NO_LIVE_MODEL")
        self.assertFalse(live["ok"])
        self.assertNotIn("win_rate_on_decisive", live)

    def test_04_ten_lane_research_and_no_treatment_honesty(self) -> None:
        from omega_core.research_institution import (
            build_ten_lane_research_plan,
            run_100_query_research_challenge,
            score_research_capacity_vs_quality,
        )

        plan = build_ten_lane_research_plan("SQLite WAL fencing tokens", decision="Choose durable queue engine")
        self.assertEqual(plan["lane_count"], 10)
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

    def test_05_bug_sweep_fingerprint_cache_invalidates_on_edit(self) -> None:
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

    def test_06_endurance_fails_closed_without_phone_receipt(self) -> None:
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
