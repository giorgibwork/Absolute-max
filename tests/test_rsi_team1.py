"""Regression tests for Team 1 RSI fixes across free_compute, non_consensus_v2, and plan_build_loop."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from omega_core import free_compute as fc, get_paths
from omega_core import non_consensus_v2 as nc
from omega_core.plan_build_loop import (
    DEFAULT_CODERS,
    FAILOVER_CODER_POOL,
    BuildPlan,
    execute_plan_build_loop,
)
from tests._isolation import IsolatedOmegaTest

MUSE = "opencode/muse-ember-1.1-free"
NEMO = "opencode/nemotron-3.5-lightning-free"
DEEPSEEK = "opencode/deepseek-v4.1-flash-free"
MIMO = "opencode/mimo-v2.6-flash-free"
SUBQ = "opencode/subq-savant-1.4-free"


def _proc(stdout: str = "", stderr: str = "", rc: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["opencode", "run"], returncode=rc, stdout=stdout, stderr=stderr
    )


class TestFreeComputeRateLimitAndPool(IsolatedOmegaTest):
    def setUp(self) -> None:
        from omega_core.drift_state import restore_model

        for m in fc.ALL_FREE_MODELS:
            restore_model(m)

    def test_is_rate_limit_error_classifiers(self) -> None:
        self.assertTrue(fc.is_rate_limit_error("Error: Free usage limit reached. Subscribe to OpenCode Go."))
        self.assertTrue(fc.is_rate_limit_error("Connect a provider or subscribe to continue"))
        self.assertTrue(fc.is_rate_limit_error("rate limit exceeded for model"))
        self.assertTrue(fc.is_rate_limit_error("HTTP 429 Too Many Requests"))
        self.assertTrue(fc.is_rate_limit_error("429"))
        self.assertTrue(fc.is_rate_limit_error("quota exceeded"))
        self.assertTrue(fc.is_rate_limit_error('{"error": "Free usage limit reached"}'))
        self.assertFalse(fc.is_rate_limit_error("patched!"))
        self.assertFalse(fc.is_rate_limit_error('{"answer": 42, "ok": true}'))
        self.assertFalse(fc.is_rate_limit_error("benchmark took 429 ms"))

    def test_run_free_opencode_rate_limit_rc0_and_rc1_fails_over_to_mimo(self) -> None:
        calls: list[str] = []

        def side(cmd, **kw):
            model = cmd[3]
            calls.append(model)
            if model == MUSE:
                return _proc("Error: Free usage limit reached. Subscribe to OpenCode Go.", "", rc=0)
            if model == NEMO:
                return _proc("", "Connect a provider or subscribe", rc=1)
            if model == DEEPSEEK:
                return _proc('{"error": "429 Too Many Requests"}', "", rc=0)
            if model == MIMO:
                return _proc('{"answer": 42, "ok": true}', "", rc=0)
            return _proc("", "unexpected", rc=1)

        with patch("omega_core.free_compute.subprocess.run", side_effect=side):
            res = fc.run_free("return json", role="code")

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["model_used"], MIMO)
        self.assertEqual(calls[-1], MIMO)
        self.assertGreaterEqual(len(calls), 3)
        self.assertEqual(res["models_tried"], calls)
        self.assertIn("42", res["text"])

    def test_run_free_all_rate_limited_never_returns_ok_true(self) -> None:
        with patch(
            "omega_core.free_compute.subprocess.run",
            return_value=_proc("Error: Free usage limit reached.", "", rc=0),
        ):
            res = fc.run_free("hi", role="code")

        self.assertFalse(res["ok"], res)
        self.assertNotEqual(res["rc"], 0)
        self.assertEqual(res["text"], "")
        self.assertTrue(res.get("rate_limited"))
        self.assertIn(MIMO, res["models_tried"])

    def test_active_role_chain_includes_mimo_post_dec15(self) -> None:
        chain_dec15 = fc.active_role_chain("code", today_iso="2026-12-15")
        chain_dec16 = fc.active_role_chain("code", today_iso="2026-12-16")
        self.assertEqual(chain_dec15, chain_dec16)
        self.assertEqual(chain_dec16[0], MUSE)
        self.assertEqual(fc.active_role_chain("critic"), list(fc.ROLE_CHAINS["audit"]))
        self.assertIn(MIMO, fc.OPENCODE_FREE_POOL)

    def test_code_and_verify_never_passes_when_run_free_fails(self) -> None:
        with patch(
            "omega_core.free_compute.run_free",
            return_value={
                "ok": False,
                "rc": 1,
                "attempts": 4,
                "model_used": MIMO,
                "models_tried": [MUSE, NEMO, DEEPSEEK, MIMO],
                "text": "",
                "stdout": "Free usage limit reached",
                "stderr": "Free usage limit reached",
            },
        ), patch("omega_core.free_compute._run_verify", return_value=(0, "stale pass")) as mock_verify:
            res = fc.code_and_verify("fix bug", "python3 -m unittest", max_retries=1)

        self.assertFalse(res["ok"], res)
        self.assertFalse(res["verified"], res)
        mock_verify.assert_not_called()


class TestNonConsensusV2Fixes(IsolatedOmegaTest):
    def test_call_free_gemini_spills_to_opencode_when_api_key_missing(self) -> None:
        calls: list[str] = []

        def fake_run_free(prompt: str, *, role: str = "fast", model: str = "", timeout: int = 10, fallback: bool = False):
            calls.append(model)
            if model == DEEPSEEK:
                return {"ok": True, "rc": 0, "text": "Error: Free usage limit reached. Subscribe to OpenCode Go."}
            if model == MIMO:
                return {"ok": True, "rc": 0, "text": '{"verdict": "PASS", "reason": "verified"}'}
            return {"ok": False, "rc": 1, "text": ""}

        td = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(td.cleanup)
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False), \
                patch("omega_core.non_consensus_v2.Path.home", return_value=Path(td.name)), \
                patch("omega_core.non_consensus_v2.run_free", side_effect=fake_run_free):
            os.environ.pop("OMEGA_NO_MUSE_FALLBACK", None)
            out = nc._call_free_gemini("test prompt", timeout_s=10)

        self.assertEqual(calls, [DEEPSEEK, MIMO])
        self.assertIn('"verdict": "PASS"', out)

    def test_call_free_gemini_rejects_nonzero_rc_and_respects_deadline(self) -> None:
        calls: list[str] = []

        def fake_run_free(prompt: str, *, role: str = "fast", model: str = "", timeout: int = 10, fallback: bool = False):
            calls.append(model)
            return {
                "ok": False,
                "rc": 1,
                "text": "",
                "stdout": '{"must_not_read": true}',
                "stderr": "Connect a provider or subscribe",
            }

        td = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(td.cleanup)
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False), \
                patch("omega_core.non_consensus_v2.Path.home", return_value=Path(td.name)), \
                patch("omega_core.non_consensus_v2.run_free", side_effect=fake_run_free):
            out = nc._call_free_gemini("test prompt", timeout_s=5)

        self.assertEqual(out, "")
        self.assertEqual(calls[:2], [DEEPSEEK, MIMO])

    def test_prosecute_consensus_slop_rejects_error_json_or_missing_verdict(self) -> None:
        draft = "Concrete orthogonal mechanism with falsifiable 48h telemetry probe and zero-cost measurement. " * 2
        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.non_consensus_v2.decide", return_value={"ok": False}), \
                    patch("omega_core.non_consensus_v2._call_free_gemini", return_value='{"error": "Free usage limit reached"}'):
                r1 = nc.prosecute_consensus_slop("goal", draft)
            with patch("omega_core.non_consensus_v2.decide", return_value={"ok": False}), \
                    patch("omega_core.non_consensus_v2._call_free_gemini", return_value='{"note": "no verdict field"}'):
                r2 = nc.prosecute_consensus_slop("goal", draft)

        self.assertEqual(r1["mode"], "fail_closed_offline")
        self.assertEqual(r1["verdict"], "VETO")
        self.assertEqual(r2["mode"], "fail_closed_offline")
        self.assertEqual(r2["verdict"], "VETO")

    def test_decompose_move37_axes_canonical_and_no_kernel_arxiv_leakage(self) -> None:
        canonical = {"contract_dissolution", "control_inversion", "substrate_subsidy", "asymmetry_arbitrage"}
        for goal in (
            "build an armwrestling tendon hypertrophy plan",
            "UK spouse visa savings compliance",
        ):
            dec = nc.decompose_move37_axes(goal, use_llm=False)
            axes = dec["axes"]
            self.assertEqual({a["axis"] for a in axes}, canonical, goal)
            blob = json.dumps(axes).lower()
            for leaked in ("kernel", "github", "arxiv"):
                self.assertNotIn(leaked, blob, (goal, leaked, axes))
            self.assertFalse(any(ch.isascii() and ch.isalpha() for ch in dec["native_zh"]), dec["native_zh"])
            self.assertFalse(any(ch.isascii() and ch.isalpha() for ch in dec["native_ru"]), dec["native_ru"])

    def test_negative_constraints_ignore_stopwords_and_filter_run_non_consensus_v2(self) -> None:
        paths = get_paths()
        nc.record_negative_constraint("os_research", "generic blog checklist", "Auto-captured live user pushback — banned from future consensus replies.", paths=paths)
        nc.record_negative_constraint("physical_training", "pull-up bar statics", "User hard-rejected pull-up bar statics", paths=paths)

        # Unrelated query sharing only stopwords ("for", "plan", "from", etc.) must NOT trigger os_research or physical_training.
        unrelated = nc.match_negative_constraints("turn 2000 GEL into 10000 GEL for my plan", paths=paths)
        self.assertEqual(unrelated, [], unrelated)

        # Related query matches physical_training constraint and kills matching probes/survivors in run_non_consensus_v2.
        fake_hn = [
            {
                "source": "hn_live",
                "title": "Pull-up bar statics for tendon hypertrophy",
                "url": "https://example.com/bad-pullup",
                "date": "2026-10-01",
                "snippet": "Try pull-up bar statics every day for tendon hypertrophy.",
            },
            {
                "source": "hn_live",
                "title": "Heavy isometric pronation strap tendon hypertrophy",
                "url": "https://example.com/good-isometric",
                "date": "2026-10-02",
                "snippet": "6-hour collagen synthesis isometric strap loading for armwrestling tendon hypertrophy.",
            },
        ]
        with patch.object(nc, "_probe_hn_live", return_value=fake_hn), \
                patch.object(nc, "_probe_github_primary", return_value=[]), \
                patch.object(nc, "_probe_arxiv_recent", return_value=[]), \
                patch.object(nc, "_probe_juejin_cn", return_value=[]), \
                patch.object(nc, "_probe_habr_ru", return_value=[]), \
                patch.object(nc, "_probe_live_grant_and_hackathon_apis", return_value=[]):
            res = nc.run_non_consensus_v2("armwrestling tendon hypertrophy pull-up bar statics", use_llm=False, paths=paths)

        survivor_urls = [s.get("url") for s in res["survivors"]]
        self.assertNotIn("https://example.com/bad-pullup", survivor_urls)
        self.assertIn("https://example.com/good-isometric", survivor_urls)
        self.assertTrue(any("pull-up bar statics" in json.dumps(k).lower() for k in res["kill_log"]), res["kill_log"])

    def test_run_non_consensus_v2_offline_nonempty_kill_log_and_survivors(self) -> None:
        res = nc.run_non_consensus_v2("build an armwrestling tendon hypertrophy plan", use_llm=False, paths=get_paths())
        self.assertTrue(res["ok"])
        self.assertEqual(res["domain"], "physical_training")
        self.assertGreaterEqual(len(res["kill_log"]), 1)
        self.assertGreaterEqual(len(res["survivors"]), 1)
        for s in res["survivors"]:
            self.assertLessEqual(float(s["prior_p"]), 0.15)
            self.assertTrue(s["first_48h_test"])

    def test_verbalized_sample_candidates_goal_conditioned_no_lottery_cliche(self) -> None:
        cash = nc.verbalized_sample_candidates("turn 2000 GEL into 10000 GEL in 60 days", k=5, use_llm=False)
        phys = nc.verbalized_sample_candidates("armwrestling tendon hypertrophy", k=5, use_llm=False)
        self.assertNotIn("grants/apis/cloud credits", json.dumps(cash).lower())
        self.assertNotEqual(
            [c["mechanism"] for c in cash["candidates"]],
            [c["mechanism"] for c in phys["candidates"]],
        )
        self.assertLessEqual(cash["alien_space_winner"]["prior_p"], 0.15)
        self.assertLessEqual(phys["alien_space_winner"]["prior_p"], 0.15)


class TestPlanBuildLoopHardening(IsolatedOmegaTest):
    def _plan(self) -> BuildPlan:
        return BuildPlan(
            goal="write demo.py with VALUE = 42",
            target_files=["demo.py"],
            spec="Create demo.py containing VALUE = 42.",
            verify_cmd='python3 -c "from demo import VALUE; assert VALUE == 42"',
        )

    def test_coder_nonzero_rc_unchanged_hashes_blocks_verify_and_fails_over(self) -> None:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as td:
            base = Path(td)
            coder_calls: list[str] = []
            verify_calls: list[str] = []
            backoffs: list[tuple[int, str]] = []

            def coder_fn(spec: str, model: str):
                coder_calls.append(model)
                if model == MUSE:
                    return {"ok": False, "rc": 1, "stderr": "boom"}
                (base / "demo.py").write_text("VALUE = 42\n", encoding="utf-8")
                return {"ok": True, "rc": 0}

            def verify_fn(cmd: str, timeout_s: int):
                verify_calls.append(cmd)
                # Simulate pre-existing passing check if verify were wrongly called!
                return 0, "stale pass"

            res = execute_plan_build_loop(
                self._plan(),
                cwd=td,
                coder_fn=coder_fn,
                verify_fn=verify_fn,
                backoff_fn=lambda n, m: backoffs.append((n, m)),
            )

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["status"], "DONE")
        self.assertEqual(res["rounds"], 1)
        self.assertEqual(res["coder_used"], DEEPSEEK)
        self.assertEqual(coder_calls, [MUSE, DEEPSEEK])
        self.assertEqual(len(verify_calls), 1)
        self.assertEqual(backoffs, [(1, MUSE)])
        self.assertEqual(res["round_snapshots"][0]["coders_failed"], [MUSE])

    def test_free_usage_limit_reached_rc0_unchanged_hashes_triggers_failover_with_backoff(self) -> None:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as td:
            base = Path(td)
            coder_calls: list[str] = []
            backoffs: list[tuple[int, str]] = []

            def coder_fn(spec: str, model: str):
                coder_calls.append(model)
                if model in (MUSE, DEEPSEEK):
                    return {
                        "ok": True,
                        "rc": 0,
                        "stdout": "Error: Free usage limit reached. Connect a provider or subscribe.",
                    }
                (base / "demo.py").write_text("VALUE = 42\n", encoding="utf-8")
                return {"ok": True, "rc": 0}

            res = execute_plan_build_loop(
                self._plan(),
                cwd=td,
                coder_fn=coder_fn,
                verify_fn=lambda cmd, t: (0, "ok"),
                backoff_fn=lambda n, m: backoffs.append((n, m)),
            )

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["status"], "DONE")
        self.assertEqual(res["coder_used"], MIMO)
        self.assertEqual(coder_calls, [MUSE, DEEPSEEK, MIMO])
        self.assertEqual(backoffs, [(1, MUSE), (2, DEEPSEEK)])

    def test_all_pool_coders_fail_unchanged_hashes_escalates_never_done(self) -> None:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as td:
            verify_calls: list[str] = []
            coder_calls: list[str] = []

            def coder_fn(spec: str, model: str):
                coder_calls.append(model)
                return {"ok": True, "rc": 0, "stdout": "Error: Free usage limit reached."}

            res = execute_plan_build_loop(
                self._plan(),
                cwd=td,
                max_rounds=3,
                coder_fn=coder_fn,
                verify_fn=lambda cmd, t: verify_calls.append(cmd) or (0, "stale pass"),
                backoff_fn=lambda n, m: None,
            )

        self.assertFalse(res["ok"], res)
        self.assertEqual(res["status"], "NEEDS_ARCHITECT_REVIEW")
        self.assertEqual(verify_calls, [])
        self.assertEqual(set(coder_calls), set(DEFAULT_CODERS) | set(FAILOVER_CODER_POOL))

    def test_legacy_mock_coder_none_and_rc0_without_mutation_still_passes(self) -> None:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as td:
            r_none = execute_plan_build_loop(
                self._plan(), cwd=td, coder_fn=lambda s, m: None, verify_fn=lambda c, t: (0, "ok")
            )
            r_dict = execute_plan_build_loop(
                self._plan(), cwd=td, coder_fn=lambda s, m: {"ok": True, "rc": 0}, verify_fn=lambda c, t: (0, "ok")
            )
        self.assertTrue(r_none["ok"])
        self.assertEqual(r_none["status"], "DONE")
        self.assertTrue(r_dict["ok"])
        self.assertEqual(r_dict["status"], "DONE")

    def test_critic_fail_never_emits_done_status(self) -> None:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as td:
            base = Path(td)

            def coder_fn(spec: str, model: str):
                (base / "demo.py").write_text("VALUE = 42\n", encoding="utf-8")
                return {"ok": True, "rc": 0}

            res = execute_plan_build_loop(
                self._plan(),
                cwd=td,
                coder_fn=coder_fn,
                verify_fn=lambda c, t: (0, "ok"),
                critic=True,
                critic_fn=lambda p, r: {"verdict": "FAIL", "ok": False, "summary": "unwired"},
            )
        self.assertFalse(res["ok"])
        self.assertTrue(res["critic_failed"])
        self.assertEqual(res["status"], "NEEDS_ARCHITECT_REVIEW")

    def test_final_round_timeout_124_reverifies_with_doubled_budget(self) -> None:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as td:
            base = Path(td)
            timeouts: list[int] = []

            def coder_fn(spec: str, model: str):
                (base / "demo.py").write_text("VALUE = 42\n", encoding="utf-8")
                return {"ok": True}

            def verify_fn(cmd: str, timeout_s: int):
                timeouts.append(timeout_s)
                return (124, "timeout") if len(timeouts) == 1 else (0, "ok")

            res = execute_plan_build_loop(
                self._plan(),
                cwd=td,
                max_rounds=1,
                coder_fn=coder_fn,
                verify_fn=verify_fn,
                verify_timeout_s=15,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["status"], "DONE")
        self.assertEqual(timeouts, [15, 30])

    def test_parse_failure_extracts_and_deduplicates_traceback_locations(self) -> None:
        from omega_core.plan_build_loop import _parse_failure

        tb = (
            'Traceback (most recent call last):\n'
            '  File "omega_core/demo.py", line 12, in run\n'
            '  File "omega_core/demo.py", line 12, in run\n'
            '  File "omega_core/helper.py", line 44, in helper\n'
            'omega_core/extra.py:99:1: F401 unused import\n'
            'ValueError: bad input\n'
        )
        kind, locations, _tests, exceptions = _parse_failure(tb, 1)
        self.assertEqual(kind, "verify_failure")
        self.assertEqual(
            locations,
            ["omega_core/demo.py:12", "omega_core/helper.py:44", "omega_core/extra.py:99"],
        )
        self.assertTrue(any("ValueError" in e for e in exceptions))


if __name__ == "__main__":
    unittest.main()
