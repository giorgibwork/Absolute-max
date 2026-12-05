"""Tests for omega_core.depth_gate.py — always analyze deeply, never coverage-only."""
from __future__ import annotations

import unittest

from omega_core.depth_gate import assess_depth, depth_directive


SHALLOW = """
Here is everything:
- item one
- item two
- item three
- item four
- item five
- item six
"""

DEEP = (
    "The non-obvious question is why the loop stays open. The root cause is that LEARN has no "
    "owner: because observations never feed routing weights, every turn re-derives from scratch. "
    "Evidence: self_model.db had 0 rows, and 10 circular imports were measured in 29,517 LOC. "
    "This implies the leverage is in the injection layer, therefore the next move is closing "
    "OBSERVE -> LEARN. Would disprove: if routing weights already updated from outcomes, the "
    "gap would be elsewhere. Combining the doctrine map with the module map shows the pattern: "
    "the OS delegates cognition to the model and owns only memory, tools, verification."
)


class TestDepthGate(unittest.TestCase):
    def test_shallow_list_revise(self):
        res = assess_depth(SHALLOW)
        self.assertEqual(res["verdict"], "REVISE")
        self.assertEqual(res["reason"], "coverage_without_mechanism")
        self.assertTrue(res["coverage_only"])
        self.assertIn("mechanism (explain WHY, not just WHAT)", res["missing"])

    def test_deep_answer_pass(self):
        res = assess_depth(DEEP)
        self.assertEqual(res["verdict"], "PASS")
        self.assertGreaterEqual(res["depth_score"], 0.35)
        self.assertEqual(res["signals"]["mechanisms"] > 0, True)
        self.assertEqual(res["signals"]["implications"] > 0, True)

    def test_short_answer_not_punished(self):
        res = assess_depth("Done. 34/34 PASS.")
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["reason"], "short_answer")

    def test_hedges_lower_score(self):
        hedged = DEEP + " It depends. Generally speaking, best practices vary. There is no one-size-fits-all."
        plain = assess_depth(DEEP)["depth_score"]
        noisy = assess_depth(hedged)["depth_score"]
        self.assertLess(noisy, plain)

    def test_evidence_counted(self):
        res = assess_depth("Measured omega preflight 491 ms -> 74 ms warm at file:///omega_core/power_tools.py, 58 files.")
        self.assertGreaterEqual(res["signals"]["evidence"], 2)

    def test_falsifier_required_for_long(self):
        long_no_falsifier = (
            "Because A causes B, therefore C follows, and this implies D. "
            "Evidence: 34/34 tests, 14.5 ms at file:///x.py. "
        ) * 5
        res = assess_depth(long_no_falsifier)
        self.assertIn("falsifier (what would disprove the conclusion)", res["missing"])

    def test_synthesis_required_when_many_items(self):
        many_items = "\n".join(f"- item {i} because reason {i}" for i in range(6))
        res = assess_depth(many_items + "\nThis implies a pattern.")
        self.assertIn("synthesis (combine the items; do not just list them)", res["missing"])

    def test_directive_contains_contract(self):
        out = depth_directive("kernel auth")
        self.assertIn("<depth_contract>", out)
        self.assertIn("</depth_contract>", out)
        self.assertIn("mechanism (WHY)", out)
        self.assertIn("highest-leverage implication", out)

    def test_competing_hypothesis_required(self):
        res = assess_depth(DEEP)
        self.assertIn(
            "competing hypothesis (anchor: consider at least one alternative explanation)",
            res["missing"],
        )
        with_alt = DEEP + (
            " An alternative explanation is that the weights were already cached; "
            "this is ruled out by the measured 0% hit rate."
        )
        res2 = assess_depth(with_alt)
        self.assertNotIn(
            "competing hypothesis (anchor: consider at least one alternative explanation)",
            res2["missing"],
        )

    def test_vanity_counts_require_quality_measure(self):
        text = (
            "We have 33 docs, 40 indexes, 12 modules and 5 sources because everything grows. "
            "This implies scale matters."
        )
        res = assess_depth(text)
        self.assertIn("quality measure (raw counts need a paired precision/accuracy/verdict)", res["missing"])

    def test_raw_dump_without_interpretation(self):
        dump = "```\n" + ("x = 1\n" * 200) + "```\n"
        res = assess_depth(dump)
        self.assertEqual(res["verdict"], "REVISE")
        self.assertEqual(res["reason"], "raw_dump_without_interpretation")
        self.assertIn("interpretation (large raw dump without reasoning)", res["missing"])
        self.assertGreater(res["signals"]["raw_dump_ratio"], 0.55)

    def test_raw_dump_with_interpretation_passes(self):
        dump = (
            "```\n" + ("x = 1\n" * 100) + "```\n"
            "The root cause is that x is reassigned in a loop, therefore the final value "
            "is the last write. This implies the loop is O(n). Measured 12 ms, 34/34 tests at file:///a.py. "
            "Would disprove: if x were immutable the pattern would not appear. "
        )
        res = assess_depth(dump)
        self.assertNotEqual(res["reason"], "raw_dump_without_interpretation")


class TestConfigDriftGuard(unittest.TestCase):
    def test_drift_warns_once(self):
        import os
        import tempfile
        import time
        from unittest.mock import patch
        from omega_core import router

        with tempfile.NamedTemporaryFile(suffix=".md", delete=False) as tf:
            cfg = tf.name
        try:
            st = {}
            with patch.object(router, "KV_WATCHED_CONFIGS", (cfg,)):
                first = router._config_drift_warning(st)  # snapshot only
                self.assertEqual(first, "")
                time.sleep(0.01)
                os.utime(cfg, None)
                os.utime(cfg, (time.time() + 5, time.time() + 5))
                second = router._config_drift_warning(st)
                self.assertIn("config changed mid-chat", second)
                third = router._config_drift_warning(st)
                self.assertEqual(third, "")  # warns once
        finally:
            os.unlink(cfg)


if __name__ == "__main__":
    unittest.main()
