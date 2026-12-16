"""Offline unit tests for omega_core/free_compute.py (mocked subprocess + decide, <0.2s)."""
from __future__ import annotations

import json
import os
import subprocess
import time
import unittest
from unittest.mock import patch

from omega_core import free_compute as fc
from tests._isolation import IsolatedOmegaTest
from omega_core.free_compute import (
    ALL_FREE_MODELS,
    KILO_AUTO_FREE,
    ROLE_CHAINS,
    _clean_opencode_output,
    benchmark_free_models,
    code_and_verify,
    council_vote,
    dispatch_parallel,
    discover_kilo_free_models,
    kilo_gateway_allowed,
    reset_kilo_models_cache,
    run_free,
    run_kilo_free,
)

MUSE = "opencode/muse-ember-1.1-free"
NEMO = "opencode/nemotron-3.5-lightning-free"
DEEPSEEK = "opencode/deepseek-v4.1-flash-free"
SUBQ = "opencode/subq-savant-1.4-free"
MIMO = "opencode/mimo-v2.6-flash-free"
FLINT = "opencode/flint-40b-free"


def _proc(stdout: str = "", stderr: str = "", rc: int = 0, args: list | None = None) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=args or ["opencode", "run"], returncode=rc, stdout=stdout, stderr=stderr)


def _model_of(cmd: list) -> str:
    return cmd[3]


class TestRosterAndCleaning(IsolatedOmegaTest):
    def test_role_chains_and_all_models_exact(self) -> None:
        self.assertEqual(
            ROLE_CHAINS,
            {
                "code": (MUSE, NEMO, DEEPSEEK),
                "reason": (SUBQ, DEEPSEEK, MUSE),
                "fast": (NEMO, MUSE, MIMO),
                "audit": (SUBQ, MIMO, DEEPSEEK),
                "private": (DEEPSEEK, MIMO, MUSE, SUBQ),
            },
        )
        self.assertEqual(ALL_FREE_MODELS, (MUSE, NEMO, SUBQ, MIMO, DEEPSEEK))
        for role, chain in ROLE_CHAINS.items():
            expected_len = 4 if role == "private" else 3
            self.assertEqual(len(chain), expected_len)
            for m in chain:
                self.assertIn(m, ALL_FREE_MODELS)

    def test_clean_strips_ansi_and_build_banner(self) -> None:
        raw = "\x1b[36m> build \u00b7 opencode/muse-ember-1.1-free\x1b[0m\n\nHello \x1b[1mworld\x1b[0m\n"
        self.assertEqual(_clean_opencode_output(raw), "Hello world")

    def test_clean_plain_banner_and_leading_blanks(self) -> None:
        raw = "\n\n> build \u00b7 opencode/subq-savant-1.4-free\nAnswer line\nsecond\n"
        self.assertEqual(_clean_opencode_output(raw), "Answer line\nsecond")

    def test_clean_preserves_non_leading_gt_lines_and_ansi_in_body(self) -> None:
        raw = "> build \u00b7 opencode/muse-ember-1.1-free\n> a quote stays\n\x1b[31mred\x1b[0m tail"
        self.assertEqual(_clean_opencode_output(raw), "> a quote stays\nred tail")

    def test_clean_empty_and_none(self) -> None:
        self.assertEqual(_clean_opencode_output(""), "")
        self.assertEqual(_clean_opencode_output("\x1b[36m> build \u00b7 x\x1b[0m\n"), "")


