"""Unit tests for omega_core/antirot.py (stdout compression, parallel workers, STATE.md checkpoints)."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from omega_core.antirot import (
    compress_output,
    run_compressed,
    run_parallel_workers,
    write_state_checkpoint,
)


class AntiRotTests(unittest.TestCase):
    def test_compress_500_lines_success(self) -> None:
        raw = "\n".join(f"line-{i}" for i in range(500))
        out = compress_output(raw, returncode=0, max_lines=24, log_path="/tmp/x.log")
        lines = out.splitlines()
        self.assertLessEqual(len(lines), 24)
        self.assertIn("compressed", out)
        self.assertIn("line-0", out)
        self.assertIn("line-499", out)

    def test_compress_failure_keeps_error_lines(self) -> None:
        noise = [f"ok-step-{i}" for i in range(200)]
        noise[50] = "AssertionError: expected 1 got 2"
        raw = "\n".join(noise)
        out = compress_output(raw, returncode=1, max_lines=24, log_path="/tmp/err.log")
        self.assertIn("AssertionError: expected 1 got 2", out)
        self.assertIn("exit=1", out)

    def test_run_compressed_writes_full_log(self) -> None:
        res = run_compressed([sys.executable, "-c", "for i in range(120): print(f'row-{i}')"])
        self.assertTrue(res["ok"])
        self.assertEqual(res["raw_lines"], 120)
        self.assertLessEqual(res["compressed_lines"], 28)
        self.assertTrue(os.path.isfile(res["log_path"]))

    def test_parallel_workers_isolate_env_and_return_results(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake_agy = os.path.join(td, "fake_agy")
            with open(fake_agy, "w", encoding="utf-8") as f:
                f.write(
                    f"#!{sys.executable}\n"
                    "import os, sys\n"
                    "print('OK', os.environ.get('OMEGA_VERBOSE_SESSION'), sys.argv[-1].splitlines()[-1])\n"
                )
            os.chmod(fake_agy, os.stat(fake_agy).st_mode | stat.S_IEXEC)
            outs = run_parallel_workers(["angle-A", "angle-B", "angle-C"], agy_bin=fake_agy)
            self.assertEqual(len(outs), 3)
            self.assertTrue(all(o["ok"] for o in outs))
            self.assertIn("OK 0 angle-A", outs[0]["output"])
            self.assertIn("OK 0 angle-C", outs[2]["output"])

    def test_state_checkpoint_respects_threshold_and_writes_md(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(["git", "init", "-q", td], check=True)
            subprocess.run(["git", "-C", td, "config", "user.email", "t@o.local"], check=True)
            subprocess.run(["git", "-C", td, "config", "user.name", "Test"], check=True)
            p = os.path.join(td, "a.py")
            with open(p, "w", encoding="utf-8") as f:
                f.write("x = 1\n")
            subprocess.run(["git", "-C", td, "add", "a.py"], check=True)
            subprocess.run(["git", "-C", td, "commit", "-q", "-m", "init"], check=True)

            small = os.path.join(td, "small.jsonl")
            with open(small, "w", encoding="utf-8") as f:
                f.write("hello\n")
            r_skip = write_state_checkpoint(td, transcript_path=small, threshold_bytes=1000)
            self.assertFalse(r_skip["written"])

            r_ok = write_state_checkpoint(td, objective="Ship anti-rot", force=True)
            self.assertTrue(r_ok["written"])
            with open(r_ok["path"], encoding="utf-8") as fh:
                txt = fh.read()
            self.assertIn("Ship anti-rot", txt)
            self.assertIn("init", txt)


if __name__ == "__main__":
    unittest.main()
