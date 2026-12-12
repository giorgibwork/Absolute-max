"""Offline unit tests for omega_core/bayesian_engine.py.

Covers exact Bayes posteriors, Cromwell clamping, auto H_other, bits
reduction, Bayes factors, the Decision-1 ``noul``-first trap, VOI/EVPI
ranking, Savage minimax regret with ruin-floor veto + Kelly sizing, and
the SQLite-WAL belief ledger with Brier-score resolution.
"""
from __future__ import annotations

import math
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from omega_core import get_paths
from omega_core import bayesian_engine
from omega_core.bayesian_engine import (
    bayesian_update,
    calibration_summary,
    expected_value_of_information,
    kl_divergence,
    minimax_regret_and_kelly,
    resolve_belief,
    shannon_entropy,
)


class TestEntropyAndKL(unittest.TestCase):
    def test_shannon_entropy_exact_bits(self) -> None:
        self.assertAlmostEqual(shannon_entropy({"a": 0.5, "b": 0.5}), 1.0, places=12)
        self.assertAlmostEqual(shannon_entropy({"a": 1.0}), 0.0, places=12)
        self.assertAlmostEqual(shannon_entropy({"a": 1.0, "b": 0.0}), 0.0, places=12)
        self.assertAlmostEqual(
            shannon_entropy({"a": 0.25, "b": 0.25, "c": 0.25, "d": 0.25}), 2.0, places=12
        )
        self.assertEqual(shannon_entropy({}), 0.0)

    def test_kl_divergence_bits(self) -> None:
        post = {"a": 0.75, "b": 0.25}
        self.assertAlmostEqual(kl_divergence(post, dict(post)), 0.0, places=12)
        self.assertAlmostEqual(
            kl_divergence({"a": 1.0, "b": 0.0}, {"a": 0.5, "b": 0.5}), 1.0, places=12
        )
        # Asymmetry: KL is not symmetric (exact values by hand).
        forward = kl_divergence({"a": 0.9, "b": 0.1}, {"a": 0.5, "b": 0.5})
        backward = kl_divergence({"a": 0.5, "b": 0.5}, {"a": 0.9, "b": 0.1})
        self.assertAlmostEqual(
            forward, 0.9 * math.log2(1.8) + 0.1 * math.log2(0.2), places=12
        )
        self.assertAlmostEqual(
            backward, 0.5 * math.log2(0.5 / 0.9) + 0.5 * math.log2(0.5 / 0.1), places=12
        )
        self.assertNotAlmostEqual(forward, backward, places=9)
        self.assertGreater(backward, forward)


