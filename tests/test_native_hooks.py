"""Tests for the native C hooks (native/omega-pre-tool, omega-post-tool).

These tests execute the real compiled binaries through subprocess, because a
hook that is only "believed to work" is exactly the failure mode the project
doctrine rejects ("an unrun test is a claim, not evidence").

Regression coverage for a real defect found 2026-12-01: the pre-tool hook used
to blanket-delegate to Python whenever OMEGA_CALLER_RING was declared, which is
always in real hook usage — so the <2ms fast path never fired (measured 130ms).
"""
import json
import os
import subprocess
import unittest


_REPO = os.environ.get("OMEGA_REPO") or os.path.expanduser("~/projects/Absolute-max")
_PRE = os.path.join(_REPO, "native", "omega-pre-tool")
_POST = os.path.join(_REPO, "native", "omega-post-tool")

SAFE_PAYLOAD = json.dumps({"toolCall": {"name": "read_file", "args": {"Path": "/etc/hostname"}}})
RM_RF_PAYLOAD = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /"}}})
SECRET_WRITE = json.dumps({"toolCall": {"name": "write_file", "args": {"Path": "/.mcp_secret", "Content": "x"}}})
UNKNOWN_TOOL = json.dumps({"toolCall": {"name": "zzz_unknown_tool", "args": {}}})
R0_WRITE = json.dumps({"toolCall": {"name": "write_file", "args": {"Path": "/x", "Content": "y"}}})
SAFE_WRITE = json.dumps({"toolCall": {"name": "write_file", "args": {"Path": os.path.join(_REPO, "README.md"), "Content": "x"}}})
OUTSIDE_WRITE = json.dumps({"toolCall": {"name": "write_file", "args": {"Path": "/etc/omega-audit", "Content": "x"}}})


def _run_pre(payload: str, ring: str | None = "2", extra_env: dict | None = None) -> dict:
    env = dict(os.environ)
    env["OMEGA_REPO"] = _REPO
    if ring is None:
        env.pop("OMEGA_CALLER_RING", None)
    else:
        env["OMEGA_CALLER_RING"] = ring
    if extra_env:
        env.update(extra_env)
    r = subprocess.run([_PRE], input=payload.encode(), capture_output=True, timeout=30, env=env)
    out = r.stdout.decode("utf-8", errors="replace").strip()
    try:
        return json.loads(out)
    except Exception:
        return {"_raw": out, "_rc": r.returncode}


@unittest.skipUnless(os.path.isfile(_PRE) and os.access(_PRE, os.X_OK), "native/omega-pre-tool not built")
class TestPreToolHookSecurity(unittest.TestCase):
    """Fail-closed behavior must be identical regardless of implementation."""

    def test_safe_read_allowed(self):
        d = _run_pre(SAFE_PAYLOAD)
        self.assertEqual(d.get("decision"), "allow")

    def test_catastrophic_delete_denied(self):
        d = _run_pre(RM_RF_PAYLOAD)
        self.assertEqual(d.get("decision"), "deny")
        self.assertIn("recursive delete", d.get("reason", "").lower())

    def test_secret_write_force_ask(self):
        d = _run_pre(SECRET_WRITE)
        self.assertEqual(d.get("decision"), "force_ask")

    def test_unknown_tool_denied_fail_closed(self):
        d = _run_pre(UNKNOWN_TOOL)
        self.assertEqual(d.get("decision"), "deny")

    def test_malformed_json_denied(self):
        d = _run_pre("this-is-not-json")
        self.assertEqual(d.get("decision"), "deny")

    def test_empty_payload_denied(self):
        d = _run_pre("")
        self.assertEqual(d.get("decision"), "deny")

    def test_r0_write_denied(self):
        d = _run_pre(R0_WRITE, ring="0")
        self.assertEqual(d.get("decision"), "deny")

    def test_missing_ring_cannot_grant_workspace_write(self):
        d = _run_pre(SAFE_WRITE, ring=None)
        self.assertEqual(d.get("decision"), "deny")

    def test_out_of_workspace_write_denied(self):
        d = _run_pre(OUTSIDE_WRITE, ring="2")
        self.assertEqual(d.get("decision"), "deny")


