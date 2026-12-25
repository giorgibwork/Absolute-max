"""Deterministic regression tests for hook hygiene:
- Zero duplicate PreInvocation System Notifications on mid-turn tool-call loops
  (even as transcript.jsonl grows in size and mtime).
- Immediate re-injection when compaction shrinks transcript.jsonl.
- Immediate re-injection when a new user turn arrives.
- Zero stale `omega codemode` references across hooks, manifests, and operator docs.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PRE_INVOKE_PY = REPO / "adapters" / "antigem" / "pre_invocation_router.py"
BLOOD_HOOKS = Path.home() / ".local" / "bin" / "omega-hooks"


class TestHookHygiene(unittest.TestCase):
    def _run_hook(self, cmd: list[str], payload: dict, env: dict[str, str]) -> dict:
        r = subprocess.run(
            cmd,
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        self.assertEqual(r.returncode, 0, f"{cmd} failed: {r.stderr}")
        out = r.stdout.strip()
        return json.loads(out) if out else {}

    def test_zero_mid_turn_notification_spam_and_compaction_recovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="omega_hook_hyg_") as td:
            env = dict(os.environ)
            env["OMEGA_HOME"] = td
            env["OMEGA_IS_TEST"] = "1"
            tfile = Path(td) / "transcript.jsonl"
            tfile.write_text('{"role":"user","text":"fix all slow hooks"}\n', encoding="utf-8")

            p1 = {
                "conversationId": "test_hygiene_conv",
                "lastUserInput": "fix all slow hooks across the repo right now",
                "transcriptPath": str(tfile),
            }
            # Turn 1: should inject once
            res1 = self._run_hook([sys.executable, str(PRE_INVOKE_PY)], p1, env)
            self.assertIn("injectSteps", res1)

            # Mid-turn tool call 1: transcript.jsonl GROWS (size & mtime increase)
            time.sleep(0.02)
            with tfile.open("a", encoding="utf-8") as f:
                f.write('{"role":"tool","output":"tool result 1 "}\n' * 10)

            # Both Python router and Blood omega-hooks MUST return {} (zero spam!)
            res_mid_py = self._run_hook([sys.executable, str(PRE_INVOKE_PY)], p1, env)
            self.assertEqual(res_mid_py, {}, f"Python mid-turn spammed: {res_mid_py}")

            if BLOOD_HOOKS.is_file() and os.access(BLOOD_HOOKS, os.X_OK):
                res_mid_blood = self._run_hook([str(BLOOD_HOOKS), "pre_invoke"], p1, env)
                self.assertEqual(res_mid_blood, {}, f"Blood mid-turn spammed: {res_mid_blood}")

            # Compaction: transcript.jsonl SHRINKS -> MUST re-inject immediately!
            tfile.write_text('{"type":"CHECKPOINT"}\n', encoding="utf-8")
            res_compact = self._run_hook([sys.executable, str(PRE_INVOKE_PY)], p1, env)
            self.assertIn("injectSteps", res_compact)

            # Turn 2: new user prompt -> MUST inject once
            p2 = dict(p1, lastUserInput="now benchmark the new blood binary live")
            res2 = self._run_hook([sys.executable, str(PRE_INVOKE_PY)], p2, env)
            self.assertIn("injectSteps", res2)

            # Mid-turn after Turn 2 -> MUST return {}
            with tfile.open("a", encoding="utf-8") as f:
                f.write('{"role":"tool","output":"bench ok"}\n' * 5)
            res2_mid = self._run_hook([sys.executable, str(PRE_INVOKE_PY)], p2, env)
            self.assertEqual(res2_mid, {})

    def test_no_stale_omega_codemode_refs(self) -> None:
        targets = [
            REPO / "OMEGA_MASTER_OPERATOR.md",
            REPO / "omega_core" / "tool_manifest.py",
            REPO / "native" / "blood" / "omega-hooks" / "hooks.blood",
        ]
        for path in targets:
            txt = path.read_text(encoding="utf-8", errors="ignore")
            self.assertNotIn("omega codemode run", txt, f"Stale 'omega codemode run' in {path}")


if __name__ == "__main__":
    unittest.main()
