"""Stage A2 arsenal tests: real, unmocked, isolated via OMEGA_HOME + OMEGA_SHARED_ROOT.

Every test gets a fresh shared root and omega home under $TMPDIR (never the
system temp root literal) and runs fully offline: alien/bayes/decide/verify/
the chained apex pipeline is exercised through deterministic offline paths.
Run: python3 -m unittest tests/test_omega_arsenal.py -v
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_EXO = os.path.join(_ROOT, "exocortex")
for _p in (_ROOT, _EXO):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import omega_arsenal  # noqa: E402
import singularity_hub  # noqa: E402


def _cli(*args: str) -> dict:
    proc = subprocess.run(
        [sys.executable, os.path.join(_EXO, "omega_arsenal.py"), *args],
        capture_output=True, text=True, timeout=60, cwd=_ROOT,
    )
    if proc.returncode != 0:
        raise AssertionError(f"CLI {args} exited {proc.returncode}: {proc.stderr[-1000:]} {proc.stdout[-500:]}")
    return json.loads(proc.stdout)


def _omega_cli(*args: str) -> dict:
    proc = subprocess.run(
        [sys.executable, "-m", "omega_core.cli", *args],
        capture_output=True, text=True, timeout=60, cwd=_ROOT,
    )
    if proc.returncode != 0:
        raise AssertionError(f"omega CLI {args} exited {proc.returncode}: {proc.stderr[-1000:]} {proc.stdout[-500:]}")
    return json.loads(proc.stdout)


class IsolatedArsenalTest(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("TMPDIR") or os.path.expanduser("~")
        self.iso = tempfile.mkdtemp(prefix="arsenal-test-", dir=base)
        self.shared = os.path.join(self.iso, "shared")
        self.omega_home = os.path.join(self.iso, "omega_home")
        self.tmpdir = os.path.join(self.iso, "tmpdir")
        for d in (self.shared, self.omega_home, self.tmpdir, os.path.join(self.iso, "queue")):
            os.makedirs(d, exist_ok=True)
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("OMEGA_SHARED_ROOT", "OMEGA_QUEUE", "OMEGA_HOME", "TMPDIR")
        }
        os.environ["OMEGA_SHARED_ROOT"] = self.shared
        os.environ["OMEGA_QUEUE"] = os.path.join(self.iso, "queue", "missions.json")
        os.environ["OMEGA_HOME"] = self.omega_home
        os.environ["TMPDIR"] = self.tmpdir

    def tearDown(self):
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.iso, ignore_errors=True)

    def read_history(self) -> list:
        path = os.path.join(self.shared, "arsenal", "history.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def read_last_runs(self) -> dict:
        path = os.path.join(self.shared, "arsenal", "last_runs.json")
        if not os.path.exists(path):
            return {}
        with open(path, encoding="utf-8") as f:
            return json.load(f)


class EngineImportTests(IsolatedArsenalTest):
    def test_import_non_consensus_v2(self):
        from omega_core import non_consensus_v2 as m
        self.assertTrue(callable(m.decompose_move37_axes))
        self.assertTrue(callable(m.run_non_consensus_v2))
        self.assertTrue(callable(m.verbalized_sample_candidates))

    def test_import_bayesian_engine(self):
        from omega_core import bayesian_engine as m
        self.assertTrue(callable(m.bayesian_update))
        self.assertTrue(callable(m.minimax_regret_and_kelly))
        self.assertTrue(callable(m.expected_value_of_information))

    def test_import_decision_engines(self):
        from omega_core import decision_engines as m
        self.assertTrue(callable(m.eig_select_next_test))
        self.assertTrue(callable(m.sprt_evaluate))
        self.assertTrue(callable(m.ergodic_ruin_check))
        self.assertTrue(callable(m.fermi_decompose))
        self.assertTrue(callable(m.conformal_shortlist))

    def test_import_veriharness(self):
        from omega_core import veriharness as m
        self.assertTrue(callable(m.extract_claims))
        self.assertTrue(callable(m.challenge_consensus))
        self.assertTrue(callable(m.verify_output))

    def test_legacy_duplicates_removed_from_omega_core_kept_in_legacy(self):
        for name in ("rlm_engine.py", "prm_harness.py", "context_fold.py", "skill_crystal.py"):
            self.assertFalse(os.path.exists(os.path.join(_ROOT, "omega_core", name)), name)
            self.assertTrue(os.path.exists(os.path.join(_ROOT, "legacy", "omega_core", name)), name)
        self.assertEqual(omega_arsenal.ENGINE_NAMES,
                         ["alien_space", "bayesian_engine", "decision_engines", "veriharness"])


class HealthTests(IsolatedArsenalTest):
    def test_health_all_four_engines_ok(self):
        result = omega_arsenal.health()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["healthy"], 4)
        self.assertEqual(result["total"], 4)
        self.assertEqual([e["name"] for e in result["engines"]], omega_arsenal.ENGINE_NAMES)
        for engine in result["engines"]:
            self.assertTrue(engine["ok"], engine)
            self.assertTrue(engine["detail"], engine)

    def test_health_writes_health_json_and_persists(self):
        omega_arsenal.health()
        path = os.path.join(self.shared, "arsenal", "health.json")
        self.assertTrue(os.path.exists(path))
        with open(path, encoding="utf-8") as f:
            stored = json.load(f)
        self.assertEqual(stored["healthy"], 4)
        self.assertEqual(stored["total"], 4)
        history = self.read_history()
        self.assertTrue(any(h["kind"] == "health" for h in history), history)

    def test_singularity_root_and_arsenal_dir_follow_env(self):
        self.assertEqual(omega_arsenal.singularity_root(), self.shared)
        self.assertEqual(omega_arsenal.arsenal_dir(), os.path.join(self.shared, "arsenal"))


class AlienTests(IsolatedArsenalTest):
    GOAL = "turn 2000 GEL into 10000 GEL in 60 days from Georgia"

    def test_alien_offline_structure(self):
        result = omega_arsenal.alien(self.GOAL, offline=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["goal"], self.GOAL)
        self.assertEqual(result["mode"], "offline")
        self.assertGreaterEqual(len(result["banned_consensus"]), 3)
        self.assertTrue(result["survivors"])
        self.assertTrue(result["kill_log"])

    def test_alien_offline_exactly_four_orthogonal_axes(self):
        result = omega_arsenal.alien("make my android kernel benchmark faster", offline=True)
        self.assertEqual(len(result["axes"]), 4)
        names = [a["axis"] for a in result["axes"]]
        self.assertEqual(len(set(names)), 4, names)
        for ax in result["axes"]:
            self.assertTrue(ax["angle"], ax)
            self.assertTrue(ax["query_en"], ax)

    def test_alien_gel_goal_bans_consensus_defaults(self):
        result = omega_arsenal.alien(self.GOAL, offline=True)
        banned_blob = " ".join(result["banned_consensus"]).lower()
        self.assertIn("upwork", banned_blob)
        self.assertTrue(result["hidden_defaults"])

    def test_alien_survivors_killlog_and_tail_winner(self):
        result = omega_arsenal.alien(self.GOAL, offline=True)
        winner = result["alien_space_winner"]
        self.assertLessEqual(float(winner["prior_p"]), 0.15)
        for survivor in result["survivors"]:
            self.assertTrue(survivor["move"], survivor)
            self.assertTrue(survivor["first_48h_test"], survivor)
        for killed in result["kill_log"]:
            self.assertTrue(killed["option"], killed)
            self.assertTrue(killed["why_killed"], killed)
        self.assertEqual(result["first_48h_test"], result["survivors"][0]["first_48h_test"])
        self.assertEqual(result["falsification_test"], result["first_48h_test"])

    def test_alien_history_and_last_runs_persistence(self):
        omega_arsenal.alien(self.GOAL, offline=True)
        history = self.read_history()
        alien_records = [h for h in history if h["kind"] == "alien"]
        self.assertEqual(len(alien_records), 1)
        self.assertEqual(alien_records[0]["result"]["goal"], self.GOAL)
        last_runs = self.read_last_runs()
        self.assertEqual(last_runs["runs"]["alien"]["result"]["goal"], self.GOAL)
        self.assertEqual(len(last_runs["runs"]["alien"]["result"]["axes"]), 4)

    def test_alien_offline_is_deterministic(self):
        first = omega_arsenal.alien("grow revenue from Georgia", offline=True)
        second = omega_arsenal.alien("grow revenue from Georgia", offline=True)
        self.assertEqual(first["axes"], second["axes"])
        self.assertEqual(first["banned_consensus"], second["banned_consensus"])
        self.assertEqual(first["alien_space_winner"], second["alien_space_winner"])

    def test_alien_empty_goal_rejected(self):
        result = omega_arsenal.alien("  ", offline=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "goal_required")


class BayesTests(IsolatedArsenalTest):
    def test_bayes_topic_only_quick_mode(self):
        result = omega_arsenal.bayes("should I ship the prototype this week")
        self.assertTrue(result["ok"], result)
        self.assertIn("H_other", result["posteriors"])
        self.assertGreater(float(result["H_other_posterior"]), 0.0)
        self.assertAlmostEqual(sum(result["posteriors"].values()), 1.0, places=6)
        self.assertEqual(len(result["hypotheses"]), 4)  # 3 defaults + H_other tail
        self.assertIn(result["top_hypothesis"], result["posteriors"])

    def test_bayes_explicit_priors_and_evidence_update(self):
        result = omega_arsenal.bayes(
            "which route works",
            priors=[{"id": "H1", "label": "route a", "prior": 0.6},
                    {"id": "H2", "label": "route b", "prior": 0.4}],
            evidence=[{"evidence": "strong primary signal", "likelihoods": {"H1": 0.9, "H2": 0.1}}],
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["top_hypothesis"], "H1")
        self.assertGreater(result["posteriors"]["H1"], result["priors"]["H1"])
        self.assertAlmostEqual(sum(result["posteriors"].values()), 1.0, places=6)
        self.assertGreater(result["bits_reduced"], 0.0)

    def test_bayes_minimax_regret_and_kelly_sizing(self):
        result = omega_arsenal.bayes(
            "bet sizing",
            options={
                "options": ["safe", "risky"],
                "states": ["good", "bad"],
                "state_probs": {"good": 0.6, "bad": 0.4},
                "payoff_matrix": {"safe": {"good": 10, "bad": 10}, "risky": {"good": 100, "bad": -50}},
                "bankroll": 1000,
                "kelly_fraction": 0.25,
            },
        )
        self.assertTrue(result["ok"], result)
        minimax = result["minimax"]
        self.assertTrue(minimax["ok"], minimax)
        self.assertEqual(minimax["ev_winner"], "risky")
        self.assertAlmostEqual(float(minimax["kelly"]["risky"]["kelly_fraction"]), 0.10, places=9)
        self.assertAlmostEqual(float(minimax["kelly"]["risky"]["kelly_stake"]), 100.0, places=6)

    def test_bayes_ruin_floor_veto_via_options(self):
        result = omega_arsenal.bayes(
            "protect principal",
            options={
                "options": ["safe", "risky", "mid"],
                "states": ["good", "bad"],
                "state_probs": {"good": 0.5, "bad": 0.5},
                "payoff_matrix": {
                    "safe": {"good": 10, "bad": 10},
                    "risky": {"good": 100, "bad": -50},
                    "mid": {"good": 40, "bad": 0},
                },
                "bankroll": 40,
                "ruin_floor": 30,
            },
        )
        self.assertTrue(result["ok"], result)
        self.assertIn("risky", result["minimax"]["vetoed_options"])
        self.assertNotEqual(result["minimax"]["ev_winner"], "risky")


class DecideTests(IsolatedArsenalTest):
    def test_decide_eig_default_and_explicit(self):
        default = omega_arsenal.decide("eig")
        self.assertTrue(default["ok"], default)
        self.assertEqual(default["best_test"], "informative")
        explicit = omega_arsenal.decide("eig", payload={
            "priors": {"H1": 0.5, "H2": 0.5},
            "tests": [{"name": "only", "cost": 2.0,
                       "likelihoods": {"pos": {"H1": 0.95, "H2": 0.05}, "neg": {"H1": 0.05, "H2": 0.95}}}],
        })
        self.assertTrue(explicit["ok"], explicit)
        self.assertEqual(explicit["best_test"], "only")
        self.assertGreater(explicit["ranked_tests"][0]["eig_bits"], 0.5)

    def test_decide_sprt_rejects_h0(self):
        result = omega_arsenal.decide("sprt", payload={"llrs": [0.9, 0.9, 0.9, 0.9]})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["decision"], "reject_H0")
        self.assertIsNotNone(result["stopped_at_step"])

    def test_decide_ergodicity_trap(self):
        result = omega_arsenal.decide("ergodicity", payload={
            "outcomes": [{"prob": 0.9, "return_mult": 0.2}, {"prob": 0.1, "return_mult": -0.9}],
            "stake_fraction": 1.0, "current_capital": 2500.0, "ruin_floor": 0.0,
        })
        self.assertTrue(result["ok"], result)
        self.assertGreater(result["ensemble_ev_pct"], 0.0)
        self.assertLess(result["time_average_growth_pct"], 0.0)
        self.assertTrue(result["ergodic_trap"])
        self.assertEqual(result["verdict"], "REJECT_ERGODIC_TRAP")

    def test_decide_conformal_default(self):
        result = omega_arsenal.decide("conformal")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["shortlist"], ["A"])

    def test_decide_fermi_explicit_math(self):
        # sqrt(4*9)=6 and sqrt(2*8)=4 -> mid 24, low 8, high 72
        result = omega_arsenal.decide("fermi", payload={
            "factors": [{"low": 4, "high": 9}, {"low": 2, "high": 8}],
        })
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(result["low"], 8.0, places=6)
        self.assertAlmostEqual(result["mid"], 24.0, places=6)
        self.assertAlmostEqual(result["high"], 72.0, places=6)

    def test_decide_unknown_mode_rejected(self):
        result = omega_arsenal.decide("nope")
        self.assertFalse(result["ok"])
        self.assertIn("unknown_mode", result["error"])


class VerifyTests(IsolatedArsenalTest):
    def test_verify_extracts_and_challenges_claims(self):
        result = omega_arsenal.verify(
            "Fixed omega_core/non_consensus_v2.py and all 42 tests pass with 100% guarantee"
        )
        self.assertTrue(result["ok"], result)
        kinds = {c["kind"] for c in result["claims"]}
        self.assertIn("numeric", kinds)
        self.assertIn("file_path", kinds)
        self.assertGreaterEqual(result["claim_count"], 3)
        self.assertGreaterEqual(result["challenge_count"], 1)
        self.assertFalse(result["has_evidence"])
        self.assertTrue(any(c["severity"] == "high" for c in result["challenges"]), result["challenges"])

    def test_verify_detects_quoted_evidence(self):
        result = omega_arsenal.verify(
            "Claim: 42 tests pass. Evidence: ran `python3 -m unittest tests.test_omega_arsenal -v`, "
            "exit code 0, rc=0 in test output"
        )
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["has_evidence"])

    def test_legacy_rlm_fold_crystal_doors_removed(self):
        self.assertFalse(hasattr(omega_arsenal, "rlm"))
        self.assertFalse(hasattr(omega_arsenal, "fold"))
        self.assertFalse(hasattr(omega_arsenal, "crystal"))
        proc = subprocess.run(
            [sys.executable, os.path.join(_EXO, "omega_arsenal.py"), "rlm",
             "--path", self.iso, "--query", "needle"],
            capture_output=True, text=True, timeout=60, cwd=_ROOT)
        self.assertNotEqual(proc.returncode, 0)

class StatusAndCliTests(IsolatedArsenalTest):
    def test_status_contract_before_any_run(self):
        result = omega_arsenal.status()
        self.assertTrue(result["ok"])
        self.assertEqual(result["history_count"], 0)
        self.assertEqual(result["last_10"], [])
        self.assertEqual(result["health"]["healthy"], 0)
        self.assertEqual(result["health_source"], "missing")

    def test_status_contract_and_fast_after_runs(self):
        omega_arsenal.health()
        omega_arsenal.alien("grow revenue", offline=True)
        best = min(
            (lambda t0: (omega_arsenal.status(), time.perf_counter() - t0)[1])(time.perf_counter())
            for _ in range(5)
        )
        self.assertLess(best, 0.08, f"status() best-of-5 took {best:.4f}s")
        result = omega_arsenal.status()
        self.assertEqual(result["health"]["healthy"], 4)
        self.assertEqual(result["health_source"], "file")
        self.assertGreaterEqual(result["history_count"], 2)
        self.assertEqual(len(result["last_10"]), result["history_count"])
        self.assertIn("alien", result["last_runs"])
        self.assertIn("health", result["last_runs"])

    def test_cli_health_roundtrip(self):
        result = _cli("health")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["healthy"], 4)
        self.assertEqual(result["total"], 4)

    def test_cli_alien_offline_roundtrip(self):
        result = _cli("alien", "--goal", "turn 2000 GEL into 10000 GEL", "--offline")
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["axes"]), 4)
        self.assertTrue(result["survivors"])
        history = self.read_history()
        self.assertTrue(any(h["kind"] == "alien" for h in history), history)

    def test_cli_bayes_topic_only_roundtrip(self):
        result = _cli("bayes", "--topic", "quick phone tap topic")
        self.assertTrue(result["ok"], result)
        self.assertIn("H_other", result["posteriors"])

    def test_cli_decide_roundtrips(self):
        eig = _cli("decide", "--mode", "eig")
        self.assertTrue(eig["ok"], eig)
        fermi = _cli("decide", "--mode", "fermi", "--payload",
                     json.dumps({"factors": [{"low": 4, "high": 9}, {"low": 2, "high": 8}]}))
        self.assertTrue(fermi["ok"], fermi)
        self.assertAlmostEqual(fermi["mid"], 24.0, places=6)

    def test_cli_verify_status_roundtrip(self):
        verified = _cli("verify", "--text", "Fixed omega_core/non_consensus_v2.py and all 42 tests pass")
        self.assertTrue(verified["ok"], verified)
        self.assertGreaterEqual(verified["claim_count"], 1)
        status = _cli("status")
        self.assertTrue(status["ok"], status)
        self.assertGreaterEqual(status["history_count"], 1)

    def test_cli_apex_offline_roundtrip(self):
        result = _cli("apex", "--goal", "turn 2000 GEL into 10000 GEL", "--offline")
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["axes"]), 4)
        self.assertIn("H_other", result["posteriors"])
        self.assertTrue(any(h["kind"] == "apex" for h in self.read_history()))

    def test_omega_cli_nc_bayes_arsenal_roundtrips(self):
        nc = _omega_cli("nc", "--offline", "turn", "2000", "GEL", "into", "10000", "GEL")
        self.assertTrue(nc["ok"], nc)
        self.assertEqual(len(nc["axes"]), 4)
        bayes = _omega_cli("bayes", "--topic", "quick omega topic")
        self.assertTrue(bayes["ok"], bayes)
        self.assertIn("H_other", bayes["posteriors"])
        arsenal = _omega_cli("arsenal", "status")
        self.assertTrue(arsenal["ok"], arsenal)
        self.assertGreaterEqual(arsenal["history_count"], 2)
        health = _omega_cli("arsenal", "health")
        self.assertEqual(health["healthy"], 4)

    def test_copied_to_shared_exocortex_still_runs_health(self):
        # Simulate the omega_shared/exocortex copy: derived repo root has no
        # omega_core there, so the ~/projects/Absolute-max sys.path fallback must fire.
        copied_dir = os.path.join(self.iso, "omega_shared", "exocortex")
        os.makedirs(copied_dir, exist_ok=True)
        copied = os.path.join(copied_dir, "omega_arsenal.py")
        shutil.copyfile(os.path.join(_EXO, "omega_arsenal.py"), copied)
        env = dict(os.environ)
        env["OMEGA_SHARED_ROOT"] = os.path.join(self.iso, "omega_shared")
        proc = subprocess.run(
            [sys.executable, copied, "health"],
            capture_output=True, text=True, timeout=60, cwd=self.iso, env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-1000:])
        result = json.loads(proc.stdout)
        self.assertEqual(result["healthy"], 4)
        self.assertEqual(result["root"], os.path.join(self.iso, "omega_shared"))

    def test_singularity_hub_status_includes_arsenal(self):
        self.assertEqual(singularity_hub.get_status()["arsenal"]["history_count"], 0)  # fresh root
        omega_arsenal.health()
        omega_arsenal.alien("grow revenue", offline=True)
        snap = singularity_hub.get_status()
        self.assertIn("arsenal", snap)
        self.assertGreaterEqual(snap["arsenal"]["history_count"], 2)
        self.assertEqual(snap["arsenal"]["healthy"], 4)
        self.assertEqual(snap["arsenal"]["total"], 4)
        self.assertTrue(snap["arsenal"]["ok"])
        brief = singularity_hub.morning_brief()
        self.assertEqual(brief["summary"]["arsenal_healthy"], 4)


if __name__ == "__main__":
    unittest.main()
