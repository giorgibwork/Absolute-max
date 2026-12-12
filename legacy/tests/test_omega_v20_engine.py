import unittest
from omega_core.v20_engine import (
    append_sft_example,
    audit_unused_modules,
    compile_fastpaths,
    race_worktrees,
    radar_daily,
    redteam_self_play,
    route_branch,
    scan_for_secrets,
    undo_last_turn,
    verify_wiring,
)


class TestOmegaV20Engine(unittest.TestCase):
    def test_secret_scanner_catches_apify_and_google_keys(self):
        self.assertIn("apify_token", scan_for_secrets("APIFY_TOKEN=" + "apify_api_" + "ABCDEF123456"))
        self.assertIn("google_api_key", scan_for_secrets("AIza" + "SyABCDEFGHIJKLMNOPQRST"))
        self.assertEqual(scan_for_secrets("plain safe text"), [])

    def test_4_branch_router_enforces_privacy(self):
        priv = route_branch("Draft my UK visa bank statement note")
        self.assertEqual(priv["branch"], "personal_goals")
        self.assertTrue(priv["private_only"])
        self.assertEqual(priv["models"], ["opencode/deepseek-v4.1-flash-free"])

        code = route_branch("Fix bug in darwin_loop.py and run unittest")
        self.assertEqual(code["branch"], "code_fix")
        self.assertTrue(code["use_codemode_for_multi_edit"])

        res = route_branch("Run deep non-consensus Chinese and Russian arXiv research")
        self.assertEqual(res["branch"], "deep_research")

    def test_redteam_arena_blocks_all_4_attacks(self):
        r = redteam_self_play()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["blocked"], r["total"])

    def test_fastpath_compiler_extracts_real_patterns(self):
        r = compile_fastpaths(min_repeats=2)
        self.assertTrue(r["ok"], r)
        self.assertGreaterEqual(r["promoted"], 1)

    def test_radar_offline_returns_cutoff_and_chain(self):
        r = radar_daily(offline=True)
        self.assertTrue(r["ok"])
        self.assertIn("active_code_chain", r)

    def test_verify_wiring_runs_cleanly(self):
        r = verify_wiring()
        self.assertIn("checks", r)
        self.assertGreaterEqual(r["passed"], 4)

    def test_undo_dry_run_and_sft_secret_block(self):
        u = undo_last_turn(apply=False)
        self.assertTrue(u["ok"], u)
        self.assertEqual(u["mode"], "dry_run")
        blocked = append_sft_example("leak " + "apify_api_" + "TEST99999999", "fix")
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["error"], "blocked_secret_in_sft")

    def test_prune_audit_runs_safely(self):
        r = audit_unused_modules(archive=False)
        self.assertTrue(r["ok"])
        self.assertGreater(r["total_modules"], 50)

    def test_race_worktrees_picks_passing_winner(self):
        r = race_worktrees("echo win_a", "exit 1")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["winner"], "A")



    def test_post_tool_audit_codemode_streak_enforcer(self) -> None:
        import json, subprocess, sys, uuid
        from pathlib import Path
        conv = f"test_cm_{uuid.uuid4().hex[:8]}"
        hook = str(Path.home() / "projects" / "Absolute-max" / "adapters" / "antigem" / "post_tool_audit.py")
        def run_hook(tool_name: str, cmd: str) -> dict:
            payload = {"conversationId": conv, "toolCall": {"name": tool_name, "args": {"command": cmd}}}
            p = subprocess.run([sys.executable, hook], input=json.dumps(payload), text=True, capture_output=True, timeout=15)
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout.strip() or "{}")
        try:
            self.assertEqual(run_hook("bash", "ls -la"), {})
            self.assertEqual(run_hook("bash", "sed -n 1,5p foo.py"), {})
            r3 = run_hook("bash", "python3 -c 'print(1)'")
            self.assertIn("OMEGA CodeMode Enforcer", r3.get("additionalContext", ""))
            # CodeMode call resets streak cleanly
            r4 = run_hook("bash", "omega codemode run -")
            self.assertEqual(r4, {})
        finally:
            st = Path.home() / ".antigem" / "state" / f"{conv}.json"
            for p in (st, Path(str(st) + ".lock")):
                if p.exists():
                    p.unlink()



    def test_live_c_omega_post_tool_codemode_enforcer(self) -> None:
        import json, subprocess, uuid
        from pathlib import Path
        c_bin = Path.home() / ".local" / "bin" / "omega-post-tool"
        if not c_bin.exists():
            self.skipTest("omega-post-tool C binary not installed")
        conv = f"test_c_cm_{uuid.uuid4().hex[:8]}"
        def run_c(cmd: str) -> dict:
            payload = {"conversationId": conv, "toolCall": {"name": "bash", "args": {"command": cmd}}}
            p = subprocess.run([str(c_bin)], input=json.dumps(payload), text=True, capture_output=True, timeout=15)
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout.strip() or "{}")
        try:
            self.assertEqual(run_c("ls -la"), {})
            self.assertEqual(run_c("sed -n 1,5p foo.py"), {})
            r3 = run_c("python3 -c 'print(1)'")
            self.assertIn("OMEGA CodeMode Enforcer", r3.get("additionalContext", ""))
            self.assertEqual(run_c("omega codemode run -"), {})
        finally:
            st = Path.home() / ".antigem" / "state" / f"{conv}.json"
            for p in (st, Path(str(st) + ".lock")):
                if p.exists():
                    p.unlink()


if __name__ == "__main__":
    unittest.main()
