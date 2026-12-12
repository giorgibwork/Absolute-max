"""Comprehensive regression tests for OMEGA APEX v12.5 — Hybrid Voice + 7-Superpower Singularity.

Runs cleanly on BOTH Android Termux ($TMPDIR) AND Ubuntu GitHub Actions CI with zero network flakiness:
1. Darwin-Godel v12.5 — AST hot-window slicing, protected security guard, tournament dry-run.
2. Paid Bounty Sniper v12.5 — payout parser, spam filter, solvability score, ref validation.
3. Cloud Compute Army v12.5 — workflow validity + local artifact auto-ingest pipeline.
4. Quant Lab v12.5 — walk-forward OOS loser killer + Half-Kelly + MC DD95 + forward scan evaluator.
5. Biomech v2.5 — 2D optical flow, concentric/eccentric tempo, VBT RPE/RIR, peak/stick JPEGs, PR history.
6. Cross-Chat Hive Mind v12.5 — secret filtering, voice-directive mining, micro-script forging.
7. Personal Palantir v12.5 — 6-silo sync, typed causal edges, 2-hop recursive CTE chains, brief, router alert.
8. Hybrid Voice Engine v12.5 — automatic Gemini->Whisper fallback, persistent cache, search, & post-compact voice restore!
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
from unittest import mock

from omega_core import atomic_json_write, ensure_dirs, get_paths
from omega_core.biomech_v2 import analyze_biomech_v2, biomech_history
from omega_core.bounty_sniper import _SPAM_REPO_RX, _extract_payout_usd, _solvability_score, inspect_bounty
from omega_core.cloud_army import _ingest_synced_artifacts
from omega_core.compact_anchor import _extract_verbatim_tail
from omega_core.darwin_loop import PROTECTED_PATHS, _extract_hot_window, diagnose_targets, run_darwin_cycle
from omega_core.hive_mind import _forge_micro_script, _normalize_cmd, distill_hive_mind, hive_status
from omega_core.oss_arsenal import code_metrics
from omega_core.palantir import palantir_brief, palantir_check, sync_palantir
from omega_core.quant_lab import eval_forward_scans, run_meme_hypothesis_factory
from omega_core.router import route_invocation
from omega_core.voice_transcribe import search_voice_transcripts, transcribe_audio, voice_status


def _tmp_dir() -> str:
    return os.environ.get("TMPDIR") or tempfile.gettempdir()


class TestOmegaV12Singularity(unittest.TestCase):
    def test_01_darwin_ast_slicing_and_protected_file_guard(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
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

            dry = run_darwin_cycle(dry_run=True, candidates=2, paths=p)
            self.assertTrue(dry["ok"])
            self.assertEqual(dry["mode"], "dry_run")
            self.assertGreater(dry["hot_window_chars"], 100)

            big_src = "import os\n" + "\n".join(f"def fn_{i}():\n    return {i}\n" for i in range(400))
            sliced = _extract_hot_window(big_src, "fn_350 sqlite3 error", max_chars=2000)
            self.assertLessEqual(len(sliced), 2000)
            self.assertIn("fn_350", sliced)

    def test_02_bounty_payout_spam_and_solvability(self) -> None:
        self.assertEqual(_extract_payout_usd("[Bounty] ($500) Fix race condition", "", []), 500)
        self.assertEqual(_extract_payout_usd("Add parser", "Reward: USD 1,250 via algora.io", ["bounty"]), 1250)
        self.assertEqual(_extract_payout_usd("Typo fix", "no dollar reward", []), 0)
        self.assertIsNotNone(_SPAM_REPO_RX.search("user/bounty-plaza"))
        self.assertIsNone(_SPAM_REPO_RX.search("pydantic/pydantic"))
        self.assertGreater(
            _solvability_score("Fix crash", "Steps to reproduce:\n```\npytest\n```" + "x" * 300, 1, ["bug"]),
            _solvability_score("Rewrite entire app from scratch", "short", 30, []),
        )
        bad = inspect_bounty("not-a-valid-ref")
        self.assertFalse(bad["ok"])
        self.assertIn("invalid_ref", bad["error"])

    def test_03_cloud_army_workflow_and_artifact_ingest(self) -> None:
        wf = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "omega_cloud_army.yml"
        self.assertTrue(wf.is_file())
        txt = wf.read_text(encoding="utf-8")
        for job in ("os-adversarial-ci:", "quant-lab:", "bounty-radar:", "research-harvest:", "bounty-verify:"):
            self.assertIn(job, txt)

        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            rdir = Path(td) / "cloud_run"
            rdir.mkdir()
            (rdir / "bounty_radar.json").write_text(json.dumps({"top_bounties": [{"ref": "a/b#1", "payout_usd": 200}]}), encoding="utf-8")
            (rdir / "polymarket_edges.json").write_text(json.dumps({"arb_candidates": [], "dislocations": []}), encoding="utf-8")
            (rdir / "research_harvest.json").write_text(json.dumps({
                "topic": "test",
                "items": [{"url": "https://arxiv.org/abs/2605.99999", "source": "arxiv", "lane": "academic", "title": "Cloud Harvest Test Paper", "snippet": "Verified cloud ingest."}],
            }), encoding="utf-8")
            ing = _ingest_synced_artifacts(str(rdir), p)
            self.assertTrue(ing["bounty_radar"])
            self.assertTrue(ing["quant_edges"])
            self.assertEqual(ing["bounties_count"], 1)
            self.assertEqual(ing["corpus_docs"], 1)
            self.assertEqual(ing["corpus_docs_new"], 1)

    def test_04_quant_lab_kelly_mc_dd_and_forward_scans(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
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
                con.execute(
                    "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (i + 1, f"MINT{i}", f"TOK{i}", 1.0, 100.0, 100.0, t_open, t_open + 300, 0.75, -25.0, "CLOSED", "[GO] test", 1.02),
                )
                con.execute(
                    "INSERT INTO scans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (i * 2 + 1, t_open - 30, f"MINT{i}", f"TOK{i}", 1.0, 80000.0, 90000.0, 1000000.0, 2.0, 12.0, 80.0, "GO", "t", "{}"),
                )
                con.execute(
                    "INSERT INTO scans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (i * 2 + 2, t_open + 1800, f"MINT{i}", f"TOK{i}", 0.90, 75000.0, 80000.0, 900000.0, 1.1, 12.0, 70.0, "GO", "t", "{}"),
                )
            con.commit()
            con.close()

            res = run_meme_hypothesis_factory(db_path=db, fee_rt=0.015)
            self.assertTrue(res["ok"])
            self.assertEqual(res["promoted_count"], 0)
            self.assertEqual(res["verdict"], "NO_STATISTICAL_EDGE_STAY_PAPER")
            self.assertIn("mc_dd95_pct", res["top_5"][0]["oos"])
            self.assertIn("kelly_half_pct", res["top_5"][0]["oos"])
            fwd = eval_forward_scans(db_path=db)
            self.assertTrue(fwd["ok"])
            self.assertEqual(fwd["forward_buckets_15m_4h"]["all_tracked"]["n"], 16)

    def test_05_biomech_v25_optical_flow_vbt_and_artifacts(self) -> None:
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not available")
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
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
            # Offline optical-flow fallback (--no-pose)
            r1 = analyze_biomech_v2(vid, exercise="pronation_curl", load_kg=42.5, sample_fps=15, height_cm=180.0, use_neural_pose=False, out_dir=os.path.join(td, "out1"), paths=p)
            self.assertTrue(r1["ok"], r1)
            self.assertEqual(r1["engine"], "biomech_v25_optical_flow_3zone")
            self.assertIn("vbt_rpe_rir", r1)
            self.assertIn("sticking_point_rom_pct", r1)
            self.assertIn("calibrated_mcv_m_s", r1)
            self.assertTrue(os.path.isfile(r1["artifacts"]["chart_svg"]))
            self.assertTrue(os.path.isfile(r1["artifacts"]["peak_frame_jpg"]))
            self.assertTrue(os.path.isfile(r1["artifacts"]["sticking_frame_jpg"]))

            # Neural 10-point pose geometry + skeleton SVG overlay (deterministic unit test)
            from omega_core.biomech_v2 import compute_pose_angles
            lms = {
                "head": [0.5, 0.15, 0.95], "left_shoulder": [0.42, 0.30, 0.95], "right_shoulder": [0.58, 0.30, 0.95],
                "left_elbow": [0.42, 0.50, 0.95], "left_wrist": [0.62, 0.50, 0.95],
                "right_elbow": [0.58, 0.50, 0.95], "right_wrist": [0.58, 0.70, 0.95],
                "hip": [0.50, 0.65, 0.95], "knee": [0.50, 0.85, 0.95], "load_point": [0.62, 0.50, 0.95],
            }
            ang = compute_pose_angles(lms)
            self.assertAlmostEqual(ang["left_elbow_deg"], 90.0, delta=0.5)
            self.assertAlmostEqual(ang["right_elbow_deg"], 180.0, delta=0.5)

            mock_pose = {"ok": True, "engine": "gemini_vision_10pt_pose", "human_detected": True, "phases": [{"phase": "sticking", "landmarks": lms, "angles_deg": ang}], "biomech_notes": {}}
            with mock.patch("omega_core.biomech_v2.extract_neural_pose_keyframes", return_value=mock_pose):
                r2 = analyze_biomech_v2(vid, exercise="pronation_curl", load_kg=45.0, sample_fps=15, use_neural_pose=True, out_dir=os.path.join(td, "out2"), paths=p)
            self.assertTrue(r2["ok"], r2)
            self.assertEqual(r2["engine"], "biomech_v3_neural_pose_plus_optical_flow")
            self.assertEqual(r2["pr_comparison"]["history_sessions"], 1)
            self.assertIn("NEURAL 10-PT SKELETON", Path(r2["artifacts"]["chart_svg"]).read_text(encoding="utf-8"))

            hist = biomech_history(exercise="pronation_curl", paths=p)
            self.assertEqual(hist["count"], 2)

    def test_06_hive_mind_secret_filtering_and_micro_script_forge(self) -> None:
        self.assertEqual(_normalize_cmd("export GEMINI_API_KEY=AQ.secret123 && omega critic"), "")
        self.assertEqual(_normalize_cmd("python3 -"), "")
        self.assertIn("omega doctor", _normalize_cmd('"cd ~/projects/Absolute-max && omega doctor --no-heal"'))
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            sc = _forge_micro_script("omega preflight && omega doctor", 4, p)
            self.assertIsNotNone(sc)
            assert sc is not None
            self.assertTrue(os.access(sc["path"], os.X_OK))
            # Must block unsafe commands
            self.assertIsNone(_forge_micro_script("rm -rf /sdcard", 5, p))
            self.assertIsNone(_forge_micro_script("su -c id", 5, p))
            st = hive_status(p)
            self.assertTrue(st["ok"])
            self.assertEqual(st["forged_micro_scripts"], 1)

    def test_07_palantir_6silo_2hop_chains_brief_and_zero_cycles(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            # Seed a voice directive about miui so Palantir links voice -> veto via causal edge!
            atomic_json_write(
                os.path.join(p.state_dir, "voice_transcripts.json"),
                {
                    "by_sha": {
                        "abc123456789": {
                            "sha256": "abc123456789",
                            "filename": "media_test.mp4",
                            "engine": "gemini_flash",
                            "text": "Always avoid miui speed_mode on vermeer and keep bootguard snapshots safe.",
                            "ts": int(time.time()),
                        }
                    },
                    "by_name": {"media_test.mp4": "abc123456789"},
                },
            )
            sy = sync_palantir(include_obsidian=False, paths=p)
            self.assertTrue(sy["ok"])
            self.assertGreaterEqual(sy["total_nodes"], 8)
            self.assertGreater(sy["total_edges"], 0)

            chk = palantir_check("enable speed_mode POWER_PERFORMANCE_MODE_OPEN on miui vermeer", paths=p)
            self.assertEqual(chk["risk_level"], "HIGH_CONTRADICTION")
            self.assertTrue(any("miui" in c["key"] for c in chk["contradictions_and_traps"]))
            self.assertGreater(len(chk["causal_chains_2hop"]), 0)

            br = palantir_brief("miui vermeer", use_llm=False, paths=p)
            self.assertTrue(br["ok"])
            self.assertIn("Personal Palantir Dossier", br["brief_markdown"])

            out = route_invocation(
                {"conversationId": "conv_palantir_test", "lastUserInput": "turn on speed_mode and POWER_PERFORMANCE_MODE_OPEN"},
                paths=p,
            )
            self.assertIn("<palantir_alert", json.dumps(out))

        repo_root = Path(__file__).resolve().parent.parent
        cm = code_metrics(str(repo_root / "omega_core"))
        self.assertEqual(cm["python_graph"]["circular_imports"], [])

    def test_08_hybrid_voice_auto_fallback_cache_and_compact_restore(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            fake_audio = Path(td) / "media_12345_test.mp4"
            fake_audio.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"audio_payload" * 32)

            # Simulate Gemini quota 429 -> MUST automatically fall back to Whisper!
            with mock.patch(
                "omega_core.voice_transcribe._transcribe_gemini",
                return_value={"ok": False, "engine": "gemini_flash", "error": "http_429", "quota_exhausted": True},
            ), mock.patch(
                "omega_core.voice_transcribe._transcribe_whisper",
                return_value={"ok": True, "engine": "whisper_cpp", "model": "ggml-base-q5_1.bin", "text": "Use whisper fallback automatically for bounty sniper.", "ms": 410.0},
            ):
                r1 = transcribe_audio(str(fake_audio), engine="auto", paths=p)
                self.assertTrue(r1["ok"])
                self.assertEqual(r1["engine"], "whisper_cpp")
                self.assertEqual(r1["fallback_reason"], "http_429")
                self.assertFalse(r1["cached"])

            # Second call hits cache in <5ms without invoking either engine
            r2 = transcribe_audio(str(fake_audio), engine="auto", paths=p)
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["cached"])
            self.assertIn("bounty sniper", r2["text"])

            # Search hits cached voice transcript
            hits = search_voice_transcripts("bounty sniper", paths=p)
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["source"], "voice")

            # Verify compact_anchor resolves "Voice note" via cached transcript!
            tf = Path(td) / "transcript.jsonl"
            tf.write_text(
                json.dumps({
                    "type": "USER_INPUT",
                    "content": "<USER_REQUEST>\nVoice note\n</USER_REQUEST>",
                    "media": [{"mime_type": "audio/mp4", "uri": str(fake_audio)}],
                }) + "\n",
                encoding="utf-8",
            )
            with mock.patch("omega_core.voice_transcribe.get_paths", return_value=p):
                tail = _extract_verbatim_tail(str(tf))
            self.assertEqual(len(tail["user_turns"]), 1)
            self.assertIn("[Voice]:", tail["user_turns"][0])
            self.assertIn("bounty sniper", tail["user_turns"][0])
            self.assertTrue(voice_status(p)["ok"])


if __name__ == "__main__":
    unittest.main()
