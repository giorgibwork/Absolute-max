"""Tests for omega_core.synthesis_ledger.py — analysis compounds across turns.

Uses IsolatedOmegaTest so tests never touch live state.
"""
from __future__ import annotations

import unittest

from tests._isolation import IsolatedOmegaTest
from omega_core import get_paths
from omega_core.synthesis_ledger import (
    add_findings,
    clear,
    extract_findings,
    mine_text,
    render_running,
    stats,
)


TURN_TEXT = (
    "The root cause is that LEARN has no owner because observations never feed routing weights. "
    "This implies the leverage is in the injection layer. "
    "Measured: preflight 491 ms -> 74 ms warm at file:///omega_core/power_tools.py. "
    "Hello there. Just a normal sentence with no insight. "
)


class TestSynthesisLedger(IsolatedOmegaTest):
    def test_extract_findings(self):
        found = extract_findings(TURN_TEXT, limit=4)
        self.assertGreaterEqual(len(found), 2)
        joined = " ".join(found).lower()
        self.assertIn("root cause", joined)
        self.assertIn("implies", joined)
        # plain sentence without mechanism is not a finding
        self.assertFalse(any(f.startswith("Hello there") for f in found))

    def test_add_and_render(self):
        add_findings("conv1", ["Because A, therefore B is the bottleneck."], source="t")
        out = render_running("conv1", limit=3)
        self.assertIn("<running_synthesis>", out)
        self.assertIn("bottleneck", out)
        self.assertIn("</running_synthesis>", out)

    def test_mine_dedup_and_cap(self):
        for _ in range(40):
            mine_text("conv2", TURN_TEXT)
        entries = stats()["per_conv"].get("conv2", 0)
        self.assertLessEqual(entries, 24)
        # dedup: same findings repeated do not grow past the cap
        self.assertGreaterEqual(entries, 2)

    def test_clear(self):
        add_findings("conv3", ["Because X, the pattern is Y."])
        self.assertIsNotNone(render_running("conv3"))
        clear("conv3")
        self.assertEqual(render_running("conv3"), "")

    def test_empty_render(self):
        self.assertEqual(render_running("never_seen"), "")

    def test_finding_cap_chars(self):
        long = "Because " + "x" * 500 + ", therefore y."
        add_findings("conv4", [long])
        out = render_running("conv4")
        # each injected finding is capped at 220 chars
        for line in out.splitlines():
            if line.strip().startswith("- "):
                self.assertLessEqual(len(line.strip()), 230)


if __name__ == "__main__":
    unittest.main()
