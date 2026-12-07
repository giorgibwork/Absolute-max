"""Unit tests for OMEGA APEX v15.0 — Extreme Non-Consensus v2, Radical Subtraction & Zero-Friction Hooks."""
from __future__ import annotations

import os
import tempfile
import unittest

from adapters.antigem.post_tool_audit import TEST_EXEC_RX
from adapters.antigem.stop_verify import _BG_TEST_PASS_RX
from omega_core import get_paths
from omega_core.attention_heads import route_attention_heads
from omega_core.non_consensus_v2 import (
    auto_capture_pushback,
    decompose_move37_axes,
    list_negative_constraints,
    match_negative_constraints,
    record_negative_constraint,
)
from omega_core.tool_manifest import get_live_tool_manifest


class TestOmegaV15Singularity(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or tempfile.gettempdir())
        self._old_home = os.environ.get("OMEGA_HOME")
        os.environ["OMEGA_HOME"] = self._tmp.name
        self.paths = get_paths()

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("OMEGA_HOME", None)
        else:
            os.environ["OMEGA_HOME"] = self._old_home
        self._tmp.cleanup()

    def test_glued_slash_voice_note_routes_full_stack(self) -> None:
        r = route_attention_heads("/goal/boostVoice Note (1:06)", tier="standard")
        self.assertTrue(r["active"])
        self.assertEqual(r["route"], "full_stack")
        self.assertIn("omega nc", r["directive"])

    def test_radical_subtraction_manifest_is_compact(self) -> None:
        m = get_live_tool_manifest(self.paths, force=True)
        self.assertIn("<omega_tools", m)
        self.assertIn("CORE WEAPONS", m)
        self.assertIn("nc", m)
        self.assertLess(len(m), 950, f"Manifest too bloated: {len(m)} bytes")

    def test_parallel_test_runner_recognized_by_hooks(self) -> None:
        self.assertIsNotNone(TEST_EXEC_RX.search("cd ~/projects/Absolute-max && python3 tools/run_tests_parallel.py"))
        self.assertIsNotNone(_BG_TEST_PASS_RX.search("PARALLEL TESTS OK: 39/39 modules passed in 15.2s"))

    def test_negative_constraints_auto_capture_and_match(self) -> None:
        cap = auto_capture_pushback("none of this Upwork freelance advice is going to work for my GEL goal", paths=self.paths)
        self.assertIsNotNone(cap)
        self.assertEqual(cap["entry"]["domain"], "cashflow")
        self.assertEqual(len(list_negative_constraints(paths=self.paths)), 1)

        record_negative_constraint("vermeer", "MIUI speed_mode", "User vetoed consensus toggle", paths=self.paths)
        hits = match_negative_constraints("optimize my vermeer phone speed_mode", paths=self.paths)
        self.assertTrue(any("speed_mode" in h["banned"] for h in hits), hits)

    def test_move37_4_axis_decomposition_offline(self) -> None:
        dec = decompose_move37_axes("turn 2000 GEL into 10000 GEL in 60 days from Georgia", use_llm=False)
        self.assertGreaterEqual(len(dec["banned_consensus"]), 3)
        self.assertEqual(len(dec["axes"]), 4)
        self.assertTrue(dec["native_zh"])
        self.assertTrue(dec["native_ru"])


if __name__ == "__main__":
    unittest.main()
