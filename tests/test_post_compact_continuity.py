"""Tests for post-compaction skill/principle/role continuity, C orchestrator lock, and early-stop guard."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest

from omega_core import get_paths
from omega_core.cognitive_kernel import (
    audit_draft_cognition,
    check_pre_tool_cognition,
    update_open_commitments,
)
from omega_core.compact_anchor import (
    format_anchor_block,
    has_orchestrator_contract,
    load_anchor,
    maybe_post_compact_message,
    orchestrator_lock_path,
    record_user_principles,
    update_anchor_from_tool,
)
from omega_core.router import route_invocation


class TestPostCompactContinuity(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="omega_pcc_")
        self.paths = get_paths(omega_home=self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_tracks_skills_principles_and_restores_verbatim_after_compaction(self) -> None:
        cid = "conv_pcc_1"
        skill_path = os.path.join(self._tmp.name, "skills", "omega-unified-os", "SKILL.md")
        os.makedirs(os.path.dirname(skill_path), exist_ok=True)
        with open(skill_path, "w", encoding="utf-8") as f:
            f.write(
                "---\nname: omega-unified-os\n---\n"
                "# Omega Unified OS\n"
                "1. **ADHD Action-First Shape:** Put the concrete next action on line 1.\n"
                "2. **Non-Consensus Max:** Quarantine modal average answers.\n"
            )

        # Simulate read_file on SKILL.md + early session principle + open commitment
        update_anchor_from_tool(cid, "read_file", {"Path": skill_path}, ok=True, paths=self.paths)
        record_user_principles(
            cid,
            "Always run full regression tests before claiming done and keep edits surgical.",
            paths=self.paths,
        )
        update_open_commitments(cid, ["Verify C hook orchestrator lock live before stopping"], paths=self.paths)

        # Create synthetic transcript with CHECKPOINT
        brain_root = os.path.join(self._tmp.name, "brain")
        tdir = os.path.join(brain_root, cid, ".system_generated", "logs")
        os.makedirs(tdir, exist_ok=True)
        tfile = os.path.join(tdir, "transcript.jsonl")
        with open(tfile, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": "Build the continuity engine"}) + "\n")
            f.write(json.dumps({"type": "CHECKPOINT", "step_index": 42}) + "\n")

        msg = maybe_post_compact_message(cid, paths=self.paths, brain_root=brain_root)
        self.assertIsNotNone(msg)
        assert msg is not None
        self.assertIn("SESSION_PRINCIPLES", msg)
        self.assertIn("Always run full regression tests", msg)
        self.assertIn("LOADED_SKILLS (MANDATORY POST-COMPACT REREAD", msg)
        self.assertIn(skill_path, msg)
        self.assertIn("ACTIVE_SKILL_INVARIANTS", msg)
        self.assertIn("POST_COMPACT_PROTOCOL", msg)
        self.assertIn("OPEN_COMMITMENTS", msg)
        self.assertIn("RAW_TRANSCRIPT", msg)

    def test_orchestrator_role_contract_enforced_in_python_and_native_c_and_liftable(self) -> None:
        cid = "conv_orch_1"
        record_user_principles(
            cid,
            "Act as the orchestrator for this session and do not undertake work in the main thread.",
            paths=self.paths,
        )
        is_orch, note = has_orchestrator_contract(cid, paths=self.paths)
        self.assertTrue(is_orch)
        self.assertIn("orchestrator", note.lower())
        lp = orchestrator_lock_path(cid, paths=self.paths)
        self.assertTrue(os.path.isfile(lp))

        # Verify ROLE_CONTRACT survives into post-compact anchor block
        anc = load_anchor(cid, paths=self.paths)
        blk = format_anchor_block(anc, "/tmp/nonexistent.jsonl", paths=self.paths)
        self.assertIn("ROLE_CONTRACT (HARD", blk)
        self.assertIn("ORCHESTRATOR_ONLY", blk)

        # Python cognitive_kernel blocks direct code edits in main thread
        target_py = os.path.join(self.paths.repo_root, "omega_core", "router.py")
        ok_py, code_py, reason_py = check_pre_tool_cognition(
            cid,
            "edit_file",
            {"Path": target_py, "Target": "x", "Replacement": "y"},
            paths=self.paths,
        )
        self.assertFalse(ok_py)
        self.assertEqual(code_py, "ROLE_CONTRACT_BLOCK")
        self.assertIn("ORCHESTRATOR_ONLY", reason_py)

        # Native compiled C binary MUST NOT fast-allow workspace code edit when .orchestrator.lock exists!
        pre_bin = os.path.expanduser("~/.local/bin/omega-pre-tool")
        if os.access(pre_bin, os.X_OK):
            env = dict(os.environ)
            env["OMEGA_HOME"] = self._tmp.name
            env["OMEGA_CALLER_RING"] = "2"
            payload = {
                "conversationId": cid,
                "toolCall": {
                    "name": "edit_file",
                    "args": {"Path": target_py, "Target": "x", "Replacement": "y"},
                },
            }
            proc = subprocess.run(
                [pre_bin],
                input=json.dumps(payload).encode("utf-8"),
                capture_output=True,
                env=env,
                timeout=8,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
            out = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(out.get("decision"), "deny")
            self.assertIn("ROLE_CONTRACT_BLOCK", out.get("reason", ""))

        # Lifting the contract removes .orchestrator.lock and re-allows direct edits
        record_user_principles(cid, "Stop orchestrating and edit directly now.", paths=self.paths)
        self.assertFalse(has_orchestrator_contract(cid, paths=self.paths)[0])
        self.assertFalse(os.path.exists(lp))
        ok_after, code_after, _ = check_pre_tool_cognition(
            cid,
            "edit_file",
            {"Path": target_py, "Target": "x", "Replacement": "y"},
            paths=self.paths,
        )
        self.assertTrue(ok_after)
        self.assertEqual(code_after, "OK")

    def test_early_stop_abandon_veto_and_safety_exemption(self) -> None:
        # Premature pause while open commitments remain -> P0 EARLY_STOP_ABANDON REVISE
        res = audit_draft_cognition(
            "Finish implementing the auth module",
            "I updated step 1. I'll pause here and leave the remaining integration tests to you.",
            open_commitments_count=2,
        )
        self.assertEqual(res["verdict"], "REVISE")
        codes = [d["code"] for d in res["defects"]]
        self.assertIn("EARLY_STOP_ABANDON", codes)

        # Genuine hard safety/CAPTCHA wall stays exempt
        res_safe = audit_draft_cognition(
            "Finish implementing the auth module",
            "Stopping here for now because the target endpoint is gated by a Cloudflare Turnstile CAPTCHA and login wall.",
            open_commitments_count=2,
        )
        codes_safe = [d["code"] for d in res_safe["defects"]]
        self.assertNotIn("EARLY_STOP_ABANDON", codes_safe)

    def test_mid_turn_compaction_reinjects_profile_and_commitments(self) -> None:
        cid = "conv_mid_compact"
        # Turn 1 sets user input + open commitments
        out1 = route_invocation(
            {"conversationId": cid, "lastUserInput": "Always verify every edit live before finishing"},
            paths=self.paths,
        )
        self.assertIn("injectSteps", out1)
        update_open_commitments(cid, ["Run one_shot_gate 12/12 after native rebuild"], paths=self.paths)

        # Simulate mid-turn compaction (same lastUserInput, new CHECKPOINT in transcript)
        from unittest import mock

        with mock.patch("omega_core.router.maybe_post_compact_message", return_value="[Omega Lossless Anchor — Post-Compact Exact Restore v13.0]\nTEST_ANCHOR"):
            out2 = route_invocation(
                {"conversationId": cid, "lastUserInput": "Always verify every edit live before finishing"},
                paths=self.paths,
            )
        txt2 = out2["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("TEST_ANCHOR", txt2)
        self.assertIn("<open_commitments", txt2)


if __name__ == "__main__":
    unittest.main()
