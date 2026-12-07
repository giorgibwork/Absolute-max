"""Comprehensive regression tests for OMEGA APEX v12.0 — The 7-Superpower Singularity Build.

Verifies all 7 engines end-to-end with zero network flakiness and full state isolation:
1. Darwin-Godel Loop (`omega_core/darwin_loop.py`) — target diagnosis, security-file guard, queue persistence.
2. Paid Bounty Sniper (`omega_core/bounty_sniper.py`) — payout extraction, EV ranking, ref validation.
3. $0 Cloud Compute Army (`omega_core/cloud_army.py` + `.github/workflows/omega_cloud_army.yml`) — workflow validity.
4. Quant Hypothesis Factory (`omega_core/quant_lab.py`) — walk-forward OOS evaluation & loser-killing gate.
5. Biomech v2 (`omega_core/biomech_v2.py`) — pure-stdlib 3-zone kinematics + PR history DB on synthetic clip.
6. Cross-Chat Hive Mind (`omega_core/hive_mind.py`) — command normalization, secret blocking, status/distill.
7. Personal Palantir (`omega_core/palantir.py`) — causal graph sync, hard veto detection, router active alert.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from omega_core import ensure_dirs, get_paths
from omega_core.biomech_v2 import analyze_biomech_v2, biomech_history
from omega_core.bounty_sniper import _extract_payout_usd, inspect_bounty
from omega_core.darwin_loop import PROTECTED_PATHS, diagnose_targets, run_darwin_cycle
from omega_core.hive_mind import _normalize_cmd, hive_status
from omega_core.oss_arsenal import code_metrics
from omega_core.palantir import palantir_check, sync_palantir
from omega_core.quant_lab import run_meme_hypothesis_factory
from omega_core.router import route_invocation


class TestOmegaV12Singularity(unittest.TestCase):
    def test_01_darwin_diagnose_and_protected_file_guard(self) -> None:
        with tempfile.TemporaryDirectory(dir="/data/user/0/ai.antigem/files/usr/tmp") as td:
            p = get_paths(td)
            ensure_dirs(p)
            d = diagnose_targets(p)
            self.assertTrue(d["ok"])
            self.assertGreater(d["targets_found"], 0)
            for t in d["targets"]:
                self.assertNotIn(t["file"], PROTECTED_PATHS)

            blocked = run_darwin_cycle(target_file="omega_core/kernel.py", dry_run=True, paths=p)
            self.assertFalse(blocked["ok"])
            self.assertIn("protected_security_file", blocked["error"])

            dry = run_darwin_cycle(dry_run=True, paths=p)
            self.assertTrue(dry["ok"])
            self.assertEqual(dry["mode"], "dry_run")

    def test_02_bounty_payout_parser_and_ref_validation(self) -> None:
        self.assertEqual(_extract_payout_usd("[Bounty] ($500) Fix race condition", "", []), 500)
        self.assertEqual(_extract_payout_usd("Add parser", "Reward: USD 1,250 via algora.io", ["bounty"]), 1250)
        self.assertEqual(_extract_payout_usd("Typo fix", "no dollar reward", []), 0)
        bad = inspect_bounty("not-a-valid-ref")
        self.assertFalse(bad["ok"])
        self.assertIn("invalid_ref", bad["error"])

    def test_03_cloud_army_workflow_present_and_well_formed(self) -> None:
        wf = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "omega_cloud_army.yml"
        self.assertTrue(wf.is_file())
        txt = wf.read_text(encoding="utf-8")
        for job in ("os-adversarial-ci:", "quant-lab:", "bounty-radar:", "research-harvest:"):
            self.assertIn(job, txt)

    def test_04_quant_lab_kills_negative_ev_strategies_honestly(self) -> None:
        with tempfile.TemporaryDirectory(dir="/data/user/0/ai.antigem/files/usr/tmp") as td:
            db = Path(td) / "meme_test.db"
            con = sqlite3.connect(str(db))
            con.executescript(
                """
                CREATE TABLE positions (
                    id INTEGER PRIMARY KEY, mint TEXT, symbol TEXT, entry_price REAL,
                    usd_size REAL, tokens REAL, opened_at INTEGER, closed_at INTEGER,
                    exit_price REAL, pnl_usd REAL, status TEXT, note TEXT, peak_price REAL
                );
                CREATE TABLE scans (
                    id INTEGER PRIMARY KEY, scanned_at INTEGER, mint TEXT, symbol TEXT,
                    price_usd REAL, liq_usd REAL, vol_1h REAL, fdv REAL, buy_sell_1h REAL,
                    rug_score REAL, score REAL, verdict TEXT, thesis TEXT, breakdown_json TEXT
                );
                """
            )
            now = int(time.time()) - 50000
            for i in range(16):
                t_open = now + i * 1000
                # All losing trades -> every hypothesis MUST be KILLED!
                con.execute(
                    "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (i + 1, f"MINT{i}", f"TOK{i}", 1.0, 100.0, 100.0, t_open, t_open + 300, 0.75, -25.0, "CLOSED", "[GO] test", 1.02),
                )
                con.execute(
                    "INSERT INTO scans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (i + 1, t_open - 30, f"MINT{i}", f"TOK{i}", 1.0, 80000.0, 90000.0, 1000000.0, 1.8, 12.0, 80.0, "HIGH_CONVICTION_LONG", "t", "{}"),
                )
            con.commit()
            con.close()

            res = run_meme_hypothesis_factory(db_path=db, fee_rt=0.015)
            self.assertTrue(res["ok"])
            self.assertEqual(res["promoted_count"], 0)
            self.assertEqual(res["verdict"], "NO_STATISTICAL_EDGE_STAY_PAPER")

    def test_05_biomech_v2_kinematics_and_pr_history(self) -> None:
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not available")
        with tempfile.TemporaryDirectory(dir="/data/user/0/ai.antigem/files/usr/tmp") as td:
            p = get_paths(td)
            ensure_dirs(p)
            vid = os.path.join(td, "lift.mp4")
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "quiet",
                    "-f", "lavfi", "-i",
                    "color=c=black:s=160x120:d=2:r=15,geq=lum='if(lt(abs(Y-(60+32*sin(4*PI*T/2)))+abs(X-80),14),255,10)'",
                    "-pix_fmt", "yuv420p", vid,
                ],
                check=True,
                timeout=20,
            )
            r1 = analyze_biomech_v2(vid, exercise="pronation_curl", load_kg=42.5, sample_fps=15, out_dir=os.path.join(td, "out1"), paths=p)
            self.assertTrue(r1["ok"], r1)
            self.assertGreater(r1["frames_analyzed"], 15)
            self.assertTrue(os.path.isfile(r1["chart_svg"]))

            # Second session compares against PR history!
            r2 = analyze_biomech_v2(vid, exercise="pronation_curl", load_kg=45.0, sample_fps=15, out_dir=os.path.join(td, "out2"), paths=p)
            self.assertTrue(r2["ok"], r2)
            self.assertEqual(r2["pr_comparison"]["history_sessions"], 1)

            hist = biomech_history(exercise="pronation_curl", paths=p)
            self.assertEqual(hist["count"], 2)

    def test_06_hive_mind_secret_filtering_and_status(self) -> None:
        self.assertEqual(_normalize_cmd("export GEMINI_API_KEY=AQ.secret123 && omega critic"), "")
        self.assertEqual(_normalize_cmd("python3 -"), "")
        self.assertIn("omega doctor", _normalize_cmd('"cd ~/projects/Absolute-max && omega doctor --no-heal"'))
        with tempfile.TemporaryDirectory(dir="/data/user/0/ai.antigem/files/usr/tmp") as td:
            p = get_paths(td)
            st = hive_status(p)
            self.assertTrue(st["ok"])

    def test_07_palantir_veto_interception_and_zero_circular_imports(self) -> None:
        with tempfile.TemporaryDirectory(dir="/data/user/0/ai.antigem/files/usr/tmp") as td:
            p = get_paths(td)
            ensure_dirs(p)
            sy = sync_palantir(include_obsidian=False, paths=p)
            self.assertTrue(sy["ok"])
            self.assertGreaterEqual(sy["total_nodes"], 6)

            chk = palantir_check("enable speed_mode POWER_PERFORMANCE_MODE_OPEN on poco", paths=p)
            self.assertEqual(chk["risk_level"], "HIGH_CONTRADICTION")
            self.assertTrue(any("miui" in c["key"] for c in chk["contradictions_and_traps"]))

            # Router must actively inject <palantir_alert> on vetoed proposals!
            out = route_invocation(
                {"conversationId": "conv_palantir_test", "lastUserInput": "turn on speed_mode and POWER_PERFORMANCE_MODE_OPEN"},
                paths=p,
            )
            self.assertIn("<palantir_alert", json.dumps(out))

        # Strict DAG check: all 7 new modules keep circular_imports == []
        repo_root = Path(__file__).resolve().parent.parent
        cm = code_metrics(str(repo_root / "omega_core"))
        self.assertEqual(cm["python_graph"]["circular_imports"], [])


if __name__ == "__main__":
    unittest.main()
