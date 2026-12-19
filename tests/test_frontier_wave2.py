import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from omega_core import belief_calibrator as bc
from omega_core import minority_sentinel as ms
from omega_core import redna_diverge as rd
from omega_core import tool_chain_router as tr
from omega_core import world_evolver as we


class TestFrontierWave2(unittest.TestCase):
    def test_redna_decoupling_and_momentum(self) -> None:
        r0 = rd.build_redna_prompt("searxng cold start", failed_attempts=["retry 1"], goal="fix latency")
        self.assertFalse(r0["decouple_goal"])
        r1 = rd.build_redna_prompt("searxng cold start", failed_attempts=["retry 1", "retry 2"], goal="fix latency")
        self.assertTrue(r1["decouple_goal"])
        self.assertIn("Ignore the original goal", r1["prompt"])

        m = rd.divergence_momentum(
            "Pre-warm SQLite WAL pool using persistent unix socket daemon",
            consensus_pool=["Just increase curl timeout and sleep longer"],
            evidence_terms=["SQLite", "socket", "daemon", "latency"],
        )
        self.assertTrue(m["ok"])
        self.assertTrue(m["keep_in_failure_memory"])
        self.assertGreater(m["originality"], 0.7)

    def test_epistemic_and_fasttts(self) -> None:
        cue = rd.epistemic_recovery_cue(0.85, attempt=1)
        self.assertEqual(cue["urgency"], "high_late_trace")
        self.assertTrue(cue["cue"])
        self.assertEqual(rd.adaptive_step_budget(0, 0.9)["step_token_budget"], 64)
        self.assertEqual(rd.adaptive_step_budget(4, 0.1)["phase"], "prune")
        self.assertGreater(rd.adaptive_step_budget(4, 0.95, max_tokens=1024)["step_token_budget"], 800)

    def test_minority_sentinel_dissent_split_control(self) -> None:
        res = ms.audit_debate_minority([
            {"agent": "a", "answer": "wrong", "rationale": "feels right probably fine", "flipped": True},
            {"agent": "b", "answer": "wrong", "rationale": "agree with previous agent", "flipped": True},
            {"agent": "c", "answer": "right", "rationale": "measured 503 https://example.com 402 0.63s", "flipped": False},
        ])
        self.assertTrue(res["ok"])
        self.assertTrue(res["overturn_recommended"])
        self.assertEqual(res["selected_answer"], "right")

        self.assertFalse(ms.should_stop_debate(["alpha beta"], ["alpha gamma delta epsilon"], round_num=1)["stop"])
        self.assertTrue(ms.should_stop_debate(["alpha beta"], ["alpha beta"], round_num=1)["stop"])
        self.assertEqual(ms.split_control_action(0.8, 0.3, 2, reversible=False)["action"], "abstain_and_ask_user")
        self.assertEqual(ms.split_control_action(0.4, 0.3, 2)["action"], "resample_locally")
        self.assertEqual(ms.split_control_action(0.9, 0.65, 2)["action"], "escalate_frontier")

    def test_world_evolver_countermem(self) -> None:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as td:
            sp = Path(td) / "world_rules.json"
            rec = we.record_transition(
                "omega-doctor searxng check",
                "HTTP 200 in 1s",
                "timeout after 3s cold start",
                counterfactual="If max-time=8s instead of 3s, passes HTTP 200.",
                store_path=sp,
            )
            self.assertTrue(rec["mismatch"])
            self.assertTrue(rec["stored"])
            warn = we.predict_and_warn("omega-doctor searxng", store_path=sp)
            self.assertTrue(warn["has_warning"])
            self.assertIn("max-time=8s", warn["warnings"][0]["counterfactual"])

    def test_belief_calibration_and_goodhart(self) -> None:
        cap = bc.capped_belief_update(0.5, 1000.0, source_reliability=0.9, max_log_odds_shift=1.2)
        self.assertTrue(cap["was_capped"])
        self.assertLess(cap["posterior"], 0.8)

        cal = bc.calibrate_outcome_beta(9, 1)
        self.assertGreater(cal["calibrated_success_prob"], 0.75)
        self.assertTrue(bc.goodhart_gap(0.95, 0.50)["reward_hacking_flagged"])
        self.assertFalse(bc.goodhart_gap(0.90, 0.85)["reward_hacking_flagged"])

        probe = bc.probe_near_miss_hacks("try:\n    f()\nexcept Exception:\n    pass\n")
        self.assertTrue(probe["flagged"])
        self.assertIn("silent_except_pass", probe["findings"])

    def test_tool_chain_odar_islands(self) -> None:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as td:
            cp = Path(td) / "chains.json"
            tr.record_tool_chain(["grep", "read_file", "edit", "pytest"], cache_path=cp)
            tr.record_tool_chain(["read_file", "edit"], cache_path=cp)
            recs = tr.recommend_next_tools("read_file", cache_path=cp)
            self.assertEqual(recs["recommendations"][0]["tool"], "edit")

        self.assertEqual(tr.varentropy_route([0.97, 0.02, 0.01])["selected_model"], "local_omega_llm")
        self.assertEqual(tr.varentropy_route([0.34, 0.33, 0.33])["selected_model"], "gemini-4-neon-high")

        isl = tr.islands_select(
            [
                {"id": "a", "island": 0, "fitness": 0.9},
                {"id": "b", "island": 0, "fitness": 0.8},
                {"id": "c", "island": 1, "fitness": 0.4},
                {"id": "d", "island": 2, "fitness": 0.2},
            ],
            n_islands=3,
            per_island=1,
        )
        self.assertEqual(isl["selected_count"], 3)

    def test_cli_frontier2_live(self) -> None:
        import shutil
        import sys
        cmd = ["omega"] if shutil.which("omega") else [sys.executable, "-m", "omega_core.cli"]
        p = subprocess.run(
            cmd + ["frontier2", "varentropy", "--payload", '{"probs":[0.97,0.02,0.01]}'],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["selected_model"], "local_omega_llm")


if __name__ == "__main__":
    unittest.main()
