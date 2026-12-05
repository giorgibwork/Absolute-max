"""Tests for omega_core/user_profile.py — the parsed OMEGA user profile (CODE, not prose).

Covers: profile structure, render output, inject_directive, and router JIT hydration.
These encode the user's hard requirements from the full 72-turn "Implement Omega OS
Backend" chat so they can never silently regress.
"""
from __future__ import annotations

import os
import unittest

from omega_core.user_profile import USER, render, get_profile, inject_directive
from omega_core.router import route_invocation
from omega_core import get_paths


_PROFILE_CONV = "ut_profile_isolated"


def _clean_profile_state() -> None:
    """Remove any persisted router state for our isolated conv id (suite shares ~/.antigem/state)."""
    p = get_paths()
    if not os.path.isdir(p.state_dir):
        return
    for f in os.listdir(p.state_dir):
        if f.startswith(_PROFILE_CONV):
            try:
                os.remove(os.path.join(p.state_dir, f))
            except OSError:
                pass


class TestUserProfile(unittest.TestCase):
    def setUp(self) -> None:
        _clean_profile_state()

    def tearDown(self) -> None:
        _clean_profile_state()

    def test_profile_has_required_keys(self):
        for key in (
            "device", "os_version", "repo", "cost", "operating_style",
            "request_types", "hard_requirements", "forbidden_behaviors",
            "success_criteria", "os_requirements", "auth", "communication_style",
            "evidence_turns",
        ):
            self.assertIn(key, USER, f"missing profile key: {key}")

    def test_get_profile_returns_dict(self):
        prof = get_profile()
        self.assertIsInstance(prof, dict)
        self.assertEqual(prof["id"], "giorgi_vermeer")
        self.assertEqual(prof["device"], "POCO F6 Pro (vermeer), Android 16 / Termux aarch64, non-root uid 2000")

    def test_render_non_empty(self):
        out = render()
        self.assertIsInstance(out, str)
        self.assertGreater(len(out), 200)
        self.assertIn("POCO F6 Pro", out)
        self.assertIn("$0.00", out)

    def test_inject_directive_contains_hard_rules(self):
        d = inject_directive()
        self.assertEqual(d["intent"], "USER_PROFILE")
        text = d["directive"]
        for token in ("DO IT", "never ask", "code, not just prompts", "99% KV-cache",
                      "no root/adb/rish/axsh", "non-consensus", "be-delusional",
                      "measured ms/%", "3 worst flaws"):
            self.assertIn(token, text, f"directive missing token: {token}")

    def test_forbidden_behaviors_non_empty(self):
        self.assertIsInstance(USER["forbidden_behaviors"], list)
        self.assertGreater(len(USER["forbidden_behaviors"]), 5)
        self.assertTrue(any("want me to apply" in b for b in USER["forbidden_behaviors"]))

    def test_success_criteria(self):
        sc = USER["success_criteria"]
        self.assertEqual(sc["omega_doctor"], "ok:true, health_score:100")
        self.assertEqual(sc["omega_suite"], "all missions PASS (34/34)")
        self.assertIn(">=99%", sc["kv_cache"])

    def test_router_injects_user_profile(self):
        paths = get_paths()
        out = route_invocation(
            {"lastUserInput": "fix everything and make it 1000x", "conversationId": _PROFILE_CONV},
            paths=paths,
        )
        self.assertIsNotNone(out)
        msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Omega->USER_PROFILE", msg)

    def test_router_empty_input_returns_none(self):
        paths = get_paths()
        self.assertEqual(route_invocation({"lastUserInput": "", "conversationId": "ut_empty"}, paths=paths), {})


if __name__ == "__main__":
    unittest.main()
