"""Tests for Soteria — Formally Verified Planning (arXiv:2611.17880)."""
import unittest

from omega_core.soteria import (
    PlanStep,
    HierarchicalPlan,
    PlanVerifier,
    RuntimeEnforcer,
    SoteriaPlanner,
    soteria_plan,
    soteria_verify,
)


class TestPlanStep(unittest.TestCase):
    def test_step_creation(self):
        s = PlanStep(
            step_id="s1",
            goal="read file",
            tool_class="READ",
            action="cat /etc/hosts",
            preconditions=[],
            postconditions=["file_contents_available"],
            risk_tier="T0",
        )
        self.assertEqual(s.step_id, "s1")
        self.assertEqual(s.status, "pending")


class TestPlanVerifier(unittest.TestCase):
    def setUp(self):
        self.verifier = PlanVerifier()

    def test_valid_plan_passes(self):
        plan = HierarchicalPlan(
            plan_id="PLAN-1",
            top_level_goal="test",
            steps=[
                PlanStep(
                    step_id="s1", goal="read", tool_class="READ", action="cat file",
                    preconditions=[], postconditions=["data_available"], risk_tier="T0",
                ),
                PlanStep(
                    step_id="s2", goal="edit", tool_class="EDIT", action="write file",
                    preconditions=["data_available"], postconditions=["file_written"], risk_tier="T1",
                ),
            ],
        )
        ok, reason = self.verifier.verify(plan)
        self.assertTrue(ok)

    def test_unsatisfied_precondition_fails(self):
        plan = HierarchicalPlan(
            plan_id="PLAN-2",
            top_level_goal="test",
            steps=[
                PlanStep(
                    step_id="s1", goal="edit", tool_class="EDIT", action="write file",
                    preconditions=["nonexistent_condition"], postconditions=[], risk_tier="T0",
                ),
            ],
        )
        ok, reason = self.verifier.verify(plan)
        self.assertFalse(ok)
        self.assertIn("precondition", reason.lower())

    def test_unapproved_high_risk_fails(self):
        plan = HierarchicalPlan(
            plan_id="PLAN-3",
            top_level_goal="test",
            steps=[
                PlanStep(
                    step_id="s1", goal="shell", tool_class="SHELL", action="rm -rf /",
                    preconditions=[], postconditions=[], risk_tier="T2",
                ),
            ],
        )
        ok, reason = self.verifier.verify(plan)
        self.assertFalse(ok)
        self.assertIn("approval", reason.lower())

    def test_device_requires_approval(self):
        plan = HierarchicalPlan(
            plan_id="PLAN-4",
            top_level_goal="test",
            steps=[
                PlanStep(
                    step_id="s1", goal="ui", tool_class="DEVICE", action="tap button",
                    preconditions=[], postconditions=[], risk_tier="T3",
                ),
            ],
        )
        ok, reason = self.verifier.verify(plan)
        self.assertFalse(ok)
        self.assertIn("device", reason.lower())

    def test_approved_high_risk_passes(self):
        plan = HierarchicalPlan(
            plan_id="PLAN-5",
            top_level_goal="test",
            steps=[
                PlanStep(
                    step_id="s1", goal="shell", tool_class="SHELL", action="safe cmd",
                    preconditions=[], postconditions=[], risk_tier="T2", approved=True,
                ),
            ],
        )
        ok, reason = self.verifier.verify(plan)
        self.assertTrue(ok)


class TestRuntimeEnforcer(unittest.TestCase):
    def setUp(self):
        self.plan = HierarchicalPlan(
            plan_id="PLAN-E",
            top_level_goal="test",
            steps=[
                PlanStep(
                    step_id="s1", goal="read", tool_class="READ", action="cat file",
                    preconditions=[], postconditions=["data"], risk_tier="T0",
                ),
            ],
        )
        self.plan.verified = True

    def test_allowed_action(self):
        enforcer = RuntimeEnforcer(self.plan)
        result = enforcer.enforce("cat file", "READ", "s1")
        self.assertTrue(result["allowed"])

    def test_wrong_tool_class_blocked(self):
        enforcer = RuntimeEnforcer(self.plan)
        result = enforcer.enforce("write file", "EDIT", "s1")
        self.assertFalse(result["allowed"])
        self.assertIn("tool class", result["reason"].lower())

    def test_unverified_plan_blocked(self):
        plan = HierarchicalPlan(
            plan_id="PLAN-U",
            top_level_goal="test",
            steps=[
                PlanStep(
                    step_id="s1", goal="read", tool_class="READ", action="cat file",
                    preconditions=[], postconditions=[], risk_tier="T0",
                ),
            ],
        )
        enforcer = RuntimeEnforcer(plan)
        result = enforcer.enforce("cat file", "READ", "s1")
        self.assertFalse(result["allowed"])
        self.assertIn("not formally verified", result["reason"].lower())

    def test_wrong_step_blocked(self):
        enforcer = RuntimeEnforcer(self.plan)
        result = enforcer.enforce("cat file", "READ", "s2")
        self.assertFalse(result["allowed"])
        self.assertIn("step", result["reason"].lower())


class TestSoteriaPlanner(unittest.TestCase):
    def test_generate_and_verify(self):
        planner = SoteriaPlanner()
        plan = planner.generate_plan(
            top_level_goal="Fix audio bug",
            steps=[
                {"step_id": "s1", "goal": "read logs", "tool_class": "READ", "action": "cat logs",
                 "preconditions": [], "postconditions": ["logs_read"], "risk_tier": "T0"},
                {"step_id": "s2", "goal": "patch code", "tool_class": "EDIT", "action": "edit file",
                 "preconditions": ["logs_read"], "postconditions": ["patched"], "risk_tier": "T1"},
            ],
        )
        self.assertIsNotNone(plan.plan_id)
        self.assertEqual(len(plan.steps), 2)

        ok, reason = planner.verify_plan(plan.plan_id)
        self.assertTrue(ok)

    def test_enforce_action(self):
        planner = SoteriaPlanner()
        plan = planner.generate_plan(
            top_level_goal="test",
            steps=[
                {"step_id": "s1", "goal": "read", "tool_class": "READ", "action": "cat",
                 "preconditions": [], "postconditions": ["data"], "risk_tier": "T0"},
            ],
        )
        ok, _ = planner.verify_plan(plan.plan_id)
        self.assertTrue(ok)

        result = planner.enforce_action(plan.plan_id, "cat file", "READ", "s1")
        self.assertTrue(result["allowed"])

    def test_list_plans(self):
        planner = SoteriaPlanner()
        planner.generate_plan(top_level_goal="g1", steps=[])
        planner.generate_plan(top_level_goal="g2", steps=[])
        self.assertEqual(len(planner.list_plans()), 2)


class TestSoteriaConvenience(unittest.TestCase):
    def test_soteria_plan(self):
        plan = soteria_plan(
            top_level_goal="test goal",
            steps=[{"step_id": "s1", "goal": "s1", "tool_class": "READ", "action": "a",
                    "preconditions": [], "postconditions": [], "risk_tier": "T0"}],
        )
        self.assertIsNotNone(plan.plan_id)

    def test_soteria_verify(self):
        plan = soteria_plan(
            top_level_goal="test",
            steps=[{"step_id": "s1", "goal": "s1", "tool_class": "READ", "action": "a",
                    "preconditions": [], "postconditions": [], "risk_tier": "T0"}],
        )
        ok, reason = soteria_verify(plan.plan_id)
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()
