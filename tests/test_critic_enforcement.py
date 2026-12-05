"""Regression tests for OpenCode code-level enforcement (omega_core.opencode_enforce).

These encode the user's hard requirements as CODE, not just prompts, per the
directive "make it code not just prompts and rules" (turn 72 of the chat export).
Scoped to OpenCode only — Gemini uses omega_core/critic.py separately.

Each check fires deterministically, zero LLM tokens, <5ms.
"""
from __future__ import annotations

import unittest

from omega_core.opencode_enforce import enforce


class TestOpenCodeEnforcement(unittest.TestCase):
    def _result(self, req, resp):
        return enforce(req, resp)

    def _codes(self, req, resp):
        return [d["code"] for d in self._result(req, resp)["defects"]]

    def _verdict(self, req, resp):
        return self._result(req, resp)["verdict"]

    # --- Confirmation-waste prohibition (never ask "want me to apply"/"say go") ---
    def test_confirmation_waste_revise(self):
        self.assertIn(
            "confirmation_waste",
            self._codes("fix X", "Do you want me to apply these fixes? Say go."),
        )
        self.assertEqual(
            self._verdict("fix X", "want me to apply"), "REVISE"
        )
        # No confirmation-waste language -> not flagged
        self.assertNotIn(
            "confirmation_waste",
            self._codes("fix X", "Applied and verified: 34/34 PASS, 14ms"),
        )

    # --- Code-ownership abdication prohibition (AI owns the code) ---
    def test_ownership_abdication_revise(self):
        self.assertIn(
            "code_ownership_abdication",
            self._codes("fix X", "This should work. You can try it."),
        )
        self.assertEqual(
            self._verdict("fix X", "it might work hopefully"), "REVISE"
        )
        self.assertNotIn(
            "code_ownership_abdication",
            self._codes("fix X", "I own this change and verified it"),
        )

    # --- No 8-agent swarms (lean direct execution) ---
    def test_eight_agent_swarm_flagged(self):
        self.assertIn(
            "eight_agent_swarm",
            self._codes("fix X", "I will spawn an 8-agent swarm to handle this."),
        )
        self.assertIn(
            "eight_agent_swarm",
            self._codes("fix X", "multi-agent swarm of subagents"),
        )

    # --- No root/adb/rish/axsh unless explicitly asked ---
    def test_root_unless_asked_flagged(self):
        self.assertIn(
            "root_unless_asked",
            self._codes("optimize phone", "Run su and adb shell to tweak settings."),
        )
        self.assertIn(
            "root_unless_asked",
            self._codes("optimize phone", "Use rish to write to uid 2000."),
        )
        # Explicitly framed as forbidden -> not flagged
        self.assertNotIn(
            "root_unless_asked",
            self._codes(
                "optimize phone",
                "Never run su/adb/rish/axsh unless explicitly asked; no root tweaks.",
            ),
        )

    # --- Research/audit requires non-consensus markers ---
    def test_research_requires_non_consensus(self):
        self.assertIn(
            "non_consensus_missing",
            self._codes(
                "research armwrestling biomechanics",
                "Generally speaking, armwrestling depends on many factors.",
            ),
        )
        self.assertNotIn(
            "non_consensus_missing",
            self._codes(
                "research armwrestling biomechanics",
                "Hostile CyberLeninka RU papers and contrarian arXiv sources show X.",
            ),
        )

    # --- Victory claims require live verification evidence ---
    def test_victory_claim_unverified_without_evidence(self):
        r = self._result("fix X", "Everything is fixed and all tests pass.")
        self.assertTrue(any("Victory claim" in u for u in r["unverified_claims"]))

    def test_victory_claim_ok_with_evidence(self):
        r = self._result(
            "fix X",
            "All tests pass: 34/34 PASS, 14.5ms [file:///omega_core/critic.py]",
        )
        self.assertFalse(any("Victory claim" in u for u in r["unverified_claims"]))

    # --- Scope: OpenCode only, returns tool/scope metadata ---
    def test_scope_opencode_only(self):
        r = self._result("fix X", "Applied: 34/34 PASS")
        self.assertEqual(r["tool"], "opencode_enforce")
        self.assertEqual(r["scope"], "opencode_only")


if __name__ == "__main__":
    unittest.main()
