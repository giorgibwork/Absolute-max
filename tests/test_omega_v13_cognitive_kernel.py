"""Regression tests for OMEGA APEX v13.0 — Hard Code-Level Cognitive Kernel.

Proves that Giorgi's thinking DNA is enforced as DETERMINISTIC EXECUTABLE CODE across all hooks:
1. Voice notes NEVER get trivialized to 50ms thinking (`thinking_allocator.py`).
2. PreToolUse physically DENIES:
   - User-vetoed device mutations (`speed_mode`, `pm uninstall`)
   - Mid-chat `~/.gemini/config/` KV-cache poisoning edits
   - 5th+ raw `search_web` spam without `omega research`
   - 3rd+ serial raw `edit_file` code mutation (forces `omega codemode`)
3. PostToolUse detects `WALL_EVENT`s and tracks orthogonal `$0` Bypass Rungs.
4. PreInvocation injects `<cognitive_bypass_ladder>` mid-turn whenever a wall is open.
5. Stop hook physically vetoes (`decision: continue`) on:
   - `P0:PREMATURE_SURRENDER` (claiming a limit without exhausting >=2 orthogonal bypasses)
   - `P0:CONFIRMATION_WASTE` ("want me to apply?")
   - `P0:OWNERSHIP_ABDICATION` ("this should work" after code edits)
   - `P1:MEDIOCRE_CEILING` (consensus filler on 100x/maximize requests)
6. OpenCode `enforce()` + `critic.py` share the exact same Cognitive Kernel rules + 0 circular imports!
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from omega_core import ensure_dirs, get_paths
from omega_core.cognitive_kernel import (
    audit_draft_cognition,
    audit_stop_cognition,
    check_pre_tool_cognition,
    record_post_tool_cognition,
    render_bypass_ladder,
    reset_turn_cognition,
)
from omega_core.critic import critique_response
from omega_core.opencode_enforce import enforce as opencode_enforce
from omega_core.oss_arsenal import code_metrics
from omega_core.router import route_invocation
from omega_core.thinking_allocator import allocate_thinking


def _tmp_dir() -> str:
    return os.environ.get("TMPDIR") or tempfile.gettempdir()


class TestOmegaV13CognitiveKernel(unittest.TestCase):
    def test_01_voice_note_never_trivial_thinking(self) -> None:
        a1 = allocate_thinking("Voice note")
        self.assertIn(a1["tier"], ("deep", "max"))
        self.assertGreaterEqual(a1["thinking_ms"], 2000)
        a2 = allocate_thinking("Voice Note (0:34)")
        self.assertIn(a2["tier"], ("deep", "max"))

    def test_02_pre_tool_blocks_vetoes_kv_poison_search_spam_and_serial_edits(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            cid = "conv_cog_test"
            reset_turn_cognition(cid, "turn1", paths=p)

            # A. Hard user veto blocked
            ok, code, _ = check_pre_tool_cognition(cid, "run_command", {"CommandLine": "settings put system speed_mode 1"}, paths=p)
            self.assertFalse(ok)
            self.assertEqual(code, "USER_VETO_BLOCK")

            # Read-only grep mentioning speed_mode MUST be allowed (0 FP!)
            ok_ro, _, _ = check_pre_tool_cognition(cid, "run_command", {"CommandLine": "rg speed_mode omega_core/"}, paths=p)
            self.assertTrue(ok_ro)

            # B. Mid-chat ~/.gemini/config/ edit blocked (KV cache shield)
            ok_kv, code_kv, _ = check_pre_tool_cognition(cid, "edit_file", {"Path": "/data/user/0/ai.antigem/files/home/.gemini/config/GEMINI.md"}, paths=p)
            self.assertFalse(ok_kv)
            self.assertEqual(code_kv, "KV_CACHE_SHIELD")

            # C. 5th search_web without omega research blocked; allowed once omega research runs!
            for _ in range(4):
                record_post_tool_cognition(cid, "search_web", {"query": "test"}, ok=True, paths=p)
            ok_sw, code_sw, _ = check_pre_tool_cognition(cid, "search_web", {"query": "5th query"}, paths=p)
            self.assertFalse(ok_sw)
            self.assertEqual(code_sw, "LAZY_SEARCH_SPAM")
            record_post_tool_cognition(cid, "run_command", {"CommandLine": 'omega research "topic"'}, ok=True, paths=p)
            ok_sw2, _, _ = check_pre_tool_cognition(cid, "search_web", {"query": "gap fill"}, paths=p)
            self.assertTrue(ok_sw2)

            # D. 3rd raw code edit_file blocked (forces omega codemode!)
            record_post_tool_cognition(cid, "edit_file", {"Path": "/x/a.py"}, ok=True, paths=p)
            record_post_tool_cognition(cid, "edit_file", {"Path": "/x/b.py"}, ok=True, paths=p)
            ok_ed, code_ed, _ = check_pre_tool_cognition(cid, "edit_file", {"Path": "/x/c.py"}, paths=p)
            self.assertFalse(ok_ed)
            self.assertEqual(code_ed, "SERIAL_EDIT_WASTE")

    def test_03_wall_detection_bypass_ladder_and_premature_surrender_veto(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            cid = "conv_wall_test"
            reset_turn_cognition(cid, "turn_wall", paths=p)

            # Simulate hitting a wheel wall on Android
            record_post_tool_cognition(
                cid, "run_command", {"CommandLine": "pip install mediapipe"},
                ok=False, err="ERROR: No matching distribution found for mediapipe", paths=p,
            )

            # Bypass ladder MUST inject mid-turn!
            ladder = render_bypass_ladder(cid, paths=p)
            self.assertIn("<cognitive_bypass_ladder", ladder)
            self.assertIn("cloud_offload", ladder)

            # Stop hook MUST physically veto a draft that surrenders!
            lazy_draft = "Done. Remaining limit: MediaPipe wheels aren't installed in Termux so we are still limited to optical flow."
            veto = audit_stop_cognition(cid, "make biomech 1000x better", lazy_draft, paths=p)
            self.assertTrue(veto["block"])
            self.assertIn("PREMATURE_SURRENDER", veto["reason"])

            # Once >=2 orthogonal bypass rungs are executed & draft explains the real bypass -> PASS!
            record_post_tool_cognition(cid, "run_command", {"CommandLine": "clang++ -O3 -march=armv8.2-a main.cpp"}, ok=True, paths=p)
            record_post_tool_cognition(cid, "run_command", {"CommandLine": "omega cloud dispatch bounty-verify"}, ok=True, paths=p)
            good_draft = (
                "Fixed via orthogonal $0 workaround: routed 5 keyframes through Gemini Vision multimodal inlineData "
                "because Termux Python 3.14 lacks wheels, plus offloaded tests to the Ubuntu cloud sandbox (8s PASS)."
            )
            ok_stop = audit_stop_cognition(cid, "make biomech 1000x better", good_draft, paths=p)
            self.assertFalse(ok_stop["block"])

    def test_04_confirmation_waste_ownership_and_cross_harness_parity(self) -> None:
        a1 = audit_draft_cognition("fix all bugs", "I found 3 bugs in router.py. " + "Details " * 25 + "Do you want me to apply these fixes now?")
        self.assertEqual(a1["verdict"], "REVISE")
        self.assertTrue(any(d["code"] == "CONFIRMATION_WASTE" for d in a1["defects"]))

        # Meta-quoting the banned phrase in docs must NOT false-positive!
        a1_meta = audit_draft_cognition("explain kernel", "The stop hook blocks `" + "want me to apply?" + "` automatically across all sessions. " + "Verified live. " * 15)
        self.assertEqual(a1_meta["verdict"], "PASS")

        a2 = audit_draft_cognition("fix daemon", "Edited daemon.py and this should work now.", code_edited=True)
        self.assertEqual(a2["verdict"], "REVISE")
        self.assertTrue(any(d["code"] == "OWNERSHIP_ABDICATION" for d in a2["defects"]))

        # Shared parity with critic.py & opencode_enforce.py
        cr = critique_response("maximize biomech", "Remaining limit: MediaPipe is not available on Android so we are still limited to basic diffs.", use_llm=False)
        self.assertEqual(cr["verdict"], "REVISE")
        self.assertTrue(any(d["code"] == "PREMATURE_SURRENDER" for d in cr["defects"]))

        oc = opencode_enforce("maximize biomech", "Remaining limit: MediaPipe is not available on Android so we are still limited to basic diffs.")
        self.assertEqual(oc["verdict"], "REVISE")

        # 5. Depth gate Pre-Execution Ceiling-Break Contract + premature_surrender -> REVISE
        from omega_core.depth_gate import assess_depth, depth_directive
        self.assertIn("Ceiling-Break", depth_directive("optimize OS"))
        dg = assess_depth("Done. Remaining limit: MediaPipe is not available on Android so we are still limited to simple diffs.")
        self.assertEqual(dg["verdict"], "REVISE")
        self.assertEqual(dg["reason"], "premature_surrender")

        # 6. Darwin anti-10%-mediocrity gate kills ambition_score < 6
        from omega_core.darwin_loop import _evaluate_candidate
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td2:
            p2 = get_paths(td2)
            ensure_dirs(p2)
            ev = _evaluate_candidate(
                p2, "omega_core/foo.py", {"file": "omega_core/foo.py", "axis": "paradigm_shift_and_radical_subtraction"},
                "x = 1\n", {"old": "x = 1", "new": "x = 2", "rationale": "tiny tweak", "ambition_score": 3},
                "paradigm_shift_and_radical_subtraction", 10.0,
            )
            self.assertEqual(ev["verdict"], "KILLED_MEDIOCRE_10PCT")

        # 7. Open Commitments tracker carries unfinished items across user pivots!
        from omega_core.cognitive_kernel import extract_open_commitments, render_open_commitments, update_open_commitments
        sample_reply = (
            "### 4 Places Our OS Code STILL Breaks\n"
            "1. Depth gate lacks pre-execution ceiling-break check.\n"
            "2. Darwin loop still accepts timid 10% cosmetic patches.\n"
        )
        items = extract_open_commitments(sample_reply)
        self.assertEqual(len(items), 2)
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td3:
            p3 = get_paths(td3)
            ensure_dirs(p3)
            update_open_commitments("conv_commit", items, paths=p3)
            blk = render_open_commitments("conv_commit", paths=p3)
            self.assertIn("<open_commitments>", blk)
            self.assertIn("Depth gate lacks", blk)
            out_r = route_invocation({"conversationId": "conv_commit", "lastUserInput": "also add code enforcement"}, paths=p3)
            self.assertIn("<open_commitments>", json.dumps(out_r))

        # Zero circular imports preserved!
        repo_root = Path(__file__).resolve().parent.parent
        cm = code_metrics(str(repo_root / "omega_core"))
        self.assertEqual(cm["python_graph"]["circular_imports"], [])


if __name__ == "__main__":
    unittest.main()
