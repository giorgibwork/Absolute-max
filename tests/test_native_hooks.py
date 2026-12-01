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

from omega_core import get_paths

_REPO = os.environ.get("OMEGA_REPO") or os.path.expanduser("~/projects/Absolute-max")
_PRE = os.path.join(_REPO, "native", "omega-pre-tool")
_POST = os.path.join(_REPO, "native", "omega-post-tool")

SAFE_PAYLOAD = json.dumps({"toolCall": {"name": "read_file", "args": {"Path": "/etc/hostname"}}})
RM_RF_PAYLOAD = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /"}}})
SECRET_WRITE = json.dumps({"toolCall": {"name": "write_file", "args": {"Path": "/.mcp_secret", "Content": "x"}}})
UNKNOWN_TOOL = json.dumps({"toolCall": {"name": "zzz_unknown_tool", "args": {}}})
R0_WRITE = json.dumps({"toolCall": {"name": "write_file", "args": {"Path": "/x", "Content": "y"}}})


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


@unittest.skipUnless(os.path.isfile(_PRE) and os.access(_PRE, os.X_OK), "native/omega-pre-tool not built")
class TestPreToolHookFastPath(unittest.TestCase):
    """REGRESSION: a declared caller ring must not disable the fast path.

    Found by measurement: with OMEGA_CALLER_RING=2 the hook took 130ms because
    it always delegated to Python even for verified-safe read-only tools.
    Real hook usage always declares a ring, so the speedup never applied.
    """

    def test_fast_path_fires_with_declared_ring(self):
        """A safe read at a valid ring must NOT route through Python (~118ms)."""
        # Run it and time it. The Python cold start alone is ~110ms on this host,
        # so anything under 40ms proves the fast path fired.
        import time

        env = dict(os.environ)
        env["OMEGA_REPO"] = _REPO
        env["OMEGA_CALLER_RING"] = "2"
        t0 = time.monotonic()
        for _ in range(5):
            subprocess.run([_PRE], input=SAFE_PAYLOAD.encode(), capture_output=True, timeout=30, env=env)
        avg_ms = (time.monotonic() - t0) / 5 * 1000
        self.assertLess(avg_ms, 40.0, f"fast path did not fire: {avg_ms:.1f}ms avg (delegating to Python)")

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