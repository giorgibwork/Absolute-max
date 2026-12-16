"""Tests for OMEGA HyperResearch (Karpathy-style single-file scalar-metric git ratchet)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from exocortex.self_evolve import run_hyperresearch, should_keep_hyperresearch  # noqa: E402


class TestHyperResearch(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.work = tempfile.mkdtemp(prefix="omega_hyperresearch_", dir=base)
        subprocess.run(["git", "init", "-q"], cwd=self.work, check=True)
        subprocess.run(["git", "config", "user.email", "test@omega.local"], cwd=self.work, check=True)
        subprocess.run(["git", "config", "user.name", "Omega Test"], cwd=self.work, check=True)
        self.target = Path(self.work) / "algo.py"
        self.target.write_text(
            "def score():\n"
            "    # baseline slow/bloated\n"
            "    a = 10\n"
            "    b = 5\n"
            "    c = 5\n"
            "    return a + b + c\n"
            "if __name__ == '__main__':\n"
            "    print('metric:', score())\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "algo.py"], cwd=self.work, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=self.work, check=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)

    def test_simplicity_criterion_logic(self) -> None:
        self.assertEqual(should_keep_hyperresearch(10.0, 8.0, 20, 25, direction="lower"), (True, "improved"))
        self.assertEqual(should_keep_hyperresearch(10.0, 10.0, 20, 15, direction="lower"), (True, "simplicity_win"))
        self.assertEqual(should_keep_hyperresearch(10.0, 10.0, 20, 20, direction="lower"), (False, "tie_no_simplification"))
        self.assertEqual(should_keep_hyperresearch(10.0, 12.0, 20, 10, direction="lower"), (False, "regressed"))
        self.assertEqual(should_keep_hyperresearch(0.80, 0.90, 20, 22, direction="higher"), (True, "improved"))

    def test_live_git_ratchet_keep_discard_simplify_and_crash(self) -> None:
        proposals = [
            # iter 1: strict improvement (20 -> 12) -> KEEP
            ("cut score to 12", "def score():\n    a = 6\n    b = 6\n    return a + b\nif __name__ == '__main__':\n    print('metric:', score())\n"),
            # iter 2: regression (12 -> 30) -> DISCARD + rollback
            ("bad regression", "def score():\n    return 30\nif __name__ == '__main__':\n    print('metric:', score())\n"),
            # iter 3: syntax crash -> CRASH + rollback
            ("broken syntax", "def score(:\n    return 1\n"),
            # iter 4: simplicity win (same 12, fewer lines) -> KEEP
            ("simplify same 12", "def score():\n    return 12\nif __name__ == '__main__':\n    print('metric:', score())\n"),
        ]
        idx = {"n": 0}

        def _prop(_code, _hist):
            item = proposals[idx["n"]]
            idx["n"] += 1
            return item

        res = run_hyperresearch(
            str(self.target),
            f"{sys.executable} algo.py",
            direction="lower",
            iterations=4,
            budget_sec=10,
            repo_dir=self.work,
            tag="unit1",
            proposer=_prop,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["branch"], "hyperresearch/unit1")
        self.assertEqual(res["baseline_metric"], 20.0)
        self.assertEqual(res["best_metric"], 12.0)
        self.assertEqual(res["kept"], 2)
        self.assertEqual(res["discarded"], 1)
        self.assertEqual(res["crashed"], 1)
        self.assertLess(res["best_loc"], res["baseline_loc"])
        self.assertTrue(os.path.isfile(res["results_tsv"]))
        # File on disk matches the simplicity-win final commit
        self.assertIn("return 12", self.target.read_text(encoding="utf-8"))
        # Git log has init + 2 kept commits
        log_out = subprocess.run(["git", "log", "--oneline"], cwd=self.work, capture_output=True, text=True, check=True).stdout
        self.assertEqual(len(log_out.strip().splitlines()), 3)

    def test_cli_offline_baseline_roundtrip(self) -> None:
        r = subprocess.run(
            [
                sys.executable,
                os.path.join(REPO_ROOT, "exocortex", "self_evolve.py"),
                "hyperresearch",
                str(self.target),
                "--metric-cmd",
                f"{sys.executable} algo.py",
                "--iterations",
                "1",
                "--tag",
                "cli_smoke",
                "--offline",
            ],
            cwd=self.work,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["baseline_metric"], 20.0)
        self.assertEqual(data["best_metric"], 20.0)


if __name__ == "__main__":
    unittest.main()