class TestRunFree(IsolatedOmegaTest):
    def test_success_first_try_args_kwargs_and_cleaned_text(self) -> None:
        banner = "\x1b[36m> build \u00b7 opencode/muse-ember-1.1-free\x1b[0m\npatched!"
        with patch("omega_core.free_compute.subprocess.run", return_value=_proc(banner)) as mock_run:
            res = run_free("do it", role="code", cwd="/somewhere", timeout=9)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["model_used"], MUSE)
        self.assertEqual(res["role"], "code")
        self.assertEqual(res["attempts"], 1)
        self.assertEqual(res["rc"], 0)
        self.assertEqual(res["text"], "patched!")
        self.assertEqual(res["stdout"], banner)
        self.assertIn("ms", res)
        args, kwargs = mock_run.call_args
        self.assertEqual(args[0], ["opencode", "run", "-m", MUSE, "do it"])
        self.assertTrue(kwargs["capture_output"])
        self.assertTrue(kwargs["text"])
        self.assertEqual(kwargs["timeout"], 9)
        self.assertEqual(kwargs["cwd"], "/somewhere")

    def test_failover_on_nonzero_rc(self) -> None:
        calls: list[str] = []

        def side(cmd, **kw):
            calls.append(_model_of(cmd))
            if len(calls) == 1:
                return _proc("", "boom", rc=1)
            return _proc("recovered")

        with patch("omega_core.free_compute.subprocess.run", side_effect=side):
            res = run_free("p", role="code")
        self.assertTrue(res["ok"], res)
        self.assertEqual(calls, [MUSE, NEMO])
        self.assertEqual(res["model_used"], NEMO)
        self.assertEqual(res["attempts"], 2)
        self.assertEqual(res["text"], "recovered")

    def test_failover_on_timeout(self) -> None:
        def side(cmd, **kw):
            if _model_of(cmd) == MUSE:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=kw.get("timeout", 1))
            return _proc("after-timeout")

        with patch("omega_core.free_compute.subprocess.run", side_effect=side):
            res = run_free("p", role="code", timeout=3)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["model_used"], NEMO)
        self.assertEqual(res["attempts"], 2)
        self.assertEqual(res["text"], "after-timeout")

    def test_failover_on_empty_output_and_spawn_error(self) -> None:
        seq = iter([_proc("   \n"), _proc("real answer")])

        def side_empty(cmd, **kw):
            return next(seq)

        with patch("omega_core.free_compute.subprocess.run", side_effect=side_empty):
            res = run_free("p", role="reason")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["model_used"], DEEPSEEK)  # reason chain: SUBQ (empty) -> DEEPSEEK
        self.assertEqual(res["attempts"], 2)

        calls = {"n": 0}

        def side_spawn(cmd, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise FileNotFoundError("no opencode")
            return _proc("spawn-recovered")

        with patch("omega_core.free_compute.subprocess.run", side_effect=side_spawn):
            res2 = run_free("p", role="fast")
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["model_used"], MUSE)  # fast chain head NEMO raised -> MUSE

    def test_explicit_model_prepended_to_chain_on_fallback(self) -> None:
        calls: list[str] = []

        def side(cmd, **kw):
            m = _model_of(cmd)
            calls.append(m)
            return _proc("ok-text") if m == NEMO else _proc("", "err", rc=2)

        with patch("omega_core.free_compute.subprocess.run", side_effect=side):
            res = run_free("p", role="code", model=FLINT)
        self.assertTrue(res["ok"], res)
        self.assertEqual(calls, [FLINT, MUSE, NEMO])

    def test_no_fallback_single_attempt(self) -> None:
        with patch(
            "omega_core.free_compute.subprocess.run", return_value=_proc("", "nope", rc=1)
        ) as mock_run:
            res = run_free("p", role="audit", fallback=False)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["attempts"], 1)
        self.assertEqual(res["model_used"], SUBQ)
        self.assertEqual(mock_run.call_count, 1)

        with patch(
            "omega_core.free_compute.subprocess.run", return_value=_proc("", "nope", rc=1)
        ) as mock_run2:
            res2 = run_free("p", role="audit", model=MIMO, fallback=False)
        self.assertFalse(res2["ok"], res2)
        self.assertEqual(res2["model_used"], MIMO)
        self.assertEqual(mock_run2.call_count, 1)

    def test_all_chains_exhausted(self) -> None:
        with patch(
            "omega_core.free_compute.subprocess.run", return_value=_proc("", "down", rc=1)
        ) as mock_run:
            res = run_free("p", role="code")
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["attempts"], 3)
        self.assertEqual(res["model_used"], DEEPSEEK)
        self.assertEqual(res["rc"], 1)
        self.assertEqual(res["stderr"], "down")
        self.assertEqual(mock_run.call_count, 3)

    def test_unknown_role_defaults_to_code_chain(self) -> None:
        with patch("omega_core.free_compute.subprocess.run", return_value=_proc("hi")) as mock_run:
            res = run_free("p", role="bogus-role")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["role"], "bogus-role")
        self.assertEqual(mock_run.call_args[0][0][3], MUSE)


