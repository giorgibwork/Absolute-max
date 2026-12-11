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


if __name__ == "__main__":
    unittest.main()
