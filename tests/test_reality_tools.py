"""Unit tests for omega_core/reality_tools.py (omega-probe, omega-ab, omega-diffstat)."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from omega_core.reality_tools import run_ab_bench, run_diffstat, run_probe


class RealityToolsTests(unittest.TestCase):
    def test_probe_pass_and_fail(self) -> None:
        r_ok = run_probe(f'{sys.executable} -c "print(\'hello 42\')"', expect_rc=0, match=r"hello \d+")
        self.assertTrue(r_ok["ok"])
        self.assertTrue(r_ok["line"].startswith("PASS"))

        r_bad = run_probe(f'{sys.executable} -c "print(\'nope\')"', expect_rc=0, match=r"expected")
        self.assertFalse(r_bad["ok"])
        self.assertTrue(r_bad["line"].startswith("FAIL"))

        r_forbid = run_probe(f'{sys.executable} -c "print(\'ERROR: boom\')"', not_match=r"ERROR:")
        self.assertFalse(r_forbid["ok"])

    def test_ab_bench_picks_faster_winner(self) -> None:
        slow = f'{sys.executable} -c "import time; time.sleep(0.15)"'
        fast = f'{sys.executable} -c "pass"'
        r = run_ab_bench(slow, fast, runs=3)
        self.assertTrue(r["ok"])
        self.assertEqual(r["winner"], "B")
        self.assertIn("WINNER: B", r["text"])

    def test_diffstat_detects_radical_subtraction_and_stubs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(["git", "init", "-q", td], check=True)
            subprocess.run(["git", "-C", td, "config", "user.email", "t@o.local"], check=True)
            subprocess.run(["git", "-C", td, "config", "user.name", "Test"], check=True)
            p = os.path.join(td, "mod.py")
            with open(p, "w", encoding="utf-8") as f:
                f.write("\n".join(f"x_{i} = {i}" for i in range(20)) + "\n")
            subprocess.run(["git", "-C", td, "add", "mod.py"], check=True)
            subprocess.run(["git", "-C", td, "commit", "-q", "-m", "init"], check=True)

            # Radical subtraction with zero stubs
            with open(p, "w", encoding="utf-8") as f:
                f.write("x = 1\n")
            r_sub = run_diffstat(td)
            self.assertTrue(r_sub["ok"])
            self.assertLess(r_sub["net"], 0)
            self.assertIn("RADICAL SUBTRACTION", r_sub["line"])

            # Inject stub -> caught deterministically
            with open(p, "w", encoding="utf-8") as f:
                f.write("def foo():\n    raise NotImplementedError\n")
            r_stub = run_diffstat(td)
            self.assertFalse(r_stub["ok"])
            self.assertEqual(len(r_stub["stubs"]), 1)


if __name__ == "__main__":
    unittest.main()
