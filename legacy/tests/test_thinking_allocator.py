"""Tests for omega_core.thinking_allocator.py — dynamic thinking budget."""
from __future__ import annotations

import unittest

from omega_core.thinking_allocator import allocate_thinking, thinking_directive


class TestThinkingAllocator(unittest.TestCase):
    def test_trivial_task(self):
        res = allocate_thinking("hi thanks good")
        self.assertEqual(res["tier"], "trivial")
        self.assertEqual(res["thinking_ms"], 50)

    def test_complex_task(self):
        res = allocate_thinking("refactor the kernel race condition in the bootloop auth")
        self.assertEqual(res["tier"], "max")
        self.assertEqual(res["thinking_ms"], 5000)
        self.assertIn("complex_signal", res["signals"])
        self.assertIn("mutation_signal", res["signals"])

    def test_max_task(self):
        res = allocate_thinking("distributed consensus cryptographic exploit payload reverse engineer kernel driver bootloop")
        self.assertEqual(res["tier"], "deep")
        self.assertEqual(res["thinking_ms"], 2000)
        self.assertIn("complex_signal", res["signals"])

    def test_mutation_gets_thinking(self):
        res = allocate_thinking("edit omega_core/critic.py to fix the bug")
        self.assertIn("mutation_signal", res["signals"])

    def test_long_request(self):
        res = allocate_thinking("x" * 600)
        self.assertIn("long_request", res["signals"])

    def test_thinking_directive(self):
        out = thinking_directive("refactor kernel race condition")
        self.assertIn("<thinking_alloc", out)
        self.assertIn("</thinking_alloc>", out)
        self.assertIn("max", out)

    def test_thinking_directive_trivial(self):
        out = thinking_directive("hi")
        self.assertIn("trivial", out)
        self.assertIn("near-zero thinking", out)

    def test_score_is_int(self):
        res = allocate_thinking("refactor auth race condition exploit")
        self.assertIsInstance(res["score"], int)
        self.assertGreater(res["score"], 0)


if __name__ == "__main__":
    unittest.main()
