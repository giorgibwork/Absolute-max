"""Offline unit tests for omega_core/plan_build_loop.py (fake coder/verify, no network)."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from omega_core.plan_build_loop import (
    BuildPlan,
    diagnose_failure,
    execute_plan_build_loop,
    main,
)
from tests._isolation import IsolatedOmegaTest

MUSE = "opencode/muse-ember-1.1-free"
DEEPSEEK = "opencode/deepseek-v4.1-flash-free"
FAIL_OUT = 'AssertionError: VALUE != 42\n  File "demo.py", line 1, in <module>\nAssertionError\n'


def _plan(**overrides) -> BuildPlan:
    kwargs = {
        "goal": "write demo.py with VALUE = 42",
        "target_files": ["demo.py"],
        "spec": "Create demo.py containing VALUE = 42.",
        "verify_cmd": 'python3 -c "from demo import VALUE; assert VALUE == 42"',
    }
    kwargs.update(overrides)
    return BuildPlan(**kwargs)


class TestPlanBuildLoop(IsolatedOmegaTest):
    def test_round1_pass_done_with_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            seen: list[tuple[str, str]] = []

            def coder_fn(spec: str, model: str) -> dict:
                seen.append((spec, model))
                (base / "demo.py").write_text("VALUE = 42\n", encoding="utf-8")
                return {"ok": True}

            def verify_fn(cmd: str, timeout_s: int) -> tuple[int, str]:
                self.assertEqual(cmd, _plan().verify_cmd)
                return 0, "ok: VALUE = 42"

            result = execute_plan_build_loop(_plan(), cwd=td, coder_fn=coder_fn, verify_fn=verify_fn)

            self.assertTrue(result["ok"], result)
            self.assertEqual(result["status"], "DONE")
            self.assertEqual(result["rounds"], 1)
            self.assertEqual(result["coder_used"], MUSE)
            self.assertEqual(result["verify_rc"], 0)
            self.assertEqual(seen[0][1], MUSE)
            expected = hashlib.sha256(b"VALUE = 42\n").hexdigest()
            self.assertEqual(result["file_hashes"], {"demo.py": expected})

    def test_round1_fail_reviewer_perfected_spec_alternates_coder(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            prompts: list[tuple[str, str]] = []
            verify_calls: list[str] = []

            def coder_fn(spec: str, model: str) -> dict:
                prompts.append((spec, model))
                value = 1 if len(prompts) == 1 else 42
                (base / "demo.py").write_text(f"VALUE = {value}\n", encoding="utf-8")
                return {"ok": True}

            def verify_fn(cmd: str, timeout_s: int) -> tuple[int, str]:
                verify_calls.append(cmd)
                if len(verify_calls) == 1:
                    return 1, FAIL_OUT
                return 0, "ok"

            def reviewer_fn(diag: dict) -> dict:
                return {
                    "root_cause": "reviewer root cause: demo.py value wrong",
                    "perfected_spec": f"REVIEWER_PERFECTED_SPEC round={diag['round']}",
                }

            result = execute_plan_build_loop(
                _plan(), cwd=td, coder_fn=coder_fn, verify_fn=verify_fn, reviewer_fn=reviewer_fn,
            )

            self.assertTrue(result["ok"], result)
            self.assertEqual(result["status"], "DONE")
            self.assertEqual(result["rounds"], 2)
            self.assertEqual(result["coder_used"], DEEPSEEK)
            self.assertEqual([m for _, m in prompts], [MUSE, DEEPSEEK])
            self.assertEqual(prompts[0][0], "Create demo.py containing VALUE = 42.")
            self.assertEqual(prompts[1][0], "REVIEWER_PERFECTED_SPEC round=1")
            self.assertEqual(len(result["history"]), 1)
            self.assertEqual(result["history"][0]["root_cause"], "reviewer root cause: demo.py value wrong")
            self.assertEqual(result["history"][0]["coder_model"], MUSE)
            self.assertEqual(result["history"][0]["failing_locations"], ["demo.py:1"])
            self.assertEqual(result["history"][0]["failure_kind"], "assertion_error")

    def test_out_of_scope_files_caught_and_injected_into_perfected_spec(self) -> None:
        plan = _plan(invariants=["timeout="])
        diag = diagnose_failure(
            plan, 1, MUSE, 1, FAIL_OUT,
            changed_files=["demo.py", "/somewhere/demo.py", "evil.py", "sub/other.py"],
            git_diff="diff --git a/demo.py b/demo.py\n+VALUE = 1\n",
        )
        self.assertEqual(diag["out_of_scope_files"], ["evil.py", "sub/other.py"])
        self.assertIn("evil.py", diag["perfected_spec"])
        self.assertIn("sub/other.py", diag["perfected_spec"])
        self.assertIn("timeout=", diag["perfected_spec"])
        self.assertEqual(diag["failing_locations"], ["demo.py:1"])
        self.assertEqual(diag["failure_kind"], "assertion_error")
        self.assertIn("AssertionError", diag["root_cause"])
        self.assertEqual(
            set(diag.keys()),
            {"round", "coder_model", "verify_rc", "failure_kind",
             "failing_locations", "out_of_scope_files", "root_cause", "perfected_spec"},
        )

    def test_verify_timeout_124_reverifies_doubled_without_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            coder_calls: list[str] = []
            timeouts: list[int] = []

            def coder_fn(spec: str, model: str) -> dict:
                coder_calls.append(model)
                (base / "demo.py").write_text("VALUE = 42\n", encoding="utf-8")
                return {"ok": True}

            def verify_fn(cmd: str, timeout_s: int) -> tuple[int, str]:
                timeouts.append(timeout_s)
                if len(timeouts) == 1:
                    return 124, "timed out"
                return 0, "ok after reverify"

            result = execute_plan_build_loop(
                _plan(), cwd=td, coder_fn=coder_fn, verify_fn=verify_fn, verify_timeout_s=10,
            )

            self.assertTrue(result["ok"], result)
            self.assertEqual(result["status"], "DONE")
            self.assertEqual(result["rounds"], 1)
            self.assertEqual(coder_calls, [MUSE])
            self.assertEqual(timeouts, [10, 20])

    def test_exhausting_max_rounds_needs_architect_review(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            models: list[str] = []

            def coder_fn(spec: str, model: str) -> dict:
                models.append(model)
                (base / "demo.py").write_text("VALUE =\n", encoding="utf-8")
                return {"ok": True}

            def verify_fn(cmd: str, timeout_s: int) -> tuple[int, str]:
                return 1, 'SyntaxError: invalid syntax\n  File "demo.py", line 1\nSyntaxError\n'

            result = execute_plan_build_loop(
                _plan(), cwd=td, max_rounds=2, coder_fn=coder_fn, verify_fn=verify_fn,
            )

            self.assertFalse(result["ok"], result)
            self.assertEqual(result["status"], "NEEDS_ARCHITECT_REVIEW")
            self.assertEqual(result["rounds"], 2)
            self.assertEqual(models, [MUSE, DEEPSEEK])
            self.assertEqual(len(result["history"]), 2)
            last = result["last_diagnosis"]
            self.assertEqual(last["round"], 2)
            self.assertEqual(last["failure_kind"], "syntax_error")
            self.assertIn(_plan().verify_cmd, last["perfected_spec"])
            for heading in (
                "(a) Original Goal & Spec",
                "(b) Exact Root Cause & Failing Assertions",
                "(c) Scope/Invariant Corrections",
                "(d) Surgical Rebuild Instructions",
                "(e) Exact verify_cmd that must exit 0",
            ):
                self.assertIn(heading, last["perfected_spec"])

    def test_cli_selftest_returns_zero_and_valid_json(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["selftest"])
        payload = json.loads(buf.getvalue())
        self.assertEqual(rc, 0)
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["status"], "DONE")
        self.assertEqual(payload["rounds"], 2)
        self.assertEqual(payload["coders_tried"], [MUSE, DEEPSEEK])
        self.assertIn("demo.py", payload["file_hashes"])

    def test_omega_cli_build_forwards_dash_flags_directly(self) -> None:
        from omega_core import cli as omega_cli

        buf = io.StringIO()
        with redirect_stdout(buf):
            omega_cli.main(["build", "--selftest"])
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["status"], "DONE")

    def test_tool_manifest_cold_vs_warm_disk_cache_byte_identical(self) -> None:
        import dataclasses

        from omega_core import get_paths
        from omega_core.tool_manifest import _MEM_CACHE, get_live_tool_manifest

        with tempfile.TemporaryDirectory() as td:
            p = dataclasses.replace(get_paths(), state_dir=td)
            _MEM_CACHE.pop(p.state_dir, None)
            cold = get_live_tool_manifest(p, force=True)
            _MEM_CACHE.clear()
            warm = get_live_tool_manifest(p, force=False)
            self.assertEqual(cold, warm)
            self.assertEqual(cold.encode("utf-8"), warm.encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
