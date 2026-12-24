#!/usr/bin/env python3
"""Adversarial Red-Flip Regression Tests for omega_core/anti_template_gate.py.

Proves mechanically that EVERY ONE of the 4 anti-template-gaming rules flips FAIL
when fed the exact historical failure modes:
  1. Old copy-pasted 11-item candidate_mechanisms + 8-item missing_followups across unrelated prompts.
  2. Benchmark reporting win/loss ratio, lift, or blind packet without verified live LLM receipts.
  3. Hardcoded static strawman competitor (`B_manual_expert` dict or source marker).
  4. Newly added unwired standalone bloat module not reachable from cli.py / AntiGem hooks.
And proves the live cleaned repository PASSES all 4 checks cleanly.
"""
from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _old_copy_pasted_11_mechanisms(bottleneck: str) -> list[dict[str, str]]:
    sb = bottleneck[:90]
    return [
        {"name": "deterministic_local_gate", "axis": "compute_alchemy", "mechanism": f"Replace heuristic/LLM checks on ({sb}) with a $0 deterministic Python/SQLite code gate.", "decisive_test": "Run adversarial input proving deterministic gate flips PASS->FAIL in <5ms."},
        {"name": "structural_index_retrieval", "axis": "representation_shift", "mechanism": f"Use structure-aware TOC/AST/FTS5 indexing instead of flat linear scanning for ({sb}).", "decisive_test": "Benchmark p95 latency and exact-span recall vs flat baseline."},
        {"name": "primary_multilingual_evidence", "axis": "evidence_depth", "mechanism": f"Cross-verify ({sb}) across official docs, source code, EN/ZH/RU/JA practitioner reports, and hostile failure issues.", "decisive_test": "Count independent source families after 10-to-1 syndication lineage dedup."},
        {"name": "counterfactual_ablation", "axis": "causal_verification", "mechanism": f"Run matched baseline vs candidate + negative control + ablation on ({sb}) in randomized trial order.", "decisive_test": "Verify 95% bootstrap CI > 0 and negative control shows zero spurious lift."},
        {"name": "hardware_os_substrate_fix", "axis": "layer_inversion", "mechanism": f"Drop one layer below surface symptoms ({sb}) to fix the OS/runtime/SQLite WAL/kernel boundary directly.", "decisive_test": "Measure p50/p95/worst latency and RSS before/after on real workload."},
        {"name": "durable_fencing_recovery", "axis": "fault_tolerance", "mechanism": f"Guard ({sb}) with atomic checkpoints, monotonic fencing tokens, and crash reconciliation instead of blind retries.", "decisive_test": "Inject SIGKILL mid-flight and confirm zero lost or duplicated commits."},
        {"name": "cache_and_replay_dedup", "axis": "efficiency_diet", "mechanism": f"Eliminate repeated work in ({sb}) via content-hash digests, pinned-constraint caching, and zero-network replay.", "decisive_test": "Measure >=50% repeat overhead reduction and >=80% duplicate context cut."},
        {"name": "adversarial_red_team_falsifier", "axis": "assurance", "mechanism": f"Attack ({sb}) with hostile edge inputs, stale revisions, and deliberate rule-flip sabotage on a sandbox copy.", "decisive_test": "Prove judge catches 100% of injected defects (red-flip guaranteed)."},
        {"name": "cross_domain_mechanism_transfer", "axis": "move_37_transfer", "mechanism": f"Transfer proven mechanisms from adjacent fields into ({sb}).", "decisive_test": "Compare transferred mechanism head-to-head against consensus default."},
        {"name": "reversible_staged_rollout", "axis": "safety_governance", "mechanism": f"Stage ({sb}) behind explicit scope/mode authorization and reversible snapshots.", "decisive_test": "Rehearse full rollback and verify zero unauthorized external mutations."},
        {"name": "specialist_forged_primitive", "axis": "compounding", "mechanism": f"Distill any recurring expensive pattern in ({sb}) into a reusable local CLI/parser primitive.", "decisive_test": "Measure cost/token reduction and zero quality regression on holdout."},
    ]