class TestDispatchParallel(IsolatedOmegaTest):
    def test_order_preserved_despite_completion_order(self) -> None:
        def side(cmd, **kw):
            prompt = cmd[4]
            if "slow-first" in prompt:
                time.sleep(0.05)
            return _proc(f"done:{prompt}")

        tasks = [
            {"prompt": "slow-first", "id": "a"},
            {"prompt": "second", "id": "b", "role": "fast"},
            {"prompt": "third", "id": "c", "model": FLINT},
        ]
        with patch("omega_core.free_compute.subprocess.run", side_effect=side):
            res = dispatch_parallel(tasks, max_workers=3)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["passed"], 3)
        self.assertEqual(res["total"], 3)
        self.assertEqual([r["id"] for r in res["results"]], ["a", "b", "c"])
        self.assertEqual(
            [r["text"] for r in res["results"]],
            ["done:slow-first", "done:second", "done:third"],
        )
        self.assertEqual(res["results"][1]["model_used"], NEMO)  # fast chain head
        self.assertEqual(res["results"][2]["model_used"], FLINT)

    def test_partial_failure_counts_and_default_ids(self) -> None:
        def side(cmd, **kw):
            if "bad" in cmd[4]:
                return _proc("", "err", rc=1)
            return _proc("good")

        tasks = [{"prompt": "bad"}, {"prompt": "good-one"}]
        with patch("omega_core.free_compute.subprocess.run", side_effect=side):
            res = dispatch_parallel(tasks, max_workers=2)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["passed"], 1)
        self.assertEqual(res["total"], 2)
        self.assertEqual([r["id"] for r in res["results"]], [0, 1])

    def test_empty_tasks(self) -> None:
        res = dispatch_parallel([])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["passed"], 0)
        self.assertEqual(res["total"], 0)
        self.assertEqual(res["results"], [])


def _cv_side_factory(verify_rc_sequence: list[int], verify_stderr: str = "AssertionError: boom\n", record: list | None = None):
    """Dispatching mock: opencode always succeeds; bash follows verify_rc_sequence."""
    state = {"bash_calls": 0}

    def side(cmd, **kw):
        if record is not None:
            record.append((list(cmd), dict(kw)))
        if cmd[0] == "opencode":
            return _proc("coder-output")
        if cmd[0] == "bash":
            state["bash_calls"] += 1
            idx = min(state["bash_calls"] - 1, len(verify_rc_sequence) - 1)
            rc = verify_rc_sequence[idx]
            return _proc("PASS-OUT" if rc == 0 else "", "" if rc == 0 else verify_stderr, rc=rc)
        raise AssertionError(f"unexpected cmd {cmd!r}")

    return side


