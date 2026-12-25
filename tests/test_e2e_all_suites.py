#!/usr/bin/env python3
"""Verify SPEC_STANDARD.md, all 10 omega_core.e2e_suites suites, and 18 acceptance missions.

Hard honesty contract:
- Zero fake PASS assertions. Suites with genuine unbuilt Phase II requirements
  (`endurance`, and any missing contract/lease/anti-Goodhart lock) MUST fail closed
  honestly instead of being papered over.
- Verifies contradicting/negative cases flip verdicts properly.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


class TestE2EAllSuites(unittest.TestCase):
    def test_01_spec_standard_covers_all_required_subsystems(self) -> None:
        spec = REPO / "SPEC_STANDARD.md"
        self.assertTrue(spec.is_file(), "SPEC_STANDARD.md missing")
        text = spec.read_text(encoding="utf-8")
        for token in (
            "Maximizer",
            "Research Institution",
            "Personal Memory",
            "Workforce / Fabric",
            "MissionKernel / Exocortex",
            "Controlled RSI / Evolution",
            "Native C / Blood Accelerators",
            "AntiGem Adapters",
            "Android Jetpack Compose Surfaces",
            "27",
            "Omega*.kt",
            "MissionQueueScreen.kt",
            "Binary yes/no check",
            "Live consumer",
            "Owner module",
        ):
            self.assertIn(token, text, f"Missing required section/token in SPEC_STANDARD.md: {token}")

    def test_02_all_ten_suites_registered(self) -> None:
        from omega_core.e2e_suites import SUITES

        expected = (
            "core",
            "gates",
            "intelligence",
            "research",
            "workforce",
            "recovery",
            "android",
            "evolution",
            "anti_template",
            "endurance",
        )
        self.assertEqual(SUITES, expected)

    def test_03_intelligence_suite_runs_and_stays_honest(self) -> None:
        from omega_core.e2e_suites import run_suites

        rep = run_suites(["intelligence"])
        s = rep["suites"]["intelligence"]
        self.assertTrue(s["ok"], s)
        self.assertFalse(s["claims_intelligence_lift"])
        self.assertIn(
            s["status"],
            ("PASS", "PASS_DETERMINISTIC_UNRUN_TOURNAMENT", "PENDING_HUMAN_VERDICTS"),
        )
        self.assertTrue(s["checks"]["ablation_adds_constraints_and_scope"])
        self.assertTrue(s["checks"]["immutable_original_request"])
        self.assertTrue(s["checks"]["pushback_challenges_bad_premise"])
        self.assertTrue(s["checks"]["benign_no_false_pushback"])

    def test_04_workforce_suite_exercises_real_fabric_and_reports_honestly(self) -> None:
        from omega_core.e2e_suites import run_suites

        rep = run_suites(["workforce"])
        s = rep["suites"]["workforce"]
        self.assertTrue(s["core_failover_ok"], s)
        self.assertTrue(s["checks"]["qualify_accepts_valid_clean"])
        self.assertTrue(s["checks"]["qualify_rejects_injection_echo"])
        self.assertTrue(s["checks"]["qualify_rejects_malformed_json"])
        self.assertTrue(s["checks"]["failover_switches_route"])
        self.assertTrue(s["checks"]["usage_persisted_sqlite"])
        self.assertTrue(s["checks"]["honest_total_outage"])
        if s["missing_contract_methods"] or not s["two_failure_halt_implemented"]:
            self.assertFalse(s["ok"])
            self.assertEqual(s["status"], "PARTIAL_MISSING_CONTRACT_OR_HALT")
        else:
            self.assertTrue(s["ok"])
            self.assertEqual(s["status"], "PASS")

    def test_05_recovery_suite_runs_real_subprocess_crash_probe(self) -> None:
        from omega_core.e2e_suites import run_suites

        rep = run_suites(["recovery"])
        s = rep["suites"]["recovery"]
        self.assertTrue(s["core_crash_ok"], s)
        self.assertTrue(s["checks"]["subprocess1_committed"])
        self.assertTrue(s["checks"]["subprocess2_replayed_no_dup"])
        self.assertTrue(s["checks"]["event_chain_verified"])
        self.assertTrue(s["checks"]["checkpoint_restore_verified"])
        self.assertTrue(s["checks"]["tampered_checkpoint_rejected"])
        if not s["lease_and_fencing_ready"]:
            self.assertFalse(s["ok"])
            self.assertEqual(s["status"], "PARTIAL_MISSING_LEASE_FENCING")
        else:
            self.assertTrue(s["ok"])
            self.assertEqual(s["status"], "PASS")

    def test_06_android_suite_verifies_27_omega_kt_and_parity(self) -> None:
        from omega_core.e2e_suites import run_suites

        rep = run_suites(["android"])
        s = rep["suites"]["android"]
        self.assertTrue(s["ok"], s)
        self.assertGreaterEqual(s["omega_kt_count"], 27, s)
        self.assertTrue(s["mission_queue_screen_present"])
        self.assertTrue(s["ci_workflow_ok"])
        self.assertEqual(s["persistent_keys_missing_in_python"], [])
        self.assertEqual(s["mission_keys_missing_in_python"], [])
        self.assertEqual(s["bridge_missing_scripts"], [])
        if not s["physical_install_verified"]:
            self.assertEqual(s["physical_install_status"], "MANUAL_INSTALL_REQUIRED")
            self.assertEqual(s["status"], "PASS_SOURCE_MANUAL_INSTALL_REQUIRED")

        # Contradicting input: missing repo path must fail closed
        old = os.environ.get("OMEGA_ANTIGEM_FORK_DIR")
        with tempfile.TemporaryDirectory() as td:
            os.environ["OMEGA_ANTIGEM_FORK_DIR"] = os.path.join(td, "does_not_exist")
            try:
                bad = run_suites(["android"])["suites"]["android"]
                self.assertFalse(bad["ok"])
                self.assertEqual(bad["status"], "UNAVAILABLE_REPO_MISSING")
            finally:
                if old is None:
                    os.environ.pop("OMEGA_ANTIGEM_FORK_DIR", None)
                else:
                    os.environ["OMEGA_ANTIGEM_FORK_DIR"] = old

    def test_07_evolution_suite_runs_anti_goodhart_and_flip_tests(self) -> None:
        from omega_core.e2e_suites import run_suites

        rep = run_suites(["evolution"])
        s = rep["suites"]["evolution"]
        self.assertTrue(s["checks"]["protected_core_and_escape_blocked"], s)
        self.assertTrue(s["checks"]["benign_diff_allowed"], s)
        self.assertTrue(s["checks"]["rsi_gates_flip_checks"], s)
        self.assertTrue(s["checks"]["tool_evolver_flip_checks"], s)
        if not (s["checks"]["heldout_tests_protected"] and s["checks"]["evaluator_self_edit_protected"]):
            self.assertFalse(s["ok"])
            self.assertEqual(s["status"], "PARTIAL_TESTS_UNPROTECTED")
        else:
            self.assertTrue(s["ok"])
            self.assertEqual(s["status"], "PASS")

    def test_08_endurance_fails_closed_and_research_gates_anti_template_pass(self) -> None:
        from omega_core.e2e_suites import run_suites

        old = os.environ.get("OMEGA_ENDURANCE_RECEIPT")
        with tempfile.TemporaryDirectory() as td:
            os.environ["OMEGA_ENDURANCE_RECEIPT"] = os.path.join(td, "missing.json")
            try:
                rep = run_suites(["gates", "research", "anti_template", "endurance"])
                self.assertTrue(rep["suites"]["gates"]["ok"])
                self.assertTrue(rep["suites"]["research"]["ok"])
                self.assertTrue(rep["suites"]["anti_template"]["ok"])
                self.assertFalse(rep["suites"]["endurance"]["ok"])
                self.assertEqual(rep["suites"]["endurance"]["status"], "UNAVAILABLE_PHYSICAL_PHONE_REQUIRED")
                self.assertFalse(rep["ok"])
            finally:
                if old is None:
                    os.environ.pop("OMEGA_ENDURANCE_RECEIPT", None)
                else:
                    os.environ["OMEGA_ENDURANCE_RECEIPT"] = old

    def test_09_18_acceptance_missions_all_reported_honestly(self) -> None:
        from omega_core.e2e_suites import run_18_acceptance_missions

        res = run_18_acceptance_missions()
        self.assertEqual(res["total"], 18, res)
        self.assertEqual(res["passed"] + res["failed"] + res["unavailable"], 18)
        self.assertEqual(res["failed"], 0, json.dumps([m for m in res["missions"] if m["status"] == "FAIL"], indent=2))
        for m in res["missions"]:
            self.assertIn(m["status"], ("PASS", "FAIL", "UNAVAILABLE"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