class TestBayesianUpdateExact(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="omega_bayes_ut_")
        self.paths = get_paths(omega_home=self.tmp)
        self.hypotheses = [
            {"id": "H1", "label": "Hypothesis one", "prior": 0.6},
            {"id": "H2", "label": "Hypothesis two", "prior": 0.4},
        ]

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_exact_posterior_cromwell_h_other_bits_and_bayes_factor(self) -> None:
        res = bayesian_update(
            self.hypotheses,
            [{"evidence": "strong signal", "likelihoods": {"H1": 1.0, "H2": 0.0}}],
            use_decision1=False,
            damping=1.0,
            paths=self.paths,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["output_tokens"], 0)

        # H_other auto-appended at raw prior 0.08, then all priors renormalized.
        self.assertIn("H_other", res["priors"])
        self.assertIn("H_other", res["posteriors"])
        self.assertAlmostEqual(sum(res["priors"].values()), 1.0, places=12)
        self.assertAlmostEqual(sum(res["posteriors"].values()), 1.0, places=12)
        self.assertAlmostEqual(res["priors"]["H_other"], 0.08 / 1.08, places=12)

        # Cromwell's rule: likelihoods 1.0/0.0 clamp to 0.98/0.02, so beliefs
        # never collapse to exactly 0 or 1. Missing H_other defaults to 0.5.
        self.assertEqual(res["likelihoods"][0]["H1"], 0.98)
        self.assertEqual(res["likelihoods"][0]["H2"], 0.02)
        self.assertEqual(res["likelihoods"][0]["H_other"], 0.5)
        self.assertGreater(res["posteriors"]["H2"], 0.0)
        self.assertLess(res["posteriors"]["H1"], 1.0)

        # Exact posterior by hand: prior_i * clamped_likelihood_i, normalized.
        raw = {
            "H1": (0.6 / 1.08) * 0.98,
            "H2": (0.4 / 1.08) * 0.02,
            "H_other": (0.08 / 1.08) * 0.5,
        }
        total = sum(raw.values())
        for hid, expected in raw.items():
            self.assertAlmostEqual(res["posteriors"][hid], expected / total, places=12, msg=hid)

        self.assertEqual(res["top_hypothesis"], "H1")
        self.assertEqual(res["top_hypothesis"]["id"], "H1")

        expected_entropy_before = shannon_entropy(res["priors"])
        expected_entropy_after = shannon_entropy(res["posteriors"])
        self.assertAlmostEqual(res["entropy_before"], expected_entropy_before, places=12)
        self.assertAlmostEqual(res["entropy_after"], expected_entropy_after, places=12)
        self.assertAlmostEqual(
            res["bits_reduced"], expected_entropy_before - expected_entropy_after, places=12
        )
        self.assertGreater(res["bits_reduced"], 0.0)
        self.assertAlmostEqual(res["kl_bits"], kl_divergence(res["posteriors"], res["priors"]), places=12)

        # Bayes factor top-vs-second overall: second by posterior is H_other
        # (likelihood 0.5), so BF = (post_H1/post_other)/(prior_H1/prior_other)
        # = likelihood ratio 0.98/0.5 = 1.96.
        ranked = sorted(res["posteriors"], key=lambda h: res["posteriors"][h], reverse=True)
        self.assertEqual(ranked[:2], ["H1", "H_other"])
        expected_bf = (res["posteriors"]["H1"] / res["posteriors"]["H_other"]) / (
            res["priors"]["H1"] / res["priors"]["H_other"]
        )
        self.assertAlmostEqual(res["bayes_factor_1v2"], expected_bf, places=9)
        self.assertAlmostEqual(res["bayes_factor_1v2"], 1.96, places=9)
        self.assertAlmostEqual(res["bayes_factor_top_vs_second"], 1.96, places=9)
        # Named-pair Bayes factor H1-vs-H2 is the clamped likelihood ratio 49.
        named_bf = (res["posteriors"]["H1"] / res["posteriors"]["H2"]) / (
            res["priors"]["H1"] / res["priors"]["H2"]
        )
        self.assertAlmostEqual(named_bf, 49.0, places=9)

    def test_damping_zero_leaves_priors_unchanged(self) -> None:
        res = bayesian_update(
            self.hypotheses,
            [{"likelihoods": {"H1": 0.98, "H2": 0.02, "H_other": 0.02}}],
            use_decision1=False,
            damping=0.0,
            paths=self.paths,
        )
        self.assertTrue(res["ok"])
        for hid, prior in res["priors"].items():
            self.assertAlmostEqual(res["posteriors"][hid], prior, places=12, msg=hid)
        self.assertAlmostEqual(res["bits_reduced"], 0.0, places=12)

    def test_neutral_string_evidence_without_decision1_is_noop(self) -> None:
        res = bayesian_update(
            self.hypotheses,
            ["smoke observed"],
            use_decision1=False,
            damping=1.0,
            paths=self.paths,
        )
        self.assertTrue(res["ok"])
        for hid, prior in res["priors"].items():
            self.assertAlmostEqual(res["posteriors"][hid], prior, places=12, msg=hid)

    def test_empty_hypotheses_fails_closed(self) -> None:
        res = bayesian_update([], ["anything"], use_decision1=False, paths=self.paths)
        self.assertFalse(res["ok"])
        self.assertEqual(res["posteriors"], {})

    def test_no_bare_silent_except_in_source(self) -> None:
        src_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "omega_core",
            "bayesian_engine.py",
        )
        with open(src_path, encoding="utf-8") as f:
            src = f.read()
        bare = "except Exception:" + " pass"
        self.assertNotIn(bare, src)
        self.assertIn("swallow(", src)