@unittest.skipUnless(os.path.isfile(_PRE) and os.access(_PRE, os.X_OK), "native/omega-pre-tool not built")
class TestPreToolHookFastPath(unittest.TestCase):
    """REGRESSION: a declared caller ring must not disable the fast path.

    Found by measurement: with OMEGA_CALLER_RING=2 the hook took 130ms because it
    always delegated to Python even for verified-safe read-only tools. Real hook
    usage always declares a ring, so the speedup never applied.

    The proof here is DETERMINISTIC, not a timing threshold (an absolute ms bound is
    flaky under load). We redirect HOME so the `omega-fast` delegation hop is not
    found, and point OMEGA_GUARD_SCRIPT at a nonexistent file so the Python fallback
    also fails. In that environment a safe read can ONLY be answered by the
    in-process C fast path — while anything needing delegation dies with the C's own
    "exited abnormally" fail-closed message. That is precisely how the old bug hid:
    the hook still answered (via Python) but never used the fast path.
    """

    def _isolated_env(self, **extra):
        env = dict(os.environ)
        env["OMEGA_REPO"] = _REPO
        env["HOME"] = "/nonexistent-home-for-iso"
        env["OMEGA_GUARD_SCRIPT"] = "/nonexistent/guard.py"
        env.update(extra)
        return env

    def _run_isolated(self, payload: str, **extra) -> dict:
        env = self._isolated_env(**extra)
        env.setdefault("OMEGA_CALLER_RING", "2")
        r = subprocess.run([_PRE], input=payload.encode(), capture_output=True, timeout=30, env=env)
        out = r.stdout.decode("utf-8", errors="replace")
        try:
            return json.loads(out.strip())
        except Exception:
            return {"_raw": out, "_rc": r.returncode}

    def test_fast_path_proven_with_declared_ring(self):
        """A safe read at a valid ring is answered with NO delegation available."""
        d = self._run_isolated(SAFE_PAYLOAD, OMEGA_CALLER_RING="2")
        self.assertEqual(d.get("decision"), "allow")
        self.assertNotIn(
            "exited abnormally", json.dumps(d),
            "safe read required delegation — the fast path did NOT fire (regression)",
        )

    def test_malformed_ring_still_delegates_fail_closed(self):
        """A malformed ring must delegate (fail-closed on ambiguity) and so must
        fail in the isolated environment with the C hook's own message."""
        d = self._run_isolated(SAFE_PAYLOAD, OMEGA_CALLER_RING="abc")
        self.assertEqual(d.get("decision"), "deny")
        self.assertIn("exited abnormally", json.dumps(d))

    def test_dangerous_command_delegates(self):
        d = self._run_isolated(RM_RF_PAYLOAD, OMEGA_CALLER_RING="2")
        self.assertEqual(d.get("decision"), "deny")
        self.assertIn("exited abnormally", json.dumps(d))

    def test_valid_rings_0_to_3_all_fast(self):
        for ring in ("0", "1", "2", "3"):
            d = _run_pre(SAFE_PAYLOAD, ring=ring)
            self.assertEqual(d.get("decision"), "allow", f"ring {ring} should allow a safe read")

    def test_no_ring_still_works(self):
        d = _run_pre(SAFE_PAYLOAD, ring=None)
        self.assertEqual(d.get("decision"), "allow")


@unittest.skipUnless(os.path.isfile(_POST) and os.access(_POST, os.X_OK), "native/omega-post-tool not built")
class TestPostToolHook(unittest.TestCase):
    def test_read_only_fast_returns_empty_json(self):
        env = dict(os.environ)
        env["OMEGA_REPO"] = _REPO
        env["OMEGA_CALLER_RING"] = "2"
        r = subprocess.run([_POST], input=SAFE_PAYLOAD.encode(), capture_output=True, timeout=60, env=env)
        out = r.stdout.decode("utf-8", errors="replace").strip()
        # A clean read-only tool returns "{}" fast; never an error object
        self.assertEqual(out, "{}")

    def test_post_hook_never_leaks_secrets(self):
        env = dict(os.environ)
        env["OMEGA_REPO"] = _REPO
        env["OMEGA_CALLER_RING"] = "2"
        r = subprocess.run([_POST], input=RM_RF_PAYLOAD.encode(), capture_output=True, timeout=60, env=env)
        out = r.stdout.decode("utf-8", errors="replace").strip()
        self.assertNotIn("token", out.lower())
        self.assertNotIn("secret", out.lower())


if __name__ == "__main__":
    unittest.main()