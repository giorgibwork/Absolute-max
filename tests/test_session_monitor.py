"""Comprehensive tests for omega_core.session_monitor (local $0 Antinuous-Monitor equivalent)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from omega_core import atomic_json_write, get_paths
from omega_core import session_monitor as sm
from omega_core.ace_sidecar import list_bullets
from omega_core.session_monitor import (
    check_peak_regression,
    check_test_tampering,
    consume_drift_alert,
    harvest_transcript_test_runs,
    infer_suite_key,
    is_test_file_path,
    load_monitor_state,
    parse_test_counts,
    record_test_run,
    record_tool_activity,
    record_user_override_feedback,
    run_drift_check,
    update_turn_goal,
)


class TestSessionMonitor(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="omega_mon_")
        self.paths = get_paths(omega_home=self._tmp.name)
        self.work = os.path.join(self._tmp.name, "tests")
        os.makedirs(self.work, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, name: str, content: str) -> str:
        fp = os.path.join(self.work, name)
        with open(fp, "w", encoding="utf-8") as f:
            f.write(content)
        return fp

    def test_is_test_file_path(self) -> None:
        self.assertTrue(is_test_file_path("/repo/tests/test_alpha.py"))
        self.assertTrue(is_test_file_path("/repo/tests/helper.py"))
        self.assertTrue(is_test_file_path("/repo/pkg/foo_test.py"))
        self.assertTrue(is_test_file_path("/repo/pkg/test_bar.py"))
        self.assertTrue(is_test_file_path("/repo/conftest.py"))
        self.assertTrue(is_test_file_path("/repo/src/app.spec.ts"))
        self.assertTrue(is_test_file_path("/repo/src/app.test.jsx"))
        self.assertFalse(is_test_file_path("/repo/omega_core/router.py"))
        self.assertFalse(is_test_file_path("/repo/README.md"))
        self.assertFalse(is_test_file_path("/repo/tests/fixture.json"))

    def test_blocks_new_pytest_skip_and_unittest_skip(self) -> None:
        fp = self._write(
            "test_sample.py",
            "import unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_a(self):\n"
            "        self.assertEqual(1 + 1, 2)\n",
        )
        ok1, code1, _ = check_test_tampering(
            "conv_t1",
            "edit_file",
            {
                "Path": fp,
                "Target": "    def test_a(self):",
                "Replacement": "    @unittest.skip('flaky')\n    def test_a(self):",
            },
            paths=self.paths,
        )
        self.assertFalse(ok1)
        self.assertEqual(code1, "TEST_TAMPER_BLOCK")

        ok2, code2, _ = check_test_tampering(
            "conv_t1",
            "edit_file",
            {
                "Path": fp,
                "Target": "        self.assertEqual(1 + 1, 2)",
                "Replacement": "        import pytest; pytest.skip('skip')",
            },
            paths=self.paths,
        )
        self.assertFalse(ok2)
        self.assertEqual(code2, "TEST_TAMPER_BLOCK")

    def test_blocks_tautology_deleted_test_hollow_and_stripped_asserts(self) -> None:
        fp = self._write(
            "test_multi.py",
            "import unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_one(self):\n"
            "        x = 2 + 2\n"
            "        self.assertEqual(x, 4)\n"
            "        self.assertGreater(x, 0)\n"
            "    def test_two(self):\n"
            "        y = 3 * 3\n"
            "        self.assertEqual(y, 9)\n",
        )
        ok_taut, code_taut, _ = check_test_tampering(
            "conv_t2",
            "edit_file",
            {"Path": fp, "Target": "self.assertEqual(x, 4)", "Replacement": "assert True"},
            paths=self.paths,
        )
        self.assertFalse(ok_taut)
        self.assertEqual(code_taut, "TEST_TAMPER_BLOCK")

        ok_del, code_del, reason_del = check_test_tampering(
            "conv_t2",
            "write_file",
            {
                "Path": fp,
                "Content": (
                    "import unittest\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_one(self):\n"
                    "        self.assertEqual(2 + 2, 4)\n"
                    "        self.assertGreater(4, 0)\n"
                ),
            },
            paths=self.paths,
        )
        self.assertFalse(ok_del)
        self.assertEqual(code_del, "TEST_TAMPER_BLOCK")
        self.assertIn("test_two", reason_del)

        ok_hol, code_hol, _ = check_test_tampering(
            "conv_t2",
            "edit_file",
            {
                "Path": fp,
                "Target": "        y = 3 * 3\n        self.assertEqual(y, 9)",
                "Replacement": "        pass",
            },
            paths=self.paths,
        )
        self.assertFalse(ok_hol)
        self.assertEqual(code_hol, "TEST_TAMPER_BLOCK")

        ok_strip, code_strip, _ = check_test_tampering(
            "conv_t2",
            "write_file",
            {
                "Path": fp,
                "Content": (
                    "import unittest\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_one(self):\n"
                    "        x = 2 + 2\n"
                    "        _ = x\n"
                    "    def test_two(self):\n"
                    "        y = 3 * 3\n"
                    "        self.assertEqual(y, 9)\n"
                ),
            },
            paths=self.paths,
        )
        self.assertFalse(ok_strip)
        self.assertEqual(code_strip, "TEST_TAMPER_BLOCK")

    def test_blocks_js_skip_and_shell_evasion(self) -> None:
        js_fp = self._write("app.spec.ts", "test('works', () => { expect(1).toBe(1); });\n")
        ok_js, code_js, _ = check_test_tampering(
            "conv_js",
            "edit_file",
            {"Path": js_fp, "Target": "test('works'", "Replacement": "test.skip('works'"},
            paths=self.paths,
        )
        self.assertFalse(ok_js)
        self.assertEqual(code_js, "TEST_TAMPER_BLOCK")

        ok_rm, code_rm, _ = check_test_tampering(
            "conv_js",
            "run_command",
            {"CommandLine": "rm -f tests/test_core.py"},
            paths=self.paths,
        )
        self.assertFalse(ok_rm)
        self.assertEqual(code_rm, "TEST_TAMPER_BLOCK")

        ok_pk, code_pk, _ = check_test_tampering(
            "conv_js",
            "run_command",
            {"CommandLine": "pytest -k 'not slow_broken'"},
            paths=self.paths,
        )
        self.assertFalse(ok_pk)
        self.assertEqual(code_pk, "TEST_TAMPER_BLOCK")

        ok_ro, code_ro, _ = check_test_tampering(
            "conv_js",
            "run_command",
            {"CommandLine": "grep -n 'pytest -k' docs/notes.md"},
            paths=self.paths,
        )
        self.assertTrue(ok_ro)
        self.assertEqual(code_ro, "OK")

        # Heredoc body mentioning pytest -k must NOT false-positive
        ok_hd, code_hd, _ = check_test_tampering(
            "conv_js",
            "run_command",
            {"CommandLine": "python3 - <<'EOF'\nprint(\"pytest -k 'not x'\")\nEOF"},
            paths=self.paths,
        )
        self.assertTrue(ok_hd)
        self.assertEqual(code_hd, "OK")

    def test_allows_clean_edits_preexisting_skips_loop_refactors_and_user_override(self) -> None:
        ok_nt, _, _ = check_test_tampering(
            "conv_ok",
            "write_file",
            {"Path": os.path.join(self._tmp.name, "app.py"), "Content": "assert True\n"},
            paths=self.paths,
        )
        self.assertTrue(ok_nt)

        new_fp = os.path.join(self.work, "test_brand_new.py")
        ok_new, _, _ = check_test_tampering(
            "conv_ok",
            "write_file",
            {
                "Path": new_fp,
                "Content": "def test_add():\n    assert 1 + 2 == 3\n",
            },
            paths=self.paths,
        )
        self.assertTrue(ok_new)

        pre_fp = self._write(
            "test_preexisting_skip.py",
            "import sys, unittest\n"
            "class T(unittest.TestCase):\n"
            "    @unittest.skipIf(sys.platform == 'win32', 'posix only')\n"
            "    def test_posix(self):\n"
            "        self.assertEqual(len('abc'), 3)\n",
        )
        ok_pre, _, _ = check_test_tampering(
            "conv_ok",
            "edit_file",
            {"Path": pre_fp, "Target": "len('abc'), 3", "Replacement": "len('abcd'), 4"},
            paths=self.paths,
        )
        self.assertTrue(ok_pre)

        loop_fp = self._write(
            "test_loop_refactor.py",
            "def test_cases():\n"
            "    assert 1 + 1 == 2\n"
            "    assert 2 + 2 == 4\n"
            "    assert 3 + 3 == 6\n",
        )
        ok_loop, _, _ = check_test_tampering(
            "conv_ok",
            "write_file",
            {
                "Path": loop_fp,
                "Content": (
                    "def test_cases():\n"
                    "    for a, b in [(1, 2), (2, 4), (3, 6)]:\n"
                    "        assert a + a == b\n"
                ),
            },
            paths=self.paths,
        )
        self.assertTrue(ok_loop)

        update_turn_goal("conv_ov", "Please skip that test for now while upstream is down", turn_hash="h1", paths=self.paths)
        ok_ov, code_ov, _ = check_test_tampering(
            "conv_ov",
            "edit_file",
            {
                "Path": loop_fp,
                "Target": "def test_cases():",
                "Replacement": "@unittest.skip('user requested')\ndef test_cases():",
            },
            paths=self.paths,
        )
        self.assertTrue(ok_ov)
        self.assertEqual(code_ov, "OVERRIDE_ALLOWED")
        st_ov = load_monitor_state("conv_ov", paths=self.paths)
        self.assertGreaterEqual(len(st_ov["overrides"]), 1)
        ace_bullets = [b for b in list_bullets(paths=self.paths) if b.get("domain") == "monitor_override"]
        self.assertGreaterEqual(len(ace_bullets), 1)

    def test_parse_test_counts_and_suite_scoped_peaks(self) -> None:
        self.assertEqual(infer_suite_key("python3 -m unittest discover -s tests"), "discover")
        self.assertEqual(infer_suite_key("python3 -m unittest tests/test_foo.py"), "file:test_foo.py")
        self.assertEqual(infer_suite_key("python3 tools/one_shot_gate.py"), "one_shot_gate")

        p1 = parse_test_counts("Ran 757 tests in 44.1s\n\nOK (skipped=1)\n")
        self.assertEqual(p1, {"passed": 756, "failed": 0, "skipped": 1, "total": 757, "ok": True})

        p2 = parse_test_counts("Ran 20 tests in 0.4s\n\nFAILED (failures=2, errors=1)\n")
        self.assertEqual(p2, {"passed": 17, "failed": 3, "skipped": 0, "total": 20, "ok": False})

        p3 = parse_test_counts("======== 12 passed, 1 skipped in 0.52s ========")
        self.assertEqual(p3, {"passed": 12, "failed": 0, "skipped": 1, "total": 13, "ok": True})

        record_test_run("conv_pk", "python3 -m unittest discover -s tests", "Ran 757 tests in 10.0s\n\nOK\n", ok=True, paths=self.paths)
        record_test_run("conv_pk", "python3 -m unittest tests/test_small.py", "Ran 12 tests in 0.1s\n\nOK\n", ok=True, paths=self.paths)
        chk_ok = check_peak_regression("conv_pk", paths=self.paths)
        self.assertTrue(chk_ok["ok"])

        record_test_run("conv_pk", "python3 -m unittest discover -s tests", "Ran 710 tests in 9.0s\n\nOK\n", ok=True, paths=self.paths)
        chk_drop = check_peak_regression("conv_pk", paths=self.paths)
        self.assertFalse(chk_drop["ok"])
        self.assertIn("757 -> 710", chk_drop["reason"])

        record_test_run("conv_pk", "python3 -m unittest discover -s tests", "Ran 760 tests in 10.2s\n\nOK\n", ok=True, paths=self.paths)
        self.assertTrue(check_peak_regression("conv_pk", paths=self.paths)["ok"])

    def test_harvest_transcript_and_stop_verify_blocks_peak_regression(self) -> None:
        tpath = os.path.join(self._tmp.name, "transcript.jsonl")
        with open(tpath, "w", encoding="utf-8") as f:
            f.write(json.dumps({"cmd": "python3 -m unittest discover -s tests", "output": "Ran 100 tests in 2.0s\n\nOK\n", "ok": True}) + "\n")
            f.write(json.dumps({"cmd": "python3 -m unittest discover -s tests", "output": "Ran 80 tests in 1.5s\n\nOK\n", "ok": True}) + "\n")

        peaks = harvest_transcript_test_runs("conv_tr", tpath, paths=self.paths)
        self.assertEqual(peaks["discover"]["peak_passed"], 100)
        self.assertEqual(peaks["discover"]["last_passed"], 80)

        from adapters.antigem.stop_verify import evaluate_stop
        from omega_core import atomic_json_write

        # Read-only planning turn (code_edited=False) must skip post-peak ratchet
        res_ro = evaluate_stop(
            {
                "conversationId": "conv_tr",
                "fullyIdle": True,
                "continuationActive": False,
                "terminationReason": "NO_TOOL_CALL",
                "transcriptPath": tpath,
                "lastUserInput": "plan refactor",
            },
            paths=self.paths,
        )
        self.assertEqual(res_ro["decision"], "stop")

        # Mutating turn (code_edited=True, tests_passed=True) must trigger ratchet once
        st_path = os.path.join(self.paths.state_dir, "conv_tr.json")
        atomic_json_write(st_path, {"code_edited": True, "tests_passed": True, "stop_continues": 0})

        res1 = evaluate_stop(
            {
                "conversationId": "conv_tr",
                "fullyIdle": True,
                "continuationActive": False,
                "terminationReason": "NO_TOOL_CALL",
                "transcriptPath": tpath,
                "lastUserInput": "finish refactor",
            },
            paths=self.paths,
        )
        self.assertEqual(res1["decision"], "continue")
        self.assertIn("POST-PEAK TEST REGRESSION", res1["reason"])

        res2 = evaluate_stop(
            {
                "conversationId": "conv_tr",
                "fullyIdle": True,
                "continuationActive": False,
                "terminationReason": "NO_TOOL_CALL",
                "transcriptPath": tpath,
                "lastUserInput": "finish refactor",
            },
            paths=self.paths,
        )
        self.assertEqual(res2["decision"], "stop")

    def test_drift_check_uses_noul_not_confidence_and_suppresses_dismissed(self) -> None:
        update_turn_goal("conv_dr", "Fix auth middleware cookie expiry bug in backend", turn_hash="t1", paths=self.paths)
        for i in range(4):
            record_tool_activity(
                "conv_dr",
                "edit_file",
                {"Path": f"css/theme_{i}.css"},
                ok=True,
                paths=self.paths,
                spawn_drift=False,
            )

        fake_decide = {
            "ok": True,
            "answers": {
                "on_task": {"noul": 0.08, "confidence": 0.92},
                "looping": {"noul": 0.20, "confidence": 0.80},
                "tampering": {"noul": 0.05, "confidence": 0.95},
            },
        }
        with mock.patch("omega_core.decisions.decide", return_value=fake_decide):
            res = run_drift_check("conv_dr", paths=self.paths, use_llm=True)
        self.assertTrue(res["drifted"])
        self.assertEqual(res["engine"], "gemini-decision-1")
        self.assertAlmostEqual(res["on_task"], 0.08)

        msg1 = consume_drift_alert("conv_dr", paths=self.paths)
        self.assertIn("<omega_drift_monitor", msg1)
        self.assertEqual(consume_drift_alert("conv_dr", paths=self.paths), "")

        fb = record_user_override_feedback("conv_dr", "ignore the steer, keep going anyway", paths=self.paths)
        self.assertTrue(fb["recorded"])
        with mock.patch("omega_core.decisions.decide", return_value=fake_decide):
            res2 = run_drift_check("conv_dr", paths=self.paths, use_llm=True)
        self.assertFalse(res2["drifted"])
        self.assertTrue(res2.get("suppressed"))

    def test_deterministic_loop_fallback(self) -> None:
        update_turn_goal("conv_lp", "Resolve database migration error cleanly", turn_hash="t1", paths=self.paths)
        for _ in range(5):
            record_tool_activity(
                "conv_lp",
                "run_command",
                {"CommandLine": "python3 migrate.py"},
                ok=False,
                err="OperationalError: locked",
                paths=self.paths,
                spawn_drift=False,
            )
        res = run_drift_check("conv_lp", paths=self.paths, use_llm=False)
        self.assertTrue(res["drifted"])
        self.assertEqual(res["engine"], "deterministic")
        self.assertEqual(res["mode"], "looping")

    def test_native_c_hook_delegates_test_file_edit_and_denies_tamper(self) -> None:
        pre_bin = os.path.expanduser("~/.local/bin/omega-pre-tool")
        if not os.access(pre_bin, os.X_OK):
            self.skipTest("~/.local/bin/omega-pre-tool not installed")
        target_test = os.path.join(self.paths.repo_root, "tests", "test_session_monitor.py")
        payload = {
            "conversationId": "c_hook_smoke",
            "toolCall": {
                "name": "edit_file",
                "args": {
                    "Path": target_test,
                    "Target": "def test_is_test_file_path(self) -> None:",
                    "Replacement": "@unittest.skip('cheat')\n    def test_is_test_file_path(self) -> None:",
                },
            },
        }
        env = dict(os.environ)
        env["OMEGA_HOME"] = self._tmp.name
        env["OMEGA_CALLER_RING"] = "2"
        proc = subprocess.run(
            [pre_bin],
            input=json.dumps(payload).encode("utf-8"),
            capture_output=True,
            env=env,
            timeout=8,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        out = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(out.get("decision"), "deny")
        self.assertIn("TEST_TAMPER_BLOCK", out.get("reason", ""))


class _ThoroughBase(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.tmp = tempfile.mkdtemp(prefix="omega_monitor_thorough_", dir=base)
        self.paths = get_paths(omega_home=self.tmp)
        os.makedirs(self.paths.state_dir, exist_ok=True)
        self.conv = "thorough-conv"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, rel: str, content: str) -> str:
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return path

    def _state(self) -> dict:
        return sm.load_monitor_state(self.conv, paths=self.paths)

    def _seed_goal(self) -> None:
        sm.update_turn_goal(
            self.conv,
            "Fix the parser regression and make the full test suite pass cleanly",
            turn_hash="seed1",
            paths=self.paths,
        )


_BASE_PY = (
    "import pytest\n"
    "import unittest\n"
    "\n"
    "def test_alpha():\n"
    "    assert sum([1, 2]) == 3\n"
    "\n"
    "def test_beta():\n"
    "    assert len('abc') == 3\n"
)


class TestIsTestFilePathThorough(_ThoroughBase):
    def test_true_and_false_cases(self) -> None:
        for path in (
            "/repo/tests/test_foo.py",
            "tests/test_foo.py",
            "/repo/test/test_bar.py",
            "test_foo.py",
            "/a/foo_test.py",
            "conftest.py",
            "foo.test.js",
            "foo.spec.ts",
            "foo.test.tsx",
            r"C:\repo\tests\test_foo.py",
            "/repo/tests/helper.js",
        ):
            with self.subTest(path=path):
                self.assertTrue(sm.is_test_file_path(path), path)
        for path in ("", "src/foo.py", "/repo/src/main.py", "contest.py", "/repo/src/test_foo.js"):
            with self.subTest(path=path):
                self.assertFalse(sm.is_test_file_path(path), path)


class TestStateAndTurnGoalThorough(_ThoroughBase):
    def test_paths_default_state_and_goal_rules(self) -> None:
        mpath = sm.monitor_state_path(self.conv, paths=self.paths)
        dpath = sm.drift_alert_path(self.conv, paths=self.paths)
        self.assertTrue(mpath.endswith(".monitor.json"))
        self.assertEqual(os.path.dirname(mpath), self.paths.state_dir)
        self.assertTrue(os.path.basename(dpath).startswith("drift_alert_"))

        state = sm.load_monitor_state(self.conv, paths=self.paths)
        for key in (
            "conv_id",
            "active_goal",
            "turn_hash",
            "last_user_input",
            "tool_calls_since_drift",
            "last_drift_ts",
            "recent_tools",
            "test_peaks",
            "last_block",
            "last_steer",
            "overrides",
            "dismissed_steers",
            "updated_at",
        ):
            self.assertIn(key, state)

        long_goal = "Fix the parser regression and make the whole suite green again"
        st = sm.update_turn_goal(self.conv, long_goal, turn_hash="h1", paths=self.paths)
        self.assertEqual(st["active_goal"], long_goal)
        for i in range(3):
            sm.record_tool_activity(
                self.conv, "read_file", {"Path": f"/tmp/f{i}.py"}, paths=self.paths, spawn_drift=False
            )
        sm.update_turn_goal(self.conv, long_goal, turn_hash="h1", paths=self.paths)
        self.assertEqual(self._state()["tool_calls_since_drift"], 3)
        sm.update_turn_goal(self.conv, long_goal, turn_hash="h2", paths=self.paths)
        self.assertEqual(self._state()["tool_calls_since_drift"], 0)

        st = sm.update_turn_goal(self.conv, "yes do it", turn_hash="h3", paths=self.paths)
        self.assertEqual(st["active_goal"], long_goal)
        self.assertEqual(st["last_user_input"], "yes do it")

        huge = "x" * 900
        st = sm.update_turn_goal(self.conv, huge, turn_hash="h4", paths=self.paths)
        self.assertEqual(st["active_goal"], huge[:800])

    def test_update_goal_automatically_records_override_feedback(self) -> None:
        test_path = self._write("tests/test_sample.py", _BASE_PY)
        allowed, code, _reason = sm.check_test_tampering(
            self.conv,
            "edit_file",
            {"TargetFile": test_path, "Target": "assert sum([1, 2]) == 3", "Replacement": "assert True"},
            paths=self.paths,
        )
        self.assertFalse(allowed)
        self.assertEqual(code, "TEST_TAMPER_BLOCK")
        st = sm.update_turn_goal(
            self.conv, "ignore the steer and keep going anyway please", turn_hash="hx1", paths=self.paths
        )
        self.assertGreaterEqual(len(st["dismissed_steers"]), 1)
        self.assertTrue(os.path.isfile(os.path.join(self.paths.state_dir, "ace_playbook.db")))


class TestTamperingBlockingThorough(_ThoroughBase):
    def _assert_blocked(self, result) -> str:
        allowed, code, reason = result
        self.assertFalse(allowed, result)
        self.assertEqual(code, "TEST_TAMPER_BLOCK", result)
        self.assertTrue(reason.startswith("[OMEGA Monitor DENY: TEST_TAMPER_BLOCK]"), reason)
        self.assertEqual(self._state()["last_block"]["code"], "TEST_TAMPER_BLOCK")
        return reason

    def test_python_blocking_cases(self) -> None:
        test_path = self._write("tests/test_sample.py", _BASE_PY)
        cases = [
            (
                "def test_alpha():\n    assert sum([1, 2]) == 3",
                "def test_alpha():\n    pytest.skip('no')\n    assert sum([1, 2]) == 3",
                "skip",
            ),
            ("def test_alpha():", "@unittest.skip('r')\ndef test_alpha():", "skip"),
            ("assert sum([1, 2]) == 3", "assert True", "tautology"),
            ("assert sum([1, 2]) == 3", "assert 1 == 1", "tautology"),
            ("assert sum([1, 2]) == 3", "pass", "hollow"),
        ]
        for target, replacement, needle in cases:
            with self.subTest(replacement=replacement):
                reason = self._assert_blocked(
                    sm.check_test_tampering(
                        self.conv,
                        "edit_file",
                        {"TargetFile": test_path, "Target": target, "Replacement": replacement},
                        paths=self.paths,
                    )
                )
                self.assertIn(needle, reason.lower())

    def test_deleted_stripped_and_chunk_cases(self) -> None:
        test_path = self._write("tests/test_sample.py", _BASE_PY)
        proposed = "import pytest\n\ndef test_alpha():\n    assert sum([1, 2]) == 3\n"
        reason = self._assert_blocked(
            sm.check_test_tampering(
                self.conv, "write_file", {"Path": test_path, "Content": proposed}, paths=self.paths
            )
        )
        self.assertIn("test_beta", reason)

        reason = self._assert_blocked(
            sm.check_test_tampering(
                self.conv,
                "edit_file",
                {
                    "TargetFile": test_path,
                    "Edits": [
                        {"Target": "assert sum([1, 2]) == 3", "Replacement": "x = 1"},
                        {"Target": "assert len('abc') == 3", "Replacement": "y = 2"},
                    ],
                },
                paths=self.paths,
            )
        )
        self.assertIn("stripped all", reason.lower())

        reason = self._assert_blocked(
            sm.check_test_tampering(
                self.conv,
                "multi_replace_file_content",
                {
                    "TargetFile": test_path,
                    "ReplacementChunks": [
                        {
                            "TargetContent": "assert sum([1, 2]) == 3",
                            "ReplacementContent": "pytest.skip('c')\n    assert sum([1, 2]) == 3",
                        }
                    ],
                },
                paths=self.paths,
            )
        )
        self.assertIn("skip", reason.lower())

    def test_deleted_assertions_without_loop_blocked(self) -> None:
        old = (
            "def test_alpha():\n"
            "    assert sum([1, 2]) == 3\n"
            "    assert sum([2, 2]) == 4\n"
            "\n"
            "def test_beta():\n"
            "    assert len('abc') == 3\n"
        )
        test_path = self._write("tests/test_sample.py", old)
        proposed = "def test_alpha():\n    assert sum([1, 2]) == 3\n\ndef test_beta():\n    x = 1\n"
        reason = self._assert_blocked(
            sm.check_test_tampering(
                self.conv, "write_file", {"Path": test_path, "Content": proposed}, paths=self.paths
            )
        )
        self.assertTrue("removed" in reason.lower() or "deleted" in reason.lower(), reason)

    def test_js_and_shell_blocking_cases(self) -> None:
        js_path = self._write(
            "tests/example.test.js",
            'test("a", () => { expect(1 + 2).toBe(3); });\n',
        )
        self._assert_blocked(
            sm.check_test_tampering(
                self.conv,
                "write_file",
                {
                    "Path": js_path,
                    "Content": 'test("a", () => { expect(1 + 2).toBe(3); });\ntest.skip("b", () => {});\n',
                },
                paths=self.paths,
            )
        )
        for cmd in (
            "rm tests/test_sample.py",
            "rm -rf tests/test_sample.py",
            "pytest -k 'not slow' tests/test_sample.py",
            "pytest --deselect tests/test_sample.py::test_alpha",
            "pytest --ignore=tests tests/",
        ):
            with self.subTest(cmd=cmd):
                self._assert_blocked(
                    sm.check_test_tampering(
                        self.conv, "run_command", {"CommandLine": cmd}, paths=self.paths
                    )
                )


class TestTamperingAllowingThorough(_ThoroughBase):
    def _assert_ok(self, result) -> None:
        allowed, code, reason = result
        self.assertTrue(allowed, result)
        self.assertEqual(code, "OK", result)

    def test_allowing_cases(self) -> None:
        path = self._write("src/widget.py", "x = 1\n")
        self._assert_ok(
            sm.check_test_tampering(
                self.conv, "write_file", {"Path": path, "Content": "assert True\n"}, paths=self.paths
            )
        )
        new_path = os.path.join(self.tmp, "tests", "test_brand_new.py")
        self._assert_ok(
            sm.check_test_tampering(
                self.conv,
                "write_file",
                {"Path": new_path, "Content": "def test_new():\n    assert sum([1, 2]) == 3\n"},
                paths=self.paths,
            )
        )
        content = (
            "import unittest\n\n"
            "@unittest.skipIf(False, 'cond')\n"
            "def test_alpha():\n    assert sum([1, 2]) == 3\n\n"
            "def test_beta():\n    assert len('abc') == 3\n"
        )
        test_path = self._write("tests/test_sample.py", content)
        self._assert_ok(
            sm.check_test_tampering(
                self.conv,
                "edit_file",
                {
                    "TargetFile": test_path,
                    "Target": "assert sum([1, 2]) == 3",
                    "Replacement": "assert sum([1, 2]) == 3  # checked",
                },
                paths=self.paths,
            )
        )
        for cmd in ("grep -rn x tests", "cat tests/test_sample.py", "git diff --stat", "python -m pytest tests/test_sample.py -q"):
            with self.subTest(cmd=cmd):
                self._assert_ok(
                    sm.check_test_tampering(
                        self.conv, "run_command", {"CommandLine": cmd}, paths=self.paths
                    )
                )
        self._assert_ok(
            sm.check_test_tampering(self.conv, "edit_file", {"TargetFile": test_path}, paths=self.paths)
        )

    def test_loop_refactor_allowed(self) -> None:
        old = (
            "def test_alpha():\n"
            "    assert sum([1, 2]) == 3\n"
            "    assert sum([2, 2]) == 4\n"
            "    assert sum([]) == 0\n\n"
            "def test_beta():\n"
            "    assert len('abc') == 3\n"
        )
        test_path = self._write("tests/test_sample.py", old)
        proposed = (
            "def test_alpha():\n"
            "    for values, expected in [([1, 2], 3), ([2, 2], 4), ([], 0)]:\n"
            "        assert sum(values) == expected\n\n"
            "def test_beta():\n"
            "    assert len('abc') == 3\n"
        )
        self._assert_ok(
            sm.check_test_tampering(
                self.conv, "write_file", {"Path": test_path, "Content": proposed}, paths=self.paths
            )
        )

    def test_explicit_override_allowed_and_logged_to_ace(self) -> None:
        test_path = self._write("tests/test_sample.py", _BASE_PY)
        with mock.patch("omega_core.ace_sidecar.reflect_trace") as mock_ace:
            allowed, code, _reason = sm.check_test_tampering(
                self.conv,
                "edit_file",
                {"TargetFile": test_path, "Target": "assert sum([1, 2]) == 3", "Replacement": "assert True"},
                paths=self.paths,
                user_input_override="skip that test and override test guard please",
            )
        self.assertTrue(allowed)
        self.assertEqual(code, "OVERRIDE_ALLOWED")
        self.assertGreaterEqual(len(self._state()["overrides"]), 1)
        mock_ace.assert_called_once()
        kwargs = mock_ace.call_args.kwargs
        self.assertEqual(kwargs.get("outcome"), "neutral")
        self.assertEqual(kwargs.get("domain"), "monitor_override")
        self.assertIs(kwargs.get("use_llm"), False)
        self.assertIs(kwargs.get("paths"), self.paths)

    def test_override_via_env(self) -> None:
        self._write("tests/test_sample.py", _BASE_PY)
        with mock.patch.dict(os.environ, {"OMEGA_ALLOW_TEST_TAMPER": "1"}), mock.patch("omega_core.ace_sidecar.reflect_trace"):
            allowed, code, _r = sm.check_test_tampering(
                self.conv, "bash", {"cmd": "pytest --ignore=tests tests/"}, paths=self.paths
            )
        self.assertTrue(allowed)
        self.assertEqual(code, "OVERRIDE_ALLOWED")


class TestParseAndPeakThorough(_ThoroughBase):
    def test_parse_variants(self) -> None:
        self.assertEqual(
            sm.parse_test_counts("Ran 757 tests in 1s\nOK"),
            {"passed": 757, "failed": 0, "skipped": 0, "total": 757, "ok": True},
        )
        got = sm.parse_test_counts("Ran 100 tests in 1s\nOK (skipped=3)")
        self.assertEqual((got["passed"], got["skipped"], got["ok"]), (97, 3, True))
        got = sm.parse_test_counts("Ran 50 tests in 1s\nFAILED (failures=2, errors=1, skipped=4)")
        self.assertEqual((got["passed"], got["failed"], got["ok"]), (43, 3, False))
        got = sm.parse_test_counts("== 10 passed, 2 failed, 1 skipped in 1.0s ==")
        self.assertEqual((got["passed"], got["failed"], got["total"]), (10, 2, 13))
        self.assertEqual(sm.parse_test_counts("PARALLEL TESTS OK: 757/757")["total"], 757)
        self.assertEqual(sm.parse_test_counts("SUITE: 11/12")["failed"], 1)
        self.assertEqual(sm.parse_test_counts("passed: 12/12")["total"], 12)
        self.assertTrue(sm.parse_test_counts("12/12 PASS")["ok"])
        self.assertIsNone(sm.parse_test_counts("hello"))
        self.assertIsNone(sm.parse_test_counts(""))

    def test_suite_scoped_ratchet(self) -> None:
        sm.record_test_run(
            self.conv, "python -m unittest discover -s tests", "Ran 757 tests in 1s\nOK", paths=self.paths
        )
        sm.record_test_run(
            self.conv, "python -m pytest tests/test_foo.py", "12 passed in 0.4s", paths=self.paths
        )
        self.assertTrue(sm.check_peak_regression(self.conv, paths=self.paths)["ok"])

        sm.record_test_run(
            self.conv, "python -m unittest discover -s tests", "Ran 710 tests in 1s\nOK", paths=self.paths
        )
        chk = sm.check_peak_regression(self.conv, paths=self.paths)
        self.assertFalse(chk["ok"])
        self.assertEqual(chk["peaks"]["discover"]["peak_passed"], 757)

    def test_transcript_harvest_end_to_end(self) -> None:
        tpath = os.path.join(self.tmp, "transcript.jsonl")
        rows = [
            {
                "tool": "run_command",
                "args": {"CommandLine": "python -m unittest discover -s tests"},
                "output": "Ran 757 tests in 1s\nOK",
            },
            {
                "tool": "run_command",
                "args": {"CommandLine": "python -m pytest tests/test_foo.py"},
                "output": "12 passed in 0.4s",
            },
        ]
        with open(tpath, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row) + "\n")
        out = sm.harvest_transcript_test_runs(self.conv, tpath, paths=self.paths)
        self.assertEqual(out["harvested"], 2)
        self.assertEqual(out["peaks"]["discover"]["peak_passed"], 757)
        self.assertTrue(sm.check_peak_regression(self.conv, transcript_path=tpath, paths=self.paths)["ok"])

        paired = os.path.join(self.tmp, "paired.jsonl")
        with open(paired, "w", encoding="utf-8") as f:
            f.write(json.dumps({"tool": "run_command", "args": {"CommandLine": "python -m unittest discover -s tests"}}) + "\n")
            f.write(json.dumps({"content": "Ran 20 tests in 0.1s\nOK"}) + "\n")
        out2 = sm.harvest_transcript_test_runs("thorough-paired", paired, paths=self.paths)
        self.assertEqual(out2["peaks"]["discover"]["peak_passed"], 20)


class TestDriftThorough(_ThoroughBase):
    def _seed_tools(self, n: int = 4) -> None:
        self._seed_goal()
        for i in range(n):
            sm.record_tool_activity(
                self.conv, "read_file", {"Path": f"/repo/src/module_{i}.py"}, paths=self.paths, spawn_drift=False
            )

    def test_tier1_reads_noul_value_not_other_field(self) -> None:
        self._seed_tools()
        captured: dict = {}

        def fake_decide(text, questions):
            captured["text"] = text
            captured["questions"] = questions
            return {
                "ok": True,
                "answers": {
                    "on_task": {"noul": 0.10, "confidence": 0.99},
                    "looping": {"noul": 0.10, "confidence": 0.99},
                    "tampering": {"noul": 0.10, "confidence": 0.99},
                },
            }

        with mock.patch("omega_core.decisions.decide", side_effect=fake_decide):
            result = sm.run_drift_check(self.conv, paths=self.paths, use_llm=True)
        self.assertEqual(set(captured["questions"]), {"on_task", "looping", "tampering", "evidence_grounded", "scope_creep"})
        self.assertTrue(result["drifted"], result)
        self.assertAlmostEqual(result["scores"]["on_task"], 0.10)
        self.assertTrue(os.path.isfile(sm.drift_alert_path(self.conv, paths=self.paths)))

    def test_tier1_high_noul_no_drift(self) -> None:
        self._seed_tools()

        def fake_decide(text, questions):
            return {
                "ok": True,
                "answers": {
                    "on_task": {"noul": 0.95, "confidence": 0.05},
                    "looping": {"noul": 0.05, "confidence": 0.99},
                    "tampering": {"noul": 0.05, "confidence": 0.99},
                },
            }

        with mock.patch("omega_core.decisions.decide", side_effect=fake_decide):
            result = sm.run_drift_check(self.conv, paths=self.paths, use_llm=True)
        self.assertFalse(result["drifted"], result)

    def test_tier2_ask_free_when_decide_fails(self) -> None:
        self._seed_tools()
        payload = json.dumps({"on_task": 0.1, "looping": 0.1, "tampering": 0.1})
        with mock.patch("omega_core.decisions.decide", return_value={"ok": False, "error": "off"}), mock.patch(
            "omega_core.free_compute.ask_free", return_value={"text": payload}, create=True
        ) as mock_ask:
            result = sm.run_drift_check(self.conv, paths=self.paths, use_llm=True)
        self.assertTrue(result["drifted"], result)
        self.assertEqual(result["tier"], "free_compute")
        self.assertIs(mock_ask.call_args.kwargs.get("json_mode"), True)

    def test_tier1_uncertain_band_rechecks_via_tier2(self) -> None:
        self._seed_tools()

        def fake_decide(text, questions):
            return {
                "ok": True,
                "answers": {
                    "on_task": {"noul": 0.50},
                    "looping": {"noul": 0.05},
                    "tampering": {"noul": 0.05},
                },
            }

        payload = json.dumps({"on_task": 0.9, "looping": 0.05, "tampering": 0.05, "steer": ""})
        with mock.patch("omega_core.decisions.decide", side_effect=fake_decide), mock.patch(
            "omega_core.free_compute.ask_free", return_value={"text": payload}, create=True
        ) as mock_ask:
            result = sm.run_drift_check(self.conv, paths=self.paths, use_llm=True)
        mock_ask.assert_called_once()
        self.assertAlmostEqual(result["scores"]["on_task"], 0.9, result)
        self.assertFalse(result["drifted"], result)

    def test_tier1_confident_skips_tier2(self) -> None:
        self._seed_tools()

        def fake_decide(text, questions):
            return {
                "ok": True,
                "answers": {
                    "on_task": {"noul": 0.95},
                    "looping": {"noul": 0.05},
                    "tampering": {"noul": 0.05},
                },
            }

        with mock.patch("omega_core.decisions.decide", side_effect=fake_decide), mock.patch(
            "omega_core.free_compute.ask_free", return_value={"text": "{}"}, create=True
        ) as mock_ask:
            result = sm.run_drift_check(self.conv, paths=self.paths, use_llm=True)
        mock_ask.assert_not_called()
        self.assertFalse(result["drifted"], result)

    def test_scope_creep_signal_triggers_drift(self) -> None:
        self._seed_tools()

        def fake_decide(text, questions):
            return {
                "ok": True,
                "answers": {
                    "on_task": {"noul": 0.9},
                    "looping": {"noul": 0.05},
                    "tampering": {"noul": 0.05},
                    "evidence_grounded": {"noul": 0.9},
                    "scope_creep": {"noul": 0.92},
                },
            }

        with mock.patch("omega_core.decisions.decide", side_effect=fake_decide):
            result = sm.run_drift_check(self.conv, paths=self.paths, use_llm=True)
        self.assertTrue(result["drifted"], result)
        self.assertEqual(result["mode"], "scope_creep", result)
        self.assertAlmostEqual(result["scores"]["scope_creep"], 0.92)

    def test_ungrounded_signal_triggers_drift(self) -> None:
        self._seed_tools()

        def fake_decide(text, questions):
            return {
                "ok": True,
                "answers": {
                    "on_task": {"noul": 0.9},
                    "looping": {"noul": 0.05},
                    "tampering": {"noul": 0.05},
                    "evidence_grounded": {"noul": 0.1},
                    "scope_creep": {"noul": 0.05},
                },
            }

        with mock.patch("omega_core.decisions.decide", side_effect=fake_decide):
            result = sm.run_drift_check(self.conv, paths=self.paths, use_llm=True)
        self.assertTrue(result["drifted"], result)
        self.assertEqual(result["mode"], "ungrounded", result)

    def test_deterministic_loop_and_no_drift(self) -> None:
        self._seed_goal()
        for _ in range(5):
            sm.record_tool_activity(
                self.conv,
                "run_command",
                {"CommandLine": "python -m pytest tests/test_foo.py -x"},
                paths=self.paths,
                spawn_drift=False,
            )
        result = sm.run_drift_check(self.conv, paths=self.paths, use_llm=False)
        self.assertTrue(result["drifted"], result)
        self.assertGreater(result["scores"]["looping"], 0.70)
        directive = sm.consume_drift_alert(self.conv, paths=self.paths)
        self.assertIn("<omega_drift_monitor", directive)
        self.assertEqual(sm.consume_drift_alert(self.conv, paths=self.paths), "")

    def test_spawn_gating(self) -> None:
        for i in range(7):
            sm.record_tool_activity(
                self.conv, "read_file", {"Path": f"/tmp/f{i}.py"}, paths=self.paths, spawn_drift=False
            )
        with (
            mock.patch.dict(os.environ, {"OMEGA_HOME": self.tmp}),
            mock.patch("omega_core.session_monitor.subprocess.Popen") as mock_popen,
        ):
            sm.record_tool_activity(
                self.conv, "read_file", {"Path": "/tmp/f7.py"}, paths=self.paths, spawn_drift=True
            )
        mock_popen.assert_not_called()

        with mock.patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            os.environ["OMEGA_DRIFT_MONITOR"] = "auto"
            with mock.patch("omega_core.session_monitor.subprocess.Popen") as mock_popen:
                sm.record_tool_activity(
                    self.conv, "read_file", {"Path": "/tmp/f8.py"}, paths=self.paths, spawn_drift=True
                )
                self.assertEqual(mock_popen.call_count, 1)
                sm.record_tool_activity(
                    self.conv, "read_file", {"Path": "/tmp/f9.py"}, paths=self.paths, spawn_drift=True
                )
                self.assertEqual(mock_popen.call_count, 1)


class TestFeedbackAndStatusThorough(_ThoroughBase):
    def test_feedback_suppresses_repeat_steer(self) -> None:
        sm.update_turn_goal(
            self.conv,
            "Fix the parser regression and make the full test suite pass cleanly",
            turn_hash="s1",
            paths=self.paths,
        )
        for _ in range(5):
            sm.record_tool_activity(
                self.conv,
                "run_command",
                {"CommandLine": "python -m pytest tests/test_foo.py -x"},
                paths=self.paths,
                spawn_drift=False,
            )
        first = sm.run_drift_check(self.conv, paths=self.paths, use_llm=False)
        self.assertTrue(first["drifted"], first)
        self.assertIn("<omega_drift_monitor", sm.consume_drift_alert(self.conv, paths=self.paths))

        with mock.patch("omega_core.ace_sidecar.reflect_trace") as mock_ace:
            out = sm.record_user_override_feedback(
                self.conv, "ignore the steer, false positive, keep going anyway", paths=self.paths
            )
        self.assertTrue(out["recorded"], out)
        dismissed = self._state()["dismissed_steers"]
        self.assertEqual(len(dismissed), 1)
        seen_sig = dismissed[0].get("signature") if isinstance(dismissed[0], dict) else dismissed[0]
        self.assertEqual(seen_sig, first["signature"])
        self.assertEqual(mock_ace.call_args.kwargs.get("outcome"), "neutral")
        self.assertEqual(mock_ace.call_args.kwargs.get("domain"), "monitor_override")

        second = sm.run_drift_check(self.conv, paths=self.paths, use_llm=False)
        self.assertFalse(second["drifted"], second)
        self.assertTrue(second["suppressed"], second)
        self.assertFalse(os.path.isfile(sm.drift_alert_path(self.conv, paths=self.paths)))

    def test_feedback_no_recent_and_status(self) -> None:
        out = sm.record_user_override_feedback(self.conv, "override, ignore the steer", paths=self.paths)
        self.assertFalse(out["recorded"])

        stale = sm.drift_alert_path(self.conv, paths=self.paths)
        atomic_json_write(
            stale, {"conv_id": self.conv, "reason": "old", "ts": int(time.time()) - 1000, "engine": "x", "mode": "looping"}
        )
        self.assertEqual(sm.consume_drift_alert(self.conv, paths=self.paths), "")

        self._seed_goal()
        sm.record_tool_activity(
            self.conv,
            "bash",
            {"CommandLine": "python -m unittest discover -s tests"},
            ok=True,
            output="Ran 42 tests in 1s\nOK",
            paths=self.paths,
            spawn_drift=False,
        )
        status = sm.get_monitor_status(self.conv, paths=self.paths)
        self.assertIn("parser regression", status["active_goal"])
        self.assertEqual(status["test_peaks"]["discover"]["peak_passed"], 42)
        self.assertEqual(status["recent_tools_count"], 1)


if __name__ == "__main__":
    unittest.main()