class TestCodeAndVerify(IsolatedOmegaTest):
    def test_first_try_pass(self) -> None:
        record: list = []
        with patch(
            "omega_core.free_compute.subprocess.run",
            side_effect=_cv_side_factory([0], record=record),
        ):
            res = code_and_verify("write code", "python3 -m unittest -v", cwd="/work", timeout=11, verify_timeout=7)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["verified"])
        self.assertEqual(res["attempts"], 1)
        self.assertEqual(res["verify_rc"], 0)
        self.assertIn("PASS-OUT", res["verify_tail"])
        self.assertEqual(res["model_used"], MUSE)
        self.assertEqual(res["models_tried"], [MUSE])
        self.assertIn("ms", res)
        self.assertEqual(record[0][0][:4], ["opencode", "run", "-m", MUSE])
        self.assertEqual(record[1][0], ["bash", "-c", "python3 -m unittest -v"])
        self.assertEqual(record[1][1]["cwd"], "/work")
        self.assertEqual(record[1][1]["timeout"], 7)

    def test_verify_timeout_reverified_without_repair(self) -> None:
        # arXiv:2608.02645 verify-before-retry: a verify timeout is AMBIGUOUS
        # (the write may have landed) — re-verify before repairing; a landed
        # write must never be re-applied blind.
        with patch(
            "omega_core.free_compute.run_free",
            return_value={"ok": True, "rc": 0, "attempts": 1, "model_used": MUSE, "text": "wrote"},
        ) as mock_run, patch(
            "omega_core.free_compute._run_verify",
            side_effect=[(124, "verify timed out"), (0, "PASS")],
        ):
            res = code_and_verify("write code", "pytest -q", max_retries=2)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["reverified"], res)
        self.assertEqual(res["attempts"], 1)
        mock_run.assert_called_once()

    def test_verify_timeout_then_fail_still_repairs(self) -> None:
        with patch(
            "omega_core.free_compute.run_free",
            return_value={"ok": True, "rc": 0, "attempts": 1, "model_used": MUSE, "text": "x"},
        ) as mock_run, patch(
            "omega_core.free_compute._run_verify",
            side_effect=[(124, "timeout"), (1, "FAIL-tail"), (0, "PASS")],
        ):
            res = code_and_verify("write code", "pytest -q", max_retries=2)
        self.assertTrue(res["verified"], res)
        self.assertFalse(res["reverified"], res)
        self.assertEqual(res["attempts"], 2)
        self.assertEqual(mock_run.call_count, 2)

    def test_second_try_self_heal_repair_prompt_has_exact_cmd_and_1600_tail(self) -> None:
        record: list = []
        failing = ("A" * 500) + ("B" * 1500) + "\nAssertionError: tail-marker\n"
        with patch(
            "omega_core.free_compute.subprocess.run",
            side_effect=_cv_side_factory([1, 0], verify_stderr=failing, record=record),
        ):
            res = code_and_verify("fix it", "pytest -q tests/test_x.py", max_retries=2)
        self.assertTrue(res["verified"], res)
        self.assertEqual(res["attempts"], 2)
        self.assertEqual(res["verify_rc"], 0)
        self.assertEqual(res["models_tried"], [MUSE, MUSE])
        opencode_prompts = [c[4] for c, _kw in record if c[0] == "opencode"]
        self.assertEqual(len(opencode_prompts), 2)
        repair = opencode_prompts[1]
        self.assertIn("pytest -q tests/test_x.py", repair)
        self.assertIn("AssertionError: tail-marker", repair)
        self.assertIn("B" * 1500, repair)
        # exactly last 1600 chars: tail is A*... (100) + B*1500 + marker line; a longer run of A's must not appear
        self.assertNotIn("A" * 400, repair)

    def test_exhausted_retries_failure(self) -> None:
        record: list = []
        with patch(
            "omega_core.free_compute.subprocess.run",
            side_effect=_cv_side_factory([1, 1, 1], record=record),
        ):
            res = code_and_verify("fix it", "make test", max_retries=2)
        self.assertFalse(res["ok"], res)
        self.assertFalse(res["verified"])
        self.assertEqual(res["attempts"], 3)
        self.assertEqual(res["verify_rc"], 1)
        self.assertIn("AssertionError: boom", res["verify_tail"])
        self.assertEqual(res["models_tried"], [MUSE, MUSE, MUSE])
        self.assertEqual(sum(1 for c, _ in record if c[0] == "opencode"), 3)
        self.assertEqual(sum(1 for c, _ in record if c[0] == "bash"), 3)

    def test_verify_timeout_reverified_then_pass_no_repair(self) -> None:
        # Verify-before-retry (arXiv:2608.02645): a verify timeout is ambiguous,
        # so the loop re-verifies once instead of blindly repairing. The second
        # bash call passes -> done in 1 attempt, model called exactly once.
        state = {"bash": 0, "opencode": 0}

        def side(cmd, **kw):
            if cmd[0] == "opencode":
                state["opencode"] += 1
                return _proc("coder-output")
            state["bash"] += 1
            if state["bash"] == 1:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=kw.get("timeout", 1))
            return _proc("PASS-OUT", "", rc=0)

        with patch("omega_core.free_compute.subprocess.run", side_effect=side):
            res = code_and_verify("fix it", "slow-verify", max_retries=1, verify_timeout=5)
        self.assertTrue(res["verified"], res)
        self.assertTrue(res["reverified"], res)
        self.assertEqual(res["attempts"], 1)
        self.assertEqual(state["opencode"], 1)


def _council_opencode_side(texts_by_model: dict[str, str]):
    def side(cmd, **kw):
        m = _model_of(cmd)
        prompt = cmd[4]
        assert "<=120 words" in prompt, prompt
        if m in texts_by_model:
            return _proc(texts_by_model[m])
        return _proc("", "model-down", rc=1)

    return side


