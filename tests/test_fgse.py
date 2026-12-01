"""Tests for FGSE — Falsification-Gated Self-Evolution (arXiv:2611.14326)."""
import unittest
import tempfile

from omega_core.fgse import (
    Hypothesis,
    ProbeResult,
    FGSEDecision,
    FGSEGate,
    DEFAULT_ETA,
    DEFAULT_DELTA,
    DEFAULT_BETA,
    fgse_gate,
)
from omega_core import get_paths


class TestHypothesis(unittest.TestCase):
    def test_creation(self):
        h = Hypothesis(
            hypothesis_id="H1",
            precondition="when cache is cold",
            behavior_change="preload top-k entries",
            expected_effect="+15% hit rate",
            verifier="cache_bench",
        )
        self.assertEqual(h.hypothesis_id, "H1")
        self.assertIsNotNone(h.created_at)


class TestProbeResult(unittest.TestCase):
    def test_creation(self):
        p = ProbeResult("target_transfer", True, 0.15, "gain meets threshold")
        self.assertTrue(p.passed)
        self.assertEqual(p.score, 0.15)


class TestFGSEGate(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.gate = FGSEGate(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_commit_all_pass(self):
        h = Hypothesis("H1", "pre", "behavior", "effect", "verifier")
        decision = self.gate.evaluate(
            h,
            ProbeResult("target_transfer", True, 0.10),   # gain >= eta (0.03)
            ProbeResult("falsification", True, 0.95),     # fail_rate 0.05 <= delta (0.05)
            ProbeResult("archived_regression", True, 0.005),  # damage <= beta (0.01)
        )
        self.assertEqual(decision.decision, "commit")

    def test_reject_regression(self):
        h = Hypothesis("H2", "pre", "behavior", "effect", "verifier")
        decision = self.gate.evaluate(
            h,
            ProbeResult("target_transfer", True, 0.10),
            ProbeResult("falsification", True, 0.95),
            ProbeResult("archived_regression", True, 0.05),  # damage 0.05 > beta (0.01)
        )
        self.assertEqual(decision.decision, "reject")

    def test_refine_transfer_fail(self):
        h = Hypothesis("H3", "pre", "behavior", "effect", "verifier")
        decision = self.gate.evaluate(
            h,
            ProbeResult("target_transfer", True, 0.01),  # gain 0.01 < eta (0.03)
            ProbeResult("falsification", True, 0.95),
            ProbeResult("archived_regression", True, 0.001),
        )
        self.assertEqual(decision.decision, "refine")

    def test_refine_falsification_fail(self):
        h = Hypothesis("H4", "pre", "behavior", "effect", "verifier")
        decision = self.gate.evaluate(
            h,
            ProbeResult("target_transfer", True, 0.10),
            ProbeResult("falsification", True, 0.80),  # fail_rate 0.20 > delta (0.05)
            ProbeResult("archived_regression", True, 0.001),
        )
        self.assertEqual(decision.decision, "refine")

    def test_persist_and_retrieve(self):
        h = Hypothesis("H5", "pre", "behavior", "effect", "verifier")
        decision = self.gate.evaluate(
            h,
            ProbeResult("target_transfer", True, 0.10),
            ProbeResult("falsification", True, 0.95),
            ProbeResult("archived_regression", True, 0.001),
        )
        retrieved = self.gate.get_decision("H5")
        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved.decision, "commit")

    def test_list_decisions(self):
        h1 = Hypothesis("H6", "pre", "behavior", "effect", "verifier")
        self.gate.evaluate(
            h1,
            ProbeResult("target_transfer", True, 0.10),
            ProbeResult("falsification", True, 0.95),
            ProbeResult("archived_regression", True, 0.001),
        )
        decisions = self.gate.list_decisions()
        self.assertGreaterEqual(len(decisions), 1)


class TestFGSEConvenience(unittest.TestCase):
    def test_fgse_gate(self):
        h = Hypothesis("H7", "pre", "behavior", "effect", "verifier")
        decision = fgse_gate(
            h,
            ProbeResult("target_transfer", True, 0.10),
            ProbeResult("falsification", True, 0.95),
            ProbeResult("archived_regression", True, 0.001),
        )
        self.assertEqual(decision.decision, "commit")


if __name__ == "__main__":
    unittest.main()
