"""Unit tests for omega_core/tx_gate.py and stop_verify.py transactional quarantine."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest

from omega_core import get_paths
from omega_core.tx_gate import (
    audit_research_lanes,
    benchmark_receipt,
    py_compile_dirty,
    quarantine_dirty_edits,
)


def _init_git_repo(root: str) -> None:
    subprocess.run(["git", "init", "-q", root], check=True)
    subprocess.run(["git", "-C", root, "config", "user.email", "test@omega.local"], check=True)
    subprocess.run(["git", "-C", root, "config", "user.name", "Omega Test"], check=True)
    p = os.path.join(root, "app.py")
    with open(p, "w", encoding="utf-8") as f:
        f.write("def ok():\n    return 1\n")
    subprocess.run(["git", "-C", root, "add", "app.py"], check=True)
    subprocess.run(["git", "-C", root, "commit", "-q", "-m", "init"], check=True)


class TxGateTests(unittest.TestCase):
    def test_py_compile_catches_syntax_error_and_quarantines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            state = os.path.join(tmp, "state")
            os.makedirs(repo)
            _init_git_repo(repo)

            # Inject broken syntax into tracked file
            app = os.path.join(repo, "app.py")
            with open(app, "w", encoding="utf-8") as f:
                f.write("def broken(:\n    return 1\n")

            chk = py_compile_dirty(repo)
            self.assertFalse(chk["ok"])
            self.assertEqual(chk["errors"][0]["file"], "app.py")

            # Quarantine with restore=True saves recoverable patch AND restores clean tracked file
            rec = quarantine_dirty_edits(repo, state, "conv-1", "syntax broken", restore=True)
            self.assertTrue(os.path.isfile(rec["patch_path"]))
            self.assertTrue(os.path.isfile(rec["receipt_path"]))
            self.assertTrue(rec["reverted"])
            self.assertTrue(py_compile_dirty(repo)["ok"])

    def test_audit_research_lanes_rejects_seo_and_stale(self) -> None:
        seo_only = [
            {"url": "https://medium.com/foo/bar-2026", "title": "10 Tips"},
            {"url": "https://geeksforgeeks.org/python-tips", "title": "Basics"},
            {"url": "https://github.com/org/repo/issues/1", "title": "Old bug 2019"},
        ]
        res_bad = audit_research_lanes(seo_only, current_year=2026)
        self.assertFalse(res_bad["ok"])
        self.assertEqual(res_bad["status"], "INSUFFICIENT_SIGNAL")
        self.assertEqual(res_bad["dropped_seo"], 2)
        self.assertEqual(res_bad["dropped_stale"], 1)

        orthogonal = [
            {"url": "https://github.com/org/repo/issues/99", "title": "2026 race regression"},
            {"url": "https://arxiv.org/abs/2601.12345", "title": "2026 harness paper"},
            {"url": "https://habr.com/ru/articles/999999/", "title": "2026 Android scheduler"},
        ]
        res_ok = audit_research_lanes(orthogonal, current_year=2026)
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["status"], "OK")
        self.assertGreaterEqual(len(res_ok["lanes"]), 3)

    def test_benchmark_receipt_rewards_radical_subtraction(self) -> None:
        rec = benchmark_receipt(
            "hook_p50_ms",
            baseline=6.0,
            after=5.9,
            lower_is_better=True,
            net_loc=-1200,
            tests_passed=True,
        )
        self.assertTrue(rec["radical_subtraction_win"])
        self.assertTrue(rec["accepted"])

        rec_fail = benchmark_receipt(
            "hook_p50_ms",
            baseline=6.0,
            after=3.0,
            lower_is_better=True,
            net_loc=-100,
            tests_passed=False,
        )
        self.assertFalse(rec_fail["accepted"])

    def test_stop_verify_quarantines_after_max_continues(self) -> None:
        from adapters.antigem.stop_verify import MAX_STOP_CONTINUES, evaluate_stop

        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            home = os.path.join(tmp, "omega_home")
            os.makedirs(repo)
            _init_git_repo(repo)
            with open(os.path.join(repo, "app.py"), "w", encoding="utf-8") as f:
                f.write("def changed():\n    return 2\n")

            old_env = os.environ.get("OMEGA_HOME")
            os.environ["OMEGA_HOME"] = home
            try:
                p = get_paths()
                iso_state = os.path.join(home, "state")
                p_custom = type(p)(
                    **{**p.__dict__, "repo_root": repo, "state_dir": iso_state}
                )
                os.makedirs(p_custom.state_dir, exist_ok=True)
                st_file = os.path.join(p_custom.state_dir, "c1.json")
                with open(st_file, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "code_edited": True,
                            "tests_passed": False,
                            "stop_continues": MAX_STOP_CONTINUES,
                        },
                        f,
                    )
                out = evaluate_stop(
                    {"conversationId": "c1", "fullyIdle": True, "terminationReason": "NO_TOOL_CALL"},
                    paths=p_custom,
                )
                self.assertEqual(out["decision"], "stop")
                qdir = os.path.join(p_custom.state_dir, "quarantine")
                self.assertTrue(os.path.isdir(qdir))
                patches = [x for x in os.listdir(qdir) if x.endswith(".patch")]
                self.assertEqual(len(patches), 1)
            finally:
                if old_env is None:
                    os.environ.pop("OMEGA_HOME", None)
                else:
                    os.environ["OMEGA_HOME"] = old_env




class TestPreToolGuardTxGate(unittest.TestCase):
    def test_pre_tool_guard_enforces_action_constraints(self) -> None:
        import json
        import os
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        repo = Path(__file__).resolve().parent.parent
        guard = repo / "adapters" / "antigem" / "pre_tool_guard.py"
        with tempfile.TemporaryDirectory() as td:
            cfile = Path(td) / "constraints.json"
            cfile.write_text(
                json.dumps({"max_hours_to_close": 2.0, "max_stake": 50.0, "forbidden_terms": ["rm -rf"]}),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["OMEGA_ACTION_CONSTRAINTS_FILE"] = str(cfile)
            bad_payload = json.dumps({
                "conversationId": "txgate_test",
                "toolCall": {
                    "name": "read_file",
                    "args": {"Path": str(repo / "README.md"), "hours_to_close": 17520.0, "stake": 10.0},
                },
            })
            r_bad = subprocess.run(
                [sys.executable, str(guard)],
                input=bad_payload,
                capture_output=True,
                text=True,
                env=env,
                timeout=15,
            )
            self.assertEqual(r_bad.returncode, 0, r_bad.stderr)
            out_bad = json.loads(r_bad.stdout)
            self.assertEqual(out_bad.get("decision"), "deny", out_bad)
            self.assertIn("EXPIRY_EXCEEDS_MAX_HOURS", out_bad.get("reason", ""))

            ok_payload = json.dumps({
                "conversationId": "txgate_test",
                "toolCall": {
                    "name": "read_file",
                    "args": {"Path": str(repo / "README.md"), "hours_to_close": 1.5, "stake": 25.0},
                },
            })
            r_ok = subprocess.run(
                [sys.executable, str(guard)],
                input=ok_payload,
                capture_output=True,
                text=True,
                env=env,
                timeout=15,
            )
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
            out_ok = json.loads(r_ok.stdout)
            self.assertIn(out_ok.get("decision"), ("allow", "auto_approve"), out_ok)


if __name__ == "__main__":
    unittest.main()
