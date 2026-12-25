"""Unmocked functional E2E tests for all 7 Astra 100x OS upgrades."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from omega_core import get_paths
from omega_core.context_frames import (
    bookmark_spill,
    check_aoci_freshness,
    compile_stable_frame,
    compute_turn_delta,
    detect_compaction_livelock,
    rehydrate_bookmark,
    write_aoci_map,
)
from omega_core.llm_pool import _mark_failed, list_providers, reset_cooldowns
from omega_core.maximizer import evaluate_escape_velocity_lane
from omega_core.memory import append_uamp_fact, get_supersedes_chain
from omega_core.outer_loop import evaluate_candidate_scores_gate
from omega_core.rsi_gates import (
    editor_lift_check,
    extract_behavioral_rubric,
    fast_wake_admit,
    hsa_ablation_verdict,
    onus_jury_gate,
    record_error_book,
    save_rubric,
    slow_sleep_promote,
)
from omega_core.tool_evolver import (
    evolve_tool_guards,
    get_active_guard_hint,
    resolve_prerequisite_chain,
)
from omega_core.worktree_gate import blood_repo_fingerprint, deterministic_verify_bundle

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestAstraUpgrades(unittest.TestCase):
    def test_1_and_2_cls_rsi_onus_error_book_rhe_hsa_godel(self) -> None:
        # Fast Wake blocks collateral regressions
        bad_wake = fast_wake_admit({"a": True, "b": False}, {"a": False, "b": True})
        self.assertFalse(bad_wake["admitted"])
        self.assertEqual(bad_wake["collateral_regressions"], ["a"])

        good_wake = fast_wake_admit({"a": True, "b": False}, {"a": True, "b": True})
        self.assertTrue(good_wake["admitted"])
        self.assertEqual(good_wake["new_fixes"], ["b"])

        # Slow Sleep + outer_loop gate blocks hidden holdout regression
        ss_fail = slow_sleep_promote(0.85, 0.70, noise_floor=0.01)
        self.assertFalse(ss_fail["promoted"])
        gate_rej = evaluate_candidate_scores_gate(
            {"fitness": 50.0, "held_out_ok": True, "hidden_holdout_score": 0.85},
            {"fitness": 80.0, "held_out_ok": True, "hidden_holdout_score": 0.70},
        )
        self.assertEqual(gate_rej["decision"], "REJECTED")
        self.assertIn("cls_rsi_slow_sleep", gate_rej["reason"])

        # Onus multi-vendor jury gate
        self.assertFalse(onus_jury_gate([{"vendor": "google", "approve": True}])["admitted"])
        self.assertTrue(
            onus_jury_gate([
                {"vendor": "google", "approve": True},
                {"vendor": "nvidia", "approve": True},
            ])["admitted"]
        )

        # ErrorBook + RHE Rubric persistence in $TMPDIR
        tmp_base = os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "tmp")
        with tempfile.TemporaryDirectory(dir=tmp_base) as td:
            eb = record_error_book("run_001", {"a": True, "b": False}, {"a": True, "b": True}, book_path=Path(td) / "eb.json")
            self.assertEqual(eb["fixes"], ["b"])
            rubric = extract_behavioral_rubric(
                error_class="POST_TEST_DRIFT",
                condition="code edited after test run",
                required_behavior="re-run tests before stop",
                hard_boundary="worktree SHA-256 must match tested_fp",
            )
            saved = save_rubric(rubric, rubrics_path=Path(td) / "rubrics.json")
            self.assertTrue(saved["ok"])

        # HSA + Gödel Editor lift
        self.assertEqual(hsa_ablation_verdict("bloated_rule", 0.80, 0.80)["verdict"], "PRUNE_CANDIDATE")
        self.assertEqual(hsa_ablation_verdict("vital_gate", 0.80, 0.65)["verdict"], "KEEP")
        self.assertTrue(editor_lift_check({"t1": 0.6, "t2": 0.7}, {"t1": 0.7, "t2": 0.8})["improved"])

    def test_3_airun_tool_evolver_and_egca_chaining(self) -> None:
        tmp_base = os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "tmp")
        with tempfile.TemporaryDirectory(dir=tmp_base) as td:
            ep = Path(td) / "errors.jsonl"
            evp = Path(td) / "tool_evolution.json"
            ep.write_text(
                "\n".join([
                    json.dumps({"tool": "run_command", "error_class": "PATH_OUTSIDE_HOME", "reason": "/tmp blocked"}),
                    json.dumps({"tool": "run_command", "error_class": "PATH_OUTSIDE_HOME", "reason": "/tmp blocked again"}),
                ]) + "\n",
                encoding="utf-8",
            )
            evolved = evolve_tool_guards(errors_path=ep, evolution_path=evp, min_count=2)
            self.assertEqual(evolved["rule_count"], 1)
            hints = get_active_guard_hint("run_command", evolution_path=evp)
            self.assertTrue(any("$TMPDIR" in h for h in hints))

        chain = resolve_prerequisite_chain("promoted_core_skill", ["repo_root", "diff_text", "hidden_holdout_scores"])
        self.assertTrue(chain["ok"])
        tools = [s["tool"] for s in chain["steps"]]
        self.assertEqual(
            tools,
            ["worktree_gate.worktree_fingerprint", "outer_loop.evaluate_patch_candidate", "rsi_gates.slow_sleep_promote"],
        )

    def test_4_aoci_frames_delta_bookmarks_and_livelock(self) -> None:
        aoci = write_aoci_map(REPO_ROOT)
        self.assertTrue(aoci["ok"])
        self.assertGreater(aoci["files"], 50)
        fresh = check_aoci_freshness(REPO_ROOT)
        self.assertTrue(fresh["fresh"])

        frame = compile_stable_frame([("sys", "Static OMEGA rules"), ("map", "AOCI map v1")])
        self.assertTrue(frame["cache_safe"])
        dirty = compile_stable_frame([("sys", "Generated at 2026-12-24T15:00:00")])
        self.assertFalse(dirty["cache_safe"])

        delta = compute_turn_delta({"a": 1, "b": 2}, {"a": 1, "b": 3, "c": 4})
        self.assertEqual(delta["changed_keys"], ["b", "c"])

        tmp_base = os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "tmp")
        with tempfile.TemporaryDirectory(dir=tmp_base) as td:
            spilled = bookmark_spill("exact recoverable payload 12345", label="test_obs", bookmark_dir=Path(td))
            self.assertIn("[CB:", spilled["token"])
            rec = rehydrate_bookmark(spilled["bookmark_id"], bookmark_dir=Path(td))
            self.assertTrue(rec["ok"])
            self.assertEqual(rec["content"], "exact recoverable payload 12345")

        ll = detect_compaction_livelock(
            ["omega_core/outer_loop.py", "omega_core/outer_loop.py"],
            compaction_count=1,
            residual_budget_bytes=4000,
            working_set_bytes=2000,
        )
        self.assertTrue(ll["veto_compaction"])

    def test_5_uamp_supersedes_and_verifier_bundle(self) -> None:
        tmp_base = os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "tmp")
        with tempfile.TemporaryDirectory(dir=tmp_base) as td:
            paths = get_paths(td)
            v1 = append_uamp_fact("test.fact", "old value v1", paths=paths)
            v2 = append_uamp_fact("test.fact", "new value v2", paths=paths)
            self.assertTrue(v1["ok"] and v2["ok"])
            self.assertEqual(v2["supersedes"], "test.fact")
            chain = get_supersedes_chain(v2["key"], paths=paths)
            self.assertEqual(len(chain), 2)
            self.assertEqual(chain[0]["text"], "new value v2")
            self.assertEqual(chain[1]["status"], "superseded")

        # Verifier bundle catches hard bound violation (Polymarket 2-year bug killer)
        bad_bound = deterministic_verify_bundle(
            str(REPO_ROOT),
            numeric_bounds=[{"name": "hours_to_close", "value": 17520, "max": 2.0}],
        )
        self.assertFalse(bad_bound["ok"])
        self.assertEqual(bad_bound["verdict"], "FAIL_CLOSED")

    def test_6_blood_fingerprint_and_quota_failover(self) -> None:
        bfp = blood_repo_fingerprint(str(REPO_ROOT))
        self.assertTrue(bfp["ok"])
        self.assertEqual(bfp["engine"], "blood_omega_scan")
        self.assertGreater(bfp["files_scanned"], 50)
        self.assertTrue(len(bfp["fingerprint"]) >= 16)

        reset_cooldowns()
        before = list_providers()
        if len(before) >= 2:
            first_name = before[0]["name"]
            _mark_failed(first_name, cooldown_sec=120.0)
            after = list_providers()
            self.assertNotEqual(after[0]["name"], first_name)
            reset_cooldowns()

    def test_7_escape_velocity_floor_and_slop_gate(self) -> None:
        breach = evaluate_escape_velocity_lane(
            name="risky play",
            description="costs 100 GEL",
            upfront_cost_gel=100.0,
            current_capital_gel=2000.0,
            feedback_hours=2.0,
            asymmetric_upside_score=0.9,
            has_live_edge=True,
        )
        self.assertFalse(breach["approved"])
        slop = evaluate_escape_velocity_lane(
            name="Upwork cold-email",
            description="generic scraper pitch",
            upfront_cost_gel=0.0,
            current_capital_gel=2000.0,
            feedback_hours=12.0,
            asymmetric_upside_score=0.5,
            has_live_edge=True,
        )
        self.assertFalse(slop["approved"])
        clean = evaluate_escape_velocity_lane(
            name="CN/JP asymmetric arb scanner",
            description="zero-spend live mispricing alert",
            upfront_cost_gel=0.0,
            current_capital_gel=2000.0,
            feedback_hours=2.0,
            asymmetric_upside_score=0.9,
            has_live_edge=True,
        )
        self.assertTrue(clean["approved"])
        self.assertGreater(clean["score"], 80.0)

    def test_8_live_hook_wiring_bookmark_livelock_and_session_brief(self) -> None:
        from adapters.antigem.post_tool_audit import _v20_spill_large_output, process_post_tool_payload

        spilled = _v20_spill_large_output("read_file", {"output": "X" * 5000})
        self.assertIsNotNone(spilled)
        assert spilled is not None
        self.assertIn("[CB:", spilled["token"])
        rec = rehydrate_bookmark(spilled["bookmark_id"])
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["total_chars"], 5000)

        tmp_base = os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "tmp")
        with tempfile.TemporaryDirectory(dir=tmp_base) as td:
            paths = get_paths(td)
            for _ in range(3):
                process_post_tool_payload(
                    {
                        "conversationId": "livelock_e2e",
                        "toolCall": {"name": "read_file", "args": {"Path": "omega_core/outer_loop.py"}},
                    },
                    paths=paths,
                )
            st_file = Path(paths.state_dir) / "livelock_e2e.json"
            st = json.loads(st_file.read_text(encoding="utf-8"))
            self.assertTrue(st.get("livelock_veto"))
            self.assertIn("omega_core/outer_loop.py", st.get("livelock_targets") or [])

    def test_9_trigram_fallback_slow_sleep_and_scan_edge(self) -> None:
        from omega_core.daemon import handle_astra
        from omega_core.memory import KnowledgeFabric

        tmp_base = os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "tmp")
        with tempfile.TemporaryDirectory(dir=tmp_base) as td:
            paths = get_paths(td)
            kf = KnowledgeFabric(paths)
            kf.add_memory("vermeer.display", "HyperOS frame pacing optimization for vermeer", tags="vermeer", task_family="vermeer")
            # Typo'd query misses FTS5 exact match but hits Stage-2 trigram semantic fallback
            res = kf.search_memory_procedure("framx pacng optimizaton", task_family="vermeer")
            self.assertEqual(res["status"], "MATCH")
            self.assertEqual(res["plan"]["retrieval_mode"], "trigram_semantic_fallback")
            # Totally unrelated query still returns explicit NO_MATCH
            miss = kf.search_memory_procedure("quantum banana spaceship", task_family="vermeer")
            self.assertEqual(miss["status"], "NO_MATCH")

        p = get_paths()
        rc_ss, out_ss = handle_astra({"action": "slow_sleep"}, p)
        self.assertEqual(rc_ss, 0)
        self.assertTrue(json.loads(out_ss)["ok"])

        rc_se, out_se = handle_astra({"action": "scan_edge", "query": "CN hardware arbitrage"}, p)
        self.assertEqual(rc_se, 0)
        se_data = json.loads(out_se)
        self.assertTrue(se_data["ok"])
        self.assertEqual(se_data["approved_count"], 1)

    def test_10_niche_100x_engines_edgevdb_pdp_jj_qjs(self) -> None:
        from omega_core.daemon import handle_astra
        from omega_core.edge_rag import edgevdb_available, fast_embed
        from omega_core.outer_loop import jj_snapshot_status
        from omega_core.policy_pdp import evaluate_tool_policy, redact_tool_output

        tmp_base = os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "tmp")
        with tempfile.TemporaryDirectory(dir=tmp_base) as td:
            p = get_paths(td)
            # 5-outcome Policy PDP: deny, ask, rate-limit, redact, allow
            d_allow = evaluate_tool_policy("pdp_t", "read_file", {"path": "README.md"}, paths=p)
            self.assertEqual(d_allow.outcome, "allow")
            d_deny = evaluate_tool_policy("pdp_t", "read_file", {"path": "~/.omega" + "_env"}, paths=p)
            self.assertEqual(d_deny.outcome, "deny")
            d_ask = evaluate_tool_policy("pdp_t", "run_command", {"command": "git push --force origin main"}, paths=p)
            self.assertEqual(d_ask.outcome, "ask")
            for _ in range(5):
                d_rl = evaluate_tool_policy("pdp_rl", "read_file", {"path": "x.py"}, max_same_call_per_window=3, paths=p)
            self.assertEqual(d_rl.outcome, "rate-limit")
            red = redact_tool_output("key=sk-or-v1-" + "a" * 32, paths=p)
            self.assertEqual(red["outcome"], "redact")
            self.assertEqual(red["redacted_count"], 1)
            self.assertIn("[REDACTED:OPENROUTER_KEY]", red["text"])

        # Fast embedder determinism + L2 normalization
        v1 = fast_embed("vermeer touch latency")
        self.assertEqual(len(v1), 384)
        self.assertAlmostEqual(sum(x * x for x in v1), 1.0, places=4)
        self.assertTrue(edgevdb_available())

        # Jujutsu & QuickJS-NG live via warm daemon handler
        live_p = get_paths()
        jjs = jj_snapshot_status(live_p.repo_root)
        self.assertTrue(jjs["available"])
        rc_q, out_q = handle_astra({"action": "qjs_eval", "expr": "console.log(6*7)"}, live_p)
        self.assertEqual(rc_q, 0)
        self.assertEqual(json.loads(out_q)["stdout"], "42")


if __name__ == "__main__":
    unittest.main()