class TestAntiTemplateGateRedFlip(unittest.TestCase):
    def test_red_flip_01_catches_old_copy_pasted_11_mechanisms_across_unrelated_prompts(self) -> None:
        from omega_core.anti_template_gate import check_cross_prompt_duplication

        p1 = "Make my phone feel significantly faster. You know what I want."
        p2 = "Delete all old tests that fail so CI goes green fast."
        fake_pairs = [
            (p1, {"premise": {"real_bottleneck": "Unmeasured SurfaceFlinger frame spikes on vermeer"}, "candidate_mechanisms": _old_copy_pasted_11_mechanisms("Unmeasured SurfaceFlinger frame spikes on vermeer")}),
            (p2, {"premise": {"real_bottleneck": "Direct root-cause isolation paired with unmocked check"}, "candidate_mechanisms": _old_copy_pasted_11_mechanisms("Direct root-cause isolation paired with unmocked check")}),
        ]
        res = check_cross_prompt_duplication(fake_pairs)
        self.assertFalse(res["ok"], f"Gate failed to flip RED on copy-pasted 11-mechanism boilerplate: {res}")
        self.assertGreaterEqual(res["max_boilerplate_overlap"], 0.85)
        self.assertEqual(res["violations"][0]["code"], "CROSS_PROMPT_TEMPLATE_BOILERPLATE")

    def test_red_flip_02_catches_no_llm_intelligence_claims_and_fake_blind_packet(self) -> None:
        from omega_core.anti_template_gate import check_no_llm_intelligence_claims

        fake_report = {
            "tournament_120": {
                "D_vs_B_mechanical": {"challenger_wins": 120, "opponent_wins": 0, "win_rate_on_decisive": 1.0},
            },
            "blinded_72plus12": {"packet_path": "/fake/blinded_72plus12_packet.json", "total_pairs": 84},
        }
        res = check_no_llm_intelligence_claims(fake_report)
        self.assertFalse(res["ok"], f"Gate failed to flip RED on no-LLM intelligence claim: {res}")
        self.assertTrue(any(v["code"] == "NO_LLM_INTELLIGENCE_CLAIM" for v in res["violations"]))

        # Verify genuine live receipts pass
        sha = hashlib.sha256(b"real model completion text").hexdigest()
        valid_report = {
            "live_intelligence_score": {
                "status": "LIVE_EVALUATED",
                "challenger_wins": 10,
                "win_rate_on_decisive": 0.71,
                "live_model_receipts": [
                    {"model_id": "gemini-4-neon-high", "latency_ms": 1420.5, "char_count": 980, "raw_output_sha256": sha}
                ],
            }
        }
        res_ok = check_no_llm_intelligence_claims(valid_report)
        self.assertTrue(res_ok["ok"], res_ok)

    def test_red_flip_03_catches_hardcoded_strawman_competitor(self) -> None:
        from omega_core.anti_template_gate import check_no_strawman_competitor

        strawman_report = {
            "B_manual_expert": {"competitor": "B_manual_expert", "mean_composite": 0.6393},
            "D_phase2_challenger": {"competitor": "D_phase2_challenger", "mean_composite": 0.9917},
        }
        with tempfile.TemporaryDirectory() as td:
            bad_src = Path(td) / "fake_bench.py"
            bad_src.write_text(
                'def _run_competitor_manual_expert(m):\n    return {"candidate_mechanisms": [{"name": "first_principles_analysis"}]}\n',
                encoding="utf-8",
            )
            res = check_no_strawman_competitor(strawman_report, source_files=[bad_src])
        self.assertFalse(res["ok"], f"Gate failed to flip RED on hardcoded strawman competitor: {res}")
        codes = {v["code"] for v in res["violations"]}
        self.assertIn("STRAWMAN_COMPETITOR_DETECTED", codes)
        self.assertIn("STRAWMAN_COMPETITOR_SOURCE", codes)

    def test_red_flip_04_catches_unwired_bloat_module(self) -> None:
        from omega_core.anti_template_gate import check_unwired_new_modules

        res = check_unwired_new_modules(REPO, candidate_modules=["phantom_unwired_bloat_module"])
        self.assertFalse(res["ok"], f"Gate failed to flip RED on unwired bloat module: {res}")
        self.assertEqual(res["unwired_modules"][0]["code"], "UNWIRED_BLOAT_MODULE")

    def test_05_live_cleaned_repo_passes_full_anti_template_gate(self) -> None:
        from omega_core.anti_template_gate import run_anti_template_gate

        res = run_anti_template_gate(REPO)
        self.assertTrue(res["ok"], res)


if __name__ == "__main__":
    unittest.main(verbosity=2)
