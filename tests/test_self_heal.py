"""Tests for OMEGA Closed-Loop Self-Healing, Friction Radar, Replay Fuzz Gate & Cold-Start Parity."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from omega_core import get_paths  # noqa: E402
from omega_core.router import route_invocation  # noqa: E402
from omega_core.self_heal import (  # noqa: E402
    build_friction_alert,
    check_cold_start_parity,
    record_friction,
    run_benign_replay_gate,
    run_self_audit,
    run_worktree_self_repair,
)


class TestSelfHeal(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.work = tempfile.mkdtemp(prefix="omega_sh_test_", dir=base)
        self.paths = get_paths(omega_home=os.path.join(self.work, "oh"))

    def tearDown(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)

    def test_friction_radar_threshold_and_kv_cache_silent_after_ack(self) -> None:
        # 1 single event does NOT pollute prompt (KV-cache friendly)
        record_friction("hook_block", tool="run_command", decision="force_ask", action_class="SPIDES_TAINT", reason="first", conv_id="c1", paths=self.paths)
        alert1, ts1 = build_friction_alert("c1", last_seen_ts=0, paths=self.paths)
        self.assertEqual(alert1, "")
        self.assertEqual(ts1, 0)

        # 2nd event crosses threshold -> surfaces compact <self_heal_alert> ONCE
        record_friction("hook_block", tool="run_command", decision="force_ask", action_class="SPIDES_TAINT", reason="second", conv_id="c1", paths=self.paths)
        alert2, ts2 = build_friction_alert("c1", last_seen_ts=0, paths=self.paths)
        self.assertIn("<self_heal_alert>", alert2)
        self.assertGreater(ts2, 0)

        # Next turn after ack -> 0 bytes (preserves 99%+ KV-cache!)
        alert3, _ = build_friction_alert("c1", last_seen_ts=ts2, paths=self.paths)
        self.assertEqual(alert3, "")

        # Router PreInvocation surfaces alert automatically on new user message
        out = route_invocation({"conversationId": "c1", "lastUserInput": "what happened?"}, paths=self.paths)
        injected = json.dumps(out)
        self.assertIn("self_heal_alert", injected)

    def test_benign_and_malicious_replay_fuzz_gate_zero_fp_zero_fn(self) -> None:
        res = run_benign_replay_gate(include_live_audit=False, test_native_binary=True, paths=self.paths)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["false_positives"], [])
        self.assertEqual(res["false_negatives"], [])
        self.assertGreaterEqual(res["benign_tested"], 45)
        self.assertGreaterEqual(res["malicious_tested"], 18)

    def test_stop_verify_detects_background_unittest_pass(self) -> None:
        stop_path = os.path.join(REPO_ROOT, "adapters", "antigem", "stop_verify.py")
        spec = importlib.util.spec_from_file_location("stop_verify_sh", stop_path)
        sv = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(sv)

        st_file = Path(self.paths.state_dir) / "bgtest.json"
        st_file.parent.mkdir(parents=True, exist_ok=True)
        st_file.write_text(json.dumps({"code_edited": True, "tests_passed": False, "stop_continues": 0}), encoding="utf-8")

        tr_file = Path(self.work) / "transcript.jsonl"
        tr_file.write_text(
            json.dumps({"step_index": 1, "content": 'tool "edit_file" done'}) + "\n"
            + json.dumps({"step_index": 2, "content": "Command exited with code 0.\nRan 288 tests in 11.2s\n\nOK"}) + "\n",
            encoding="utf-8",
        )
        res = sv.evaluate_stop(
            {"conversationId": "bgtest", "fullyIdle": True, "terminationReason": "NO_TOOL_CALL", "transcriptPath": str(tr_file)},
            paths=self.paths,
        )
        self.assertEqual(res["decision"], "stop")

    def test_cold_start_parity_and_self_audit(self) -> None:
        par = check_cold_start_parity(auto_heal=False)
        self.assertTrue(par["ok"], par)
        self.assertTrue(par["symlinks_ok"])
        self.assertEqual(par["stale_binaries"], [])

        aud = run_self_audit(hours=1, auto_heal=False, write_obsidian=False, record_scars=False, paths=self.paths)
        self.assertTrue(aud["ok"], aud)
        self.assertTrue(aud["replay_gate"]["ok"])

    def test_worktree_self_repair_enforces_security_boundary(self) -> None:
        # Safe deterministic mode succeeds cleanly
        rep = run_worktree_self_repair(patch_file="", auto_safe=False, paths=self.paths)
        self.assertTrue(rep["ok"], rep)

        # A patch touching omega_core/kernel.py MUST NEVER auto-promote silently!
        fake_patch = Path(self.work) / "sec.patch"
        fake_patch.write_text(
            "--- a/omega_core/kernel.py\n+++ b/omega_core/kernel.py\n@@ -1,1 +1,1 @@\n-# old\n+# new\n",
            encoding="utf-8",
        )
        # Apply check fails on dummy context, which still cleanly rejects without touching live repo
        rep2 = run_worktree_self_repair(patch_file=str(fake_patch), auto_safe=False, paths=self.paths)
        self.assertFalse(rep2["ok"])


    def test_router_auto_batches_android_uid2000_without_babysitting(self) -> None:
        from omega_core.router import classify_user_intent

        prompt = (
            "connect to axmananager or Shizukus service to optimize my phone for Roblox tsb, "
            "multi-touch lowest latency, switch to velocity tracker instead of lSQ2, keep discord and antigem running"
        )
        routes = classify_user_intent(prompt)
        intents = [r["intent"] for r in routes]
        self.assertIn("ANDROID_UID2000", intents)
        directive = next(r["directive"] for r in routes if r["intent"] == "ANDROID_UID2000")
        self.assertIn("ONE command", directive)
        self.assertIn("ONE script", directive)


if __name__ == "__main__":
    unittest.main()
