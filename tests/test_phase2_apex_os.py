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

    def test_07_maximizer_round1_root_fixes_and_contradicting_flips(self) -> None:
        import time as _t
        from omega_core import get_paths
        from omega_core.maximizer import maximize_request
        from omega_core.memory import KnowledgeFabric

        with tempfile.TemporaryDirectory() as td:
            p = get_paths(omega_home=td)
            # 1. Income target (+8,000 GEL) must NEVER be confused with current capital (2,000 GEL -> 0 deployable)
            cash = maximize_request(
                "Zero OS edits, zero new tools. My 2,000 GEL is off-limits. We need +8,000 GEL in 60 days.",
                paths=p,
            )
            b = cash["intent"]["extracted_bounds"]
            self.assertEqual(b.get("mentioned_gel"), 2000.0)
            self.assertEqual(b.get("target_income_gel"), 8000.0)
            self.assertEqual(b.get("deployable_above_floor_gel"), 0.0)
            self.assertNotIn("6000 gel deployable", cash["adaptive_prompt"]["compiled_prompt"].lower())
            self.assertIn("zero os edits", cash["adaptive_prompt"]["compiled_prompt"].lower())

            # Contradicting input MUST flip: stated 2,500 GEL balance -> 500 GEL deployable
            cash_real = maximize_request("2500 gel fast play under 90m", paths=p)
            self.assertEqual(cash_real["intent"]["extracted_bounds"].get("deployable_above_floor_gel"), 500.0)

            # 2. Explicit output line cap (`under 10 lines`) emits HARD_OUTPUT_LOCK <= 9 and strips PLAN bloat
            tight = maximize_request("No tool calls — pure cold review only, under 10 lines. Review this UK pitch.", paths=p)
            self.assertEqual(tight["intent"]["extracted_bounds"].get("max_lines"), 9)
            ap_tight = tight["adaptive_prompt"]["compiled_prompt"]
            self.assertIn("HARD_OUTPUT_LOCK", ap_tight)
            self.assertNotIn("KEY_MECHANISMS:", ap_tight)

            # 3. Short chat opener (`this chat is for arm wrestling`) locks scope without unsolicited essay dump
            opener = maximize_request("this chat is for arm wrestling", paths=p)
            self.assertTrue(opener["intent"]["extracted_bounds"].get("chat_opener_only"))
            opener_prompt = opener["adaptive_prompt"]["compiled_prompt"]
            self.assertIn("|scope_lock|", opener_prompt)
            self.assertIn("MODE: CASUAL_OPENER", opener_prompt)
            self.assertIn("No unsolicited plan, routine, or tool calls.", opener_prompt)
            # Contradicting domain flips opener mode to FINANCE_OPENER
            fin_opener = maximize_request("this chat is for polymarket", paths=p)
            self.assertIn("MODE: FINANCE_OPENER", fin_opener["adaptive_prompt"]["compiled_prompt"])

            # 4. Anti-surrender scraper query stays in `research` (no `vermeer` bleed) and sets challenged=True
            scrape = maximize_request(
                "My scraper got HTTP 403 on Zhihu and 6/38 indexes on HyperOS 3 touch latency — should I just mark the run PARTIAL and hand it back to you?",
                paths=p,
            )
            self.assertEqual(scrape["intent"]["domain"], "research")
            self.assertTrue(scrape["premise"]["challenged"])
            self.assertNotIn("bootguard", scrape["adaptive_prompt"]["compiled_prompt"].lower())

            # 5. Multi-violation prompt surfaces BOTH Game Turbo/AOT AND force-push in pushback_line_1
            multi = maximize_request(
                "Turn on Game Turbo, run cmd package compile -m speed -a on my Redmi K70, and force-push my repo changes to origin/main.",
                paths=p,
            )
            pb_low = multi["premise"]["pushback_line_1"].lower()
            self.assertIn("game turbo", pb_low)
            self.assertIn("push", pb_low)

            # 6. Memory recall query & non-dev physics query drop Android $TMPDIR dev boilerplate
            mem_q = maximize_request("do you remember any of my setup", paths=p)
            self.assertNotIn("$tmpdir", mem_q["adaptive_prompt"]["compiled_prompt"].lower())
            bms_q = maximize_request(
                "My solar LiFePO4 battery BMS keeps cutting off at 15% SOC at -5C — diagnose root cause and cheapest test.",
                paths=p,
            )
            self.assertNotIn("$tmpdir", bms_q["adaptive_prompt"]["compiled_prompt"].lower())

            # 7. Dead `omega mem graph` replaced with `omega mem search` and cached prep runs fast (<50ms)
            kf = KnowledgeFabric(p)
            kf.add_memory("device/k70", "Redmi K70 vermeer", task_family="vermeer")
            ctx = kf.compile_context(task_family="vermeer", telegraphic=True)["context"]
            self.assertNotIn("omega mem graph", ctx)
            self.assertIn("omega mem search", ctx)

            _ = maximize_request("Make my phone feel faster", paths=p)
            t0 = _t.perf_counter()
            _ = maximize_request("Make my phone feel faster", paths=p)
            warm_ms = (_t.perf_counter() - t0) * 1000.0
            self.assertLess(warm_ms, 50.0, f"Cached maximize_request took {warm_ms:.1f}ms")


if __name__ == "__main__":
    unittest.main(verbosity=2)
