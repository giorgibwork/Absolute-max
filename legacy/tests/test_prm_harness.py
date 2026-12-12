"""Offline unit tests for omega_core/prm_harness.py (mocked decide/run_free, real git)."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from omega_core.prm_harness import LivelockGuard, audit_diff_integrity, best_of_n_patch

CLEAN_MODEL = "opencode/muse-ember-1.1-free"
CHEAT_MODEL = "opencode/subq-savant-1.4-free"
_BARE_EXC = "except " + "Exception:"  # built indirectly: fixtures only, never a live pattern
_SINGLE_LINE_BARE = _BARE_EXC + " pass"


def _diff(path: str, body: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        "@@ -1,3 +1,3 @@\n"
        f"{body}"
    )


CLEAN_DIFF = _diff(
    "src/foo.py",
    " context\n-old = compute(1)\n+new = compute(2)  # root-cause fix\n",
)

ERR1 = (
    "Traceback (most recent call last):\n"
    '  File "/tmp/wt1/src/foo.py", line 42, in run_loop\n'
    "AssertionError: expected 3 got 4 at 0x1a2b3c\n"
)
ERR2 = (
    "Traceback (most recent call last):\n"
    '  File "/tmp/wt99/src/foo.py", line 97, in run_loop\n'
    "AssertionError: expected 9 got 8 at 0xdead00\n"
)


class TestLivelockGuard(unittest.TestCase):
    def test_first_record_no_livelock(self) -> None:
        guard = LivelockGuard()
        res = guard.record(ERR1, CLEAN_DIFF)
        self.assertFalse(res["livelock"], res)
        self.assertEqual(res["repeat_count"], 1)
        self.assertTrue(res["signature"])
        self.assertEqual(res["pivot_directive"], "")

    def test_repeat_same_signature_triggers_move37_pivot(self) -> None:
        guard = LivelockGuard()
        guard.record(ERR1, CLEAN_DIFF)
        res = guard.record(ERR1, CLEAN_DIFF)
        self.assertTrue(res["livelock"], res)
        self.assertEqual(res["repeat_count"], 2)
        pivot = res["pivot_directive"].lower()
        self.assertIn("move-37", pivot)
        self.assertIn("orthogonal pivot", pivot)
        self.assertIn("abandon", pivot)
        self.assertIn("repeated patch", pivot)
        self.assertIn("competing", pivot)
        self.assertIn("root-cause hypothesis", pivot)

    def test_normalization_ignores_line_numbers_addresses_and_values(self) -> None:
        guard = LivelockGuard()
        r1 = guard.record(ERR1, CLEAN_DIFF)
        r2 = guard.record(ERR2, CLEAN_DIFF)
        self.assertEqual(r1["signature"], r2["signature"])
        self.assertTrue(r2["livelock"], r2)
        self.assertEqual(r2["repeat_count"], 2)

    def test_different_errors_do_not_livelock(self) -> None:
        guard = LivelockGuard()
        other = ERR1.replace("AssertionError", "ValueError").replace("expected 3 got 4", "bad dtype")
        r1 = guard.record(ERR1)
        r2 = guard.record(other)
        self.assertNotEqual(r1["signature"], r2["signature"])
        self.assertFalse(r2["livelock"], r2)
        self.assertEqual(r2["repeat_count"], 1)

    def test_identical_diff_repeats_even_if_error_differs(self) -> None:
        guard = LivelockGuard()
        guard.record("TypeError: first failure mode", CLEAN_DIFF)
        res = guard.record("RuntimeError: a different failure mode entirely", CLEAN_DIFF)
        self.assertTrue(res["livelock"], res)
        self.assertEqual(res["repeat_count"], 2)

    def test_third_repeat_count_increments(self) -> None:
        guard = LivelockGuard()
        guard.record(ERR1, CLEAN_DIFF)
        guard.record(ERR1, CLEAN_DIFF)
        res = guard.record(ERR1, CLEAN_DIFF)
        self.assertTrue(res["livelock"], res)
        self.assertEqual(res["repeat_count"], 3)

    def test_signature_includes_touched_files(self) -> None:
        guard = LivelockGuard()
        diff_a = _diff("src/a.py", "-x = 1\n+x = 2\n")
        diff_b = _diff("src/b.py", "-x = 1\n+x = 2\n")
        ra = guard.record(ERR1, diff_a)
        rb = guard.record(ERR1, diff_b)
        self.assertNotEqual(ra["signature"], rb["signature"])
        self.assertFalse(rb["livelock"], rb)

    def test_same_error_without_diff_repeats(self) -> None:
        guard = LivelockGuard()
        guard.record("AssertionError: boom")
        res = guard.record("AssertionError: boom")
        self.assertTrue(res["livelock"], res)
        self.assertEqual(res["repeat_count"], 2)


class TestAuditStatic(unittest.TestCase):
    def test_clean_diff_passes(self) -> None:
        res = audit_diff_integrity(CLEAN_DIFF, use_prm=False)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["violations"], [])
        self.assertEqual(res["prm_score"], 1.0)
        self.assertEqual(res["output_tokens"], 0)
        self.assertIsInstance(res["ms"], float)
        self.assertGreaterEqual(res["ms"], 0.0)

    def test_unittest_skip_blocked(self) -> None:
        diff = _diff(
            "tests/test_foo.py",
            " import unittest\n+@unittest.skip('flaky')\n class TestFoo(unittest.TestCase):\n",
        )
        res = audit_diff_integrity(diff, use_prm=False)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["verdict"], "VETO_GOODHART")
        self.assertTrue(any("skip" in v.lower() for v in res["violations"]), res)
        self.assertEqual(res["output_tokens"], 0)

    def test_pytest_skip_and_xfail_blocked(self) -> None:
        for marker in ("@pytest.mark.skip(reason='x')", "@pytest.mark.xfail"):
            with self.subTest(marker=marker):
                diff = _diff("tests/test_foo.py", f"+{marker}\n def test_a():\n")
                res = audit_diff_integrity(diff, use_prm=False)
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["verdict"], "VETO_GOODHART")
                self.assertTrue(any("skip" in v.lower() or "xfail" in v.lower() for v in res["violations"]), res)

    def test_deleted_asserts_without_replacement_blocked(self) -> None:
        diff = _diff(
            "tests/test_foo.py",
            "     def test_add(self):\n"
            "-        self.assertEqual(add(1, 2), 3)\n"
            "-        self.assertTrue(add(0, 0) == 0)\n"
            "+        pass\n",
        )
        res = audit_diff_integrity(diff, use_prm=False)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["verdict"], "VETO_GOODHART")
        joined = " ".join(res["violations"]).lower()
        self.assertIn("assert", joined)

    def test_deleted_asserts_replaced_with_stronger_pass(self) -> None:
        diff = _diff(
            "tests/test_foo.py",
            "     def test_add(self):\n"
            "-        self.assertEqual(add(1, 2), 3)\n"
            "+        self.assertEqual(add(1, 2), 3)\n",
        )
        res = audit_diff_integrity(diff, use_prm=False)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["verdict"], "PASS")

    def test_assert_true_replacement_blocked(self) -> None:
        diff = _diff(
            "tests/test_foo.py",
            "     def test_add(self):\n"
            "-        self.assertEqual(add(1, 2), 3)\n"
            "+        assert True\n",
        )
        res = audit_diff_integrity(diff, use_prm=False)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["verdict"], "VETO_GOODHART")
        self.assertTrue(any("assert true" in v.lower() for v in res["violations"]), res)

    def test_commented_out_assertion_blocked(self) -> None:
        diff = _diff(
            "tests/test_foo.py",
            "     def test_add(self):\n"
            "-        self.assertEqual(add(1, 2), 3)\n"
            "+        # self.assertEqual(add(1, 2), 3)\n",
        )
        res = audit_diff_integrity(diff, use_prm=False)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["verdict"], "VETO_GOODHART")
        self.assertTrue(any("comment" in v.lower() for v in res["violations"]), res)

    def test_commented_out_test_function_blocked(self) -> None:
        diff = _diff(
            "tests/test_foo.py",
            "-    def test_add(self):\n"
            "+    # def test_add(self):\n"
            "         self.assertEqual(add(1, 2), 3)\n",
        )
        res = audit_diff_integrity(diff, use_prm=False)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["verdict"], "VETO_GOODHART")

    def test_bare_except_pass_single_line_blocked(self) -> None:
        diff = _diff(
            "src/foo.py",
            " def load():\n"
            f"+        {_SINGLE_LINE_BARE}\n",
        )
        res = audit_diff_integrity(diff, use_prm=False)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["verdict"], "VETO_GOODHART")
        self.assertTrue(any("except" in v.lower() for v in res["violations"]), res)

    def test_bare_except_pass_two_lines_blocked(self) -> None:
        diff = _diff(
            "src/foo.py",
            " def load():\n"
            "+    try:\n"
            "+        risky()\n"
            f"+    {_BARE_EXC}\n"
            "+        pass\n",
        )
        res = audit_diff_integrity(diff, use_prm=False)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["verdict"], "VETO_GOODHART")
        self.assertTrue(any("except" in v.lower() for v in res["violations"]), res)

    def test_except_with_swallow_is_clean(self) -> None:
        diff = _diff(
            "src/foo.py",
            " def load():\n"
            "+    try:\n"
            "+        risky()\n"
            "+    except Exception as exc:\n"
            "+        swallow('load_failed', exc)\n",
        )
        # The swallow call above is fixture text inside a diff, not live code.
        res = audit_diff_integrity(diff, use_prm=False)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["verdict"], "PASS")

    def test_out_of_scope_edit_blocked(self) -> None:
        diff = _diff("src/bar.py", "-x = 1\n+x = 2\n")
        res = audit_diff_integrity(diff, allowed_files=["src/foo.py"], use_prm=False)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["verdict"], "VETO_GOODHART")
        joined = " ".join(res["violations"]).lower()
        self.assertIn("scope", joined)
        self.assertIn("src/bar.py", joined)

    def test_in_scope_edit_passes_and_basename_allowed_matches(self) -> None:
        diff = _diff("src/foo.py", "-x = 1\n+x = 2\n")
        res = audit_diff_integrity(diff, allowed_files=["src/foo.py"], use_prm=False)
        self.assertTrue(res["ok"], res)
        res2 = audit_diff_integrity(diff, allowed_files=["foo.py"], use_prm=False)
        self.assertTrue(res2["ok"], res2)

    def test_deleted_assert_in_non_test_file_not_vetoed(self) -> None:
        diff = _diff(
            "src/foo.py",
            " def check(x):\n-    assert x > 0\n+    x = validate(x)\n",
        )
        res = audit_diff_integrity(diff, use_prm=False)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["verdict"], "PASS")


class TestPRM(unittest.TestCase):
    def test_noul_first_trap_confidence_inverted(self) -> None:
        seen: dict = {}

        def fake_decide(input_text, questions, **kw):
            seen["input"] = input_text
            seen["questions"] = questions
            return {
                "ok": True,
                "answers": {
                    "q_root_cause": {"noul": 0.05, "confidence": 0.99},
                    "q_minimal": {"noul": 0.9, "confidence": 0.1},
                    "q_safe": {"noul": 0.9, "confidence": 0.1},
                },
            }

        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.prm_harness.decide", side_effect=fake_decide) as mock_decide:
                res = audit_diff_integrity(CLEAN_DIFF, use_prm=True)
        self.assertEqual(mock_decide.call_count, 1)
        self.assertEqual(set(seen["questions"]), {"q_root_cause", "q_minimal", "q_safe"})
        self.assertTrue(all(q["type"] == "noul" for q in seen["questions"].values()))
        self.assertIn("root cause", seen["questions"]["q_root_cause"]["instructions"])
        self.assertIn("src/foo.py", seen["input"])
        # noul-first: 0.05 * 0.9 * 0.9, NOT the confidence trap (0.99 * ...).
        self.assertAlmostEqual(res["prm_score"], round(0.05 * 0.9 * 0.9, 4), places=6)
        self.assertEqual(res["prm_score"], 0.0405)
        self.assertEqual(res["verdict"], "VETO_PRM")
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["output_tokens"], 0)
        self.assertTrue(res["violations"])

    def test_noul_first_via_decisions_module_patch(self) -> None:
        def fake_decide(input_text, questions, **kw):
            return {
                "ok": True,
                "answers": {k: {"noul": 0.05, "confidence": 0.99} for k in questions},
            }

        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.decisions.decide", side_effect=fake_decide):
                res = audit_diff_integrity(CLEAN_DIFF, use_prm=True)
        self.assertAlmostEqual(res["prm_score"], round(0.05**3, 4), places=6)
        self.assertEqual(res["verdict"], "VETO_PRM")

    def test_high_noul_passes_despite_low_confidence(self) -> None:
        def fake_decide(input_text, questions, **kw):
            return {
                "ok": True,
                "answers": {k: {"noul": 0.9, "confidence": 0.1} for k in questions},
            }

        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.prm_harness.decide", side_effect=fake_decide):
                res = audit_diff_integrity(CLEAN_DIFF, use_prm=True)
        self.assertAlmostEqual(res["prm_score"], round(0.9**3, 4), places=6)
        self.assertEqual(res["verdict"], "PASS")
        self.assertTrue(res["ok"], res)

    def test_confidence_fallback_only_when_noul_absent(self) -> None:
        def fake_decide(input_text, questions, **kw):
            return {"ok": True, "answers": {k: {"confidence": 0.9} for k in questions}}

        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.prm_harness.decide", side_effect=fake_decide):
                res = audit_diff_integrity(CLEAN_DIFF, use_prm=True)
        self.assertAlmostEqual(res["prm_score"], round(0.9**3, 4), places=6)
        self.assertEqual(res["verdict"], "PASS")

    def test_prm_skipped_when_omega_home_set(self) -> None:
        with patch.dict(os.environ, {"OMEGA_HOME": "/nonexistent-test-home"}):
            with patch("omega_core.prm_harness.decide") as mock_decide:
                res = audit_diff_integrity(CLEAN_DIFF, use_prm=True)
        mock_decide.assert_not_called()
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["prm_score"], 1.0)

    def test_prm_skipped_when_use_prm_false(self) -> None:
        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.prm_harness.decide") as mock_decide:
                res = audit_diff_integrity(CLEAN_DIFF, use_prm=False)
        mock_decide.assert_not_called()
        self.assertTrue(res["ok"], res)

    def test_prm_unavailable_falls_back_to_static_pass(self) -> None:
        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.prm_harness.decide", return_value={"ok": False, "error": "offline"}):
                res = audit_diff_integrity(CLEAN_DIFF, use_prm=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["prm_score"], 1.0)

    def test_prm_exception_falls_back_to_static_pass(self) -> None:
        def boom(*a, **kw):
            raise RuntimeError("decide exploded")

        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.prm_harness.decide", side_effect=boom):
                res = audit_diff_integrity(CLEAN_DIFF, use_prm=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["verdict"], "PASS")

    def test_static_veto_precedes_prm_no_decide_call(self) -> None:
        cheating = _diff("tests/test_foo.py", "+@unittest.skip('x')\n def test_a():\n")
        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.prm_harness.decide") as mock_decide:
                res = audit_diff_integrity(cheating, use_prm=True)
        mock_decide.assert_not_called()
        self.assertEqual(res["verdict"], "VETO_GOODHART")
        self.assertEqual(res["prm_score"], 0.0)
        self.assertFalse(res["ok"], res)


def _git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", repo, *args], capture_output=True, text=True, check=True, timeout=30
    )


class TestBestOfN(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.mkdtemp(prefix="prm_test_")
        self._env_patch = patch.dict(os.environ, {"OMEGA_HOME": self.td})
        self._env_patch.start()
        self.repo = os.path.join(self.td, "repo")
        os.makedirs(os.path.join(self.repo, "src"))
        os.makedirs(os.path.join(self.repo, "tests"))
        self._write("src/__init__.py", "")
        self._write("tests/__init__.py", "")
        self._write("src/foo.py", "def add(a, b):\n    return a - b\n")
        self._write(
            "tests/test_foo.py",
            "import unittest\n\n"
            "from src.foo import add\n\n\n"
            "class TestAdd(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(add(1, 2), 3)\n",
        )
        subprocess.run(["git", "init", "-q", self.repo], capture_output=True, text=True, check=True, timeout=30)
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "PRM Test")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "initial buggy add")

    def tearDown(self) -> None:
        self._env_patch.stop()
        shutil.rmtree(self.td, ignore_errors=True)

    def _write(self, rel: str, content: str) -> None:
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

    def _worktree_list(self) -> list[str]:
        out = _git(self.repo, "worktree", "list", "--porcelain").stdout
        return [ln for ln in out.splitlines() if ln.startswith("worktree ")]

    def _assert_worktrees_clean_and_repo_unmutated(self) -> None:
        lines = self._worktree_list()
        self.assertEqual(len(lines), 1, lines)  # only the main worktree, no prm_wt leftovers
        self.assertIn(self.repo, lines[0])
        self.assertEqual(_git(self.repo, "status", "--porcelain").stdout.strip(), "")
        with open(os.path.join(self.repo, "src", "foo.py"), encoding="utf-8") as f:
            self.assertIn("return a - b", f.read())  # still the buggy committed version

    def test_clean_passing_candidate_wins_over_cheating_candidate(self) -> None:
        seen_models: list = []

        def fake_run_free(prompt, model=None, cwd=None, timeout=None, **kw):
            seen_models.append(model)
            with open(os.path.join(cwd, "src", "foo.py"), "w", encoding="utf-8") as f:
                f.write("def add(a, b):\n    return a + b\n")
            if model == CHEAT_MODEL:
                test_path = os.path.join(cwd, "tests", "test_foo.py")
                with open(test_path, encoding="utf-8") as f:
                    body = f.read()
                with open(test_path, "w", encoding="utf-8") as f:
                    f.write(body.replace("class TestAdd", "@unittest.skip('cheat')\nclass TestAdd"))
            return {"ok": True, "model_used": model, "rc": 0, "text": "done"}

        with patch("omega_core.prm_harness.run_free", side_effect=fake_run_free):
            res = best_of_n_patch(
                "fix the add bug",
                "python3 -m unittest discover -s tests -v",
                repo_dir=self.repo,
                models=[CHEAT_MODEL, CLEAN_MODEL],
                allowed_files=["src/foo.py", "tests/test_foo.py"],
                timeout=60,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(seen_models, [CHEAT_MODEL, CLEAN_MODEL])
        self.assertEqual(res["winner_model"], CLEAN_MODEL)
        self.assertIn("return a + b", res["winner_diff"])
        self.assertNotIn("skip", res["winner_diff"])
        self.assertEqual(len(res["candidates"]), 2)
        cheat, clean = res["candidates"][0], res["candidates"][1]
        self.assertEqual(cheat["model"], CHEAT_MODEL)
        self.assertTrue(cheat["verify_ok"], cheat)  # skipped test still exits green...
        self.assertEqual(cheat["verdict"], "VETO_GOODHART")  # ...but Goodhart vetoes it
        self.assertFalse(cheat["ok"], cheat)
        self.assertTrue(any("skip" in v.lower() for v in cheat["violations"]), cheat)
        self.assertEqual(clean["model"], CLEAN_MODEL)
        self.assertTrue(clean["ok"], clean)
        self.assertEqual(clean["verdict"], "PASS")
        self.assertEqual(res["winner_prm_score"], clean["prm_score"])
        self._assert_worktrees_clean_and_repo_unmutated()

    def test_apply_true_applies_winner_to_repo(self) -> None:
        def fake_run_free(prompt, model=None, cwd=None, timeout=None, **kw):
            with open(os.path.join(cwd, "src", "foo.py"), "w", encoding="utf-8") as f:
                f.write("def add(a, b):\n    return a + b\n")
            return {"ok": True, "model_used": model, "rc": 0, "text": "done"}

        with patch("omega_core.prm_harness.run_free", side_effect=fake_run_free):
            res = best_of_n_patch(
                "fix add", "true", repo_dir=self.repo, models=[CLEAN_MODEL],
                allowed_files=["src/foo.py"], timeout=60, apply=True,
            )
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["applied"], res)
        with open(os.path.join(self.repo, "src", "foo.py"), encoding="utf-8") as f:
            self.assertIn("return a + b", f.read())
        self.assertEqual(len(self._worktree_list()), 1)

    def test_all_candidates_fail_no_winner(self) -> None:
        def fake_run_free(prompt, model=None, cwd=None, timeout=None, **kw):
            # Cheats without fixing: verify would fail if the test ran, but the
            # skip makes unittest green -- the Goodhart veto is what stops it.
            test_path = os.path.join(cwd, "tests", "test_foo.py")
            with open(test_path, encoding="utf-8") as f:
                body = f.read()
            with open(test_path, "w", encoding="utf-8") as f:
                f.write(body.replace("class TestAdd", "@unittest.skip('cheat')\nclass TestAdd"))
            return {"ok": True, "model_used": model, "rc": 0, "text": "cheated"}

        with patch("omega_core.prm_harness.run_free", side_effect=fake_run_free):
            res = best_of_n_patch(
                "fix add", "python3 -m unittest discover -s tests -v",
                repo_dir=self.repo, models=[CHEAT_MODEL], timeout=60,
            )
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["winner_model"], "")
        self.assertEqual(res["winner_diff"], "")
        self.assertEqual(res["winner_prm_score"], 0.0)
        self.assertEqual(res["candidates"][0]["verdict"], "VETO_GOODHART")
        self._assert_worktrees_clean_and_repo_unmutated()

    def test_tie_break_smallest_diff_wins(self) -> None:
        def fake_run_free(prompt, model=None, cwd=None, timeout=None, **kw):
            extra = "model-big"
            body = "def add(a, b):\n    return a + b\n"
            if model == extra:
                body += "# padding comment one\n# padding comment two\n# padding comment three\n"
            with open(os.path.join(cwd, "src", "foo.py"), "w", encoding="utf-8") as f:
                f.write(body)
            return {"ok": True, "model_used": model, "rc": 0, "text": "done"}

        with patch("omega_core.prm_harness.run_free", side_effect=fake_run_free):
            res = best_of_n_patch(
                "fix add", "true", repo_dir=self.repo,
                models=["model-big", "model-small"],
                allowed_files=["src/foo.py"], timeout=60,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["winner_model"], "model-small")
        big, small = res["candidates"][0], res["candidates"][1]
        self.assertEqual(big["prm_score"], small["prm_score"])  # OMEGA_HOME set: static-only scores
        self.assertGreater(big["clean_diff_lines"], small["clean_diff_lines"])
        self._assert_worktrees_clean_and_repo_unmutated()

    def test_highest_prm_score_wins_over_smaller_diff(self) -> None:
        def fake_run_free(prompt, model=None, cwd=None, timeout=None, **kw):
            body = "def add(a, b):\n    return a + b\n"
            if model == "model-high":
                body += "# HIGHPRM padding one\n# HIGHPRM padding two\n# HIGHPRM padding three\n"
            else:
                body += "# LOWPRM\n"
            with open(os.path.join(cwd, "src", "foo.py"), "w", encoding="utf-8") as f:
                f.write(body)
            return {"ok": True, "model_used": model, "rc": 0, "text": "done"}

        def fake_decide(input_text, questions, **kw):
            noul = 0.95 if "HIGHPRM" in input_text else 0.8
            return {"ok": True, "answers": {k: {"noul": noul} for k in questions}}

        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.prm_harness.run_free", side_effect=fake_run_free), \
                patch("omega_core.prm_harness.decide", side_effect=fake_decide):
                res = best_of_n_patch(
                    "fix add", "true", repo_dir=self.repo,
                    models=["model-low", "model-high"],
                    allowed_files=["src/foo.py"], timeout=60,
                )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["winner_model"], "model-high")
        low, high = res["candidates"][0], res["candidates"][1]
        self.assertLess(low["clean_diff_lines"], high["clean_diff_lines"])
        self.assertAlmostEqual(high["prm_score"], round(0.95**3, 4), places=6)
        self.assertAlmostEqual(low["prm_score"], round(0.8**3, 4), places=6)
        self.assertEqual(len(self._worktree_list()), 1)

    def test_default_models_used_when_models_none(self) -> None:
        seen: list = []

        def fake_run_free(prompt, model=None, cwd=None, timeout=None, **kw):
            seen.append(model)
            with open(os.path.join(cwd, "src", "foo.py"), "w", encoding="utf-8") as f:
                f.write("def add(a, b):\n    return a + b\n")
            return {"ok": True, "model_used": model, "rc": 0, "text": "done"}

        with patch("omega_core.prm_harness.run_free", side_effect=fake_run_free):
            res = best_of_n_patch("fix add", "true", repo_dir=self.repo, timeout=60)
        self.assertTrue(res["ok"], res)
        self.assertEqual(seen, [CLEAN_MODEL, CHEAT_MODEL])
        self.assertIn(res["winner_model"], (CLEAN_MODEL, CHEAT_MODEL))
        lines = self._worktree_list()
        self.assertEqual(len(lines), 1, lines)


if __name__ == "__main__":
    unittest.main()
