"""Live & unit consumer tests for OMEGA v21 Apex (all 26 high-leverage OS upgrades)."""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from omega_core import v21_autonomy as v21a
from omega_core import v21_brain as v21b
from omega_core import v21_speed as v21s


class TestOmegaV21Apex(unittest.TestCase):
    def test_playbooks_and_sim_and_cheatsheet(self) -> None:
        pb = v21b.playbook_save("Kilo OpenCode Wiring", "config", "Set providers.kilo + restart opencode serve --service", "RC=0")
        self.assertTrue(pb["ok"])
        found = v21b.playbook_search("Kilo OpenCode")
        self.assertGreaterEqual(found["count"], 1)

        sr = v21b.sim_record("start_mcp_bridge.sh", "sed patch", "clean redirect", "mangled 2> redirect", status="failed")
        self.assertTrue(sr["ok"])
        q = v21b.sim_query("start_mcp_bridge")
        self.assertGreaterEqual(len(q), 1)

        cs = v21b.cheatsheet_op("test_v21_conv", "set", "daemon_hotpath", "omega_core/daemon.py:_handle_post_tool")
        self.assertEqual(cs["count"], 1)
        v21b.cheatsheet_op("test_v21_conv", "clear")

    def test_casd_branches_heldout_and_diff_critic(self) -> None:
        c = v21b.casd_mine_failures(top_n=3)
        self.assertTrue(c["ok"])
        br = v21b.route_specialized_branch("scrape html dom selector")
        self.assertEqual(br["branch"], "scraping")
        cr = v21b.critique_git_diff("test", dry_run=True)
        self.assertTrue(cr["ok"])
        m = v21b.run_mission("echo check", "echo MISSION_OK", max_steps=1)
        self.assertTrue(m["ok"])

    def test_speed_primitives(self) -> None:
        sp = v21s.speculate_parallel(["echo A", "echo B", "echo C"])
        self.assertTrue(sp["ok"])
        self.assertEqual(sp["validated_prefix"], 3)

        turns = [{"tool": "bash", "output": "x" * 300} for _ in range(5)]
        mk = v21s.mask_observations(turns, keep_recent=2)
        self.assertTrue(mk["ok"])
        self.assertGreater(mk["saved_chars"], 500)
        self.assertIn("[masked_obs", mk["masked"][0]["output"])
        self.assertEqual(len(mk["masked"][-1]["output"]), 300)

        tc = v21s.type_compact([
            {"lane": "constraint", "text": "NEVER touch 2000 GEL principal"},
            {"lane": "preference", "text": "Plain English first"},
            {"lane": "episodic", "text": "Ran pytest and saw 65 modules pass"},
        ])
        self.assertTrue(tc["ok"])
        self.assertEqual(tc["hard_preserved"], 1)

        idx = v21s.build_ast_index()
        self.assertTrue(idx["ok"])
        self.assertGreater(idx["symbols"], 50)
        lk = v21s.lookup_ast_symbol("verify_wiring")
        self.assertTrue(any(m["name"] == "verify_wiring" for m in lk["matches"]))

        mh1 = v21s.model_health_record("test-bad-model", ok=False, ms=9000.0)
        mh2 = v21s.model_health_record("test-bad-model", ok=False, ms=9500.0)
        self.assertTrue(mh2["cooldown_active"])
        rk = v21s.model_health_rank(["test-bad-model", "kilo-auto/free"])
        self.assertEqual(rk["best"], "kilo-auto/free")

        self.assertEqual(v21s.shard_route_by_context(4_000_000)["tier"], "ultra_4m")
        self.assertEqual(v21s.shard_route_by_context(600_000)["tier"], "long_1m")
        self.assertEqual(v21s.shard_route_by_context(4000)["tier"], "fast_256k")

        ut = v21s.undo_tree_op("list")
        self.assertTrue(ut["ok"])

    def test_autonomy_primitives(self) -> None:
        st = v21a.synthesize_tool("v21_smoke_echo", "print('SYNTH_OK')\n")
        self.assertTrue(st["ok"])
        self.assertEqual(st["stdout"], "SYNTH_OK")

        hl = v21a.heal_scraper_selector("<h1>Hello World</h1>", r"<h1>(.*?)</h1>", use_llm=False)
        self.assertTrue(hl["ok"])
        self.assertEqual(hl["sample"], ["Hello World"])

        vq = v21a.queue_voice_missions(limit=5)
        self.assertTrue(vq["ok"])

        vi = v21a.ingest_video_notes("Agent Harness 2026", "$ omega preflight\nRun tests first.", "https://example.com")
        self.assertTrue(vi["ok"])
        self.assertGreaterEqual(vi["commands_extracted"], 1)

        hs = v21a.unified_hybrid_search("Kilo", limit=5)
        self.assertTrue(hs["ok"])
        self.assertGreaterEqual(hs["total_hits"], 1)

        sa = v21a.detect_staleness_and_contradictions()
        self.assertTrue(sa["ok"], sa["issues"])

    def test_live_cli_v21_wiring(self) -> None:
        omega_bin = str(Path.home() / ".local" / "bin" / "omega")
        p = subprocess.run([omega_bin, "v21", "staleness-audit"], capture_output=True, text=True, timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertTrue(data["ok"])



    def test_primary_research_depth_gate(self):
        from omega_core.v21_brain import audit_primary_research_depth
        shallow = audit_primary_research_depth("Top 10 blog tips for forearm workouts from randomsite.com")
        self.assertFalse(shallow["passed"])
        self.assertEqual(shallow["count"], 0)
        deep = audit_primary_research_depth("See https://doi.org/10.1016/j.taml.2021.100287 and https://www.mdpi.com/2076-3417/16/2/713")
        self.assertTrue(deep["passed"])
        self.assertGreaterEqual(deep["count"], 2)



    def test_oneshot_auto_escalates_shallow_research(self):
        from unittest.mock import patch
        from omega_core import v21_brain

        calls = []
        def fake_disc(q):
            calls.append(q)
            if len(calls) == 1:
                return ("Generic blog tips https://randomblog.com/tips", [])
            return ("- https://doi.org/10.1016/j.taml.2021.100287\n- https://doi.org/10.3390/app16020713", [])

        with patch.object(v21_brain, "_oneshot_discover", side_effect=fake_disc), \
             patch.object(v21_brain, "run_tournament", return_value={"ok": True, "winner_text": "PLAN", "winner_model": "m1", "passed": 3, "total": 3}), \
             patch.object(v21_brain, "_kilo_call", return_value={"text": "CRIT"}):
            res = v21_brain.run_oneshot_max("armwrestling hook peak", skip_research=False)

        self.assertTrue(res["ok"])
        self.assertEqual(len(calls), 2)
        self.assertTrue(res["research_escalated"])
        self.assertTrue(res["research_depth_gate"]["passed"])
        self.assertEqual(res["research_depth_gate"]["count"], 2)

    def test_route_branch_auto_retires_muse_ember_after_dec15(self):
        from omega_core.v21_brain import route_specialized_branch
        post = route_specialized_branch("fix python bug", today_iso="2026-12-16")
        self.assertTrue(post["ok"])
        self.assertEqual(post["branch"], "coding")
        self.assertFalse(any("muse-ember-1.1" in m for m in post["models"]))



    def test_oneshot_gate_b_auto_rewrites_generic_draft(self):
        from unittest.mock import patch
        from omega_core import v21_brain

        kilo_replies = [
            {"text": "Flaw: too generic, missing 72-78 deg hook angles and $0 constraints."},
            {"text": "72-78 deg cable hook drag 4x6 at RIR 1, 105-110 deg pronator catch 4x6, 30s tendon hold at 75% max, $0 setup on POCO."},
        ]
        with patch.object(v21_brain, "run_tournament", return_value={"ok": True, "winner_text": "Stay consistent and listen to your body.", "winner_model": "m1", "passed": 3, "total": 3}), \
             patch.object(v21_brain, "_kilo_call", side_effect=kilo_replies):
            res = v21_brain.run_oneshot_max("armwrestling hook peak", skip_research=True)

        self.assertTrue(res["ok"])
        self.assertTrue(res["auto_rewritten"])
        self.assertTrue(res["specificity_gate"]["passed"])
        self.assertGreaterEqual(res["specificity_gate"]["quant_count"], 3)
        self.assertEqual(res["specificity_gate"]["generic_flags"], [])


if __name__ == "__main__":
    unittest.main()
