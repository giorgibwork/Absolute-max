"""Unit tests for OMEGA APEX v15.0 — Extreme Non-Consensus v2, Radical Subtraction & Zero-Friction Hooks."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from adapters.antigem.post_tool_audit import TEST_EXEC_RX
from adapters.antigem.stop_verify import _BG_TEST_PASS_RX
from omega_core import get_paths
from omega_core.attention_heads import route_attention_heads
from omega_core.non_consensus_v2 import (
    _NC_MODEL_CASCADE,
    _decision_confidence,
    auto_capture_pushback,
    decompose_move37_axes,
    list_negative_constraints,
    match_negative_constraints,
    prosecute_consensus_slop,
    record_negative_constraint,
    verbalized_sample_candidates,
)
from omega_core.tool_manifest import get_live_tool_manifest


class TestOmegaV15Singularity(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or tempfile.gettempdir())
        self._old_home = os.environ.get("OMEGA_HOME")
        os.environ["OMEGA_HOME"] = self._tmp.name
        self.paths = get_paths()

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("OMEGA_HOME", None)
        else:
            os.environ["OMEGA_HOME"] = self._old_home
        self._tmp.cleanup()

    def test_glued_slash_voice_note_routes_full_stack(self) -> None:
        r = route_attention_heads("/goal/boostVoice Note (1:06)", tier="standard")
        self.assertTrue(r["active"])
        self.assertEqual(r["route"], "full_stack")
        self.assertIn("omega nc", r["directive"])

    def test_radical_subtraction_manifest_is_compact(self) -> None:
        m = get_live_tool_manifest(self.paths, force=True)
        self.assertIn("<omega_tools", m)
        self.assertIn("CORE WEAPONS", m)
        self.assertIn("nc", m)
        self.assertLess(len(m), 950, f"Manifest too bloated: {len(m)} bytes")

    def test_parallel_test_runner_recognized_by_hooks(self) -> None:
        self.assertIsNotNone(TEST_EXEC_RX.search("cd ~/projects/Absolute-max && python3 tools/run_tests_parallel.py"))
        self.assertIsNotNone(_BG_TEST_PASS_RX.search("PARALLEL TESTS OK: 39/39 modules passed in 15.2s"))

    def test_negative_constraints_auto_capture_and_match(self) -> None:
        cap = auto_capture_pushback("none of this Upwork freelance advice is going to work for my GEL goal", paths=self.paths)
        self.assertIsNotNone(cap)
        self.assertEqual(cap["entry"]["domain"], "cashflow")
        self.assertEqual(len(list_negative_constraints(paths=self.paths)), 1)

        record_negative_constraint("vermeer", "MIUI speed_mode", "User vetoed consensus toggle", paths=self.paths)
        hits = match_negative_constraints("optimize my vermeer phone speed_mode", paths=self.paths)
        self.assertTrue(any("speed_mode" in h["banned"] for h in hits), hits)

    def test_move37_4_axis_decomposition_offline(self) -> None:
        dec = decompose_move37_axes("turn 2000 GEL into 10000 GEL in 60 days from Georgia", use_llm=False)
        self.assertGreaterEqual(len(dec["banned_consensus"]), 3)
        self.assertEqual(len(dec["axes"]), 4)
        self.assertTrue(dec["native_zh"])
        self.assertTrue(dec["native_ru"])

    def test_verbalized_sampling_offline_deterministic(self) -> None:
        goal = "turn 2000 GEL into 10000 GEL in 60 days from Georgia"
        r = verbalized_sample_candidates(goal, k=5, use_llm=False)
        self.assertTrue(r["ok"])
        self.assertEqual(r["source"], "offline_deterministic_fallback")
        self.assertEqual(r["goal"], goal)
        self.assertEqual(r["decision_output_tokens"], 0)
        cands = r["candidates"]
        self.assertEqual(len(cands), 5)
        priors = [c["prior_p"] for c in cands]
        self.assertAlmostEqual(priors[0], 0.55, places=3)
        self.assertEqual(priors, sorted(priors, reverse=True))
        self.assertLess(priors[-1], 0.15)
        for c in cands:
            for field in ("id", "label", "prior_p", "mechanism", "falsifier"):
                self.assertIn(field, c)
            self.assertTrue(c["label"])
            self.assertTrue(c["mechanism"])
            self.assertTrue(c["falsifier"])
        winner = r["alien_space_winner"]
        self.assertLessEqual(winner["prior_p"], 0.15)
        self.assertIn(winner["id"], [c["id"] for c in cands])
        # OMEGA_HOME is set by setUp, so even use_llm=True must stay offline/deterministic.
        r2 = verbalized_sample_candidates(goal, k=5, use_llm=True)
        self.assertEqual(r2["source"], "offline_deterministic_fallback")
        self.assertEqual(r2["candidates"], cands)
        self.assertEqual(r2["alien_space_winner"], winner)

    def test_verbalized_sampling_mocked_decision1_path(self) -> None:
        live_payload = {
            "candidates": [
                {"id": 1, "label": "Consensus playbook", "prior_p": 0.55, "mechanism": "mainstream route", "falsifier": "baseline stalls in 48h"},
                {"id": 2, "label": "Tune harder", "prior_p": 0.35, "mechanism": "10% optimization", "falsifier": "metric gap stays in 48h"},
                {"id": 3, "label": "Contract dissolution", "prior_p": 0.22, "mechanism": "delete bottleneck step", "falsifier": "dependency blocks removal"},
                {"id": 4, "label": "Substrate subsidy", "prior_p": 0.12, "mechanism": "free primary grant substrate", "falsifier": "ineligible on primary check"},
                {"id": 5, "label": "Alien arbitrage", "prior_p": 0.08, "mechanism": "low-competition niche", "falsifier": "niche already saturated"},
            ]
        }
        seen_kwargs: dict = {}

        def fake_decide(input_text, questions, **kwargs):
            seen_kwargs.update(kwargs)
            answers = {}
            for qk in questions:
                if qk == "c3_leverage":
                    conf = 0.95
                elif qk == "c3_falsifiable":
                    conf = 0.90
                else:
                    conf = 0.40
                answers[qk] = {"confidence": conf}
            return {"ok": True, "answers": answers}

        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.non_consensus_v2._call_free_gemini", return_value=json.dumps(live_payload)) as mock_llm, patch(
                "omega_core.non_consensus_v2.decide", side_effect=fake_decide
            ) as mock_decide:
                r = verbalized_sample_candidates("grow revenue from Georgia", k=5, use_llm=True)
        self.assertTrue(mock_llm.called)
        self.assertTrue(mock_decide.called)
        self.assertEqual(seen_kwargs.get("cache_ttl"), 1800)
        # Alien Space v3 upgraded verbalized sampling to Decision-2.
        self.assertEqual(seen_kwargs.get("model"), "models/gemini-decision-2")
        self.assertTrue(r["ok"])
        self.assertEqual(r["source"], "live_verbalized_sampling")
        self.assertEqual(r["decision_output_tokens"], 0)
        self.assertEqual(len(r["candidates"]), 5)
        # Highest-EV tail candidate (prior_p<=0.15) is id 4 (c3: 0.95*0.90).
        self.assertEqual(r["alien_space_winner"]["id"], 4)
        self.assertLessEqual(r["alien_space_winner"]["prior_p"], 0.15)
        self.assertEqual(r["candidates"][3]["leverage"], 0.95)
        self.assertGreater(r["candidates"][3]["ev"], r["candidates"][4]["ev"])

    def test_verbalized_sampling_offline_fallback_when_llm_fails(self) -> None:
        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.non_consensus_v2._call_free_gemini", return_value=""):
                r = verbalized_sample_candidates("grow revenue from Georgia", k=3, use_llm=True)
        self.assertTrue(r["ok"])
        self.assertEqual(r["source"], "offline_deterministic_fallback")
        self.assertEqual(len(r["candidates"]), 3)
        self.assertIn("alien_space_winner", r)

    def _fake_decide_returning(self, scores: dict[str, float]):
        def _fake(input_text, questions, **kwargs):
            self._decide_kwargs = kwargs
            self._decide_questions = questions
            return {"ok": True, "answers": {k: {"confidence": v} for k, v in scores.items()}}
        return _fake

    def test_prosecute_decision1_veto_slop_and_broken_math_and_evasive(self) -> None:
        draft = (
            "Here is the plan: follow best practices, build a portfolio, apply on Upwork, "
            "network generically, and make a checklist. It depends on your goals. "
            "Launch in 30 days growing 2000 GEL into 10000 GEL guaranteed with zero risk. " * 2
        )
        self.assertGreaterEqual(len(draft.strip()), 120)
        cases = [
            (
                {"q_slop": 0.90, "q_unverified": 0.10, "q_evasive": 0.10, "q_alien": 0.20},
                "VETO", "AVERAGE_CHATGPT_SLOP",
            ),
            (
                {"q_slop": 0.10, "q_unverified": 0.90, "q_evasive": 0.10, "q_alien": 0.80},
                "VETO", "BROKEN_MATH",
            ),
            (
                {"q_slop": 0.10, "q_unverified": 0.10, "q_evasive": 0.85, "q_alien": 0.80},
                "VETO", "EVASIVE_OR_BLOAT",
            ),
        ]
        for scores, verdict, code in cases:
            with self.subTest(code=code), patch.dict(os.environ):
                os.environ.pop("OMEGA_HOME", None)
                with patch("omega_core.non_consensus_v2.decide", side_effect=self._fake_decide_returning(scores)), patch(
                    "omega_core.non_consensus_v2._call_free_gemini"
                ) as mock_llm:
                    r = prosecute_consensus_slop("grow my income", draft, timeout_s=6)
                mock_llm.assert_not_called()  # Decision-1 is PRIMARY; Gemini only if decide ok=False
                self.assertTrue(r["ok"])
                self.assertEqual(r["verdict"], verdict)
                self.assertEqual(r["code"], code)
                self.assertEqual(r["mode"], "gemini_decision_1")
                self.assertEqual(r["output_tokens"], 0)
                self.assertEqual(r["scores"]["q_slop"], scores["q_slop"])
                self.assertTrue(r["reason"])
                self.assertEqual(self._decide_kwargs.get("cache_ttl"), 1800)
                self.assertEqual(self._decide_kwargs.get("model"), "gemini-decision-1")
                self.assertEqual(set(self._decide_questions), {"q_slop", "q_unverified", "q_evasive", "q_alien"})

    def test_prosecute_decision1_pass_and_short_threshold_120(self) -> None:
        alien_draft = (
            "Delete the interview step: ship a funded prototype to a non-dilutive regional "
            "foundation instagrants program, verify eligibility on the primary API, and "
            "falsify in 48h by checking sponsor sub-track registrant counts before writing code. "
        )
        self.assertGreaterEqual(len(alien_draft.strip()), 120)
        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch(
                "omega_core.non_consensus_v2.decide",
                side_effect=self._fake_decide_returning(
                    {"q_slop": 0.10, "q_unverified": 0.10, "q_evasive": 0.10, "q_alien": 0.90}
                ),
            ):
                r = prosecute_consensus_slop("grow my income", alien_draft)
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(r["code"], "OK")
        self.assertEqual(r["mode"], "gemini_decision_1")
        self.assertEqual(r["output_tokens"], 0)
        self.assertEqual(r["scores"]["q_alien"], 0.90)

        # 150-char draft (120 <= len < 200) must NOT skip anymore: threshold lowered to 120.
        mid_draft = ("concrete falsifiable lever with measured primary evidence " * 3)[:150].strip()
        self.assertGreaterEqual(len(mid_draft), 120)
        self.assertLess(len(mid_draft), 200)
        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch(
                "omega_core.non_consensus_v2.decide",
                side_effect=self._fake_decide_returning(
                    {"q_slop": 0.05, "q_unverified": 0.05, "q_evasive": 0.05, "q_alien": 0.85}
                ),
            ) as mock_decide:
                r2 = prosecute_consensus_slop("grow my income", mid_draft)
        self.assertTrue(mock_decide.called)
        self.assertEqual(r2["mode"], "gemini_decision_1")

        # Below 120 chars still skips without touching Decision-1.
        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.non_consensus_v2.decide") as mock_decide2:
                r3 = prosecute_consensus_slop("grow my income", "too short")
        mock_decide2.assert_not_called()
        self.assertEqual(r3["mode"], "skipped_short_or_test")
        self.assertEqual(r3["verdict"], "PASS")

    def test_decision_confidence_noul_before_confidence_polarity_regression(self) -> None:
        # Decision-1 noul: ``noul`` is YES-probability; ``confidence`` is
        # certainty in EITHER answer (max(p, 1-p)). Reading confidence first
        # inverted every obvious NO (p=0.011) into 0.989 YES.
        ans = {"noul": 0.011, "confidence": 0.989, "type": "noul"}
        self.assertAlmostEqual(_decision_confidence(ans), 0.011, places=3)
        self.assertNotAlmostEqual(_decision_confidence(ans), 0.989, places=3)
        # Confidence-only payloads (legacy fakes) still fall back cleanly.
        self.assertAlmostEqual(_decision_confidence({"confidence": 0.7}), 0.7, places=3)
        self.assertEqual(_NC_MODEL_CASCADE, ("gemini-3.5-flash-lite", "gemini-4-hydrogen"))

        answers = {
            "q_slop": {"noul": 0.96, "confidence": 0.96},
            "q_unverified": {"noul": 0.10, "confidence": 0.90},
            "q_evasive": {"noul": 0.15, "confidence": 0.85},
            "q_alien": {"noul": 0.02, "confidence": 0.98},
        }

        def fake_decide(input_text, questions, **kwargs):
            return {"ok": True, "answers": answers}

        draft = (
            "Here is the plan: follow best practices, build a portfolio, apply on Upwork, "
            "network generically, and make a checklist. It depends on your goals. "
            "Launch in 30 days growing 2000 GEL into 10000 GEL guaranteed with zero risk. " * 2
        )
        self.assertGreaterEqual(len(draft.strip()), 120)
        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch("omega_core.non_consensus_v2.decide", side_effect=fake_decide):
                r = prosecute_consensus_slop("grow my income", draft, timeout_s=6)
        self.assertEqual(r["verdict"], "VETO")
        self.assertEqual(r["code"], "AVERAGE_CHATGPT_SLOP")
        self.assertEqual(
            r["scores"],
            {"q_slop": 0.96, "q_unverified": 0.10, "q_evasive": 0.15, "q_alien": 0.02},
        )


if __name__ == "__main__":
    unittest.main()
