"""Tests for Gate 6 Free Gemini REST Goal Critic + plan_build_loop Gemini fallback."""
from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock, patch

from omega_core import critic, goal_drive, plan_build_loop
from tests._isolation import IsolatedOmegaTest


class TestGoalGeminiCritic(IsolatedOmegaTest):
    def test_gate6_rejects_shallow_patch_and_blocks_goal_complete(self) -> None:
        mock_rest = MagicMock(
            return_value={
                "ok": True,
                "model": "gemini-3.5-flash-lite",
                "latency_ms": 420.0,
                "text": json.dumps({
                    "pass": False,
                    "gaps": ["band-aid patch instead of root-cause fix"],
                    "required_fix": "consolidate shared IO helper",
                }),
            }
        )
        mock_decide = MagicMock(
            return_value={"answers": {"G0": {"noul": 0.92}, "G1": {"noul": 0.92}, "G2": {"noul": 0.92}}}
        )
        with (
            patch.object(critic, "call_gemini_rest", mock_rest),
            patch("omega_core.decisions.decide", mock_decide),
        ):
            res = goal_drive.audit_goal_completion(
                "Fix the crash at the root cause",
                "Fixed with exit 0 and 10/10 tests passing in 12 ms.\n<!-- GOAL_COMPLETE -->",
                conv_id="conv-g6-reject",
                code_edited=True,
                tests_passed=True,
                use_llm=True,
            )
        self.assertFalse(res["ok"])
        self.assertEqual(res["verdict"], "BLOCK")
        self.assertIn("GEMINI_GOAL_CRITIC", res["failed_gates"])
        self.assertIn("band-aid patch", res["reason"])
        self.assertEqual(res["gemini_critic"]["status"], "rejected")

    def test_gate6_passes_when_critic_approves_and_respects_round_cap(self) -> None:
        mock_decide = MagicMock(
            return_value={"answers": {"G0": {"noul": 0.95}, "G1": {"noul": 0.95}, "G2": {"noul": 0.95}}}
        )
        mock_reject = MagicMock(
            return_value={
                "ok": True,
                "model": "gemini-3.5-flash-lite",
                "text": json.dumps({"pass": False, "gaps": ["still missing X"], "required_fix": "fix X"}),
            }
        )
        with (
            patch.object(critic, "call_gemini_rest", mock_reject),
            patch("omega_core.decisions.decide", mock_decide),
        ):
            for _ in range(goal_drive.MAX_GEMINI_CRITIC_ROUNDS):
                r = goal_drive.audit_goal_completion(
                    "Build feature X cleanly",
                    "Built feature X with exit 0 and 12/12 tests passing.\n<!-- GOAL_COMPLETE -->",
                    conv_id="conv-g6-cap",
                    code_edited=True,
                    tests_passed=True,
                    use_llm=True,
                )
                self.assertFalse(r["ok"])
            # Next attempt hits bounded cap and escalates cleanly instead of looping forever.
            r_cap = goal_drive.audit_goal_completion(
                "Build feature X cleanly",
                "Built feature X with exit 0 and 12/12 tests passing.\n<!-- GOAL_COMPLETE -->",
                conv_id="conv-g6-cap",
                code_edited=True,
                tests_passed=True,
                use_llm=True,
            )
            self.assertTrue(r_cap["ok"])
            self.assertEqual(r_cap["gemini_critic"]["status"], "cap_reached")

        mock_pass = MagicMock(
            return_value={
                "ok": True,
                "model": "gemini-3.5-flash-lite",
                "text": json.dumps({"pass": True, "gaps": [], "required_fix": ""}),
            }
        )
        with (
            patch.object(critic, "call_gemini_rest", mock_pass),
            patch("omega_core.decisions.decide", mock_decide),
        ):
            r_ok = goal_drive.audit_goal_completion(
                "Build feature X cleanly",
                "Built feature X with exit 0 and 12/12 tests passing.\n<!-- GOAL_COMPLETE -->",
                conv_id="conv-g6-ok",
                code_edited=True,
                tests_passed=True,
                use_llm=True,
            )
        self.assertTrue(r_ok["ok"], r_ok)
        self.assertEqual(r_ok["gemini_critic"]["status"], "passed")

    def test_plan_build_loop_default_critic_falls_back_to_gemini_rest_on_rate_limit(self) -> None:
        plan = plan_build_loop.BuildPlan(
            goal="Harden IO",
            spec="Add safe_json_load",
            target_files=["exocortex/_io_safety.py"],
            verify_cmd="python3 -m unittest -q",
        )
        with (
            patch(
                "omega_core.free_compute.run_deepseek_1214",
                return_value={"ok": False, "text": "Error: Free usage limit reached."},
            ),
            patch(
                "omega_core.critic.call_gemini_rest",
                return_value={
                    "ok": True,
                    "model": "gemini-3.5-flash-lite",
                    "text": "PASS Verified all invariants and tests.",
                },
            ),
        ):
            out = plan_build_loop._default_critic(plan, {"status": "DONE", "rounds": 1}, timeout_s=20)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["verdict"], "PASS")
        self.assertEqual(out["model"], "gemini-3.5-flash-lite")
        self.assertIn("deepseek", out.get("fallback_from", ""))


if __name__ == "__main__":
    unittest.main()
