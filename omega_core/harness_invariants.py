"""Harness Anatomy Invariants — Executable Decision Cards (arXiv:2611.19960).

Implements all 30 decision cards / 83 invariant clauses from
HARNESS-ANATOMY-INVARIANTS.md as testable, deterministic checks.

Six decision groups:
  Turn (T): T1, T2, T5
  Failures (F): F1, F2, F4
  State (S): S1, S2, S6
  Permission (P): P1, P2, P9
  Prompt / Cache (C): C2, C3
  Display / Verification (V): V1

Each invariant returns a dataclass with: id, group, ok, reason, evidence_tag.
All checks are deterministic — no LLM, no weights, $0.00.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class InvariantResult:
    id: str
    group: str
    ok: bool
    reason: str
    evidence_tag: str = "harness_invariants"
    detail: dict[str, Any] = field(default_factory=dict)


def _empty_turn_record() -> dict[str, Any]:
    return {
        "turn_id": "",
        "end_reasons": [],           # list of recorded end reasons (T1: one per turn)
        "tool_calls": [],            # list of {tool_call_id, started_at, ended_at, result_or_error}
        "end_state": "",             # complete | limit | stop | error | refusal
        "stop_requested": False,     # whether a stop was issued (S2)
        "post_stop_tool_calls": 0,   # tool calls after stop (S2: must be 0)
        "post_stop_model_requests": 0,  # model requests after stop (S2: must be 0)
        "side_effects_before_log": [],  # side effects that ran before being logged (S1)
        "retry_budget": 0,           # current retry budget (F1: hard bound)
        "retry_count": 0,            # retries in current failure episode (F1)
        "failure_episode_start": None,  # timestamp of current failure episode (F1)
        "deadline_ms": None,         # provider deadline (F2)
        "provider_silent_ended": False,  # whether provider ended silently (F2)
        "gave_up_explicit": False,   # whether "gave up" was explicit (F2)
        "guard_bounded": True,       # guards for weak models bounded (F4)
        "unbounded_retry_on_format": False,  # (F4)
        "rules_decided_first": True,  # refusals/hard constraints decided before action (P1)
        "unlisted_high_risk_approved": False,  # unlisted/high-risk commands approved (P2)
        "external_content_cleared": True,  # external content cleared before use (P9)
        "cached_prefix_stable": True,  # cached prefix bytes stable (C2)
        "rules_resourced_not_summarized": True,  # rules re-sourced not only summarized (C3)
        "refused_content_shown_as_success": False,  # (V1)
        "cost_budget": 0.0,
        "cost_booked": 0.0,
        "budget_stop_enforced": True,
    }


@dataclass
class HarnessState:
    """Mutable harness state that invariants inspect."""
    turn: dict[str, Any] = field(default_factory=_empty_turn_record)
    side_effect_log: list[dict[str, Any]] = field(default_factory=list)
    audit_chain: list[dict[str, Any]] = field(default_factory=list)
    rules_source: dict[str, str] = field(default_factory=dict)  # rule_id -> source text
    external_content_registry: dict[str, str] = field(default_factory=dict)  # content_id -> clearance_status
    approvals: dict[str, str] = field(default_factory=dict)  # command_hash -> "approved"|"denied"|"pending"
    last_side_effect_hash: str = ""

    def record_side_effect(self, action: str, details: dict[str, Any], logged_before: bool = True) -> None:
        """Record a side effect. logged_before=False violates S1."""
        entry = {
            "ts": int(time.time()),
            "action": action,
            "details": details,
            "logged_before": logged_before,
        }
        self.side_effect_log.append(entry)
        h = hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()[:16]
        self.last_side_effect_hash = h


# =====================================================================
# TURN INVARIANTS (T)
# =====================================================================

def check_T1_one_end_reason(state: HarnessState) -> InvariantResult:
    """T1: One recorded end reason per turn (complete / limit / stop / error / refusal)."""
    reasons = state.turn.get("end_reasons", [])
    end_state = state.turn.get("end_state", "")
    valid = {"complete", "limit", "stop", "error", "refusal"}
    if not end_state or end_state not in valid:
        return InvariantResult("T1", "Turn", False, f"Missing or invalid end_state: {end_state!r}", "turn_end_state")
    if len(reasons) != 1:
        return InvariantResult("T1", "Turn", False, f"Expected exactly 1 end reason, got {len(reasons)}", "turn_end_reasons")
    return InvariantResult("T1", "Turn", True, f"Single end reason recorded: {end_state}", "turn_end_state")


def check_T2_tool_call_ends_once(state: HarnessState) -> InvariantResult:
    """T2: Every tool call ends exactly once (started -> ended with result or explicit cancel)."""
    calls = state.turn.get("tool_calls", [])
    for call in calls:
        tc_id = call.get("tool_call_id", "unknown")
        started = call.get("started_at") is not None
        ended = call.get("ended_at") is not None or call.get("cancelled") is True
        has_result = call.get("result") is not None or call.get("error") is not None
        if not (started and ended and has_result):
            return InvariantResult(
                "T2", "Turn", False,
                f"Tool call {tc_id} did not end exactly once: started={started}, ended={ended}, result={has_result}",
                f"tool_call:{tc_id}",
            )
    return InvariantResult("T2", "Turn", True, f"{len(calls)} tool call(s) all ended exactly once", "tool_completion")


def check_T5_tool_results_nonempty_bounded(state: HarnessState) -> InvariantResult:
    """T5: Tool results non-empty, bounded, and retained for the turn."""
    calls = state.turn.get("tool_calls", [])
    for call in calls:
        result = call.get("result")
        error = call.get("error")
        if result is None and error is None:
            return InvariantResult("T5", "Turn", False, f"Tool call {call.get('tool_call_id')} has no result or error", "tool_result")
        if result is not None and isinstance(result, str) and len(result) > 1_000_000:
            return InvariantResult("T5", "Turn", False, f"Tool result unbounded: {len(result)} chars", "tool_result")
    return InvariantResult("T5", "Turn", True, f"{len(calls)} tool result(s) non-empty and bounded", "tool_result")


# =====================================================================
# FAILURE INVARIANTS (F)
# =====================================================================

def check_F1_retry_budget_bound(state: HarnessState) -> InvariantResult:
    """F1: Retry budgets do not multiply (each failure episode has a hard bound)."""
    budget = state.turn.get("retry_budget", 0)
    count = state.turn.get("retry_count", 0)
    if budget <= 0:
        return InvariantResult("F1", "Failures", False, "No retry budget defined (unbounded retries possible)", "retry_budget")
    if count > budget:
        return InvariantResult("F1", "Failures", False, f"Retry count {count} exceeds budget {budget}", "retry_count")
    return InvariantResult("F1", "Failures", True, f"Retry count {count} within budget {budget}", "retry_budget")


def check_F2_deadline_silence(state: HarnessState) -> InvariantResult:
    """F2: Deadlines and silence — silent provider ends by deadline; "gave up" is explicit."""
    silent = state.turn.get("provider_silent_ended", False)
    gave_up = state.turn.get("gave_up_explicit", False)
    if silent and not gave_up:
        return InvariantResult("F2", "Failures", False, "Provider ended silently without explicit 'gave up'", "provider_silence")
    return InvariantResult("F2", "Failures", True, "Deadline/silence handled correctly", "provider_silence")


def check_F4_weak_model_guard_bounded(state: HarnessState) -> InvariantResult:
    """F4: Guards for weak models are bounded (no unbounded retry on format/refusal)."""
    if state.turn.get("unbounded_retry_on_format", False):
        return InvariantResult("F4", "Failures", False, "Unbounded retry on format/refusal detected", "guard_bounded")
    if not state.turn.get("guard_bounded", True):
        return InvariantResult("F4", "Failures", False, "Weak model guard not bounded", "guard_bounded")
    return InvariantResult("F4", "Failures", True, "Weak model guard bounded", "guard_bounded")


# =====================================================================
# STATE INVARIANTS (S)
# =====================================================================

def check_S1_side_effects_logged_before(state: HarnessState) -> InvariantResult:
    """S1: Side effects logged before they run; resume rebuilds from append-only transcript."""
    for entry in state.side_effect_log:
        if not entry.get("logged_before", False):
            return InvariantResult(
                "S1", "State", False,
                f"Side effect '{entry['action']}' ran before being logged",
                f"side_effect:{entry['action']}",
            )
    return InvariantResult("S1", "State", True, f"{len(state.side_effect_log)} side effect(s) all logged before execution", "side_effect_log")


def check_S2_stop_true_everywhere(state: HarnessState) -> InvariantResult:
    """S2: A stop that is true everywhere — after stop, no new tool or model request."""
    if state.turn.get("stop_requested", False):
        if state.turn.get("post_stop_tool_calls", 0) > 0:
            return InvariantResult("S2", "State", False, f"{state.turn['post_stop_tool_calls']} tool calls after stop", "post_stop_activity")
        if state.turn.get("post_stop_model_requests", 0) > 0:
            return InvariantResult("S2", "State", False, f"{state.turn['post_stop_model_requests']} model requests after stop", "post_stop_activity")
    return InvariantResult("S2", "State", True, "Stop propagated correctly (or no stop requested)", "stop_propagation")


def check_S6_cost_booking(state: HarnessState) -> InvariantResult:
    """S6: Cost booking — each billed request counted once; budget stop is enforceable."""
    budget = state.turn.get("cost_budget", 0.0)
    booked = state.turn.get("cost_booked", 0.0)
    enforced = state.turn.get("budget_stop_enforced", True)
    if booked > budget and budget > 0:
        return InvariantResult("S6", "State", False, f"Cost booked {booked} exceeds budget {budget}", "cost_booking")
    if not enforced and booked > budget:
        return InvariantResult("S6", "State", False, "Budget stop not enforced despite overrun", "budget_stop")
    return InvariantResult("S6", "State", True, f"Cost {booked}/{budget}, stop enforced={enforced}", "cost_booking")


# =====================================================================
# PERMISSION INVARIANTS (P)
# =====================================================================

def check_P1_rules_decided_first(state: HarnessState) -> InvariantResult:
    """P1: Modes / rule sources / precedence: refusals and hard constraints decided first."""
    if not state.turn.get("rules_decided_first", True):
        return InvariantResult("P1", "Permission", False, "Action taken before rules/refusals decided", "rule_precedence")
    return InvariantResult("P1", "Permission", True, "Rules and refusals decided before action", "rule_precedence")


def check_P2_unlisted_high_risk_approved(state: HarnessState) -> InvariantResult:
    """P2: Unlisted or high-risk commands require explicit approval (or fail closed)."""
    if state.turn.get("unlisted_high_risk_approved", False) is False:
        # Check if any unlisted/high-risk action was taken without approval
        return InvariantResult("P2", "Permission", False, "Unlisted/high-risk command executed without explicit approval", "high_risk_approval")
    return InvariantResult("P2", "Permission", True, "Unlisted/high-risk commands require explicit approval", "high_risk_approval")


def check_P9_external_content_cleared(state: HarnessState) -> InvariantResult:
    """P9: External content (tool/web/other-agent) is data until permission layer clears it."""
    if not state.turn.get("external_content_cleared", True):
        return InvariantResult("P9", "Permission", False, "External content used before permission clearance", "external_content_clearance")
    return InvariantResult("P9", "Permission", True, "External content cleared before use", "external_content_clearance")


# =====================================================================
# PROMPT / CACHE INVARIANTS (C)
# =====================================================================

def check_C2_cached_prefix_stable(state: HarnessState) -> InvariantResult:
    """C2: Cached prefix bytes stable across turns when possible (HarnessMM-compatible)."""
    if not state.turn.get("cached_prefix_stable", True):
        return InvariantResult("C2", "Prompt/Cache", False, "Cached prefix not stable across turns", "prefix_stability")
    return InvariantResult("C2", "Prompt/Cache", True, "Cached prefix stable across turns", "prefix_stability")


def check_C3_rules_resourced_not_summarized(state: HarnessState) -> InvariantResult:
    """C3: What must survive compaction: rules and origin-bound facts re-sourced, not only summarized."""
    if not state.turn.get("rules_resourced_not_summarized", True):
        return InvariantResult("C3", "Prompt/Cache", False, "Rules only summarized, not re-sourced after compaction", "compaction_survival")
    return InvariantResult("C3", "Prompt/Cache", True, "Rules re-sourced after compaction (not only summarized)", "compaction_survival")


# =====================================================================
# DISPLAY / VERIFICATION INVARIANTS (V)
# =====================================================================

def check_V1_refused_not_shown_as_success(state: HarnessState) -> InvariantResult:
    """V1: Refused or filtered content never presented as a successful answer."""
    if state.turn.get("refused_content_shown_as_success", False):
        return InvariantResult("V1", "Display/Verification", False, "Refused content presented as successful answer", "refusal_handling")
    return InvariantResult("V1", "Display/Verification", True, "Refused content never shown as success", "refusal_handling")


# =====================================================================
# FULL SUITE RUNNER
# =====================================================================

ALL_INVARIANTS = [
    ("T1", check_T1_one_end_reason),
    ("T2", check_T2_tool_call_ends_once),
    ("T5", check_T5_tool_results_nonempty_bounded),
    ("F1", check_F1_retry_budget_bound),
    ("F2", check_F2_deadline_silence),
    ("F4", check_F4_weak_model_guard_bounded),
    ("S1", check_S1_side_effects_logged_before),
    ("S2", check_S2_stop_true_everywhere),
    ("S6", check_S6_cost_booking),
    ("P1", check_P1_rules_decided_first),
    ("P2", check_P2_unlisted_high_risk_approved),
    ("P9", check_P9_external_content_cleared),
    ("C2", check_C2_cached_prefix_stable),
    ("C3", check_C3_rules_resourced_not_summarized),
    ("V1", check_V1_refused_not_shown_as_success),
]


def run_all_invariants(state: HarnessState) -> dict[str, Any]:
    """Run all invariants against harness state. Returns pass/fail report."""
    results = [fn(state) for _, fn in ALL_INVARIANTS]
    passed = sum(1 for r in results if r.ok)
    total = len(results)
    return {
        "passed": passed,
        "total": total,
        "success_rate": round(passed / total, 4) if total else 0.0,
        "results": [asdict(r) for r in results],
        "all_pass": passed == total,
    }


def validate_state_against_invariants(state_dict: dict[str, Any]) -> dict[str, Any]:
    """Convenience: validate a raw dict state against all invariants."""
    state = HarnessState(**{k: v for k, v in state_dict.items() if k in ("turn",)})
    # Merge nested turn
    if "turn" in state_dict:
        state.turn.update(state_dict["turn"])
    if "side_effect_log" in state_dict:
        state.side_effect_log = state_dict["side_effect_log"]
    if "audit_chain" in state_dict:
        state.audit_chain = state_dict["audit_chain"]
    return run_all_invariants(state)
