"""Real unmocked tests for OMEGA Code Mode (AST sandbox, QuickJS-NG, security gates, MCP dispatch)."""
from __future__ import annotations

import json
import unittest

from omega_core.code_mode import describe_code_mode_api, execute_code_mode
from omega_core.remote_mcp_bridge import handle_tool


class TestOmegaCodeMode(unittest.TestCase):
    def test_api_manifest(self) -> None:
        api = describe_code_mode_api()
        self.assertTrue(api["ok"])
        self.assertEqual(api["sdk_object"], "omega")
        self.assertIn("omega.vein_fetch(url, selector='')", api["methods"])

    def test_multi_tool_chain_in_one_call(self) -> None:
        script = (
            "caps = omega.capabilities(probe_live=False)\n"
            "math_res = omega.verify_math('12 * 12 = 144')\n"
            "entries = omega.list_dir('projects/Absolute-max', limit=10)\n"
            "result = {\n"
            "    'native_ok': all(caps['native_tools'].values()),\n"
            "    'math_ok': math_res['ok'],\n"
            "    'entry_count': len(entries),\n"
            "}\n"
        )
        res = execute_code_mode(script)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["calls_used"], 3)
        self.assertTrue(res["result"]["native_ok"])
        self.assertTrue(res["result"]["math_ok"])
        self.assertGreater(res["result"]["entry_count"], 0)

    def test_qjs_engine(self) -> None:
        res = execute_code_mode("console.log(JSON.stringify([1,2,3].map(x => x * 10)))", engine="qjs")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["engine"], "qjs")
        self.assertEqual(res["stdout"], "[10,20,30]")

    def test_blocks_imports_and_dunder_escapes(self) -> None:
        r1 = execute_code_mode("import os\nresult = os.listdir('.')")
        self.assertFalse(r1["ok"])
        self.assertIn("imports_disallowed", r1["error"])

        r2 = execute_code_mode("result = ().__class__.__bases__")
        self.assertFalse(r2["ok"])
        self.assertIn("dunder_or_private_attr_disallowed", r2["error"])

    def test_blocks_secret_file_reads(self) -> None:
        res = execute_code_mode("result = omega.read_file('.mcp_secret')")
        self.assertFalse(res["ok"])
        self.assertIn("secret_path_blocked", res["error"])

    def test_enforces_call_budget(self) -> None:
        script = "for i in range(5):\n    omega.verify_math('1 + 1 = 2')\n"
        res = execute_code_mode(script, max_calls=2)
        self.assertFalse(res["ok"])
        self.assertIn("code_mode_call_budget_exceeded", res["error"])

    def test_mcp_bridge_dispatch(self) -> None:
        api_out = json.loads(handle_tool("omega_code_mode", {"action": "api"}))
        self.assertTrue(api_out["ok"])
        exec_out = json.loads(
            handle_tool(
                "omega_code_mode",
                {"action": "exec", "code": "result = omega.verify_math('7 * 8 = 56')['ok']"},
            )
        )
        self.assertTrue(exec_out["ok"])
        self.assertTrue(exec_out["result"])


if __name__ == "__main__":
    unittest.main()
