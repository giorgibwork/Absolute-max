"""Unit, boundary, metamorphic, and unmocked tests for OMEGA v21 verification & decision engines."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from omega_core import decision_engines as de
from omega_core import verification_engines as ve


class TestVerificationEngines(unittest.TestCase):
    def test_measure_then_claim_blocks_unmeasured_and_stale_edits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "omega_core").mkdir()
            (root / "tests").mkdir()
            f = root / "omega_core" / "sample.py"
            f.write_text("x = 1\n", encoding="utf-8")
            proof = root / "proof.json"

            # 1. Missing proof must fail
            r0 = ve.verify_measure_then_claim(repo_root=root, proof_file=proof)
            self.assertFalse(r0["ok"])
            self.assertEqual(r0["reason"], "missing_proof_record")

            # 2. Failing command must fail claim check
            bad = ve.run_witnessed_proof(f"{sys.executable} -c 'import sys; sys.exit(2)'", repo_root=root, proof_file=proof)
            self.assertFalse(bad["ok"])
            r_bad = ve.verify_measure_then_claim(repo_root=root, proof_file=proof)
            self.assertFalse(r_bad["ok"])
            self.assertEqual(r_bad["reason"], "last_proof_failed")

            # 3. Passing witnessed proof must pass claim check
            good = ve.run_witnessed_proof(f"{sys.executable} -c 'print(123)'", repo_root=root, proof_file=proof)
            self.assertTrue(good["ok"])
            self.assertEqual(len(good["witness_token"]), 16)
            r1 = ve.verify_measure_then_claim(repo_root=root, proof_file=proof)
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["reason"], "verified_fresh")

            # 4. Modifying 1 byte after proof must immediately invalidate DONE claim
            f.write_text("x = 2\n", encoding="utf-8")
            r2 = ve.verify_measure_then_claim(repo_root=root, proof_file=proof)
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["reason"], "stale_unmeasured_edits")

    def test_oracle_grading_catches_weak_tests(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tdir = root / "tests"
            tdir.mkdir()
            (tdir / "test_bad.py").write_text(
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_empty(self):\n"
                "        x = 1 + 1\n"
                "    def test_tautology(self):\n"
                "        assert True\n"
                "        x = 5\n"
                "        self.assertEqual(x, x)\n"
                "    def test_swallow(self):\n"
                "        try:\n"
                "            1 / 0\n"
                "        except:\n"
                "            pass\n"
                "        self.assertEqual(2, 2)\n",
                encoding="utf-8",
            )
            audit = ve.audit_test_oracles(root)
            self.assertFalse(audit["ok"])
            self.assertEqual(len(audit["zero_assertion_tests"]), 1)
            self.assertGreaterEqual(len(audit["tautology_asserts"]), 2)
            self.assertEqual(len(audit["swallowed_excepts"]), 1)

    def test_hybrid_pbt_boundary_catches_boundary_and_metamorphic_bugs(self) -> None:
        # Built-in self-check passes
        self_chk = ve.run_builtin_pbt_self_check()
        self.assertTrue(self_chk["ok"])
        self.assertGreaterEqual(self_chk["engines_verified"], 3)

        # Intentionally buggy function fails on boundary 0
        buggy = ve.hybrid_pbt_boundary_check(
            lambda x: 10 / x,
            boundary_inputs=[0, 1, -1],
            random_generator=lambda r: r.randint(1, 50),
            invariant=lambda _inp, out: out is not None,
            n_random=10,
        )
        self.assertFalse(buggy["ok"])
        self.assertEqual(buggy["failures"][0]["phase"], "boundary")


class TestDecisionEngines(unittest.TestCase):
    def test_eig_selects_most_informative_test(self) -> None:
        priors = {"bug_db": 0.5, "bug_net": 0.5}
        tests = [
            {
                "name": "useless_noise_check",
                "cost": 1.0,
                "likelihoods": {
                    "pass": {"bug_db": 0.5, "bug_net": 0.5},
                    "fail": {"bug_db": 0.5, "bug_net": 0.5},
                },
            },
            {
                "name": "decisive_db_probe",
                "cost": 1.0,
                "likelihoods": {
                    "pass": {"bug_db": 0.05, "bug_net": 0.95},
                    "fail": {"bug_db": 0.95, "bug_net": 0.05},
                },
            },
        ]
        res = de.eig_select_next_test(priors, tests)
        self.assertTrue(res["ok"])
        self.assertEqual(res["best_test"], "decisive_db_probe")
        self.assertGreater(res["ranked_tests"][0]["eig_bits"], 0.6)
        self.assertAlmostEqual(res["ranked_tests"][1]["eig_bits"], 0.0, places=5)

    def test_sprt_and_e_value_stop_cleanly(self) -> None:
        r_rej = de.sprt_evaluate([1.2, 1.2, 1.2, 1.2], alpha=0.05, beta=0.10)
        self.assertEqual(r_rej["decision"], "reject_H0")
        self.assertEqual(r_rej["stopped_at_step"], 3)

        r_cont = de.sprt_evaluate([0.2, -0.1], alpha=0.05, beta=0.10)
        self.assertEqual(r_cont["decision"], "continue")

        ev = de.e_value_sequential([3.0, 4.0, 2.5], alpha=0.05)
        self.assertTrue(ev["reject_H0"])
        self.assertEqual(ev["stopped_at_step"], 3)

    def test_extremize_and_conformal_shortlist(self) -> None:
        ext = de.extremize_forecasts([0.7, 0.7, 0.7], alpha=1.73, overlap=0.0)
        self.assertTrue(ext["ok"])
        self.assertGreater(ext["extremized"], 0.7)

        no_ext = de.extremize_forecasts([0.7, 0.7], alpha=1.73, overlap=1.0)
        self.assertAlmostEqual(no_ext["extremized"], 0.7, places=5)

        cs = de.conformal_shortlist({"A": 0.72, "B": 0.68, "C": 0.20}, q_hat=0.35)
        self.assertEqual(cs["shortlist"], ["A", "B"])

    def test_causal_dag_ergodic_ruin_mechanical_and_fermi(self) -> None:
        dag = de.causal_dag_check(
            [("sleep", "volume"), ("sleep", "strength"), ("volume", "tendon_load"), ("tendon_load", "strength"), ("volume", "fatigue"), ("strength", "fatigue")],
            treatment="volume",
            outcome="strength",
        )
        self.assertTrue(dag["has_causal_path"])
        self.assertEqual(dag["confounders_adjust_for"], ["sleep"])
        self.assertEqual(dag["mediators_do_not_adjust"], ["tendon_load"])
        self.assertEqual(dag["colliders_do_not_condition"], ["fatigue"])

        # Classic Ole Peters multiplicative coin flip: +50% / -40% at 100% stake -> +5% EV but negative time-average growth!
        trap = de.ergodic_ruin_check(
            [{"prob": 0.5, "return_mult": 0.5}, {"prob": 0.5, "return_mult": -0.4}],
            stake_fraction=1.0,
            current_capital=2500.0,
            ruin_floor=0.0,
        )
        self.assertTrue(trap["ergodic_trap"])
        self.assertEqual(trap["verdict"], "REJECT_ERGODIC_TRAP")

        # Absorbing ruin floor check (2,000 GEL ring-fence)
        ruin = de.ergodic_ruin_check(
            [{"prob": 0.8, "return_mult": 0.5}, {"prob": 0.2, "return_mult": -0.5}],
            stake_fraction=0.5,
            current_capital=2500.0,
            ruin_floor=2000.0,
        )
        self.assertTrue(ruin["ruin_breached"])
        self.assertEqual(ruin["verdict"], "REJECT_RUIN_FLOOR")

        ms = de.mechanical_score(
            {"OptionA": {"speed": 9, "cost": 4}, "OptionB": {"speed": 6, "cost": 9}},
            {"speed": 0.7, "cost": 0.3},
        )
        self.assertEqual(ms["winner"], "OptionA")
        self.assertEqual(ms["top_flip_drivers"][0]["criterion"], "cost")

        fm = de.fermi_decompose([{"low": 2, "mid": 3, "high": 4}, {"low": 10, "mid": 20, "high": 30}])
        self.assertEqual(fm["mid"], 60.0)
        fm_no_mid = de.fermi_decompose([{"low": 4, "high": 9}, {"low": 10, "high": 10}])
        self.assertTrue(fm_no_mid["ok"])
        self.assertAlmostEqual(fm_no_mid["mid"], 60.0, places=5)
        fm_bad = de.fermi_decompose([{"low": 1}])
        self.assertFalse(fm_bad["ok"])

    def test_live_cli_v21_decision_subcommands(self) -> None:
        payload = json.dumps({"probs": [0.75, 0.75], "alpha": 1.73, "overlap": 0.0})
        proc = subprocess.run(
            [sys.executable, "-m", "omega_core.cli", "v21", "extremize", payload],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertGreater(data["extremized"], 0.75)


class TestLiveSmokeAndAstGates(unittest.TestCase):
    def test_live_consumer_smoke_dry_run(self) -> None:
        from omega_core.verification_engines import run_live_consumer_smoke
        res = run_live_consumer_smoke(include_network=False)
        self.assertTrue(res["ok"], f"live-smoke dry-run failed: {res}")
        self.assertGreaterEqual(res["checks_passed"], 4)
        self.assertEqual(res["failed_checks"], [])

    def test_bug_sweep_blocks_non_daemon_wait_false(self) -> None:
        from omega_core.bug_sweep import run_bug_sweep
        res = run_bug_sweep(Path(__file__).resolve().parents[1])
        self.assertIn("non_daemon_wait_false", res)
        self.assertEqual(res["non_daemon_wait_false"], [])
