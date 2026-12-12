"""Tests for omega_core.output_compressor.py — compress my own output before emitting."""
from __future__ import annotations

import unittest

from omega_core.output_compressor import compress, enforce_token_budget


class TestOutputCompressor(unittest.TestCase):
    def test_removes_filler(self):
        res = compress("I think it is important to note that basically we can use this.")
        self.assertNotIn("i think", res["compressed"].lower())
        self.assertNotIn("basically", res["compressed"].lower())
        self.assertGreater(res["reduction_pct"], 0)

    def test_strips_fluff(self):
        res = compress("As an AI language model, i hope this helps. Please feel free to ask.")
        self.assertNotIn("as an ai language model", res["compressed"].lower())
        self.assertNotIn("i hope this helps", res["compressed"].lower())

    def test_enforces_budget(self):
        long_text = "x " * 5000  # 10000 chars
        res = enforce_token_budget(long_text, budget_chars=2000)
        self.assertTrue(res["within_budget"])
        self.assertLessEqual(res["compressed_chars"], 2000)

    def test_short_text_passes(self):
        res = compress("Use `omega profile` to see the user profile.", max_chars=2000)
        self.assertTrue(res["within_budget"])
        self.assertIn("omega profile", res["compressed"])

    def test_reduction_metric(self):
        res = compress("Basically, I think we should utilize the make use of this thing.")
        self.assertGreater(res["est_tokens_saved"], 0)
        self.assertIsInstance(res["reduction_pct"], float)


if __name__ == "__main__":
    unittest.main()
