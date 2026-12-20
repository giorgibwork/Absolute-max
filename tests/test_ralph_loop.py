"""Unmocked tests for omega_core.ralph_loop (unattended multi-hour runner)."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from omega_core.ralph_loop import get_ralph_status, run_ralph_loop


class TestRalphLoop(unittest.TestCase):
    def test_stuck_loop_detection_halts_spin(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            res = run_ralph_loop(
                "spin_test",
                [sys.executable, "-c", "print('same error every time'); raise SystemExit(1)"],
                max_iters=10,
                max_same_state=3,
                max_consecutive_failures=10,
                backoff_s=0.0,
                root=root,
            )
            self.assertEqual(res["status"], "STUCK_LOOP")
            self.assertEqual(res["iter"], 3)
            self.assertEqual(res["same_state_streak"], 3)

    def test_completion_on_done_file_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            counter_file = root / "count.txt"
            done_file = root / "DONE"
            script = (
                f"from pathlib import Path; "
                f"c = Path({str(counter_file)!r}); "
                f"n = int(c.read_text()) + 1 if c.exists() else 1; "
                f"c.write_text(str(n)); "
                f"print(f'step={{n}}'); "
                f"Path({str(done_file)!r}).write_text('ok') if n >= 3 else None"
            )
            # First run stops at max_iters=2
            r1 = run_ralph_loop(
                "resume_test",
                [sys.executable, "-c", script],
                max_iters=2,
                backoff_s=0.0,
                done_file=str(done_file),
                root=root,
            )
            self.assertEqual(r1["status"], "MAX_ITERS_REACHED")
            self.assertEqual(r1["iter"], 2)

            # Bump max_iters in checkpoint and resume -> completes on iter 3
            st_path = root / "resume_test" / "state.json"
            st_path.write_text(st_path.read_text().replace('"max_iters": 2', '"max_iters": 5'))
            r2 = run_ralph_loop("resume_test", [], resume=True, root=root)
            self.assertEqual(r2["status"], "COMPLETED")
            self.assertEqual(r2["iter"], 3)

            st = get_ralph_status("resume_test", root=root)
            self.assertEqual(st["status"], "COMPLETED")


if __name__ == "__main__":
    unittest.main()
