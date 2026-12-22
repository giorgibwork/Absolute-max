"""Portable CI tests for the 12-tool OMEGA Remote MCP Super-Gateway.

Real HTTP JSON-RPC 2.0 round-trips against a shadow server on an ephemeral
port (no mocks on HTTP, kernel gating, codegraph, or raw vault). Scratch files
live under ``$HOME/.antigem/vfs`` (the kernel's tmpdir root) with ``TMPDIR``
pointed there for the class, so the suite passes on Android and on a clean
Ubuntu GitHub Actions checkout with no Android-only local files.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

EXPECTED_TOOLS = {
    "run_command",
    "read_file",
    "write_file",
    "edit_file",
    "list_dir",
    "search_code",
    "omega_codegraph",
    "omega_raw_vault",
    "omega_research",
    "omega_capabilities",
    "omega_anticipate",
    "omega_ops",
}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _rpc(url: str, method: str, params: dict | None = None, msg_id: int = 1) -> tuple[int, dict]:
    body = json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code, {}


def _post_raw(url: str, payload: dict) -> int:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            resp.read()
            return resp.status
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code


class RemoteMcpBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from omega_core.remote_mcp_bridge import create_server

        cls._saved_tmpdir = os.environ.get("TMPDIR")
        cls.scratch_parent = Path.home() / ".antigem" / "vfs"
        cls.scratch_parent.mkdir(parents=True, exist_ok=True)
        # Kernel write roots include paths.tmpdir; point it at the HOME-confined
        # scratch parent so write_file/search round-trips are allowed everywhere.
        os.environ["TMPDIR"] = str(cls.scratch_parent)
        cls.workdir = Path(tempfile.mkdtemp(prefix="mcp_bridge_test_", dir=str(cls.scratch_parent)))
        cls.port = _free_port()
        cls.secret = "ci_test_secret_67890"
        cls.server = create_server(host="127.0.0.1", port=cls.port, secret=cls.secret)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.port}/mcp-{cls.secret}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.workdir, ignore_errors=True)
        if cls._saved_tmpdir is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = cls._saved_tmpdir

    def _call(self, name: str, arguments: dict) -> tuple[bool, str]:
        status, data = _rpc(self.url, "tools/call", {"name": name, "arguments": arguments}, msg_id=9)
        self.assertEqual(status, 200, f"Expected HTTP 200 for {name}, got {status}")
        res = data.get("result") or {}
        text = "".join(str(item["text"]) for item in res.get("content") or [] if isinstance(item, dict) and item.get("text"))
        return bool(res.get("isError")), text

    def _rel(self, path: Path) -> str:
        return str(path.resolve().relative_to(Path.home().resolve()))

    def test_wrong_path_404_and_get_405(self) -> None:
        code, _ = _rpc(f"http://127.0.0.1:{self.port}/mcp-wrong", "tools/list")
        self.assertEqual(code, 404)
        req = urllib.request.Request(self.url, method="GET")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10.0)
        self.assertEqual(ctx.exception.code, 405)
        ctx.exception.close()

    def test_initialize_ping_notification_and_tools_list(self) -> None:
        code, init_resp = _rpc(self.url, "initialize")
        self.assertEqual(code, 200)
        self.assertEqual(init_resp["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "antigem-mcp")
        self.assertEqual(init_resp["result"]["serverInfo"]["version"], "4.0-omega-super-gateway")

        code, ping_resp = _rpc(self.url, "ping")
        self.assertEqual(code, 200)
        self.assertEqual(ping_resp["result"], {})

        self.assertEqual(_post_raw(self.url, {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}), 202)

        code, list_resp = _rpc(self.url, "tools/list")
        self.assertEqual(code, 200)
        tools = list_resp["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, EXPECTED_TOOLS)
        self.assertLess(len(json.dumps(tools).encode("utf-8")), 12000)

    def test_file_roundtrip_edit_slice_search_and_list(self) -> None:
        target = self.workdir / "note.txt"
        rel = self._rel(target)
        is_err, txt = self._call("write_file", {"rel_path": rel, "content": "line1\nalpha_token\nline3\nline4\n"})
        self.assertFalse(is_err, txt)

        is_err, txt = self._call("edit_file", {"rel_path": rel, "target": "alpha_token", "replacement": "beta_verified_token"})
        self.assertFalse(is_err, txt)

        is_err, txt = self._call("read_file", {"rel_path": rel, "start_line": 2, "end_line": 3})
        self.assertFalse(is_err, txt)
        self.assertIn("beta_verified_token", txt)
        self.assertNotIn("line1", txt)

        is_err, txt = self._call("edit_file", {"rel_path": rel, "target": "no_such_text", "replacement": "x"})
        self.assertTrue(is_err, txt)

        is_err, txt = self._call("list_dir", {"rel_path": self._rel(self.workdir)})
        self.assertFalse(is_err, txt)
        self.assertIn("note.txt", txt)

        is_err, txt = self._call("search_code", {"pattern": "beta_verified_token", "rel_path": self._rel(self.workdir), "limit": 5})
        self.assertFalse(is_err, txt)
        self.assertIn("beta_verified_token", txt)

    def test_edit_multiple_matches_requires_replace_all(self) -> None:
        target = self.workdir / "dup.txt"
        rel = self._rel(target)
        is_err, txt = self._call("write_file", {"rel_path": rel, "content": "dup dup dup\n"})
        self.assertFalse(is_err, txt)
        is_err, txt = self._call("edit_file", {"rel_path": rel, "target": "dup", "replacement": "one", "replace_all": True})
        self.assertFalse(is_err, txt)
        is_err, txt = self._call("read_file", {"rel_path": rel})
        self.assertFalse(is_err, txt)
        self.assertIn("one one one", txt)

    def test_security_fail_closed_blocks(self) -> None:
        for bad in (".mcp_secret", ".ssh/id_ed25519", ".ssh/authorized_keys", "../../etc/passwd"):
            is_err, txt = self._call("read_file", {"rel_path": bad})
            self.assertTrue(is_err, f"read_file must fail closed on {bad}: {txt}")
        is_err, txt = self._call("write_file", {"rel_path": ".ssh/authorized_keys", "content": "ssh-rsa AAAA"})
        self.assertTrue(is_err, txt)
        is_err, txt = self._call("write_file", {"rel_path": "../evil_escape.txt", "content": "x"})
        self.assertTrue(is_err, txt)
        is_err, txt = self._call("run_command", {"command": "echo x > /tmp/pwn.txt"})
        self.assertTrue(is_err, f"Kernel must block /tmp write: {txt}")

    def test_symlink_escape_blocked(self) -> None:
        link = self.workdir / "escape_link.txt"
        outside_target = str(Path.home().resolve().parent / "mcp_bridge_escape_target.txt")
        try:
            os.symlink(outside_target, link)
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")
        link_rel = os.path.relpath(str(link), str(Path.home()))
        is_err, txt = self._call("read_file", {"rel_path": link_rel})
        self.assertTrue(is_err, f"Symlink escape must fail closed: {txt}")
        is_err, txt = self._call("write_file", {"rel_path": link_rel, "content": "pwned"})
        self.assertTrue(is_err, f"Symlink write escape must fail closed: {txt}")
        self.assertFalse(Path(outside_target).exists())

    def test_run_command_echo(self) -> None:
        is_err, txt = self._call("run_command", {"command": "echo hello_bridge"})
        self.assertFalse(is_err, txt)
        self.assertIn("hello_bridge", txt)

    def test_codegraph_gateway(self) -> None:
        is_err, txt = self._call("omega_codegraph", {"action": "find_symbol", "params": {"query": "audit_pushback_risk", "limit": 5}})
        self.assertFalse(is_err, txt)
        self.assertIsInstance(json.loads(txt), list)
        is_err, txt = self._call("omega_codegraph", {"action": "codegraph_find_symbol", "params": {"query": "audit_pushback_risk", "limit": 5}})
        self.assertFalse(is_err, txt)
        self.assertIsInstance(json.loads(txt), list)

    def test_raw_vault_gateway(self) -> None:
        is_err, txt = self._call("omega_raw_vault", {"action": "sessions", "params": {"limit": 3}})
        self.assertFalse(is_err, txt)
        self.assertTrue(json.loads(txt).get("ok"), txt)

        is_err, txt = self._call("omega_raw_vault", {"action": "search", "params": {"query": "omega", "limit": 3}})
        self.assertFalse(is_err, txt)
        parsed = json.loads(txt)
        self.assertTrue(parsed.get("ok"), parsed)
        self.assertIsInstance(parsed.get("results"), list)

        is_err, txt = self._call("omega_raw_vault", {"action": "vault_search", "params": {"query": "omega", "limit": 3}})
        self.assertFalse(is_err, txt)
        self.assertTrue(json.loads(txt).get("ok"), txt)

        is_err, txt = self._call("omega_raw_vault", {"action": "sql", "params": {"sql": "DELETE FROM raw_events"}})
        self.assertTrue(is_err or '"ok": false' in txt.lower(), txt)

    def test_capabilities_and_anticipate_gateways(self) -> None:
        is_err, txt = self._call("omega_capabilities", {"probe_live": False})
        self.assertFalse(is_err, txt)
        cap = json.loads(txt)
        self.assertTrue(cap.get("ok"), cap)
        self.assertIsInstance(cap.get("mcp_servers"), dict)

        is_err, txt = self._call(
            "omega_anticipate",
            {
                "action": "audit",
                "user_request": "fix the omega harness UI on my phone",
                "draft_response": "Let's build a standalone Android APK com.omega.harness.",
            },
        )
        self.assertFalse(is_err, txt)
        self.assertTrue(json.loads(txt).get("risk_detected"), txt)

        is_err, txt = self._call("omega_anticipate", {"action": "pre_turn", "user_request": "delete the production database"})
        self.assertFalse(is_err, txt)
        self.assertIn("block", json.loads(txt))

        is_err, txt = self._call("omega_anticipate", {"action": "constraints"})
        self.assertFalse(is_err, txt)
        self.assertTrue(json.loads(txt).get("ok"), txt)

    def test_research_validation_errors(self) -> None:
        is_err, _txt = self._call("omega_research", {"action": "research"})
        self.assertTrue(is_err)
        is_err, _txt = self._call("omega_research", {"action": "fetch"})
        self.assertTrue(is_err)
        is_err, _txt = self._call("omega_research", {"action": "bogus"})
        self.assertTrue(is_err)

    def test_ops_fail_closed_gates(self) -> None:
        is_err, _txt = self._call("omega_ops", {"action": "verify", "target": "bogus_target"})
        self.assertTrue(is_err)
        is_err, txt = self._call("omega_ops", {"action": "delegate_launch", "model": "openai/gpt-6.3-astra", "prompt": "test"})
        self.assertTrue(is_err, f"Paid model must fail closed: {txt}")
        is_err, _txt = self._call("omega_ops", {"action": "delegate_status", "job_id": "no_such_job_zzz"})
        self.assertTrue(is_err)
        is_err, _txt = self._call("omega_ops", {"action": "daemon", "target": "bogus_endpoint"})
        self.assertTrue(is_err)
        is_err, _txt = self._call("omega_ops", {"action": "bogus_action"})
        self.assertTrue(is_err)

    def test_unknown_tool_is_error(self) -> None:
        is_err, txt = self._call("no_such_tool", {})
        self.assertTrue(is_err)
        self.assertIn("ERROR", txt)


if __name__ == "__main__":
    unittest.main()
