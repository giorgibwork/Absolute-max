"""Tests for omega_core.self_model.py — makes the MODEL avoid its own failures."""
from __future__ import annotations

import os
import unittest

from omega_core.self_model import (
    init_self_model,
    record_error,
    get_top_error_patterns,
    render_injection,
    stats,
)
from omega_core import get_paths


class TestSelfModel(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = get_paths()
        self.db = os.path.join(os.path.dirname(self.paths.vault_db), "self_model.db")
        if os.path.exists(self.db):
            os.remove(self.db)
        init_self_model(self.paths)

    def tearDown(self) -> None:
        if os.path.exists(self.db):
            os.remove(self.db)

    def test_record_and_retrieve_error(self):
        record_error("confirmation_waste", "want me to apply", "context here", p=self.paths)
        record_error("confirmation_waste", "want me to apply", "context here", p=self.paths)
        record_error("code_ownership_abdication", "should work", p=self.paths)

        patterns = get_top_error_patterns(limit=5, p=self.paths)
        self.assertEqual(len(patterns), 2)
        # confirmation_waste should be first (count 2)
        self.assertEqual(patterns[0]["error_type"], "confirmation_waste")
        self.assertEqual(patterns[0]["count"], 2)
        self.assertEqual(patterns[1]["error_type"], "code_ownership_abdication")
        self.assertEqual(patterns[1]["count"], 1)

    def test_render_injection(self):
        record_error("confirmation_waste", "want me to apply", p=self.paths)
        out = render_injection(limit=3, p=self.paths)
        self.assertIn("<self_model>", out)
        self.assertIn("want me to apply", out)
        self.assertIn("</self_model>", out)

    def test_render_injection_empty(self):
        out = render_injection(limit=3, p=self.paths)
        self.assertEqual(out, "")

    def test_stats(self):
        record_error("eight_agent_swarm", "spawn 8 agent", p=self.paths)
        s = stats(self.paths)
        self.assertTrue(s["ok"])
        self.assertEqual(s["total_errors_logged"], 1)
        self.assertEqual(s["distinct_error_types"], 1)
        self.assertEqual(len(s["top_patterns"]), 1)
        self.assertEqual(s["top_patterns"][0]["error_type"], "eight_agent_swarm")


if __name__ == "__main__":
    unittest.main()
