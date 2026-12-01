"""Tests for HEAMS — Holistic Evaluation of Agent Memory Systems (arXiv:2611.20144)."""
import unittest

from omega_core.heams import HEAMSEvaluator, heams_evaluate, HEAMSEvaluation


class TestHEAMSEvaluator(unittest.TestCase):
    def setUp(self):
        self.evaluator = HEAMSEvaluator()

    def test_all_dimensions_measured(self):
        ev = self.evaluator.evaluate(
            memory_system_id="MS-1",
            recall_rate=0.95,
            latency_ms=50.0,
            storage_kb=500.0,
            poisoning_resistant=True,
            disclosure_controlled=True,
            user_can_inspect=True,
            user_can_correct=True,
            user_can_delete=True,
            retention_honored=True,
        )
        self.assertEqual(len(ev.dimensions), 5)
        dims = {d.dimension: d.score for d in ev.dimensions}
        self.assertEqual(dims["performance"], 0.95)
        self.assertEqual(dims["security"], 1.0)
        self.assertEqual(dims["privacy"], 1.0)
        self.assertEqual(dims["sovereignty"], 1.0)

    def test_missing_values_fail_closed(self):
        ev = self.evaluator.evaluate(memory_system_id="MS-2")
        dims = {d.dimension: d.score for d in ev.dimensions}
        self.assertEqual(dims["performance"], 0.0)
        self.assertEqual(dims["security"], 0.0)
        self.assertIn("not measured", ev.overall_notice.lower())

    def test_no_aggregation(self):
        """HEAMS does not aggregate — each dimension reported separately."""
        ev = self.evaluator.evaluate(
            memory_system_id="MS-3",
            recall_rate=1.0,  # great performance
            poisoning_resistant=False,  # bad security
        )
        dims = {d.dimension: d.score for d in ev.dimensions}
        self.assertEqual(dims["performance"], 1.0)
        self.assertEqual(dims["security"], 0.0)
        # Should NOT have an overall aggregated score
        self.assertNotIn("overall_score", ev.to_dict())

    def test_poisoning_unmeasured_high_risk(self):
        ev = self.evaluator.evaluate(
            memory_system_id="MS-4",
            recall_rate=0.9,
        )
        sec = ev.dimension_score("security")
        self.assertEqual(sec, 0.0)
        self.assertIn("high risk", ev.overall_notice.lower())

    def test_sovereignty_partial(self):
        ev = self.evaluator.evaluate(
            memory_system_id="MS-5",
            user_can_inspect=True,
            user_can_correct=False,
            user_can_delete=True,
            retention_honored=False,
        )
        sov = ev.dimension_score("sovereignty")
        self.assertEqual(sov, 0.5)  # 2/4


class TestHEAMSConvenience(unittest.TestCase):
    def test_heams_evaluate(self):
        ev = heams_evaluate(
            memory_system_id="MS-C",
            recall_rate=0.8,
            poisoning_resistant=True,
        )
        self.assertIsInstance(ev, HEAMSEvaluation)
        self.assertEqual(ev.memory_system_id, "MS-C")


if __name__ == "__main__":
    unittest.main()
