"""Comprehensive tests for OMEGA APEX v10.5 engines (EGM, Quant, Biomechanics, Hybrid Browser, Code-Metrics, Parity)."""
from __future__ import annotations

import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._isolation import IsolatedOmegaTest


class V105EnginesTests(IsolatedOmegaTest):
    def test_code_metrics_and_ast_search(self) -> None:
        from omega_core.oss_arsenal import ast_search, code_metrics
        core = Path(__file__).resolve().parent.parent / "omega_core"
        cm = code_metrics(str(core))
        self.assertTrue(cm["ok"])
        self.assertGreater(cm["python_graph"]["modules"], 25)
        r = ast_search("func", str(core / "egm.py"), name_rx="run_egm_gate")
        self.assertTrue(r["ok"])
        self.assertEqual(r["count"], 1)

    def test_egm_goldfish_deterministic_floor(self) -> None:
        from omega_core.egm import run_egm_gate
        with patch("omega_core.egm._load_gemini_api_key", return_value=""):
            res = run_egm_gate("Write files to /tmp/foo using /bin/sh and except Exception: pass.")
        self.assertTrue(res["ok"])
        self.assertEqual(res["decision"], "REVISE")
        self.assertGreaterEqual(len(res["android_traps"]), 3)

    def test_quant_engine_scan_and_oos_backtest(self) -> None:
        from omega_core.quant_engine import quant_backtest, scan_meme
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "meme_paper.db"
            c = sqlite3.connect(str(db))
            c.execute("CREATE TABLE account (id INT, cash_usd REAL, started_at INT)")
            c.execute("INSERT INTO account VALUES (1, 950.0, 1000)")
            c.execute("CREATE TABLE positions (id INT, mint TEXT, symbol TEXT, entry_price REAL, usd_size REAL, tokens REAL, opened_at INT, closed_at INT, exit_price REAL, pnl_usd REAL, status TEXT, note TEXT)")
            c.execute("CREATE TABLE scans (id INT, scanned_at INT, mint TEXT, symbol TEXT, price_usd REAL, liq_usd REAL, vol_1h REAL, fdv REAL, buy_sell_1h REAL, rug_score REAL, score REAL, verdict TEXT)")
            for i in range(10):
                pnl = 40.0 if i % 2 == 0 else -50.0
                xp = 1.4 if pnl > 0 else 0.5
                c.execute("INSERT INTO scans VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (i, 1000 + i * 10, f"m{i}", f"TOK{i}", 1.0, 60000.0, 20000.0, 500000.0, 1.6, 0.0, 75.0, "HIGH_CONVICTION_LONG"))
                c.execute("INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (i, f"m{i}", f"TOK{i}", 1.0, 100.0, 100.0, 1002 + i * 10, 1009 + i * 10, xp, pnl, "CLOSED", "take_profit" if pnl > 0 else "hard_stop_loss"))
            c.commit()
            c.close()
            sc = scan_meme(db)
            self.assertTrue(sc["ok"])
            self.assertEqual(sc["portfolio"]["closed_trades"], 10)
            self.assertEqual(sc["portfolio"]["win_rate_pct"], 50.0)
            bt = quant_backtest(db)
            self.assertTrue(bt["ok"])
            self.assertIsNotNone(bt["recommended_best"])
            self.assertGreater(bt["recommended_best"]["oos_test_stats"]["total_pnl_usd"], 0.0)

    def test_biomechanics_real_moving_bar_video(self) -> None:
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg missing")
        from omega_core.biomechanics import analyze_biomechanics
        with tempfile.TemporaryDirectory() as td:
            vid = Path(td) / "reps.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=black:s=240x180:d=3:r=15",
                    "-f", "lavfi", "-i", "color=c=white:s=36x14:d=3:r=15",
                    "-filter_complex", "[0:v][1:v]overlay=x='102+10*sin(t*2)':y='82-50*sin(t*4.2)'",
                    "-c:v", "libx264", "-preset", "ultrafast", str(vid),
                ],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
            )
            res = analyze_biomechanics(str(vid), sample_fps=15, out_dir=str(Path(td) / "out"), render_slowmo=False)
            self.assertTrue(res["ok"])
            self.assertGreaterEqual(res["reps_detected"], 2)
            self.assertTrue(Path(res["artifacts"]["chart_svg"]).is_file())
            self.assertTrue(Path(res["artifacts"]["peak_frame"]).is_file())

    def test_hybrid_browser_v8_interaction_and_secret_sandbox(self) -> None:
        from omega_core.browser_engine import browse
        html = (
            '<html><head><title>TestApp</title></head><body>'
            '<form id="f" method="POST" action="/login"><input name="user"><input name="csrf" type="hidden" value="tok99"></form>'
            """<button id="btn" onclick="this.textContent=document.querySelector('[name=user]').value+':OK'">go</button>"""
            '</body></html>'
        )
        res = browse(
            "https://app.test/",
            raw_html=html,
            session="unit_browser_test",
            fills=["[name=user]::giorgi"],
            click="#btn",
            submit="#f",
            eval_js="typeof process === 'undefined' ? 'sandboxed' : (process.env.GEMINI_API_KEY || 'no_key')",
            enable_js=True,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["eval_result"], "sandboxed")
        click_act = next(a for a in res["actions"] if a["op"] == "click")
        self.assertEqual(click_act["text"], "giorgi:OK")
        self.assertEqual(res["nav_request"]["data"]["csrf"], "tok99")
        self.assertEqual(res["nav_request"]["data"]["user"], "giorgi")

    def test_v105_cross_chat_and_subagent_parity(self) -> None:
        home = Path.home()
        gm = (home / ".gemini/config/GEMINI.md").read_text(encoding="utf-8")
        ag = (home / ".config/opencode/AGENTS.md").read_text(encoding="utf-8")
        cap_p = home / ".config/opencode/rules/capabilities.md"
        man_p = home / ".antigem/state/live_tools_manifest.txt"
        dyn = (cap_p.read_text(encoding="utf-8") if cap_p.is_file() else "") + "\n" + (man_p.read_text(encoding="utf-8") if man_p.is_file() else "")
        for cmd in ("omega egm", "omega evolve-loop", "omega quant-scan", "omega biomech", "omega browse"):
            sub = cmd.replace("omega ", "")
            self.assertTrue(cmd in gm or sub in dyn, f"{cmd} missing from GEMINI.md + live manifest")
            self.assertTrue(cmd in ag or sub in dyn, f"{cmd} missing from AGENTS.md + capabilities.md")
        pros = (home / ".gemini/config/agents/omega-prosecutor.md").read_text(encoding="utf-8")
        ver = (home / ".gemini/config/agents/omega-verifier.md").read_text(encoding="utf-8")
        res_ag = (home / ".gemini/config/agents/omega-researcher.md").read_text(encoding="utf-8")
        self.assertIn("omega evolve-loop", pros)
        self.assertIn("34/34", ver)
        self.assertNotIn("10/10", ver)
        self.assertIn("omega browse", res_ag)


if __name__ == "__main__":
    unittest.main()
