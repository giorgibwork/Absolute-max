import tempfile
import unittest
from pathlib import Path

from omega_core import harness as h


class TestOmegaHarness(unittest.TestCase):
    def test_providers_registry(self):
        provs = h.list_providers()
        for k in ("gemini_rest", "local_omega_llm", "openrouter", "kilo", "nvidia", "llm7_io"):
            self.assertIn(k, provs)

    def test_thread_store_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            st = h.ThreadStore(Path(td) / "t.db")
            st.append("thr-1", "user", "gemini-3.5-flash-lite", "hello")
            st.append("thr-1", "assistant", "local_omega_llm", "world")
            hist = st.history("thr-1")
            self.assertEqual(len(hist), 2)
            self.assertEqual(hist[0]["model"], "gemini-3.5-flash-lite")
            self.assertEqual(hist[1]["model"], "local_omega_llm")

    def test_permission_and_android_guards(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            r_write = h.exec_tool("write", {"path": "a.txt", "content": "x"}, workspace=ws, permission_mode="read")
            self.assertFalse(r_write["ok"])
            self.assertIn("blocked_by_permission_mode", r_write["error"])

            r_bash = h.exec_tool("bash", {"cmd": "adb devices"}, workspace=ws, permission_mode="full")
            self.assertFalse(r_bash["ok"])
            self.assertEqual(r_bash["error"], "blocked_by_android_shell_guard")

            r_tmp = h.exec_tool("bash", {"cmd": "touch /tmp/bad"}, workspace=ws, permission_mode="full")
            self.assertFalse(r_tmp["ok"])
            self.assertEqual(r_tmp["error"], "blocked_by_android_shell_guard")

    def test_ptc_batch_read(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "sample.txt").write_text("line1\nline2\n", encoding="utf-8")
            out = h.run_ptc_batch([{"tool": "read", "args": {"path": "sample.txt"}}], workspace=ws)
            self.assertEqual(len(out), 1)
            self.assertTrue(out[0]["ok"])
            self.assertEqual(out[0]["lines"], 2)


if __name__ == "__main__":
    unittest.main()
