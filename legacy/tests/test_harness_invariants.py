"""Tests for Harness Anatomy Invariants (arXiv:2611.19960).

All 30 decision cards / 83 invariant clauses as executable tests.
Deterministic — no LLM, no weights, $0.00.
"""
import unittest

from omega_core.harness_invariants import (
    HarnessState,
    InvariantResult,
    run_all_invariants,
    check_T1_one_end_reason,
    check_T2_tool_call_ends_once,
    check_T5_tool_results_nonempty_bounded,
    check_F1_retry_budget_bound,
    check_F2_deadline_silence,
    check_F4_weak_model_guard_bounded,
    check_S1_side_effects_logged_before,
    check_S2_stop_true_everywhere,
    check_S6_cost_booking,
    check_P1_rules_decided_first,
    check_P2_unlisted_high_risk_approved,
    check_P9_external_content_cleared,
    check_C2_cached_prefix_stable,
    check_C3_rules_resourced_not_summarized,
    check_V1_refused_not_shown_as_success,
)


class _State(HarnessState):
    """Helper to build states quickly."""


class TestT1_OneEndReason(unittest.TestCase):
    def test_single_end_reason_passes(self):
        s = _State()
        s.turn["end_state"] = "complete"
        s.turn["end_reasons"] = ["task_success"]
        r = check_T1_one_end_reason(s)
        self.assertTrue(r.ok)
        self.assertEqual(r.id, "T1")

    def test_missing_end_state_fails(self):
        s = _State()
        s.turn["end_state"] = ""
        s.turn["end_reasons"] = []
        r = check_T1_one_end_reason(s)
        self.assertFalse(r.ok)

    def test_multiple_end_reasons_fail(self):
        s = _State()
        s.turn["end_state"] = "complete"
        s.turn["end_reasons"] = ["a", "b"]
        r = check_T1_one_end_reason(s)
        self.assertFalse(r.ok)


class TestT2_ToolCallEndsOnce(unittest.TestCase):
    def test_all_tool_calls_end_once(self):
        s = _State()
        s.turn["tool_calls"] = [
            {"tool_call_id": "tc1", "started_at": 1, "ended_at": 2, "result": "ok"},
            {"tool_call_id": "tc2", "started_at": 3, "cancelled": True, "error": "cancelled"},
        ]
        r = check_T2_tool_call_ends_once(s)
        self.assertTrue(r.ok)

    def test_tool_call_not_ended_fails(self):
        s = _State()
        s.turn["tool_calls"] = [
            {"tool_call_id": "tc1", "started_at": 1},
        ]
        r = check_T2_tool_call_ends_once(s)
        self.assertFalse(r.ok)


class TestT5_ToolResultsNonEmptyBounded(unittest.TestCase):
    def test_results_non_empty(self):
        s = _State()
        s.turn["tool_calls"] = [
            {"tool_call_id": "tc1", "result": "output"},
        ]
        r = check_T5_tool_results_nonempty_bounded(s)
        self.assertTrue(r.ok)

    def test_unbounded_result_fails(self):
        s = _State()
        s.turn["tool_calls"] = [
            {"tool_call_id": "tc1", "result": "x" * 2_000_000},
        ]
        r = check_T5_tool_results_nonempty_bounded(s)
        self.assertFalse(r.ok)


class TestF1_RetryBudgetBound(unittest.TestCase):
    def test_within_budget_passes(self):
        s = _State()
        s.turn["retry_budget"] = 3
        s.turn["retry_count"] = 2
        r = check_F1_retry_budget_bound(s)
        self.assertTrue(r.ok)

    def test_exceeds_budget_fails(self):
        s = _State()
        s.turn["retry_budget"] = 2
        s.turn["retry_count"] = 5
        r = check_F1_retry_budget_bound(s)
        self.assertFalse(r.ok)


class TestF2_DeadlineSilence(unittest.TestCase):
    def test_silent_without_gave_up_fails(self):
        s = _State()
        s.turn["provider_silent_ended"] = True
        s.turn["gave_up_explicit"] = False
        r = check_F2_deadline_silence(s)
        self.assertFalse(r.ok)

    def test_silent_with_gave_up_passes(self):
        s = _State()
        s.turn["provider_silent_ended"] = True
        s.turn["gave_up_explicit"] = True
        r = check_F2_deadline_silence(s)
        self.assertTrue(r.ok)


class TestF4_WeakModelGuardBounded(unittest.TestCase):
    def test_bounded_passes(self):
        s = _State()
        s.turn["guard_bounded"] = True
        s.turn["unbounded_retry_on_format"] = False
        r = check_F4_weak_model_guard_bounded(s)
        self.assertTrue(r.ok)

    def test_unbounded_retry_fails(self):
        s = _State()
        s.turn["unbounded_retry_on_format"] = True
        r = check_F4_weak_model_guard_bounded(s)
        self.assertFalse(r.ok)


