"""Tests for omega_core.scope_ledger — deterministic full-scope completion invariant."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from omega_core import ensure_dirs, get_paths
from omega_core.router import route_invocation
from omega_core.scope_ledger import (
    audit_scope_completion,
    extract_scope_items,
    latch_turn_scope,
    render_scope_ledger,
)


def _tmp_dir() -> str:
    return os.environ.get("TMPDIR") or tempfile.gettempdir()


class TestScopeLedger(unittest.TestCase):
    def test_01_extracts_steps_and_blocks_silently_dropped_step(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            req = (
                "Step 1: Audit all 5 UK dental websites and verify SSL certificates live.\n"
                "Step 2: Build a custom mobile HTML preview and write a 3-sentence outreach email."
            )
            latch_turn_scope("conv_steps", "h1", req, paths=p)
            blk = render_scope_ledger("conv_steps", paths=p)
            self.assertIn("<scope_ledger items=2", blk)
            # Zero negative-priming words in rendered checklist
            self.assertNotIn("partial", blk.lower())
            self.assertNotIn("inclination", blk.lower())

            # Silently dropping Step 2 MUST block stop!
            dropped = (
                "Finished auditing the 5 UK dental websites and verified their SSL certificates:\n"
                "1. Clinic A\n2. Clinic B\n3. Clinic C\n4. Clinic D\n5. Clinic E"
            )
            v1 = audit_scope_completion("conv_steps", dropped, paths=p)
            self.assertTrue(v1["block"])
            self.assertIn("Scope Ledger -> VETO", v1["reason"])

            # Delivering both steps passes cleanly!
            complete = (
                "Audited all 5 UK dental websites and verified SSL certificates:\n"
                "1. Clinic A\n2. Clinic B\n3. Clinic C\n4. Clinic D\n5. Clinic E\n"
                "Built the custom mobile HTML preview and drafted the 3-sentence outreach email."
            )
            v2 = audit_scope_completion("conv_steps", complete, paths=p)
            self.assertFalse(v2["block"])

    def test_02_multi_clause_and_explicit_count_enforcement(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            req = "Implement all 5 modules, optimize the caching layer, and compile the final binary."
            latch_turn_scope("conv_multi", "h2", req, paths=p)

            # Only 2 items evidenced + missing compile -> BLOCK
            short_reply = (
                "Implemented 2 modules and optimized the caching layer:\n"
                "1. Module Alpha\n2. Module Beta"
            )
            v = audit_scope_completion("conv_multi", short_reply, paths=p)
            self.assertTrue(v["block"])
            self.assertTrue(v["under_count"])

            # All 5 modules + caching + compiled binary -> PASS
            full_reply = (
                "Implemented all 5 modules, optimized the caching layer, and compiled the final binary:\n"
                "1. Module A\n2. Module B\n3. Module C\n4. Module D\n5. Module E\n"
                "Verified 5/5 passing."
            )
            v_ok = audit_scope_completion("conv_multi", full_reply, paths=p)
            self.assertFalse(v_ok["block"])

    def test_03_zero_fp_on_simple_qa_and_router_integration(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            self.assertEqual(extract_scope_items("how much more capable are you?")["items"], [])
            out_qa = route_invocation({"conversationId": "conv_qa", "lastUserInput": "how much more capable are you?"}, paths=p)
            self.assertNotIn("<scope_ledger", json.dumps(out_qa))

            req = "Step 1: Fix router latency.\nStep 2: Add regression unit tests."
            out_multi = route_invocation({"conversationId": "conv_rt", "lastUserInput": req}, paths=p)
            self.assertIn("<scope_ledger", json.dumps(out_multi))

    def test_04_live_stop_verify_subprocess_blocks_silent_drop(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            req = "Step 1: Patch pre_tool_guard.\nStep 2: Add live benchmark script."
            latch_turn_scope("conv_sub", "h_sub", req, paths=p)
            tr = os.path.join(td, "transcript.jsonl")
            with open(tr, "w", encoding="utf-8") as f:
                f.write(json.dumps({"type": "USER_INPUT", "content": req}) + "\n")
                f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "Patched pre_tool_guard cleanly and verified exit code 0."}) + "\n")
            env = dict(os.environ, OMEGA_HOME=td, OMEGA_VERBOSE_ROUTER="0", OMEGA_PROSE_STOP_HOOK="0")
            repo = Path(__file__).resolve().parent.parent
            res = subprocess.run(
                ["python3", "-S", str(repo / "adapters" / "antigem" / "stop_verify.py")],
                input=json.dumps({
                    "conversationId": "conv_sub",
                    "fullyIdle": True,
                    "terminationReason": "NO_TOOL_CALL",
                    "transcriptPath": tr,
                    "lastUserInput": req,
                }),
                capture_output=True, text=True, env=env,
            )
            self.assertEqual(res.returncode, 0)
            data = json.loads(res.stdout)
            self.assertEqual(data["decision"], "continue")
            self.assertIn("Scope Ledger -> VETO", data["reason"])


if __name__ == "__main__":
    unittest.main()
