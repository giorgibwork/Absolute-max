import importlib.util
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from omega_core import ensure_dirs, get_paths
from omega_core import goal_drive as goal_drive_mod
from omega_core.goal_drive import (
    audit_goal_completion,
    block,
    check,
    clear_drive,
    extract_goal_requirements,
    format_goal_contract_injection,
    load,
    set_drive,
)
from omega_core.router import route_invocation

_GOAL = (
    "fix the login redirect loop in the session handler; "
    "add a dark mode toggle to the settings page and also make sure session tests pass"
)
_SLASH_GOAL = (
    "/goal fix the login redirect loop in the session handler "
    "and also add a dark mode toggle to the settings page"
)
_CLEAN_DRAFT = (
    "Fixed the login redirect loop in the session handler because the stale token kept forcing a redirect, "
    "and added a dark mode toggle to the settings page via the theme switch. Session tests pass: "
    "ran python3 -m unittest tests.test_goal_drive (12/12 OK in 340ms, exit code 0) in omega_core/goal_drive.py. "
    "The settings page toggle persists the theme preference, so dark mode now survives reloads. "
    "<!-- GOAL_COMPLETE -->"
)
_SKIP_DRAFT = (
    "Fixed the login redirect loop in the session handler because the session token was stale after rotation "
    "and forced a fresh sign-in on every request. The handler now refreshes the token via the rotation path, "
    "therefore the redirect loop ends. Verified in tests: 12/12 tests pass in 320ms, exit code 0, "
    "omega_core/goal_drive.py exercised end to end here. <!-- GOAL_COMPLETE -->"
)
_COMPACT_CLEAN = (
    "Fixed the login redirect loop in the session handler because the stale token forced a redirect, "
    "and added a dark mode toggle to the settings page via the theme switch. Verified: 12/12 tests pass in 320ms, "
    "exit code 0, omega_core/goal_drive.py. "
)


class GoalDriveTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or os.path.expanduser("~"))
        os.environ["OMEGA_HOME"] = self.td.name
        self.paths = get_paths()
        ensure_dirs(self.paths)
        self.flag = os.path.join(self.td.name, "done.flag")

    def tearDown(self):
        os.environ.pop("OMEGA_HOME", None)
        self.td.cleanup()

    def test_drive_blocks_until_acceptance_passes(self):
        d = set_drive("make it perfect", f'test -f "{self.flag}"', paths=self.paths, conv_id="chatA")
        self.assertTrue(d["active"])
        self.assertIn("goal_drive ACTIVE", block(self.paths, conv_id="chatA"))
        self.assertEqual(block(self.paths, conv_id="chatB"), "")  # no bleed into other chats
        self.assertEqual(block(self.paths), "")
        r1 = check(self.paths, force=True)
        self.assertTrue(r1["active"])
        self.assertFalse(r1["met"])
        with open(self.flag, "w") as f:
            f.write("ok")
        r2 = check(self.paths, force=True)
        self.assertFalse(r2["active"])
        self.assertTrue(r2["met"])
        self.assertEqual(block(self.paths), "")

    def test_cancel(self):
        set_drive("x", "false", paths=self.paths)
        clear_drive(self.paths)
        self.assertFalse(load(self.paths)["active"])

    # -- stop-budget behaviour (hook timeout is 15s; checks must not hang Stop) --
    def test_check_budget_exceeded_does_not_count_attempt(self):
        set_drive("slow check", "sleep 30", paths=self.paths, conv_id="chatA")
        t0 = time.time()
        r = check(self.paths, budget_s=1)
        self.assertLess(time.time() - t0, 6.0)
        self.assertTrue(r["active"])
        self.assertFalse(r["met"])
        self.assertTrue(r.get("budget_exceeded"))
        self.assertIn("omega goal --check", str(r.get("output") or ""))
        self.assertEqual(int(load(self.paths).get("attempts") or 0), 0)

    def test_check_budget_allows_fast_pass(self):
        set_drive("fast check", "true", paths=self.paths, conv_id="chatA")
        r = check(self.paths, budget_s=5)
        self.assertTrue(r["met"])

    def test_recency_return_includes_last_output(self):
        set_drive("x", "echo boom-output; exit 3", paths=self.paths, conv_id="chatA")
        r1 = check(self.paths, force=True)
        self.assertFalse(r1["met"])
        r2 = check(self.paths)  # within the 15s recency window: no re-run
        self.assertFalse(r2["met"])
        self.assertIn("boom-output", str(r2.get("output") or ""))
        self.assertIn("attempts", r2)

    # -- multi-check acceptance (primary until + extra_checks) --
    def test_multi_check_failing_extra_blocks(self):
        flag2 = os.path.join(self.td.name, "extra.flag")
        d = set_drive(
            "obj", f'test -f "{self.flag}"', paths=self.paths, conv_id="chatA",
            requirements=["R1 first requirement here"],
            extra_checks=[f'test -f "{flag2}"'],
        )
        self.assertEqual(d["requirements"], ["R1 first requirement here"])
        self.assertEqual(load(self.paths)["extra_checks"], [f'test -f "{flag2}"'])
        with open(self.flag, "w") as f:
            f.write("ok")
        r1 = check(self.paths, force=True)  # primary passes, extra fails -> blocked
        self.assertFalse(r1["met"])
        self.assertTrue(r1["active"])
        self.assertEqual(r1["attempts"], 1)
        self.assertIn(flag2, r1["output"])
        self.assertTrue(any(flag2 in c for c in r1["failed_check_cmds"]), r1["failed_check_cmds"])
        with open(flag2, "w") as f:
            f.write("ok")
        r2 = check(self.paths, force=True)  # every check exits 0 -> met
        self.assertTrue(r2["met"])
        self.assertFalse(r2["active"])
        self.assertEqual(r2["failed_checks"], [])

    def test_multi_check_reports_exact_failing_output(self):
        set_drive("obj", "true", paths=self.paths,
                  extra_checks=["echo EXTRA_FAIL_MARKER; exit 3"])
        r = check(self.paths, force=True)
        self.assertFalse(r["met"])
        self.assertIn("EXTRA_FAIL_MARKER", r["output"])
        self.assertIn("rc=3", r["output"])

    def test_multi_check_all_exit_zero_meets_goal(self):
        set_drive("obj", "true", paths=self.paths, extra_checks=["true", "echo ok"])
        r = check(self.paths, force=True)
        self.assertTrue(r["met"])
        self.assertFalse(load(self.paths)["active"])

    # -- requirement extraction / contract injection --
    def test_extract_glued_slash_commands(self):
        reqs = extract_goal_requirements(
            "/goal/boost fix the login redirect loop and also add a dark mode toggle to the settings page"
        )
        self.assertEqual(len(reqs), 2)
        self.assertIn("login redirect loop", reqs[0])
        self.assertIn("dark mode toggle", reqs[1])
        self.assertTrue(all(not r.startswith("/") for r in reqs))
        reqs2 = extract_goal_requirements("/omega-unified-os /boost improve session handling; fix login loop")
        self.assertEqual(len(reqs2), 2)

    def test_extract_numbered_list_and_multi_clause(self):
        reqs = extract_goal_requirements(
            "1. fix login redirect loop in the session handler\n"
            "2. add a dark mode toggle to the settings page\n"
            "3. make sure session tests pass reliably"
        )
        self.assertEqual(len(reqs), 3)
        self.assertIn("login", reqs[0])
        self.assertIn("dark mode", reqs[1])
        self.assertIn("session tests pass", reqs[2])
        reqs2 = extract_goal_requirements(
            "fix the login loop; improve session handling plus add a dark mode toggle"
        )
        self.assertEqual(len(reqs2), 3)
        self.assertEqual(extract_goal_requirements("/goal"), [])
        self.assertEqual(extract_goal_requirements(""), [])

    def test_extract_capped_at_eight(self):
        prompt = "; ".join(f"requirement number {i} with enough words here" for i in range(12))
        self.assertEqual(len(extract_goal_requirements(prompt)), 8)

    def test_format_contract_injection(self):
        txt = format_goal_contract_injection(_SLASH_GOAL)
        self.assertIn("<omega_goal_contract>", txt)
        self.assertIn("</omega_goal_contract>", txt)
        self.assertIn("R1:", txt)
        self.assertIn("R2:", txt)
        self.assertIn("dark mode toggle", txt)
        self.assertIn("5-Gate", txt)
        self.assertLessEqual(len(txt), 580)

    # -- 5-Gate audit --
    def test_audit_uncovered_requirement_blocked(self):
        r = audit_goal_completion(_GOAL, _SKIP_DRAFT, paths=self.paths)
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertIn("REQUIREMENT_COVERAGE", r["failed_gates"])
        self.assertEqual(len(r["uncovered_requirements"]), 1)
        self.assertIn("dark mode", r["uncovered_requirements"][0])
        self.assertIn("dark mode", r["reason"])

    def test_audit_hallucinated_file_path_blocked(self):
        draft = (
            "Fixed the login redirect loop in the session handler because the stale token forced a redirect every time. "
            "Verified in tests: 12/12 tests pass in 320ms, exit code 0. "
            "The change lives in omega_core/nonexistent_ghost_999.py:888 now. <!-- GOAL_COMPLETE -->"
        )
        r = audit_goal_completion("fix the login redirect loop in the session handler", draft, paths=self.paths)
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertIn("ZERO_HALLUCINATION", r["failed_gates"])
        self.assertIn("nonexistent_ghost_999", r["reason"])
        self.assertGreaterEqual(r["veriharness"]["refuted_count"], 1)

    def test_audit_bad_math_blocked(self):
        draft = (
            "Fixed the login redirect loop in the session handler because the stale token forced a redirect every time. "
            "Verified in tests: 12/12 tests pass in 320ms, exit code 0, omega_core/goal_drive.py. "
            "The speedup is 52 / 64 = 90% overall. <!-- GOAL_COMPLETE -->"
        )
        r = audit_goal_completion("fix the login redirect loop in the session handler", draft, paths=self.paths)
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertIn("ZERO_HALLUCINATION", r["failed_gates"])
        self.assertFalse(r["math"]["ok"])
        self.assertTrue(r["math"]["refuted"])
        self.assertIn("52 / 64", r["reason"])

    def test_audit_blog_slop_blocked(self):
        draft = (
            "Don't charge while playing, remove the thick case, close all background apps, "
            "restart your phone and lower graphics to boost fps gains."
        )
        r = audit_goal_completion(
            "optimize gaming performance on my phone with a gameplan to max out fps", draft, paths=self.paths
        )
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertIn("ZERO_LAZINESS", r["failed_gates"])
        self.assertIn("BLOG_SLOP_GAMEPLAN", r["reason"])

    def test_audit_surrender_blocked(self):
        draft = (
            "This cannot be done for the parser caching bug here because the upstream library simply will not cooperate "
            "on this platform at all today. The parser caching failure is impossible to repair in this environment, "
            "and we are stuck at this ceiling for good now, unfortunately."
        )
        r = audit_goal_completion("fix the parser caching bug", draft, paths=self.paths)
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertIn("ZERO_LAZINESS", r["failed_gates"])
        self.assertIn("PREMATURE_SURRENDER", r["reason"])

    def test_audit_unproven_code_claim_blocked(self):
        draft = (
            "Fixed the login redirect loop in the session handler and added a dark mode toggle "
            "to the settings page. All done, trust me."
        )
        r = audit_goal_completion(
            _GOAL, draft, code_edited=True, tests_passed=False, verification_ran=False, paths=self.paths
        )
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertIn("EXECUTION_PROOF", r["failed_gates"])
        self.assertIn("UNPROVEN_GOAL_COMPLETION", r["reason"])

    def test_audit_cancelled_passes_immediately(self):
        r = audit_goal_completion(_GOAL, "giving up now <!-- GOAL_CANCELLED -->", paths=self.paths)
        self.assertEqual(
            r,
            {"ok": True, "verdict": "PASS", "cancelled": True,
             "failed_gates": [], "reason": "goal cancelled by user"},
        )

    def test_audit_clean_proven_draft_passes(self):
        r = audit_goal_completion(
            _GOAL, _CLEAN_DRAFT, code_edited=True, tests_passed=True,
            verification_ran=True, use_llm=True, paths=self.paths,
        )
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(r["failed_gates"], [])
        self.assertEqual(r["uncovered_requirements"], [])
        self.assertGreaterEqual(len(r["requirements"]), 2)
        self.assertIn("elapsed_ms", r)

    def test_audit_decision1_noul_polarity_trap_blocks(self):
        seen: dict = {}

        def fake_decide(input_text, questions, **kwargs):
            seen["questions"] = questions
            return {
                "ok": True,
                "answers": {
                    "G0": {"noul": 0.12, "confidence": 0.88},  # noul says NO; confidence must be ignored
                    "G1": {"noul": 0.95, "confidence": 0.95},
                    "G2": {"noul": 0.91, "confidence": 0.91},
                },
            }

        saved_home = os.environ.pop("OMEGA_HOME", None)
        os.environ["GEMINI_API_KEY"] = "dummy-test-key"
        try:
            with mock.patch.object(goal_drive_mod, "decide", fake_decide):
                r = audit_goal_completion(
                    _GOAL, _CLEAN_DRAFT, code_edited=True, tests_passed=True,
                    verification_ran=True, use_llm=True, paths=self.paths,
                )
        finally:
            os.environ.pop("GEMINI_API_KEY", None)
            if saved_home is not None:
                os.environ["OMEGA_HOME"] = saved_home
        self.assertEqual(sorted(seen["questions"].keys()), ["G0", "G1", "G2"])
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertIn("DECISION1_QUALITY", r["failed_gates"])
        self.assertEqual(r["decision1"]["G0"], 0.12)
        self.assertIn("G0", r["reason"])

    def test_audit_decision1_patch_on_decisions_module_honoured(self):
        import omega_core.decisions as decisions_mod

        def fake_decide(input_text, questions, **kwargs):
            return {"ok": True, "answers": {"G0": {"noul": 0.9}, "G1": {"noul": 0.9}, "G2": {"noul": 0.9}}}

        saved_home = os.environ.pop("OMEGA_HOME", None)
        os.environ["GEMINI_API_KEY"] = "dummy-test-key"
        try:
            with mock.patch.object(decisions_mod, "decide", fake_decide), \
                    mock.patch.object(goal_drive_mod, "_run_gemini_goal_critic", return_value={"status": "passed", "ok": True}):
                r = audit_goal_completion(
                    _GOAL, _CLEAN_DRAFT, code_edited=True, tests_passed=True,
                    verification_ran=True, use_llm=True, paths=self.paths,
                )
        finally:
            os.environ.pop("GEMINI_API_KEY", None)
            if saved_home is not None:
                os.environ["OMEGA_HOME"] = saved_home
        self.assertEqual(r["verdict"], "PASS", r)

    # -- router /goal injection + persistence --
    def test_router_goal_turn_injects_contract_and_persists_state(self):
        user_input = (
            "/goal/boost fix the login redirect loop in the session handler "
            "and also add a dark mode toggle to the settings page"
        )
        out = route_invocation(
            {"lastUserInput": user_input, "conversationId": "goalchat1"}, paths=self.paths
        )
        self.assertTrue(out, out)
        txt = out["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("<omega_goal_contract>", txt)
        self.assertIn("R1:", txt)
        state_path = os.path.join(self.paths.state_dir, "goalchat1_router.json")
        with open(state_path, encoding="utf-8") as f:
            st = json.load(f)
        self.assertTrue(st.get("goal_active"))
        self.assertTrue(str(st.get("goal_req") or "").startswith("/goal/boost"))
        self.assertLessEqual(len(str(st.get("goal_req") or "")), 1200)


def _load_stop_verify():
    stop_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.realpath(__file__))),
        "adapters", "antigem", "stop_verify.py",
    )
    spec = importlib.util.spec_from_file_location("stop_verify_goal_drive", stop_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class GoalStopVerifyTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or os.path.expanduser("~"))
        os.environ["OMEGA_HOME"] = self.td.name
        self.paths = get_paths()
        ensure_dirs(self.paths)
        self.sv = _load_stop_verify()

    def tearDown(self):
        os.environ.pop("OMEGA_HOME", None)
        self.td.cleanup()

    def _transcript(self, name: str, req: str, draft: str) -> str:
        tp = os.path.join(self.td.name, name)
        with open(tp, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": req}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": draft, "tool_calls": []}) + "\n")
        return tp

    def _payload(self, conv: str, tp: str, req: str) -> dict:
        return {
            "conversationId": conv,
            "fullyIdle": True,
            "terminationReason": "NO_TOOL_CALL",
            "transcriptPath": tp,
            "lastUserInput": req,
        }

    def _seed_goal_state(self, conv: str, goal_req: str) -> None:
        from omega_core import atomic_json_write

        atomic_json_write(
            os.path.join(self.paths.state_dir, f"{conv}.json"),
            {"goal_active": True, "goal_req": goal_req, "code_edited": False, "tests_passed": False},
        )

    def _evaluate(self, payload: dict) -> dict:
        with mock.patch.dict(
            os.environ, {"OMEGA_PROSE_STOP_HOOK": "1", "OMEGA_LIVE_CRITIC": "off"}
        ):
            return self.sv.evaluate_stop(payload, paths=self.paths)

    def test_stop_hallucinated_goal_complete_rejected(self):
        goal = "/goal fix the login redirect loop in the session handler"
        draft = (
            "Fixed the login redirect loop in the session handler because the stale token forced a redirect every time. "
            "Verified in tests: 12/12 tests pass in 320ms, exit code 0. "
            "The change lives in omega_core/nonexistent_ghost_999.py:888 now. <!-- GOAL_COMPLETE -->"
        )
        self._seed_goal_state("hallconv", goal)
        tp = self._transcript("t_hall.jsonl", goal, draft)
        out = self._evaluate(self._payload("hallconv", tp, goal))
        self.assertEqual(out["decision"], "continue", out)
        self.assertIn("5-Gate", out.get("reason", ""))
        self.assertIn("REJECTED GOAL_COMPLETE", out.get("reason", ""))
        self.assertIn("nonexistent_ghost_999", out.get("reason", ""))

    def test_stop_skipped_requirement_bounded_at_three_retries(self):
        self._seed_goal_state("skipconv", _SLASH_GOAL)
        tp = self._transcript("t_skip.jsonl", _SLASH_GOAL, _SKIP_DRAFT)
        payload = self._payload("skipconv", tp, _SLASH_GOAL)
        outs = [self._evaluate(payload) for _ in range(4)]
        self.assertEqual([o["decision"] for o in outs], ["continue", "continue", "continue", "stop"])
        for o in outs[:3]:
            self.assertIn("5-Gate", o.get("reason", ""))
            self.assertIn("dark mode", o.get("reason", ""))
        state_path = os.path.join(self.paths.state_dir, "skipconv.json")
        with open(state_path, encoding="utf-8") as f:
            st = json.load(f)
        self.assertEqual(int(st.get("goal_audit_continues") or 0), 3)

    def test_stop_goal_cancelled_stops_immediately(self):
        self._seed_goal_state("canconv", _SLASH_GOAL)
        tp = self._transcript("t_can.jsonl", _SLASH_GOAL, _COMPACT_CLEAN + "<!-- GOAL_CANCELLED -->")
        out = self._evaluate(self._payload("canconv", tp, _SLASH_GOAL))
        self.assertEqual(out["decision"], "stop", out)

    def test_stop_clean_goal_complete_passes_and_clears_goal_active(self):
        self._seed_goal_state("passconv", _SLASH_GOAL)
        tp = self._transcript("t_pass.jsonl", _SLASH_GOAL, _COMPACT_CLEAN + "<!-- GOAL_COMPLETE -->")
        out = self._evaluate(self._payload("passconv", tp, _SLASH_GOAL))
        self.assertEqual(out["decision"], "stop", out)
        state_path = os.path.join(self.paths.state_dir, "passconv.json")
        with open(state_path, encoding="utf-8") as f:
            st = json.load(f)
        self.assertFalse(st.get("goal_active"))


if __name__ == "__main__":
    unittest.main()
