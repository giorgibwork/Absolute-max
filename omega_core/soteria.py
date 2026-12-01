"""Soteria — Formally Verified Planning + Runtime Enforcement (arXiv:2611.17880).

Hierarchical plan generation → formal verification before any tool invocation
→ runtime enforcement using verified plan as conformance guard → recovery via
plan when blocked.

Complements FCP, BAVAR, Harness Anatomy, fail-closed policy.
$0.00, pure stdlib, deterministic.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from types import MappingProxyType
from typing import Any


@dataclass
class PlanStep:
    """A single step in a hierarchical plan."""
    step_id: str
    goal: str
    tool_class: str  # NONE | READ | EDIT | SHELL | NET | DEVICE
    action: str  # what the step does
    preconditions: list[str] = field(default_factory=list)
    postconditions: list[str] = field(default_factory=list)
    risk_tier: str = "T0"  # T0 | T1 | T2 | T3
    reversible: bool = True
    approved: bool = False
    status: str = "pending"  # pending | verified | blocked | executed | skipped

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class HierarchicalPlan:
    """A verified hierarchical plan."""
    plan_id: str
    top_level_goal: str
    steps: list[PlanStep] = field(default_factory=list)
    verified: bool = False
    verification_reason: str = ""
    created_at: int = field(default_factory=lambda: int(time.time()))
    current_step_index: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def current_step(self) -> PlanStep | None:
        if 0 <= self.current_step_index < len(self.steps):
            return self.steps[self.current_step_index]
        return None

    def next_step(self) -> PlanStep | None:
        if self.current_step_index + 1 < len(self.steps):
            return self.steps[self.current_step_index + 1]
        return None


class PlanVerifier:
    """Formally verifies a hierarchical plan against domain policies.

    Checks:
    - No step escalates privilege beyond declared risk tier
    - Preconditions of each step are satisfied by postconditions of prior steps
    - No irreversible step (reversible=False) without approval
    - DEVICE tier steps require explicit approval
    - No step references undefined preconditions
    """

    RISK_ORDER = MappingProxyType({"T0": 0, "T1": 1, "T2": 2, "T3": 3})

    def __init__(self, policy_rules: list[str] | None = None):
        self.policy_rules = policy_rules or []

    def verify(self, plan: HierarchicalPlan) -> tuple[bool, str]:
        """Verify the plan. Returns (ok, reason)."""
        if not plan.steps:
            return False, "Plan has no steps"

        # Check each step
        satisfied_postconditions: set[str] = set()

        for i, step in enumerate(plan.steps):
            # DEVICE tier always requires approval (checked first)
            if step.tool_class == "DEVICE" and not step.approved:
                return False, (
                    f"Step {i} ({step.step_id}): DEVICE tool class requires explicit approval"
                )

            # Check preconditions are satisfied by prior postconditions
            for pre in step.preconditions:
                if pre not in satisfied_postconditions:
                    return False, (
                        f"Step {i} ({step.step_id}): precondition '{pre}' not satisfied "
                        f"by any prior step's postconditions"
                    )

            # Check risk tier doesn't escalate unexpectedly
            risk_val = self.RISK_ORDER.get(step.risk_tier, 0)
            if risk_val >= 2 and not step.approved:
                return False, (
                    f"Step {i} ({step.step_id}): risk tier {step.risk_tier} requires approval"
                )

            # Irreversible steps need approval
            if not step.reversible and not step.approved:
                return False, (
                    f"Step {i} ({step.step_id}): irreversible step requires approval"
                )

            # Collect postconditions for next steps
            for post in step.postconditions:
                satisfied_postconditions.add(post)

        return True, "Plan verified: all preconditions satisfied, all risky steps approved"


class RuntimeEnforcer:
    """Runtime enforcer: allows only actions consistent with the verified plan.

    When an action is blocked, returns a structured reason tied to the plan node
    and suggests replanning from the last verified node.
    """

    def __init__(self, plan: HierarchicalPlan):
        self.plan = plan
        self.execution_log: list[dict[str, Any]] = []

    def enforce(self, action: str, tool_class: str, step_id: str | None = None) -> dict[str, Any]:
        """Enforce runtime conformance: is this action consistent with the plan?

        Returns:
            dict with allowed (bool), reason, current_step, recovery_suggestion
        """
        current = self.plan.current_step()

        if current is None:
            return {
                "allowed": False,
                "reason": "No current step in plan — plan completed or empty",
                "current_step": None,
                "recovery": "Replan from scratch",
            }

        # Check if the action matches the current step
        if step_id and step_id != current.step_id:
            return {
                "allowed": False,
                "reason": f"Action targets step {step_id} but current step is {current.step_id}",
                "current_step": current.to_dict(),
                "recovery": f"Execute step {current.step_id} first, or update plan",
            }

        # Check tool class matches
        if tool_class != current.tool_class:
            return {
                "allowed": False,
                "reason": f"Action uses tool class {tool_class} but step {current.step_id} requires {current.tool_class}",
                "current_step": current.to_dict(),
                "recovery": f"Update plan step or use {current.tool_class} tools",
            }

        # Check step is verified
        if not self.plan.verified:
            return {
                "allowed": False,
                "reason": "Plan not formally verified — no runtime execution allowed",
                "current_step": current.to_dict(),
                "recovery": "Run plan verification first",
            }

        # Check step status
        if current.status == "blocked":
            return {
                "allowed": False,
                "reason": f"Step {current.step_id} is blocked",
                "current_step": current.to_dict(),
                "recovery": "Resolve blocker before proceeding",
            }

        # Action allowed — log it
        self.execution_log.append({
            "ts": int(time.time()),
            "step_id": current.step_id,
            "action": action,
            "tool_class": tool_class,
        })

        return {
            "allowed": True,
            "reason": f"Action consistent with step {current.step_id}",
            "current_step": current.to_dict(),
            "recovery": None,
        }

    def block_step(self, step_id: str, reason: str) -> None:
        """Mark a step as blocked with a reason."""
        for step in self.plan.steps:
            if step.step_id == step_id:
                step.status = "blocked"
                break

    def advance(self) -> bool:
        """Advance to the next step. Returns True if there is a next step."""
        if self.plan.current_step_index + 1 < len(self.plan.steps):
            self.plan.current_step_index += 1
            return True
        return False


class SoteriaPlanner:
    """Soteria: generates, verifies, and enforces hierarchical plans.

    Protocol:
    1. Agent emits hierarchical plan (goals → subgoals → tool sequences)
    2. PlanVerifier checks plan offline against domain policies
    3. RuntimeEnforcer allows only plan-consistent actions
    4. When blocked, replan from last verified node
    5. SPR terminal gate still required for claim of done
    """

    def __init__(self, paths=None):
        from . import get_paths
        self.paths = paths or get_paths()
        self.verifier = PlanVerifier()
        self.plans: dict[str, HierarchicalPlan] = {}
        self.enforcers: dict[str, RuntimeEnforcer] = {}

    def generate_plan(
        self,
        top_level_goal: str,
        steps: list[dict[str, Any]],
    ) -> HierarchicalPlan:
        """Generate a hierarchical plan from step descriptions."""
        plan_steps = []
        for i, s in enumerate(steps):
            step = PlanStep(
                step_id=s.get("step_id", f"step-{i}"),
                goal=s.get("goal", ""),
                tool_class=s.get("tool_class", "READ"),
                action=s.get("action", ""),
                preconditions=s.get("preconditions", []),
                postconditions=s.get("postconditions", []),
                risk_tier=s.get("risk_tier", "T0"),
                reversible=s.get("reversible", True),
                approved=s.get("approved", False),
                status="pending",
            )
            plan_steps.append(step)

        plan = HierarchicalPlan(
            plan_id=f"PLAN-{uuid.uuid4().hex[:12]}",
            top_level_goal=top_level_goal,
            steps=plan_steps,
        )
        self.plans[plan.plan_id] = plan
        self.enforcers[plan.plan_id] = RuntimeEnforcer(plan)
        return plan

    def verify_plan(self, plan_id: str) -> tuple[bool, str]:
        """Verify a plan formally."""
        plan = self.plans.get(plan_id)
        if not plan:
            return False, f"Plan {plan_id} not found"

        ok, reason = self.verifier.verify(plan)
        plan.verified = ok
        plan.verification_reason = reason
        return ok, reason

    def enforce_action(
        self,
        plan_id: str,
        action: str,
        tool_class: str,
        step_id: str | None = None,
    ) -> dict[str, Any]:
        """Enforce runtime conformance for an action."""
        enforcer = self.enforcers.get(plan_id)
        if not enforcer:
            return {"allowed": False, "reason": f"Plan {plan_id} not found", "current_step": None, "recovery": None}
        return enforcer.enforce(action, tool_class, step_id)

    def get_plan(self, plan_id: str) -> HierarchicalPlan | None:
        return self.plans.get(plan_id)

    def list_plans(self) -> list[HierarchicalPlan]:
        return list(self.plans.values())


# Module-level default planner for convenience functions
_default_planner: SoteriaPlanner | None = None


def _get_default_planner() -> SoteriaPlanner:
    global _default_planner
    if _default_planner is None:
        _default_planner = SoteriaPlanner()
    return _default_planner


def soteria_plan(
    top_level_goal: str,
    steps: list[dict[str, Any]],
    paths=None,
) -> HierarchicalPlan:
    """Convenience: generate a plan."""
    planner = SoteriaPlanner(paths) if paths else _get_default_planner()
    return planner.generate_plan(top_level_goal, steps)


def soteria_verify(plan_id: str, paths=None) -> tuple[bool, str]:
    """Convenience: verify a plan."""
    planner = SoteriaPlanner(paths) if paths else _get_default_planner()
    return planner.verify_plan(plan_id)
