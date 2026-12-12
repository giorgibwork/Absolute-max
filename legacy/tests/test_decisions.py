"""Tests for Gemini Decisions API (`omega_core/decisions.py`), CodeMode `h.decide`, and read-only doc MCP kernel allow."""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from omega_core import R0_READONLY, R2_WORKSPACE, get_paths
from omega_core.codemode import run_codemode
from omega_core.decisions import decide
from omega_core.kernel import evaluate_tool_call


class TestDecisionsAndDocMCPs(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="omega_dec_ut_")
        self.paths = get_paths(omega_home=self.tmp)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_decide_validates_empty_questions_and_r0_blocks_codemode_decide(self) -> None:
        r = decide("hello", {}, paths=self.paths)
        self.assertFalse(r["ok"])
        r0 = run_codemode(
            "result = h.decide('hi', {'q1': {'type': 'noul', 'instructions': 'ok?'}})",
            caller_ring=R0_READONLY,
            paths=self.paths,
        )
        self.assertTrue(r0["ok"])
        self.assertFalse(r0["result"]["ok"])
        self.assertIn("Gate deny", r0["result"]["error"])

    def test_kernel_allows_readonly_doc_mcps_and_still_denies_unknown(self) -> None:
        for tool in (
            "mcp_gemini-api_gemini-api-docs_gemini_search_docs",
            "mcp_gemini-api_gemini-api-docs_gemini_get_doc",
            "mcp_context7_context7_resolve-library-id",
            "mcp_context7_context7_query-docs",
        ):
            d = evaluate_tool_call({"toolCall": {"name": tool, "args": {"query": "test"}}}, paths=self.paths)
            self.assertEqual(d.decision, "allow", f"Expected allow for {tool}: {d}")
        unk = evaluate_tool_call({"toolCall": {"name": "totally_unknown_danger_tool", "args": {}}}, paths=self.paths)
        self.assertEqual(unk.decision, "deny")


if __name__ == "__main__":
    unittest.main()