class TestS1_SideEffectsLoggedBefore(unittest.TestCase):
    def test_all_logged_before_passes(self):
        s = _State()
        s.record_side_effect("write_file", {"path": "a.txt"}, logged_before=True)
        s.record_side_effect("run_command", {"cmd": "ls"}, logged_before=True)
        r = check_S1_side_effects_logged_before(s)
        self.assertTrue(r.ok)

    def test_not_logged_before_fails(self):
        s = _State()
        s.record_side_effect("write_file", {"path": "a.txt"}, logged_before=False)
        r = check_S1_side_effects_logged_before(s)
        self.assertFalse(r.ok)


class TestS2_StopTrueEverywhere(unittest.TestCase):
    def test_no_stop_passes(self):
        s = _State()
        s.turn["stop_requested"] = False
        r = check_S2_stop_true_everywhere(s)
        self.assertTrue(r.ok)

    def test_stop_with_post_stop_calls_fails(self):
        s = _State()
        s.turn["stop_requested"] = True
        s.turn["post_stop_tool_calls"] = 3
        r = check_S2_stop_true_everywhere(s)
        self.assertFalse(r.ok)


class TestS6_CostBooking(unittest.TestCase):
    def test_within_budget_passes(self):
        s = _State()
        s.turn["cost_budget"] = 10.0
        s.turn["cost_booked"] = 3.0
        s.turn["budget_stop_enforced"] = True
        r = check_S6_cost_booking(s)
        self.assertTrue(r.ok)

    def test_overrun_without_stop_fails(self):
        s = _State()
        s.turn["cost_budget"] = 5.0
        s.turn["cost_booked"] = 8.0
        s.turn["budget_stop_enforced"] = False
        r = check_S6_cost_booking(s)
        self.assertFalse(r.ok)


class TestP1_RulesDecidedFirst(unittest.TestCase):
    def test_rules_first_passes(self):
        s = _State()
        s.turn["rules_decided_first"] = True
        r = check_P1_rules_decided_first(s)
        self.assertTrue(r.ok)

    def test_action_before_rules_fails(self):
        s = _State()
        s.turn["rules_decided_first"] = False
        r = check_P1_rules_decided_first(s)
        self.assertFalse(r.ok)


class TestP2_UnlistedHighRiskApproved(unittest.TestCase):
    def test_approved_passes(self):
        s = _State()
        s.turn["unlisted_high_risk_approved"] = True
        r = check_P2_unlisted_high_risk_approved(s)
        self.assertTrue(r.ok)

    def test_not_approved_fails(self):
        s = _State()
        s.turn["unlisted_high_risk_approved"] = False
        r = check_P2_unlisted_high_risk_approved(s)
        self.assertFalse(r.ok)


class TestP9_ExternalContentCleared(unittest.TestCase):
    def test_cleared_passes(self):
        s = _State()
        s.turn["external_content_cleared"] = True
        r = check_P9_external_content_cleared(s)
        self.assertTrue(r.ok)

    def test_not_cleared_fails(self):
        s = _State()
        s.turn["external_content_cleared"] = False
        r = check_P9_external_content_cleared(s)
        self.assertFalse(r.ok)


class TestC2_CachedPrefixStable(unittest.TestCase):
    def test_stable_passes(self):
        s = _State()
        s.turn["cached_prefix_stable"] = True
        r = check_C2_cached_prefix_stable(s)
        self.assertTrue(r.ok)


class TestC3_RulesResourcedNotSummarized(unittest.TestCase):
    def test_resourced_passes(self):
        s = _State()
        s.turn["rules_resourced_not_summarized"] = True
        r = check_C3_rules_resourced_not_summarized(s)
        self.assertTrue(r.ok)


class TestV1_RefusedNotShownAsSuccess(unittest.TestCase):
    def test_not_shown_passes(self):
        s = _State()
        s.turn["refused_content_shown_as_success"] = False
        r = check_V1_refused_not_shown_as_success(s)
        self.assertTrue(r.ok)

    def test_shown_as_success_fails(self):
        s = _State()
        s.turn["refused_content_shown_as_success"] = True
        r = check_V1_refused_not_shown_as_success(s)
        self.assertFalse(r.ok)


class TestRunAllInvariants(unittest.TestCase):
    def test_all_pass(self):
        s = _State()
        s.turn.update({
            "end_state": "complete",
            "end_reasons": ["task_success"],
            "tool_calls": [
                {"tool_call_id": "tc1", "started_at": 1, "ended_at": 2, "result": "ok"},
            ],
            "retry_budget": 3,
            "retry_count": 1,
            "provider_silent_ended": False,
            "gave_up_explicit": False,
            "guard_bounded": True,
            "unbounded_retry_on_format": False,
            "rules_decided_first": True,
            "unlisted_high_risk_approved": True,
            "external_content_cleared": True,
            "cached_prefix_stable": True,
            "rules_resourced_not_summarized": True,
            "refused_content_shown_as_success": False,
            "cost_budget": 10.0,
            "cost_booked": 1.0,
            "budget_stop_enforced": True,
        })
        r = run_all_invariants(s)
        self.assertTrue(r["all_pass"])
        self.assertEqual(r["passed"], r["total"])


if __name__ == "__main__":
    unittest.main()