class TestCouncilVote(IsolatedOmegaTest):
    def test_noul_first_adjudication_picks_highest_ev(self) -> None:
        texts = {
            MUSE: "Mechanism: cache stampede lock. Falsifier: p99 unchanged under load test.",
            SUBQ: "Generic mainstream take with a long rambling paragraph about best practices.",
            DEEPSEEK: "Mechanism: negative caching. Falsifier: hit-rate does not move.",
        }
        seen: dict = {}

        def fake_decide(input_text, questions, **kw):
            seen["input"] = input_text
            seen["questions"] = questions
            # r0 is genuinely best on noul; r1 has traps: high certainty-style
            # values but near-zero noul. Reading certainty first would crown r1.
            table = {
                "r0_mechanism": (0.9, 0.1), "r0_falsifiability": (0.9, 0.1), "r0_non_consensus": (0.9, 0.1),
                "r1_mechanism": (0.2, 0.99), "r1_falsifiability": (0.99, 0.99), "r1_non_consensus": (0.0, 0.99),
                "r2_mechanism": (0.5, 0.5), "r2_falsifiability": (0.5, 0.5), "r2_non_consensus": (0.5, 0.5),
            }
            answers = {
                k: {"noul": v[0], "confidence": v[1]} for k, v in table.items() if k in questions
            }
            return {"ok": True, "answers": answers, "usage": {"total_input_tokens": 123}}

        with patch("omega_core.free_compute.subprocess.run", side_effect=_council_opencode_side(texts)), \
            patch("omega_core.free_compute.decide", side_effect=fake_decide) as mock_decide:
            res = council_vote("How to stop cache stampedes?")
        self.assertTrue(res["ok"], res)
        self.assertEqual(mock_decide.call_count, 1)
        self.assertEqual(len(seen["questions"]), 9)
        self.assertTrue(all(q["type"] == "noul" for q in seen["questions"].values()))
        for txt in texts.values():
            self.assertIn(txt[:40], seen["input"])
        self.assertEqual(res["winner_model"], MUSE)
        self.assertEqual(res["winner_text"], texts[MUSE])
        expected_ev0 = round(0.9 * 0.9 * (0.5 + 0.5 * 0.9), 6)
        self.assertAlmostEqual(res["winner_ev"], expected_ev0, places=6)
        self.assertEqual(res["decision_output_tokens"], 0)
        self.assertEqual(len(res["responses"]), 3)
        self.assertEqual([s["model"] for s in res["scores"]], [MUSE, SUBQ, DEEPSEEK])
        self.assertAlmostEqual(res["scores"][1]["ev"], round(0.2 * 0.99 * 0.5, 6), places=6)
        self.assertEqual(res["scores"][0]["source"], "decide")

    def test_decide_patch_on_decisions_module_also_honoured(self) -> None:
        texts = {MUSE: "short mechanism", SUBQ: "another answer here", DEEPSEEK: "third answer"}

        def fake_decide(input_text, questions, **kw):
            answers = {}
            for k in questions:
                if k.endswith("_mechanism"):
                    answers[k] = {"noul": 0.8 if k.startswith("r1") else 0.3}
                else:
                    answers[k] = {"noul": 0.8}
            return {"ok": True, "answers": answers}

        with patch("omega_core.free_compute.subprocess.run", side_effect=_council_opencode_side(texts)), \
            patch("omega_core.decisions.decide", side_effect=fake_decide):
            res = council_vote("q?", models=[MUSE, SUBQ, DEEPSEEK])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["winner_model"], SUBQ)
        self.assertEqual(res["scores"][1]["source"], "decide")

    def test_fallback_when_decide_unavailable_picks_longest_structured(self) -> None:
        texts = {
            MUSE: "tiny",
            SUBQ: (
                "Mechanism: exponential backoff with jitter spreads retries because "
                "synchronised clients collide. Falsifier: if p99 retry latency does not "
                "improve under the load test, this is wrong. Test: replay the storm trace."
            ),
            DEEPSEEK: "A medium answer about retries and queues without much structure at all here.",
        }
        with patch("omega_core.free_compute.subprocess.run", side_effect=_council_opencode_side(texts)), \
            patch("omega_core.free_compute.decide", return_value={"ok": False, "error": "offline"}):
            res = council_vote("How to handle retry storms?")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["winner_model"], SUBQ)
        self.assertEqual(res["winner_text"], texts[SUBQ])
        self.assertEqual(res["decision_output_tokens"], 0)
        self.assertTrue(all(s["source"] == "fallback" for s in res["scores"]))
        for s in res["scores"]:
            expected = round(s["mechanism"] * s["falsifiability"] * (0.5 + 0.5 * s["non_consensus"]), 6)
            self.assertAlmostEqual(s["ev"], expected, places=6)

    def test_fallback_when_decide_raises(self) -> None:
        texts = {MUSE: "Mechanism x. Falsifier: fails if y.", SUBQ: "medium sized non-answer text here", DEEPSEEK: "z"}

        def boom(*a, **kw):
            raise RuntimeError("decide exploded")

        with patch("omega_core.free_compute.subprocess.run", side_effect=_council_opencode_side(texts)), \
            patch("omega_core.free_compute.decide", side_effect=boom):
            res = council_vote("q?")
        self.assertTrue(res["ok"], res)
        self.assertIn(res["winner_model"], texts)

    def test_all_models_fail_no_decide_call(self) -> None:
        with patch("omega_core.free_compute.subprocess.run", side_effect=_council_opencode_side({})), \
            patch("omega_core.free_compute.decide") as mock_decide:
            res = council_vote("q?")
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["winner_model"], "")
        self.assertEqual(res["winner_text"], "")
        self.assertEqual(res["winner_ev"], 0.0)
        self.assertEqual(res["scores"], [])
        self.assertEqual(res["responses"], [])
        self.assertEqual(res["decision_output_tokens"], 0)
        mock_decide.assert_not_called()

    def test_single_survivor_still_single_decide_call(self) -> None:
        texts = {SUBQ: "only survivor mechanism falsifier text"}

        def fake_decide(input_text, questions, **kw):
            return {"ok": True, "answers": {k: {"noul": 0.7} for k in questions}}

        with patch("omega_core.free_compute.subprocess.run", side_effect=_council_opencode_side(texts)), \
            patch("omega_core.free_compute.decide", side_effect=fake_decide) as mock_decide:
            res = council_vote("q?")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["winner_model"], SUBQ)
        self.assertEqual(len(res["responses"]), 1)
        self.assertEqual(mock_decide.call_count, 1)
        args, _kw = mock_decide.call_args
        self.assertEqual(len(args[1]), 3)  # 3 dims for the single survivor


