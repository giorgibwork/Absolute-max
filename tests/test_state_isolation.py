"""Guard tests for P0 invariants: state isolation, entrypoint, replay-gate non-duplication."""
from __future__ import annotations

import os
import unittest
from pathlib import Path

from tests._isolation import IsolatedOmegaTest


class P0InvariantsTests(IsolatedOmegaTest):
    def test_isolated_omega_home_active(self) -> None:
        self.assertTrue(os.environ.get("OMEGA_HOME", "").startswith(os.environ.get("TMPDIR") or "/"))
        self.assertNotEqual(Path(os.environ["OMEGA_HOME"]).resolve(), (Path.home() / ".antigem").resolve())

    def test_omega_entrypoint_symlink_and_py_fallback(self) -> None:
        link = Path.home() / ".local/bin/omega"
        py_fb = Path.home() / ".local/bin/omega-py"
        self.assertTrue(link.is_symlink(), "~/.local/bin/omega must be a symlink to omega-fast")
        self.assertEqual(os.path.basename(os.readlink(link)), "omega-fast")
        self.assertTrue(os.access(py_fb, os.X_OK), "~/.local/bin/omega-py fallback must be executable")

    def test_replay_gate_not_on_fast_daemon_path(self) -> None:
        src = (Path(__file__).resolve().parent.parent / "native/omega_fast.c").read_text(encoding="utf-8")
        i0 = src.find("static bool is_daemon_fast_cli")
        i1 = src.find("\n}\n", i0)
        self.assertNotIn("replay-gate", src[i0:i1])


    def test_zero_bare_except_pass_in_omega_core(self) -> None:
        import re
        pat = re.compile(r"^([ \t]*)except Exception:[ \t]*(?:#[^\n]*)?\n([ \t]+)pass[ \t]*(?:#[^\n]*)?$", re.MULTILINE)
        root = Path(__file__).resolve().parent.parent / "omega_core"
        hits = []
        for py in root.glob("*.py"):
            if pat.search(py.read_text(encoding="utf-8")):
                hits.append(py.name)
        self.assertEqual(hits, [], f"Bare except Exception: pass found in {hits}")

    def test_unified_recall_and_error_sink(self) -> None:
        from omega_core.errors import get_error_summary_24h, swallow
        from omega_core.power_tools import unified_recall
        swallow("unit_test_tag", RuntimeError("boom"), hot=True)
        summary = get_error_summary_24h()
        self.assertGreaterEqual(summary["by_tag"].get("unit_test_tag", 0), 1)
        res = unified_recall("omega", limit=5)
        self.assertTrue(res["ok"])
        self.assertIn("sources_hit", res)


    def test_gemini_cli_critic_parsing_and_evolution(self) -> None:
        from unittest.mock import patch
        from omega_core.critic import _extract_json_obj, critique_response
        self.assertEqual(_extract_json_obj('```json\n{"verdict":"REVISE","score":0.4}\n```')["verdict"], "REVISE")
        fake = {
            "ok": True,
            "mode": "gemini_cli",
            "critic_model": "gemini-cli-test",
            "latency_ms": 42.0,
            "structured": {
                "verdict": "REVISE",
                "score": 0.45,
                "missed_requirements": ["Missing edge-case test"],
                "unverified_claims": [],
                "defects": [{"severity": "P1", "code": "missed_req", "detail": "Edge case skipped"}],
                "critique": "Add edge case test.",
            },
        }
        with patch("omega_core.critic._load_gemini_api_key", return_value=""), patch("omega_core.critic._invoke_gemini_cli_critic", return_value=fake):
            res = critique_response("Fix parser and test edge cases", "Fixed parser.", use_llm=True)
        self.assertEqual(res["verdict"], "REVISE")
        self.assertEqual(res["mode"], "gemini_cli")
        self.assertIn("Missing edge-case test", res["missed_requirements"])


    def test_anti_laziness_invariants_documented_and_wired(self) -> None:
        home = Path.home()
        gm = (home / ".gemini/config/GEMINI.md").read_text(encoding="utf-8")
        ag = (home / ".config/opencode/AGENTS.md").read_text(encoding="utf-8")
        cap_p = home / ".config/opencode/rules/capabilities.md"
        man_p = home / ".antigem/state/live_tools_manifest.txt"
        crit_p = home / ".gemini/config/rules/skeptical-critic.md"
        dyn = "\n".join(p.read_text(encoding="utf-8") for p in (cap_p, man_p, crit_p) if p.is_file())
        for cmd in ("omega recall", "omega critic --llm", "omega codemode", "omega doctor", "omega replay-gate"):
            sub = cmd.split()[1]
            self.assertTrue(cmd in gm or cmd in dyn or sub in dyn, f"{cmd} missing from GEMINI.md + live surface")
            self.assertTrue(cmd in ag or cmd in dyn or sub in dyn, f"{cmd} missing from AGENTS.md + live surface")
        rt = (Path(__file__).resolve().parent.parent / "omega_core/router.py").read_text(encoding="utf-8")
        self.assertIn("omega critic --llm", rt, "router.py must prioritize $0 omega critic --llm")
        self.assertIn("cmd device_config list input_native_boot", rt, "ANDROID_UID2000 route must enforce deep live AOSP probing")
        env_txt = (home / ".omega_env").read_text(encoding="utf-8")
        self.assertIn("UV_SYSTEM_CERTS", env_txt, "UV_SYSTEM_CERTS must be set so uv works on Android/Termux")


if __name__ == "__main__":
    unittest.main()