class TestDecision1NoulTrap(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="omega_bayes_dec_")
        self.paths = get_paths(omega_home=self.tmp)
        self._orig_home = os.environ.pop("OMEGA_HOME", None)
        self.calls: list[dict] = []

    def tearDown(self) -> None:
        if self._orig_home is None:
            os.environ.pop("OMEGA_HOME", None)
        else:
            os.environ["OMEGA_HOME"] = self._orig_home
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fake_decide(self, input_text, questions, paths=None):
        self.calls.append({"input": input_text, "questions": dict(questions)})
        answers = {}
        for key, q in questions.items():
            instr = q.get("instructions", "")
            if "H_good" in instr:
                # noul says likely; confidence disagrees on purpose.
                answers[key] = {"noul": 0.90, "confidence": 0.01}
            elif "H_bad" in instr:
                # THE TRAP: noul=0.05 but confidence=0.99. noul must win.
                answers[key] = {"noul": 0.05, "confidence": 0.99}
            else:
                answers[key] = {"noul": 0.5, "confidence": 0.99}
        return {"ok": True, "answers": answers}

    def _run_trap(self) -> dict:
        hypotheses = [
            {"id": "H_good", "label": "H_good", "prior": 0.5},
            {"id": "H_bad", "label": "H_bad", "prior": 0.5},
        ]
        return bayesian_update(
            hypotheses,
            ["smoke observed"],
            use_decision1=True,
            damping=1.0,
            topic="fire?",
            paths=self.paths,
        )

    def test_noul_first_via_bayesian_engine_patch(self) -> None:
        with mock.patch.object(bayesian_engine, "decide", self._fake_decide):
            res = self._run_trap()
        self.assertTrue(res["ok"])
        self.assertEqual(len(self.calls), 1, "exactly one batched Decision-1 pass")
        self.assertEqual(res["output_tokens"], 0)
        # If confidence (0.99) had won over noul (0.05), H_bad would dominate.
        self.assertEqual(res["top_hypothesis"], "H_good")
        self.assertGreater(res["posteriors"]["H_good"], res["posteriors"]["H_bad"])
        # Prompt phrasing is part of the contract.
        all_instr = " ".join(q["instructions"] for q in self.calls[0]["questions"].values())
        self.assertIn("If hypothesis [", all_instr)
        self.assertIn("were true, how likely would we be to observe evidence [", all_instr)
        self.assertIn("smoke observed", all_instr)

    def test_noul_first_via_decisions_module_patch(self) -> None:
        with mock.patch("omega_core.decisions.decide", self._fake_decide):
            res = self._run_trap()
        self.assertTrue(res["ok"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(res["top_hypothesis"], "H_good")
        self.assertGreater(res["posteriors"]["H_good"], res["posteriors"]["H_bad"])

    def test_decide_skipped_when_omega_home_set(self) -> None:
        # Contract: with OMEGA_HOME set (isolated/test home) Decision-1 is
        # never consulted, even when use_decision1=True.
        calls = []

        def counting_fake(*_args, **_kwargs):
            calls.append(1)
            return {"ok": True, "answers": {}}

        with mock.patch.dict(os.environ, {"OMEGA_HOME": self.tmp}):
            with mock.patch.object(bayesian_engine, "decide", counting_fake):
                res = bayesian_update(
                    [
                        {"id": "H_good", "label": "H_good", "prior": 0.5},
                        {"id": "H_bad", "label": "H_bad", "prior": 0.5},
                    ],
                    ["smoke observed"],
                    use_decision1=True,
                    damping=1.0,
                    paths=self.paths,
                )
        self.assertTrue(res["ok"])
        self.assertEqual(calls, [])
        for hid, prior in res["priors"].items():
            self.assertAlmostEqual(res["posteriors"][hid], prior, places=12, msg=hid)

    def test_decide_not_called_when_disabled(self) -> None:
        def boom(*_args, **_kwargs):  # pragma: no cover - must never run
            raise AssertionError("decide must not be called")

        with mock.patch.object(bayesian_engine, "decide", boom):
            res = bayesian_update(
                [
                    {"id": "H_good", "label": "H_good", "prior": 0.5},
                    {"id": "H_bad", "label": "H_bad", "prior": 0.5},
                ],
                ["smoke observed"],
                use_decision1=False,
                damping=1.0,
                paths=self.paths,
            )
        self.assertTrue(res["ok"])
        self.assertAlmostEqual(res["posteriors"]["H_good"], res["posteriors"]["H_bad"], places=12)


class TestValueOfInformation(unittest.TestCase):
    def test_evpi_and_cheapest_high_voi_ranking(self) -> None:
        hypotheses = [
            {"id": "H1", "label": "H1", "prior": 0.5},
            {"id": "H2", "label": "H2", "prior": 0.5},
        ]
        actions = [
            {"id": "bet_H1", "payoffs": {"H1": 100.0, "H2": 0.0}},
            {"id": "bet_H2", "payoffs": {"H1": 0.0, "H2": 100.0}},
        ]
        tests = [
            {"id": "expensive_perfect", "label": "Perfect, slow", "target_h": "H1",
             "sensitivity": 1.0, "specificity": 1.0, "cost_mins": 100.0},
            {"id": "weak", "label": "Weak, same cost as cheap", "target_h": "H1",
             "sensitivity": 0.6, "specificity": 0.6, "cost_mins": 10.0},
            {"id": "cheap_perfect", "label": "Perfect, cheap", "target_h": "H1",
             "sensitivity": 1.0, "specificity": 1.0, "cost_mins": 10.0},
        ]
        res = expected_value_of_information(hypotheses, actions, tests)
        self.assertTrue(res["ok"])
        self.assertAlmostEqual(res["baseline_ev"], 50.0, places=12)
        self.assertAlmostEqual(res["evpi"], 50.0, places=12)
        self.assertLessEqual(res["evpi"] + 1e-9, 50.0 + 1e-9)

        ranked_ids = [t["id"] for t in res["ranked_tests"]]
        self.assertEqual(ranked_ids[0], "cheap_perfect")
        self.assertEqual(res["best_test"], "cheap_perfect")
        self.assertEqual(res["best_test"]["id"], "cheap_perfect")
        self.assertEqual(res["best_test_id"], "cheap_perfect")

        by_id = {t["id"]: t for t in res["ranked_tests"]}
        self.assertAlmostEqual(by_id["cheap_perfect"]["voi"], 50.0, places=9)
        self.assertAlmostEqual(by_id["cheap_perfect"]["voi_per_min"], 5.0, places=9)
        self.assertAlmostEqual(by_id["expensive_perfect"]["voi"], 50.0, places=9)
        self.assertAlmostEqual(by_id["expensive_perfect"]["voi_per_min"], 0.5, places=9)
        # Weak test: posterior 0.6 either way => post-test EV 60 => VOI 10.
        self.assertAlmostEqual(by_id["weak"]["voi"], 10.0, places=9)
        self.assertAlmostEqual(by_id["weak"]["voi_per_min"], 1.0, places=9)

        per_min = [t["voi_per_min"] for t in res["ranked_tests"]]
        self.assertEqual(per_min, sorted(per_min, reverse=True))

    def test_no_tests_best_is_none(self) -> None:
        res = expected_value_of_information(
            [{"id": "H1", "prior": 1.0}],
            [{"id": "a", "payoffs": {"H1": 5.0}}],
            [],
        )
        self.assertTrue(res["ok"])
        self.assertIsNone(res["best_test"])
        self.assertEqual(res["ranked_tests"], [])
        self.assertAlmostEqual(res["baseline_ev"], 5.0, places=12)
        self.assertAlmostEqual(res["evpi"], 0.0, places=12)


class TestMinimaxRegretKellyRuinFloor(unittest.TestCase):
    def test_savage_regret_and_hard_ruin_floor_veto(self) -> None:
        options = ["safe", "risky", "mid"]
        states = ["good", "bad"]
        probs = {"good": 0.5, "bad": 0.5}
        payoffs = {
            "safe": {"good": 10.0, "bad": 10.0},
            "risky": {"good": 100.0, "bad": -50.0},
            "mid": {"good": 40.0, "bad": 0.0},
        }
        # Without a ruin floor: risky has top EV (25) and ties minimax regret.
        unguarded = minimax_regret_and_kelly(options, states, probs, payoffs)
        self.assertTrue(unguarded["ok"])
        self.assertEqual(unguarded["ev_winner"], "risky")
        table = {row["option"]: row for row in unguarded["table"]}
        self.assertAlmostEqual(table["safe"]["ev"], 10.0, places=12)
        self.assertAlmostEqual(table["risky"]["ev"], 25.0, places=12)
        self.assertAlmostEqual(table["mid"]["ev"], 20.0, places=12)
        # Best per state: good=100 (risky), bad=10 (safe).
        self.assertAlmostEqual(table["safe"]["regret"]["good"], 90.0, places=12)
        self.assertAlmostEqual(table["safe"]["regret"]["bad"], 0.0, places=12)
        self.assertAlmostEqual(table["safe"]["max_regret"], 90.0, places=12)
        self.assertAlmostEqual(table["risky"]["regret"]["bad"], 60.0, places=12)
        self.assertAlmostEqual(table["risky"]["max_regret"], 60.0, places=12)
        self.assertAlmostEqual(table["mid"]["max_regret"], 60.0, places=12)
        self.assertAlmostEqual(table["risky"]["worst_case_payoff"], -50.0, places=12)
        self.assertEqual(unguarded["vetoed_options"], [])

        # Ring-fenced principal: bankroll 40, ruin floor 30. Risky worst case
        # -50 would leave -10 < 30, so it is hard-vetoed out of BOTH winner slots.
        guarded = minimax_regret_and_kelly(
            options, states, probs, payoffs, bankroll=40.0, ruin_floor=30.0
        )
        self.assertTrue(guarded["ok"])
        self.assertIn("risky", guarded["vetoed_options"])
        self.assertEqual(guarded["vetoed_options"], ["risky"])
        self.assertEqual(guarded["vetoed_options"][0]["option"], "risky")
        self.assertEqual(guarded["vetoed_options"][0]["veto_reason"], "RUIN_FLOOR_BREACH")
        gtable = {row["option"]: row for row in guarded["table"]}
        self.assertTrue(gtable["risky"]["vetoed"])
        self.assertEqual(gtable["risky"]["veto_reason"], "RUIN_FLOOR_BREACH")
        self.assertFalse(gtable["safe"]["vetoed"])
        self.assertFalse(gtable["mid"]["vetoed"])
        # Winners must protect the principal: mid (EV 20) beats safe (EV 10),
        # and mid's max regret (60) beats safe's (90).
        self.assertEqual(guarded["ev_winner"], "mid")
        self.assertEqual(guarded["minimax_regret_winner"], "mid")
        self.assertNotEqual(guarded["ev_winner"], "risky")
        self.assertNotEqual(guarded["minimax_regret_winner"], "risky")

    def test_fractional_kelly_binary_bet(self) -> None:
        res = minimax_regret_and_kelly(
            ["bet", "pass"],
            ["win", "lose"],
            {"win": 0.6, "lose": 0.4},
            {
                "bet": {"win": 100.0, "lose": -50.0},
                "pass": {"win": 0.0, "lose": 0.0},
            },
            bankroll=1000.0,
            kelly_fraction=0.25,
        )
        self.assertTrue(res["ok"])
        table = {row["option"]: row for row in res["table"]}
        # b = 100/50 = 2, p = 0.6 => f* = (2*0.6 - 0.4)/2 = 0.4; quarter => 0.10.
        self.assertAlmostEqual(table["bet"]["kelly_full_fraction"], 0.4, places=12)
        self.assertAlmostEqual(table["bet"]["kelly_fraction"], 0.10, places=12)
        self.assertAlmostEqual(table["bet"]["kelly_stake"], 100.0, places=9)
        self.assertAlmostEqual(table["pass"]["kelly_fraction"], 0.0, places=12)
        self.assertAlmostEqual(table["pass"]["kelly_stake"], 0.0, places=12)
        self.assertEqual(res["ev_winner"], "bet")

    def test_kelly_never_negative_on_losing_bet(self) -> None:
        res = minimax_regret_and_kelly(
            ["bet"],
            ["win", "lose"],
            {"win": 0.3, "lose": 0.7},
            {"bet": {"win": 100.0, "lose": -100.0}},
            bankroll=500.0,
            kelly_fraction=0.25,
        )
        row = res["table"][0]
        self.assertAlmostEqual(row["kelly_full_fraction"], 0.0, places=12)
        self.assertAlmostEqual(row["kelly_stake"], 0.0, places=12)


class TestBeliefLedgerAndBrier(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="omega_bayes_db_")
        self.paths = get_paths(omega_home=self.tmp)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _record_one(self, topic: str = "topic-a") -> dict:
        return bayesian_update(
            [
                {"id": "H1", "label": "One", "prior": 0.6},
                {"id": "H2", "label": "Two", "prior": 0.4},
            ],
            [{"likelihoods": {"H1": 0.9, "H2": 0.1, "H_other": 0.5}}],
            use_decision1=False,
            damping=1.0,
            topic=topic,
            paths=self.paths,
            record=True,
        )

    def test_sqlite_wal_recording_and_brier_resolution(self) -> None:
        res = self._record_one()
        self.assertTrue(res["ok"])
        self.assertTrue(res["belief_id"])
        self.assertTrue(res["recorded"])

        db_path = os.path.join(self.paths.state_dir, "bayes_beliefs.db")
        self.assertTrue(os.path.isfile(db_path), db_path)

        con = sqlite3.connect(db_path)
        try:
            mode = con.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")
            cols = [r[1] for r in con.execute("PRAGMA table_info(beliefs)").fetchall()]
            self.assertEqual(
                cols,
                [
                    "belief_id", "topic", "hypotheses_json", "posteriors_json",
                    "outcome", "brier_score", "created_at", "resolved_at",
                ],
            )
            row = con.execute(
                "SELECT topic, outcome, brier_score, resolved_at FROM beliefs"
                " WHERE belief_id = ?",
                (res["belief_id"],),
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[0], "topic-a")
            self.assertEqual(row[1], "")
            self.assertIsNone(row[2])
            self.assertIsNone(row[3])
        finally:
            con.close()

        # Nothing resolved yet.
        summary0 = calibration_summary(paths=self.paths)
        self.assertTrue(summary0["ok"])
        self.assertEqual(summary0["resolved_count"], 0)
        self.assertAlmostEqual(summary0["mean_brier_score"], 0.0, places=12)

        posteriors = res["posteriors"]
        resolved = resolve_belief(res["belief_id"], "H1", paths=self.paths)
        self.assertTrue(resolved["ok"], resolved)
        expected_brier = sum(
            (prob - (1.0 if hid == "H1" else 0.0)) ** 2
            for hid, prob in posteriors.items()
        )
        self.assertAlmostEqual(resolved["brier_score"], expected_brier, places=12)
        self.assertGreaterEqual(resolved["brier_score"], 0.0)
        self.assertLessEqual(resolved["brier_score"], 2.0)

        summary = calibration_summary(paths=self.paths)
        self.assertEqual(summary["resolved_count"], 1)
        self.assertAlmostEqual(summary["mean_brier_score"], expected_brier, places=12)

        # A perfectly confident correct belief would score 0; a second
        # resolved belief moves the mean to the average of both Briers.
        res2 = self._record_one(topic="topic-b")
        resolved2 = resolve_belief(res2["belief_id"], "H2", paths=self.paths)
        self.assertTrue(resolved2["ok"], resolved2)
        expected_brier2 = sum(
            (prob - (1.0 if hid == "H2" else 0.0)) ** 2
            for hid, prob in res2["posteriors"].items()
        )
        self.assertAlmostEqual(resolved2["brier_score"], expected_brier2, places=12)
        summary2 = calibration_summary(paths=self.paths)
        self.assertEqual(summary2["resolved_count"], 2)
        self.assertAlmostEqual(
            summary2["mean_brier_score"],
            (expected_brier + expected_brier2) / 2.0,
            places=12,
        )
        self.assertFalse(math.isnan(summary2["mean_brier_score"]))

    def test_resolve_unknown_belief_fails_closed(self) -> None:
        res = resolve_belief("belief_does_not_exist", "H1", paths=self.paths)
        self.assertFalse(res["ok"])
        self.assertIsNone(res["brier_score"])

    def test_unrecorded_update_returns_no_belief_id(self) -> None:
        res = bayesian_update(
            [{"id": "H1", "label": "One", "prior": 1.0}],
            [{"likelihoods": {"H1": 0.9}}],
            use_decision1=False,
            paths=self.paths,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["belief_id"], "")
        self.assertFalse(res["recorded"])
        summary = calibration_summary(paths=self.paths)
        self.assertEqual(summary["resolved_count"], 0)


if __name__ == "__main__":
    unittest.main()
