"""Unmocked tests for Cairnmind SHA-256 Worktree-Fingerprint Test-Gate & Verbatim Quote Verifier."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from omega_core.worktree_gate import (  # noqa: E402
    check_post_test_drift,
    verify_verbatim_quote,
    worktree_fingerprint,
)


class WorktreeGateTests(unittest.TestCase):
    def _init_git_repo(self, td: str) -> Path:
        root = Path(td)
        subprocess.run(["git", "-C", td, "init", "-q"], check=True, timeout=10)
        subprocess.run(["git", "-C", td, "config", "user.email", "test@omega.local"], check=True, timeout=10)
        subprocess.run(["git", "-C", td, "config", "user.name", "Omega Test"], check=True, timeout=10)
        f = root / "app.py"
        f.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        subprocess.run(["git", "-C", td, "add", "app.py"], check=True, timeout=10)
        subprocess.run(["git", "-C", td, "commit", "-q", "-m", "init"], check=True, timeout=10)
        return f

    def test_post_test_stealth_edit_flips_drift_gate_red(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f = self._init_git_repo(td)
            fp_before = worktree_fingerprint(td)
            self.assertEqual(len(fp_before), 64)
            self.assertFalse(check_post_test_drift(td, fp_before)["drifted"])

            # Stealth post-test edit (no editor tool, direct file write)
            f.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
            drift = check_post_test_drift(td, fp_before)
            self.assertTrue(drift["drifted"], drift)
            self.assertNotEqual(drift["live_fp"], drift["tested_fp"])

            # Non-code docs edit does NOT false-trigger code drift
            f.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            (Path(td) / "NOTES.md").write_text("just notes\n", encoding="utf-8")
            self.assertFalse(check_post_test_drift(td, fp_before)["drifted"])

    def test_verbatim_quote_or_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "sample.py"
            f.write_text("alpha = 1\nbeta = 2\ngamma = 3\n", encoding="utf-8")

            ok = verify_verbatim_quote(str(f), "beta = 2")
            self.assertTrue(ok["ok"], ok)
            self.assertEqual(ok["status"], "VERIFIED")
            self.assertEqual(ok["line"], 2)

            # Mutating the file invalidates both hash-bound and text-mismatched quotes
            f.write_text("alpha = 1\nbeta = 999\ngamma = 3\n", encoding="utf-8")
            stale_hash = verify_verbatim_quote(str(f), "alpha = 1", expected_sha256=ok["file_sha256"])
            self.assertFalse(stale_hash["ok"])
            self.assertEqual(stale_hash["status"], "UNKNOWN_STALE_HASH")

            stale_text = verify_verbatim_quote(str(f), "beta = 2")
            self.assertFalse(stale_text["ok"])
            self.assertEqual(stale_text["status"], "UNKNOWN_QUOTE_MISMATCH")

    def test_kite_sqlite_fts5_temporal_and_no_match(self) -> None:
        import time
        from omega_core import get_paths
        from omega_core.memory import KnowledgeFabric

        with tempfile.TemporaryDirectory() as td:
            p = get_paths(omega_home=td)
            kf = KnowledgeFabric(p)
            now = int(time.time())
            kf.add_memory(
                "kite:test:1",
                "SQLite FTS5 temporal retrieval works without embeddings",
                tags="sqlite,memory",
                task_family="coding",
                authority="verified_log",
            )
            hit = kf.search_memory_procedure("SQLite FTS5", task_family="coding", tag_filter="sqlite", since_ts=now - 60)
            self.assertEqual(hit["status"], "MATCH", hit)
            self.assertEqual(hit["count"], 1)

            miss_time = kf.search_memory_procedure("SQLite FTS5", task_family="coding", until_ts=now - 3600)
            self.assertEqual(miss_time["status"], "NO_MATCH", miss_time)
            self.assertEqual(miss_time["count"], 0)

            miss_tag = kf.search_memory_procedure("SQLite FTS5", task_family="coding", tag_filter="other_topic")
            self.assertEqual(miss_tag["status"], "NO_MATCH", miss_tag)
            self.assertEqual(miss_tag["count"], 0)


if __name__ == "__main__":
    unittest.main()
