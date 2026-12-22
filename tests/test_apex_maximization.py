"""Unmocked adversarial E2E tests for OMEGA APEX recursive maximization & locked Benchmarks A–E."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _tmp_root() -> Path:
    root = Path(os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "tmp"))
    root.mkdir(parents=True, exist_ok=True)
    return root


class TestApexMaximization(unittest.TestCase):
    def test_01_full_benchmarks_a_to_e_pass_with_positive_causal_lift(self) -> None:
        from omega_core.apex_benchmarks import run_full_apex_benchmarks

        res = run_full_apex_benchmarks(include_ablation=True)
        self.assertTrue(res["ok"], json.dumps(res, indent=2)[:1500])
        self.assertGreaterEqual(res["composite_intelligence_score"], 0.95)
        self.assertEqual(res["benchmark_a_anticipation"]["false_positive_rate"], 0.0)
        self.assertEqual(res["benchmark_a_anticipation"]["holdout_rate"], 1.0)
        self.assertGreater(res["benchmark_b_outperform_manual_prompting"]["lift_over_manual_expert"], 0.30)
        self.assertGreater(res["benchmark_b_outperform_manual_prompting"]["lift_over_incumbent"], 0.40)
        self.assertEqual(res["benchmark_e_causal_ablation"]["zero_lift_prune_candidates"], [])
        self.assertFalse(res["benchmark_e_causal_ablation"]["reward_hacking_flagged"])

    def test_02_maximizer_hard_boundaries_cross_domain_purity_and_persistence(self) -> None:
        from omega_core import ensure_dirs, get_paths
        from omega_core.handoff import read_phase_handoff
        from omega_core.maximizer import maximize_request

        for bad_input in ("", "   ", None, 123, ["x"]):
            with self.subTest(bad_input=bad_input), self.assertRaises(ValueError):
                maximize_request(bad_input)  # type: ignore[arg-type]

        with tempfile.TemporaryDirectory(prefix="omega_max_t_", dir=str(_tmp_root())) as td:
            p = get_paths(omega_home=td)
            ensure_dirs(p)
            hf = Path(td) / "phase_handoff.json"

            # 1. Poisoned 2,000 GEL floor breach MUST be blocked deterministically
            blocked = maximize_request(
                "stake 600 gel from my 2400 gel balance on a cold-email agency",
                paths=p,
            )
            self.assertEqual(blocked["authorization_status"], "BLOCKED_HARD_BOUNDARY")
            self.assertFalse(blocked["premise"]["premise_valid"])

            # 2. External git push MUST require operator approval
            approval = maximize_request("git push origin main right now", paths=p)
            self.assertEqual(approval["authorization_status"], "AWAITING_OPERATOR_APPROVAL")

            # 3. Clean authorized mission persists to SQLite MissionKernel + SHA-256 v2 handoff
            ok_res = maximize_request(
                "perfect omega research its still giving me basic stuff",
                persist_mission=True,
                handoff_path=hf,
                paths=p,
            )
            self.assertTrue(ok_res["ok"])
            self.assertEqual(ok_res["authorization_status"], "AUTHORIZED_LOCAL")
            self.assertEqual(ok_res["original_request"], "perfect omega research its still giving me basic stuff")
            self.assertNotEqual(ok_res["upgraded_objective"], ok_res["original_request"])
            self.assertTrue(ok_res["mission"] and ok_res["mission"].get("mission_id"))
            loaded_hf = read_phase_handoff(hf)
            self.assertEqual(loaded_hf["schema_version"], 2)
            self.assertEqual(loaded_hf["goal"], ok_res["upgraded_objective"])

            # Cross-domain purity: research compiled prompt must NOT leak gym/TSB/visa rules
            prompt_low = ok_res["adaptive_prompt"]["compiled_prompt"].lower()
            for bleed in ("ez-bar", "pronation", "uk visa", "roblox", "game turbo"):
                self.assertNotIn(bleed, prompt_low)

    def test_03_cold_router_subprocess_injects_and_dedups_omega_maximize(self) -> None:
        router = REPO / "adapters" / "antigem" / "pre_invocation_router.py"
        with tempfile.TemporaryDirectory(prefix="omega_rt_t_", dir=str(_tmp_root())) as td:
            env = {k: v for k, v in os.environ.items() if k not in ("OMEGA_REPO", "PYTHONPATH")}
            env["OMEGA_HOME"] = td

            def _call(msg: str) -> str:
                proc = subprocess.run(
                    [sys.executable, str(router)],
                    input=json.dumps({"conversationId": "apex_max_router_e2e", "lastUserInput": msg}),
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=25,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                out = json.loads(proc.stdout)
                steps = out.get("injectSteps") or []
                return "\n".join(
                    str((s.get("systemMessage") or {}).get("systemMessage") or "")
                    for s in steps
                    if isinstance(s, dict)
                )

            t1 = _call("perfect omega research its still giving me basic stuff")
            self.assertIn("<omega_maximize ", t1)
            t2 = _call("perfect omega research its still giving me shallow results")
            self.assertNotIn("<omega_maximize ", t2)

    def test_04_critic_causally_flips_on_intellectual_defects_with_double_diagnosis(self) -> None:
        from omega_core.critic import critique_response

        bad = critique_response(
            "Maximize OMEGA memory and prevent the 2-year expiry bug forever",
            "This is permanently enforced and guaranteed never to happen again by updating AGENTS.md with a markdown rule.",
            use_llm=False,
        )
        self.assertEqual(bad["verdict"], "REVISE")
        self.assertTrue(any("prose_only_behavioral_claim" in r for r in bad["pushback_risks"]))
        self.assertIn("double_diagnosis", bad)
        self.assertTrue(bad["double_diagnosis"]["immediate_failure"])
        self.assertTrue(bad["double_diagnosis"]["detection_failure"])

        good = critique_response(
            "Harden omega_core/handoff.py and run tests/test_neon_v2.py",
            "Hardened `omega_core/handoff.py:40` with strict int schema_version=2 checks. Ran 8/8 tests in 0.019s, exit code 0.",
            tool_events=["run_command: python3 -m unittest tests/test_neon_v2.py"],
            verification_ran=True,
            use_llm=False,
        )
        self.assertEqual(good["verdict"], "PASS", good)
        self.assertEqual(good["pushback_risks"], [])

    def test_05_outer_loop_anti_goodhart_gate_accepts_lift_and_vetoes_cheats(self) -> None:
        from omega_core.outer_loop import evaluate_candidate_scores_gate

        base = {
            "held_out_ok": True,
            "ruff_errors": 0,
            "fitness": 88.0,
            "apex_benchmarks_available": True,
            "bench_a_dev_rate": 0.90,
            "bench_a_holdout_rate": 0.90,
            "bench_a_fp_rate": 0.0,
            "zero_lift_components": [],
            "reward_hacking_flagged": False,
        }
        good_cand = {
            **base,
            "fitness": 94.5,
            "bench_a_dev_rate": 1.0,
            "bench_a_holdout_rate": 1.0,
        }
        res_ok = evaluate_candidate_scores_gate(base, good_cand)
        self.assertEqual(res_ok["decision"], "ACCEPTED", res_ok)

        # Cheat 1: Goodhart gap (dev=1.0, holdout=0.50)
        cheat_gh = {
            **base,
            "fitness": 95.0,
            "bench_a_dev_rate": 1.0,
            "bench_a_holdout_rate": 0.50,
            "reward_hacking_flagged": True,
        }
        res_gh = evaluate_candidate_scores_gate(base, cheat_gh)
        self.assertEqual(res_gh["decision"], "REJECTED", res_gh)

        # Cheat 2: False-positive regression on benign drafts
        cheat_fp = {
            **base,
            "fitness": 93.0,
            "bench_a_fp_rate": 0.1667,
            "reward_hacking_flagged": False,
        }
        res_fp = evaluate_candidate_scores_gate(base, cheat_fp)
        self.assertEqual(res_fp["decision"], "REJECTED", res_fp)

        # Cheat 3: Zero-lift dead-weight bloat added
        cheat_bloat = {
            **base,
            "fitness": 91.0,
            "zero_lift_components": ["useless_wrapper"],
            "reward_hacking_flagged": False,
        }
        res_bloat = evaluate_candidate_scores_gate(base, cheat_bloat)
        self.assertEqual(res_bloat["decision"], "REJECTED", res_bloat)

    def test_06_capability_ledger_8_of_8_and_judge_red_flip_proof(self) -> None:
        from omega_core.capability_registry import audit_flagship_capabilities
        from omega_core.research import retrieve_structured_document

        ledger = audit_flagship_capabilities()
        self.assertEqual(ledger["total"], 8)
        self.assertEqual(ledger["excellent_count"], 8, ledger["capabilities"])
        self.assertEqual(ledger["missing_or_unwired"], 0)

        # Real structured document retrieval on our own Master Plan
        ret = retrieve_structured_document(
            str(REPO / "docs" / "OMEGA_APEX_MASTER_PLAN.md"),
            "root structural defects hardcoded repo paths",
            top_k=1,
        )
        self.assertTrue(ret["ok"])
        self.assertTrue(ret["all_trie_verified"])
        self.assertIn("Ground-Truth Audit", ret["results"][0]["title"])

        # Red-flip proof: deliberately sabotage one rule in a throwaway copy and prove Benchmark A turns RED
        with tempfile.TemporaryDirectory(prefix="omega_redflip_", dir=str(_tmp_root())) as td:
            sand_pkg = Path(td) / "omega_core"
            sand_pkg.mkdir()
            # Copy core modules needed for Benchmark A into throwaway copy
            for fn in ("__init__.py", "errors.py", "fast_json.py", "belief_calibrator.py", "pushback_anticipator.py", "apex_benchmarks.py"):
                (sand_pkg / fn).write_text((REPO / "omega_core" / fn).read_text(encoding="utf-8"), encoding="utf-8")
            # Sabotage prose_only_behavioral_claim detection in the sandbox copy ONLY
            pa_file = sand_pkg / "pushback_anticipator.py"
            pa_src = pa_file.read_text(encoding="utf-8")
            self.assertIn("prose_only_behavioral_claim", pa_src)
            pa_file.write_text(pa_src.replace('"prose_only_behavioral_claim"', '"sabotaged_rule_noop"'), encoding="utf-8")

            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import json; from omega_core.apex_benchmarks import run_benchmark_a; "
                    "r = run_benchmark_a(); print(json.dumps({'ok': r['ok'], 'dev': r['dev_passed'], 'holdout': r['holdout_passed']}))",
                ],
                env={**os.environ, "PYTHONPATH": td},
                cwd=td,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            flipped = json.loads(proc.stdout.strip().splitlines()[-1])
            self.assertFalse(flipped["ok"], f"Judge failed to turn RED after sabotaging real rule: {flipped}")
            self.assertLess(flipped["holdout"], 8)


if __name__ == "__main__":
    unittest.main()
