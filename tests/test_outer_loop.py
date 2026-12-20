"""Unmocked end-to-end tests for omega_core.outer_loop (Meta-Harness / Self-Harness)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from omega_core.outer_loop import (
    REPO_ROOT,
    check_patch_safety,
    evaluate_patch_candidate,
    get_status,
    mine_baseline,
)


class TestOuterLoop(unittest.TestCase):
    def test_protected_files_and_diff_budget(self) -> None:
        bad_hook_diff = (
            "diff --git a/omega_core/constitution.py b/omega_core/constitution.py\n"
            "--- a/omega_core/constitution.py\n"
            "+++ b/omega_core/constitution.py\n"
            "@@ -1,1 +1,2 @@\n"
            " x = 1\n"
            "+y = 2\n"
        )
        res = check_patch_safety(bad_hook_diff, max_diff_lines=80)
        self.assertFalse(res["safe"])
        self.assertTrue(any("protected_file" in v for v in res["violations"]))

        big_diff = (
            "diff --git a/omega_core/fast_json.py b/omega_core/fast_json.py\n"
            "--- a/omega_core/fast_json.py\n"
            "+++ b/omega_core/fast_json.py\n"
            "@@ -1,1 +1,12 @@\n"
            + "".join(f"+line_{i} = {i}\n" for i in range(12))
        )
        res_big = check_patch_safety(big_diff, max_diff_lines=5)
        self.assertFalse(res_big["safe"])
        self.assertTrue(any("diff_budget_exceeded" in v for v in res_big["violations"]))

    def test_worktree_mine_accept_and_reject_broken_patch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td) / "candidates"
            arch = Path(td) / "archive.json"

            # 1. Stage 1 baseline mining
            base = mine_baseline(repo_root=REPO_ROOT, candidates_dir=cdir, archive_path=arch)
            self.assertEqual(base["run_id"], "run_000")
            self.assertTrue(base["score"]["held_out_ok"])
            self.assertTrue((cdir / "run_000" / "traces" / "held_out_tests.log").exists())

            # 2. Broken syntax patch MUST be rejected inside isolated worktree
            broken_diff = (
                "diff --git a/omega_core/fast_json.py b/omega_core/fast_json.py\n"
                "--- a/omega_core/fast_json.py\n"
                "+++ b/omega_core/fast_json.py\n"
                "@@ -1,3 +1,4 @@\n"
                " \"\"\"Fast JSON helper using orjson with stdlib fallback.\"\"\"\n"
                "+def broken_syntax(:\n"
                " from __future__ import annotations\n"
            )
            rej = evaluate_patch_candidate(
                broken_diff,
                hypothesis="intentional_syntax_break",
                repo_root=REPO_ROOT,
                candidates_dir=cdir,
                archive_path=arch,
            )
            self.assertEqual(rej["decision"], "REJECTED")
            self.assertIn(rej["reason"], ("held_out_regression", "git_apply_failed"))

            # 3. Clean status summary
            st = get_status(candidates_dir=cdir, archive_path=arch)
            self.assertEqual(st["total_runs"], 2)
            self.assertIsNotNone(st["best_elite"])


if __name__ == "__main__":
    unittest.main()
