"""Comprehensive tests for the Unified Error & Tool-Denial Ledger."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from omega_core import get_paths
from omega_core.error_ledger import (
    get_error_stats,
    parse_exit_code,
    query_errors,
    record_error_event,
    resolve_model_name,
    tool_errors_db_path,
    tool_errors_md_path,
)
from omega_core.errors import swallow


class TestErrorLedger(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "vfs")
        os.makedirs(base, exist_ok=True)
        self.tmp = tempfile.mkdtemp(prefix="omega_ledger_test_", dir=base)
        self.paths = get_paths(omega_home=self.tmp)
        os.makedirs(self.paths.state_dir, exist_ok=True)
        self._old_env = {k: os.environ.get(k) for k in ("OMEGA_HOME", "OMEGA_IS_TEST", "OMEGA_TEST", "OMEGA_MODEL")}
        os.environ["OMEGA_HOME"] = self.tmp
        os.environ.pop("OMEGA_IS_TEST", None)
        os.environ.pop("OMEGA_TEST", None)
        os.environ.pop("OMEGA_MODEL", None)

    def tearDown(self) -> None:
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_wal_mode_and_schema_and_secret_scrubbing(self) -> None:
        secret_ghp = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1L2"
        secret_sk = "s" + "k-" + "Z9y8X7w6V5u4T3s2R1q0P9O8"
        secret_aiza = "AI" + "za" + "SyB1234567890abcdefghijk"
        rid = record_error_event(
            source="pre_tool_guard",
            tool="run_command",
            decision="deny",
            exit_code=None,
            error_class="SECRET_LEAK",
            reason=f"Blocked token={secret_ghp} Bearer {secret_sk} api_key={secret_aiza}",
            cmd_preview=f"curl -H 'Authorization: Bearer {secret_sk}' https://example.com password=MySuperSecret123",
            conv_id="live-conv-1234",
            model="gemini-helium-high",
            paths=self.paths,
        )
        self.assertGreater(rid, 0)

        db_path = tool_errors_db_path(self.paths)
        md_path = tool_errors_md_path(self.paths)
        self.assertTrue(os.path.isfile(db_path))
        self.assertTrue(os.path.isfile(md_path))

        conn = sqlite3.connect(db_path)
        try:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")
            row = conn.execute(
                "SELECT model, source, tool, decision, error_class, reason, cmd_preview, is_test FROM tool_errors WHERE id=?",
                (rid,),
            ).fetchone()
        finally:
            conn.close()

        self.assertEqual(row[0], "gemini-helium-high")
        self.assertEqual(row[1], "pre_tool_guard")
        self.assertEqual(row[2], "run_command")
        self.assertEqual(row[3], "deny")
        self.assertEqual(row[4], "SECRET_LEAK")
        self.assertEqual(row[7], 0)
        for sec in (secret_ghp, secret_sk, secret_aiza, "MySuperSecret123"):
            self.assertNotIn(sec, row[5])
            self.assertNotIn(sec, row[6])
        self.assertIn("[REDACTED_SECRET]", row[5])
        md = Path(md_path).read_text(encoding="utf-8")
        self.assertIn("SECRET_LEAK", md)
        self.assertIn("gemini-helium-high", md)
        for sec in (secret_ghp, secret_sk, secret_aiza, "MySuperSecret123"):
            self.assertNotIn(sec, md)

    def test_is_test_isolation_and_100_cap(self) -> None:
        record_error_event(
            source="pre_tool_guard",
            tool="read_file",
            decision="deny",
            error_class="TEST_ONLY_MARKER",
            reason="should stay hidden from TOOL_ERRORS.md",
            conv_id="test_synthetic_probe",
            paths=self.paths,
        )
        record_error_event(
            source="post_tool_audit",
            tool="run_command",
            decision="error",
            exit_code=2,
            error_class="EXPLICIT_TEST_MARKER",
            reason="explicitly flagged test",
            conv_id="real-looking-conv",
            is_test=True,
            paths=self.paths,
        )
        for i in range(115):
            record_error_event(
                source="post_tool_audit",
                tool="run_command",
                decision="error",
                exit_code=1,
                error_class=f"REAL_ERR_{i:03d}",
                reason=f"real failure {i}",
                conv_id="real-conv-cap",
                render=(i == 114),
                paths=self.paths,
            )

        md = Path(tool_errors_md_path(self.paths)).read_text(encoding="utf-8")
        self.assertNotIn("TEST_ONLY_MARKER", md)
        self.assertNotIn("EXPLICIT_TEST_MARKER", md)
        self.assertIn("REAL_ERR_114", md)
        self.assertIn("REAL_ERR_015", md)
        self.assertNotIn("REAL_ERR_014", md)

        stats = get_error_stats(self.paths)
        self.assertEqual(stats["real_total"], 115)
        self.assertEqual(stats["test_total"], 2)
        self.assertEqual(len(query_errors(limit=200, include_test=False, paths=self.paths)), 115)
        self.assertEqual(len(query_errors(limit=200, include_test=True, paths=self.paths)), 117)

    def test_resolve_model_from_transcript_tail(self) -> None:
        tfile = Path(self.tmp) / "transcript.jsonl"
        tfile.write_text(
            json.dumps({"step_index": 1, "model": "gemini-4-neon"}) + "\n"
            + json.dumps({"step_index": 2, "model": "gemini-helium-high"}) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(resolve_model_name(transcript_path=str(tfile)), "gemini-helium-high")
        self.assertEqual(resolve_model_name({"model": "override-model"}, transcript_path=str(tfile)), "override-model")
        self.assertEqual(parse_exit_code(output="Command exited with code 127\n"), 127)
        self.assertEqual(parse_exit_code(payload={"exit_code": 2}), 2)
        self.assertIsNone(parse_exit_code(output="all good"))

    def test_pre_tool_guard_captures_deny_and_empty(self) -> None:
        from adapters.antigem.pre_tool_guard import evaluate_pre_tool_raw

        rc, out = evaluate_pre_tool_raw("", caller_ring_raw="2", paths=self.paths)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["decision"], "deny")

        payload = json.dumps({
            "conversationId": "live-pre-conv",
            "model": "gemini-4-neon",
            "toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /"}},
        })
        rc2, out2 = evaluate_pre_tool_raw(payload, caller_ring_raw="2", paths=self.paths)
        self.assertEqual(rc2, 0)
        self.assertEqual(json.loads(out2)["decision"], "deny")

        rows = query_errors(source="pre_tool_guard", paths=self.paths)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["error_class"], "DESTRUCTIVE")
        self.assertEqual(rows[0]["model"], "gemini-4-neon")
        self.assertEqual(rows[1]["error_class"], "MALFORMED_INPUT")

    def test_post_tool_audit_captures_nonzero_stderr_and_omega_code(self) -> None:
        from adapters.antigem.post_tool_audit import process_post_tool_payload

        # 1. Clean exit 0 -> NOT recorded
        process_post_tool_payload(
            {
                "conversationId": "live-post-conv",
                "model": "gemini-helium-high",
                "toolCall": {"name": "run_command", "args": {"CommandLine": "echo ok"}},
                "output": "Command exited with code 0\nok\n",
            },
            paths=self.paths,
        )
        self.assertEqual(len(query_errors(paths=self.paths)), 0)

        # 1b. read_file whose text merely mentions "Command exited with code 1" -> NOT recorded
        process_post_tool_payload(
            {
                "conversationId": "live-post-conv",
                "model": "gemini-helium-high",
                "toolCall": {"name": "read_file", "args": {"Path": "/tmp/TOOL_ERRORS.md"}},
                "output": "Row 1: Command exited with code 1. Traceback (most recent call last):",
            },
            paths=self.paths,
        )
        self.assertEqual(len(query_errors(paths=self.paths)), 0)

        # 2. Non-zero exit without explicit "error" key
        process_post_tool_payload(
            {
                "conversationId": "live-post-conv",
                "model": "gemini-helium-high",
                "toolCall": {"name": "run_command", "args": {"CommandLine": "ls nonexistent_xyz"}},
                "output": "Command exited with code 2\nls: nonexistent_xyz: No such file or directory\n",
            },
            paths=self.paths,
        )
        # 3. Failed omega-code call with stderr
        process_post_tool_payload(
            {
                "conversationId": "live-post-conv",
                "model": "gemini-4-neon",
                "toolCall": {"name": "run_command", "args": {"CommandLine": "omega-code -c '1/0'"}},
                "stderr": "ZeroDivisionError: division by zero",
                "exit_code": 1,
            },
            paths=self.paths,
        )

        rows = query_errors(paths=self.paths)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["source"], "omega-code")
        self.assertEqual(rows[0]["exit_code"], 1)
        self.assertEqual(rows[0]["error_class"], "OMEGA_CODE_ERROR")
        self.assertEqual(rows[1]["source"], "post_tool_audit")
        self.assertEqual(rows[1]["exit_code"], 2)
        self.assertEqual(rows[1]["error_class"], "NON_ZERO_EXIT")

    def test_stop_verify_captures_blocks(self) -> None:
        from adapters.antigem.stop_verify import evaluate_stop

        res = evaluate_stop(
            {
                "conversationId": "live-stop-conv",
                "model": "gemini-helium-high",
                "fullyIdle": True,
                "continuationActive": False,
                "terminationReason": "NO_TOOL_CALL",
                "receipt": {"bad": True},
                "lastUserInput": "ship it",
            },
            paths=self.paths,
        )
        self.assertEqual(res["decision"], "continue")
        rows = query_errors(source="stop_verify", paths=self.paths)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["decision"], "continue")
        self.assertTrue(rows[0]["error_class"].startswith("RECEIPT_"))

    def test_errors_swallow_captures_non_hot_and_hot(self) -> None:
        swallow("unit_non_hot", ValueError("boom_non_hot"), hot=False, state_dir=self.paths.state_dir)
        swallow("unit_hot_tag", KeyError("boom_hot"), hot=True, state_dir=self.paths.state_dir)
        swallow("unit_hot_tag", KeyError("boom_hot_dup"), hot=True, state_dir=self.paths.state_dir)

        rows = query_errors(source="errors.swallow", paths=self.paths)
        self.assertEqual(len(rows), 2)
        tags = {r["tool"] for r in rows}
        self.assertEqual(tags, {"unit_non_hot", "unit_hot_tag"})

    def test_native_c_pre_tool_fail_closed_spool_and_flush(self) -> None:
        pre_bin = Path.home() / ".local" / "bin" / "omega-pre-tool"
        if not os.access(pre_bin, os.X_OK):
            self.skipTest("omega-pre-tool binary missing")
        env = dict(os.environ)
        env["OMEGA_HOME"] = self.tmp
        env["OMEGA_REPO"] = str(REPO)
        env["OMEGA_CALLER_RING"] = "2"
        env["OMEGA_GUARD_SCRIPT"] = str(Path(self.tmp) / "nonexistent_guard.py")
        env["OMEGA_MODEL"] = "gemini-helium-high"
        fake_pat = "gh" + "p_" + "SECRET1234567890123456"
        payload = json.dumps({
            "conversationId": "live-c-deny-conv",
            "toolCall": {"name": "run_command", "args": {"CommandLine": f"echo hi {fake_pat}"}},
        })
        pr = subprocess.run([str(pre_bin)], input=payload, text=True, capture_output=True, env=env, timeout=10)
        self.assertEqual(pr.returncode, 0)
        self.assertEqual(json.loads(pr.stdout)["decision"], "deny")

        rows = query_errors(source="omega-pre-tool", paths=self.paths)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["error_class"], "NATIVE_GUARD_EXIT")
        self.assertEqual(rows[0]["model"], "gemini-helium-high")
        self.assertNotIn(fake_pat, rows[0]["cmd_preview"])
        md = Path(tool_errors_md_path(self.paths)).read_text(encoding="utf-8")
        self.assertIn("omega-pre-tool", md)
        self.assertIn("NATIVE_GUARD_EXIT", md)

    def test_omega_code_cli_failure_recorded(self) -> None:
        env = dict(os.environ)
        env["OMEGA_HOME"] = self.tmp
        env["OMEGA_CONV_ID"] = "live-ocode-conv"
        env["OMEGA_MODEL"] = "gemini-helium-high"
        env["OMEGA_NO_DAEMON"] = "1"
        pr = subprocess.run(
            [str(Path.home() / ".local" / "bin" / "omega-code"), "-"],
            input="raise RuntimeError('live_omega_code_boom')\n",
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
        )
        self.assertNotEqual(pr.returncode, 0)
        rows = query_errors(source="omega-code", paths=self.paths)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["error_class"], "RuntimeError")
        self.assertEqual(rows[0]["exit_code"], 1)
        self.assertIn("live_omega_code_boom", rows[0]["reason"])

    def test_hot_path_append_latency(self) -> None:
        record_error_event(source="bench", tool="t", decision="error", error_class="B", reason="warmup", conv_id="live-bench", render=False, paths=self.paths)
        t0 = time.perf_counter()
        for i in range(50):
            record_error_event(source="bench", tool="t", decision="error", error_class="B", reason=f"r{i}", conv_id="live-bench", render=False, paths=self.paths)
        per_call_ms = (time.perf_counter() - t0) * 1000.0 / 50.0
        print(f"\n[bench] error_ledger hot-path append: {per_call_ms:.2f} ms/call")
        self.assertLess(per_call_ms, 10.0, f"hot-path append too slow: {per_call_ms:.2f}ms/call")


if __name__ == "__main__":
    unittest.main()
