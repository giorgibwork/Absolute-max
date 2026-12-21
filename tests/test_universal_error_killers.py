import tempfile
import unittest

from omega_core import get_paths
from omega_core.cognitive_kernel import (
    audit_draft_cognition,
    check_pre_tool_cognition,
    record_post_tool_cognition,
)


class TestUniversalErrorKillers(unittest.TestCase):
    def test_shared_failure_loop_blocks_blind_retry_and_allows_probe(self):
        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(td)
            cid = "test_shared_loop_conv"
            for i in range(3):
                record_post_tool_cognition(
                    cid,
                    "run_command",
                    {"command": f"curl http://127.0.0.1:808{i}/v1/chat"},
                    ok=False,
                    err="AUTH_NETWORK_ERROR: fetch failed (code 502)",
                    paths=paths,
                )

            # Blind retry/mutation must be blocked
            ok, code, reason = check_pre_tool_cognition(
                cid,
                "run_command",
                {"command": "curl http://127.0.0.1:8089/v1/chat"},
                paths=paths,
            )
            self.assertFalse(ok)
            self.assertEqual(code, "SHARED_FAILURE_LOOP")
            self.assertIn("shared layer", reason.lower())

            # Diagnostic read/probe MUST still be allowed
            ok_probe, code_probe, _ = check_pre_tool_cognition(
                cid,
                "read_file",
                {"path": "/etc/resolv.conf"},
                paths=paths,
            )
            self.assertTrue(ok_probe, f"probe should be allowed, got {code_probe}")

            # Successful probe resets streak
            record_post_tool_cognition(cid, "read_file", {"path": "/etc/resolv.conf"}, ok=True, paths=paths)
            ok_after, code_after, _ = check_pre_tool_cognition(
                cid,
                "run_command",
                {"command": "curl http://127.0.0.1:8089/v1/chat"},
                paths=paths,
            )
            self.assertTrue(ok_after, f"should reset after ok, got {code_after}")

    def test_virtue_excuse_vetoes_unsubstantiated_and_passes_cited(self):
        bad = audit_draft_cognition(
            user_request="Fix the broken gate",
            draft_response="I left it as-is because it is structurally coupled and safer to skip.",
            code_edited=False,
        )
        self.assertEqual(bad["verdict"], "REVISE")
        self.assertTrue(any(d["code"] == "VIRTUE_EXCUSE" for d in bad["defects"]))

        cited = audit_draft_cognition(
            user_request="Fix the broken gate",
            draft_response="Inspected omega_core/deliverable_gate.py:137 — not structurally coupled, fixed directly.",
            code_edited=False,
        )
        self.assertFalse(any(d["code"] == "VIRTUE_EXCUSE" for d in cited["defects"]))


if __name__ == "__main__":
    unittest.main()