class TestBenchmark(IsolatedOmegaTest):
    def test_benchmark_all_live_parallel_json_accuracy(self) -> None:
        def side(cmd, **kw):
            m = _model_of(cmd)
            prompt = cmd[4]
            self.assertIn("42", prompt)
            if m == FLINT:  # flint left the live roster; mock kept for banner-shape coverage
                return _proc('> build \u00b7 opencode/deepseek-v4.1-flash-free\n{"answer": 42, "ok": true}')
            return _proc('{"answer": 42, "ok": true}')

        with patch("omega_core.free_compute.subprocess.run", side_effect=side):
            res = benchmark_free_models(timeout=5)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["passed"], 5)
        self.assertEqual(res["total"], 5)
        self.assertEqual([r["model"] for r in res["results"]], list(ALL_FREE_MODELS))
        self.assertTrue(all(r["accuracy"] == 1.0 and r["json_ok"] and r["correct"] for r in res["results"]))
        self.assertIn(res["fastest_model"], ALL_FREE_MODELS)
        self.assertIn("ms", res)

    def test_benchmark_one_wrong_answer(self) -> None:
        def side(cmd, **kw):
            if _model_of(cmd) == MIMO:
                return _proc('{"answer": 41, "ok": true}')
            return _proc('{"answer": 42, "ok": true}')

        with patch("omega_core.free_compute.subprocess.run", side_effect=side):
            res = benchmark_free_models()
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["passed"], 4)
        mimo = [r for r in res["results"] if r["model"] == MIMO][0]
        self.assertEqual(mimo["accuracy"], 0.0)
        self.assertTrue(mimo["json_ok"])
        self.assertFalse(mimo["correct"])


class TestDecisionValueHelper(IsolatedOmegaTest):
    def test_noul_wins_over_confidence(self) -> None:
        self.assertEqual(fc._decision_value({"noul": 0.2, "confidence": 0.99}), 0.2)
        self.assertEqual(fc._decision_value({"confidence": 0.7}), 0.7)
        self.assertEqual(fc._decision_value({"noul": 0.0, "confidence": 0.99}), 0.0)
        self.assertEqual(fc._decision_value(None), 0.5)
        self.assertEqual(fc._decision_value(0.3), 0.3)


class TestKiloGateway(IsolatedOmegaTest):
    """Offline Kilo Gateway tests: live-catalog discovery + strict privacy kill-switch."""

    def setUp(self) -> None:
        reset_kilo_models_cache()

    def tearDown(self) -> None:
        reset_kilo_models_cache()

    @staticmethod
    def _status_body(body: str, status: str = "200") -> str:
        return f"{body}\n__STATUS__{status}"

    def test_discovery_filters_free_models(self) -> None:
        body = json.dumps({"data": [
            {"id": KILO_AUTO_FREE, "name": "Auto Free", "context_length": 256000, "isFree": True, "mayTrainOnYourPrompts": True},
            {"id": "anthropic/claude-sonnet-4.5", "name": "Paid", "context_length": 1000000, "isFree": False, "mayTrainOnYourPrompts": False},
            {"id": "nvidia/nemotron-3.5-lightning:free", "name": "Nemotron", "context_length": 1000000, "isFree": True, "mayTrainOnYourPrompts": True},
        ]})
        with patch("omega_core.free_compute.subprocess.run", return_value=_proc(self._status_body(body))) as m:
            disc = discover_kilo_free_models()
        self.assertTrue(disc["ok"], disc)
        self.assertEqual(disc["total"], 3)
        free_ids = [x["id"] for x in disc["free"]]
        self.assertEqual(free_ids, [KILO_AUTO_FREE, "nvidia/nemotron-3.5-lightning:free"])
        self.assertEqual(disc["free_count"], 2)
        args, kwargs = m.call_args
        self.assertIn("https://api.kilo.ai/api/gateway/models", args[0])

    def test_discovery_accepts_free_suffix_even_without_marker(self) -> None:
        body = json.dumps({"data": [
            {"id": "some/model:free", "name": "x", "context_length": 100, "isFree": False},
            {"id": "paid/model", "name": "y", "context_length": 100, "isFree": False},
        ]})
        with patch("omega_core.free_compute.subprocess.run", return_value=_proc(self._status_body(body))):
            disc = discover_kilo_free_models()
        self.assertTrue(disc["ok"], disc)
        self.assertEqual([x["id"] for x in disc["free"]], ["some/model:free"])

    def test_discovery_caches(self) -> None:
        body = json.dumps({"data": [{"id": KILO_AUTO_FREE, "name": "Auto Free", "context_length": 256000, "isFree": True}]})
        with patch("omega_core.free_compute.subprocess.run", return_value=_proc(self._status_body(body))) as m:
            disc1 = discover_kilo_free_models()
            disc2 = discover_kilo_free_models()
        self.assertEqual(m.call_count, 1)
        self.assertFalse(disc1["cached"])
        self.assertTrue(disc2["cached"])

    def test_discovery_failure_not_free(self) -> None:
        with patch("omega_core.free_compute.subprocess.run", return_value=_proc("boom", "boom", rc=1)):
            disc = discover_kilo_free_models()
        self.assertFalse(disc["ok"])
        self.assertEqual(disc["free"], [])
        self.assertIn("rc=1", disc["error"])

    def test_discovery_bad_shape_not_free(self) -> None:
        with patch("omega_core.free_compute.subprocess.run", return_value=_proc(self._status_body("not json at all"))):
            disc = discover_kilo_free_models()
        self.assertFalse(disc["ok"])
        self.assertEqual(disc["error"], "discovery_bad_shape")

    def test_run_kilo_free_success_parses_content(self) -> None:
        body = json.dumps({"model": "reflection/beam-contributor", "choices": [{"index": 0, "message": {"role": "assistant", "content": "KILO_OK"}}]})
        with patch("omega_core.free_compute.subprocess.run", return_value=_proc(self._status_body(body))) as m:
            res = run_kilo_free("hi")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["text"], "KILO_OK")
        self.assertEqual(res["model_used"], "reflection/beam-contributor")
        self.assertEqual(res["role"], "kilo")
        self.assertEqual(res["status"], "200")
        args, kwargs = m.call_args
        self.assertIn("https://api.kilo.ai/api/gateway/chat/completions", args[0])
        payload = json.loads(kwargs["input"])
        self.assertEqual(payload["model"], KILO_AUTO_FREE)
        self.assertEqual(payload["messages"], [{"role": "user", "content": "hi"}])

    def test_run_kilo_free_kill_switch_blocks_private_without_network(self) -> None:
        with (
            patch.dict(os.environ, {"OMEGA_STRICT_PRIVACY": "1"}),
            patch("omega_core.free_compute.subprocess.run") as m,
        ):
            res = run_kilo_free("secret prompt", private=True)
        self.assertFalse(res["ok"], res)
        self.assertTrue(res["privacy_kill_switch"])
        self.assertIn("privacy_kill_switch", res["gate"])
        m.assert_not_called()

    def test_run_kilo_free_non200_and_bad_json(self) -> None:
        with patch("omega_core.free_compute.subprocess.run", return_value=_proc("rate limited", "", rc=0, args=None)):
            res = run_kilo_free("hi")
        self.assertFalse(res["ok"], res)
        with patch("omega_core.free_compute.subprocess.run", return_value=_proc(self._status_body("garbage", "200"))):
            res = run_kilo_free("hi")
        self.assertFalse(res["ok"], res)

    def test_run_free_gateway_kilo_routes_and_returns(self) -> None:
        body = json.dumps({"model": "reflection/beam-contributor", "choices": [{"index": 0, "message": {"role": "assistant", "content": "ROUTED_KILO"}}]})
        with patch("omega_core.free_compute.subprocess.run", return_value=_proc(self._status_body(body))) as m:
            res = run_free("p", gateway="kilo", role="code")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["gateway"], "kilo")
        self.assertEqual(res["text"], "ROUTED_KILO")
        self.assertEqual(res["attempts"], 1)
        self.assertIn("https://api.kilo.ai", m.call_args[0][0][-1])

    def test_run_free_gateway_kilo_private_routes_to_opencode_private(self) -> None:
        def side(cmd, **kw):
            if any("kilo.ai" in str(a) for a in cmd):
                raise AssertionError("private prompt must never reach Kilo Gateway")
            return _proc("private-ok")

        with (
            patch.dict(os.environ, {"OMEGA_STRICT_PRIVACY": "1"}),
            patch("omega_core.free_compute.subprocess.run", side_effect=side),
        ):
            res = run_free("secret", gateway="kilo", role="private")
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["privacy_kill_switch"])
        self.assertIn("privacy_kill_switch", res["kill_switch_reason"])
        self.assertEqual(res["model_used"], DEEPSEEK)
        self.assertEqual(res["role"], "private")
        self.assertEqual(res["gateway"], "kilo")

    def test_run_free_gateway_kilo_dead_auto_free_fails_over_to_live_catalog(self) -> None:
        calls = []

        def side(cmd, **kw):
            calls.append(list(cmd))
            arg0 = str(cmd[-1])
            if "/api/gateway/models" in arg0:
                body = json.dumps({"data": [
                    {"id": KILO_AUTO_FREE, "name": "Auto Free", "context_length": 256000, "isFree": True},
                    {"id": "nvidia/nemotron-3.5-lightning:free", "name": "Nemotron", "context_length": 1000000, "isFree": True},
                ]})
                return _proc(self._status_body(body))
            # first chat attempt (kilo-auto/free): fail; second (nemotron): succeed
            payload = json.loads(kw.get("input") or "{}")
            if payload.get("model") == KILO_AUTO_FREE:
                return _proc(self._status_body("rate limited", "429"))
            return _proc(self._status_body(json.dumps({"model": "nvidia/nemotron-3.5-lightning:free", "choices": [{"index": 0, "message": {"role": "assistant", "content": "FAILED_OVER"}}]}), "200"))

        with patch("omega_core.free_compute.subprocess.run", side_effect=side):
            res = run_free("p", gateway="kilo", role="code")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["model_used"], "nvidia/nemotron-3.5-lightning:free")
        self.assertEqual(res["attempts"], 2)
        self.assertEqual(res["models_tried"], [KILO_AUTO_FREE, "nvidia/nemotron-3.5-lightning:free"])

    def test_kilo_gateway_allowed_gate(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OMEGA_STRICT_PRIVACY", None)
            self.assertEqual(kilo_gateway_allowed("code"), (True, "ok"))
            self.assertEqual(kilo_gateway_allowed("private"), (True, "ok"))
            self.assertEqual(kilo_gateway_allowed("code", private=True), (True, "ok"))
        with patch.dict(os.environ, {"OMEGA_STRICT_PRIVACY": "1"}):
            self.assertEqual(kilo_gateway_allowed("private"), (False, fc.KILO_PRIVACY_KILL_SWITCH_REASON))
            self.assertEqual(kilo_gateway_allowed("code", private=True), (False, fc.KILO_PRIVACY_KILL_SWITCH_REASON))


if __name__ == "__main__":
    unittest.main()
