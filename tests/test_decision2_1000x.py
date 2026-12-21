"""Offline unit tests for the 1000x Decision-2 + Anti-Niceness Engine.

All Decision-2 calls are mocked (no network, no key): decide() default model +
404/429/503 fallback, the 12-axis anti-niceness judge, the 4-tier arbiter
(with the hard <=5% Neon quota override), batched context pruning,
best-of-n tournament, and the always-on wiring in goal_drive / research /
observational_memory / vibe_shield / router.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import pathlib
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from omega_core import decisions, goal_drive, research
from omega_core.router import OMEGA_1000X_BAR, _is_anchor_part, route_invocation
from tests._isolation import IsolatedOmegaTest

REPO = pathlib.Path(__file__).resolve().parent.parent
EXO = REPO / "exocortex"
AXES = decisions.ANTI_NICENESS_AXES


def _load_exo(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(f"exo_{name}", EXO / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeResp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        return self._body


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.invalid/decisions", code, "err", {}, io.BytesIO(b'{"error":"boom"}'))


class TestDecideDefaultAndFallback(IsolatedOmegaTest):
    def test_default_model_constants(self) -> None:
        self.assertEqual(decisions.DEFAULT_DECISION_MODEL, "models/gemini-decision-2")
        self.assertEqual(decisions.FALLBACK_DECISION_MODEL, "models/gemini-decision-1")
        self.assertEqual(decisions.DEFAULT_MODEL, "models/gemini-decision-2")

    def test_default_model_sent_and_no_fallback_on_success(self) -> None:
        sent_models: list[str] = []

        def fake_urlopen(req, timeout=None):
            sent_models.append(json.loads(req.data.decode("utf-8"))["model"])
            return _FakeResp(json.dumps({"answers": {"q": {"noul": 0.5}}, "usage": {}}).encode())

        with (
            patch.object(decisions, "_load_gemini_key", return_value="test-key"),
            patch.object(urllib.request, "urlopen", side_effect=fake_urlopen),
        ):
            res = decisions.decide("input", {"q": {"type": "noul", "instructions": "ok?"}}, cache_ttl=0)
        self.assertTrue(res["ok"], res)
        self.assertEqual(sent_models, ["models/gemini-decision-2"])
        self.assertEqual(res["model"], "models/gemini-decision-2")
        self.assertNotIn("fallback_from", res)

    def test_fallback_to_decision1_on_404_429_503(self) -> None:
        for code in (404, 429, 503):
            with self.subTest(code=code):
                sent_models: list[str] = []
                calls = {"n": 0}

                def fake_urlopen(req, timeout=None, _code=code, _sent=sent_models, _calls=calls):
                    _sent.append(json.loads(req.data.decode("utf-8"))["model"])
                    _calls["n"] += 1
                    if _calls["n"] == 1:
                        raise _http_error(_code)
                    return _FakeResp(json.dumps({"answers": {"q": {"noul": 0.7}}, "usage": {}}).encode())

                with (
                    patch.object(decisions, "_load_gemini_key", return_value="test-key"),
                    patch.object(urllib.request, "urlopen", side_effect=fake_urlopen),
                ):
                    res = decisions.decide("input", {"q": {"type": "noul", "instructions": "ok?"}}, cache_ttl=0)
                self.assertTrue(res["ok"], res)
                self.assertEqual(sent_models, ["models/gemini-decision-2", "models/gemini-decision-1"])
                self.assertEqual(res["model"], "models/gemini-decision-1")
                self.assertEqual(res["fallback_from"], "models/gemini-decision-2")
                self.assertEqual(res["answers"]["q"]["noul"], 0.7)

    def test_no_fallback_on_400(self) -> None:
        calls = {"n": 0}

        def fake_urlopen(req, timeout=None):
            calls["n"] += 1
            raise _http_error(400)

        with (
            patch.object(decisions, "_load_gemini_key", return_value="test-key"),
            patch.object(urllib.request, "urlopen", side_effect=fake_urlopen),
        ):
            res = decisions.decide("input", {"q": {"type": "noul", "instructions": "ok?"}}, cache_ttl=0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], 400)
        self.assertEqual(calls["n"], 1)
        self.assertNotIn("fallback_from", res)


class TestJudge1000xAntiNiceness(IsolatedOmegaTest):
    def _fake(self, overrides: dict[str, float], default: float = 0.9):
        seen: dict = {"calls": 0, "questions": None}

        def fake_decide(input_text, questions, **kwargs):
            seen["calls"] += 1
            seen["questions"] = questions
            return {"ok": True, "model": "models/gemini-decision-2",
                    "answers": {a: {"noul": overrides.get(a, default)} for a in questions}}

        return fake_decide, seen

    def test_twelve_axis_pass(self) -> None:
        fake, seen = self._fake({})
        with patch.object(decisions, "decide", fake):
            res = decisions.judge_1000x_anti_niceness("goal", "draft")
        self.assertTrue(res["ok"])
        self.assertFalse(res["skipped"])
        self.assertEqual(res["total_axes"], 12)
        self.assertEqual(res["passed_count"], 12)
        self.assertEqual(res["failed_axes"], [])
        self.assertEqual(set(res["scores"].keys()), set(AXES))
        self.assertIn(res["weakest_axis"], AXES)
        self.assertEqual(seen["calls"], 1)
        self.assertEqual(set(seen["questions"].keys()), set(AXES))

    def test_twelve_axis_fail_exact_failed_and_weakest(self) -> None:
        fake, seen = self._fake({"anti_sycophancy_pushback": 0.40, "falsifier_present": 0.50})
        with patch.object(decisions, "decide", fake):
            res = decisions.judge_1000x_anti_niceness("goal", "draft", threshold=0.72)
        self.assertFalse(res["ok"])
        self.assertTrue(res["api_ok"])
        self.assertFalse(res["passed"])
        self.assertEqual(res["failed_axes"], ["anti_sycophancy_pushback", "falsifier_present"])
        self.assertEqual(res["weakest_axis"], "anti_sycophancy_pushback")
        self.assertEqual(res["passed_count"], 10)
        self.assertEqual(res["scores"]["falsifier_present"], 0.50)
        self.assertEqual(seen["calls"], 1)

    def test_offline_degrades_cleanly(self) -> None:
        with patch.object(decisions, "decide", return_value={"ok": False, "error": "no key"}):
            res = decisions.judge_1000x_anti_niceness("goal", "draft")
        self.assertTrue(res["ok"])
        self.assertTrue(res["skipped"])
        self.assertEqual(res["scores"], {})
        self.assertEqual(res["failed_axes"], [])
        self.assertIsNone(res["weakest_axis"])
        self.assertEqual(res["total_axes"], 12)


class TestRoute4TierArbiter(IsolatedOmegaTest):
    def _route(self, scores: dict[str, float], **kw):
        def fake_decide(input_text, questions, **kwargs):
            return {"ok": True, "model": "models/gemini-decision-2",
                    "answers": {k: {"noul": v} for k, v in scores.items()}}

        with patch.object(decisions, "decide", fake_decide):
            return decisions.route_4tier_arbiter(kw.pop("prompt", "some prompt"), **kw)

    def test_all_four_tiers(self) -> None:
        free = self._route({"complexity": 0.1, "risk": 0.1, "frontier_need": 0.1, "free_sufficient": 0.9})
        self.assertEqual(free["tier"], "FREE_OPENCODE", free)
        hydro = self._route({"complexity": 0.6, "risk": 0.2, "frontier_need": 0.5, "free_sufficient": 0.3})
        self.assertEqual(hydro["tier"], "GEMINI_HYDROGEN", hydro)
        neon = self._route({"complexity": 0.8, "risk": 0.3, "frontier_need": 0.9, "free_sufficient": 0.1})
        self.assertEqual(neon["tier"], "NEON_MAX", neon)
        boss = self._route({"complexity": 0.95, "risk": 0.9, "frontier_need": 0.95, "free_sufficient": 0.05})
        self.assertEqual(boss["tier"], "CARBON_BOSS", boss)
        for res in (free, hydro, neon, boss):
            self.assertFalse(res["offline"], res)
            self.assertFalse(res["quota_override"], res)

    def test_hard_quota_override_never_neon_at_or_below_5pct(self) -> None:
        scores = {"complexity": 0.8, "risk": 0.3, "frontier_need": 0.9, "free_sufficient": 0.1}
        for pct in (5.0, 3.0, 0.0):
            res = self._route(scores, quota_remaining_pct=pct)
            self.assertNotEqual(res["tier"], "NEON_MAX", res)
            self.assertTrue(res["quota_override"], res)
            self.assertEqual(res["requested_tier"], "NEON_MAX", res)
        res_ok = self._route(scores, quota_remaining_pct=5.1)
        self.assertEqual(res_ok["tier"], "NEON_MAX", res_ok)
        self.assertFalse(res_ok["quota_override"], res_ok)

    def test_offline_heuristic_and_quota_override(self) -> None:
        with patch.object(decisions, "decide", return_value={"ok": False, "error": "offline"}):
            trivial = decisions.route_4tier_arbiter("hello there")
            frontier = decisions.route_4tier_arbiter(
                "design a distributed consensus architecture with formal proof for the whole system"
            )
            frontier_quota = decisions.route_4tier_arbiter(
                "design a distributed consensus architecture with formal proof for the whole system",
                quota_remaining_pct=2.0,
            )
        self.assertTrue(trivial["offline"])
        self.assertEqual(trivial["tier"], "FREE_OPENCODE", trivial)
        self.assertEqual(frontier["tier"], "NEON_MAX", frontier)
        self.assertNotEqual(frontier_quota["tier"], "NEON_MAX", frontier_quota)
        self.assertTrue(frontier_quota["quota_override"], frontier_quota)


class TestPruneContextBatch(IsolatedOmegaTest):
    ITEMS = [{"text": f"doc{i} unique body {i}"} for i in range(5)]
    PROBS = [0.9, 0.5, 0.75, 0.69, 0.85]

    def _fake(self):
        seen: dict = {"calls": 0}

        def fake_decide(input_text, questions, **kwargs):
            seen["calls"] += 1
            # map i{n}_relevant -> PROBS[n] deterministically
            answers = {}
            for key in questions:
                n = int(key[1:key.index("_")])
                answers[key] = {"noul": self.PROBS[n]}
            return {"ok": True, "model": "models/gemini-decision-2", "answers": answers}

        return fake_decide, seen

    def test_filters_threshold_sorted_descending(self) -> None:
        fake, seen = self._fake()
        with patch.object(decisions, "decide", fake):
            res = decisions.prune_context_batch("query", self.ITEMS, threshold=0.70)
        self.assertTrue(res["pruned"], res)
        self.assertEqual([it["text"] for it in res["items"]],
                         ["doc0 unique body 0", "doc4 unique body 4", "doc2 unique body 2"])
        self.assertEqual(res["scores"], [0.9, 0.85, 0.75])
        self.assertEqual(seen["calls"], 1)

    def test_max_items_caps_batch_in_one_call(self) -> None:
        fake, seen = self._fake()
        with patch.object(decisions, "decide", fake):
            res = decisions.prune_context_batch("query", self.ITEMS, threshold=0.70, max_items=2)
        self.assertEqual(res["input_count"], 2)
        self.assertEqual([it["text"] for it in res["items"]], ["doc0 unique body 0"])
        self.assertEqual(seen["calls"], 1)

    def test_offline_fallback_fails_closed(self) -> None:
        with patch.object(decisions, "decide", return_value={"ok": False, "error": "offline"}):
            res = decisions.prune_context_batch("query", self.ITEMS)
        self.assertFalse(res["ok"])
        self.assertFalse(res["pruned"])
        self.assertEqual(res["items"], [])
        self.assertEqual(res["kept_count"], 0)

    def test_empty_items_no_call(self) -> None:
        called = {"n": 0}

        def fake_decide(*a, **kw):
            called["n"] += 1
            return {"ok": True, "answers": {}}

        with patch.object(decisions, "decide", fake_decide):
            res = decisions.prune_context_batch("query", [])
        self.assertEqual(res["items"], [])
        self.assertFalse(res["pruned"])
        self.assertEqual(called["n"], 0)


class TestBestOfNTournament(IsolatedOmegaTest):
    def test_one_call_multi_candidate_winner(self) -> None:
        matrix = {0: {"depth": 0.4, "proof": 0.6}, 1: {"depth": 0.9, "proof": 0.95}, 2: {"depth": 0.7, "proof": 0.7}}
        seen: dict = {"calls": 0, "n_questions": 0}

        def fake_decide(input_text, questions, **kwargs):
            seen["calls"] += 1
            seen["n_questions"] = len(questions)
            answers = {}
            for key in questions:
                cand = int(key[1:key.index("_")])
                crit = key[key.index("_") + 1:]
                answers[key] = {"noul": matrix[cand][crit]}
            return {"ok": True, "model": "models/gemini-decision-2", "answers": answers}

        cands = ["weak plan", "strong plan", "mid plan"]
        with patch.object(decisions, "decide", fake_decide):
            res = decisions.best_of_n_tournament("goal", cands, criteria=["depth", "proof"])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["winner_index"], 1)
        self.assertEqual(res["winner"], "strong plan")
        self.assertEqual(len(res["scoreboard"]), 3)
        self.assertEqual(res["scoreboard"][1]["score"], 0.925)
        self.assertEqual(seen["calls"], 1)
        self.assertEqual(seen["n_questions"], 6)

    def test_default_criteria_and_offline_and_empty(self) -> None:
        def fake_decide(input_text, questions, **kwargs):
            return {"ok": True, "answers": {k: {"noul": 0.5} for k in questions}}

        with patch.object(decisions, "decide", fake_decide):
            res = decisions.best_of_n_tournament("goal", ["a", "b"])
        self.assertEqual(res["criteria"], list(decisions._TOURNAMENT_DEFAULT_CRITERIA))
        with patch.object(decisions, "decide", return_value={"ok": False, "error": "offline"}):
            off = decisions.best_of_n_tournament("goal", ["a", "b"])
        self.assertFalse(off["ok"])
        self.assertIsNone(off["winner_index"])
        self.assertTrue(off["skipped"])
        with patch.object(decisions, "decide", fake_decide):
            empty = decisions.best_of_n_tournament("goal", [])
        self.assertFalse(empty["ok"])
        self.assertIsNone(empty["winner"])


class TestGoalDriveG3G4(IsolatedOmegaTest):
    def _run_scores(self, answers: dict, **kw):
        seen: dict = {}

        def fake_decide(input_text, questions, **kwargs):
            seen["questions"] = questions
            seen["kwargs"] = kwargs
            return {"ok": True, "answers": answers}

        from omega_core import get_paths

        with patch.object(goal_drive, "decide", fake_decide):
            scores, failed = goal_drive._decision1_scores("goal", "draft", get_paths(), **kw)
        return scores, failed, seen

    def test_forced_new_axes_sent_and_scored(self) -> None:
        answers = {g: {"noul": 0.9} for g in ("G0", "G1", "G2", "G3", "G4")}
        scores, failed, seen = self._run_scores(answers, include_new_axes=True)
        self.assertEqual(sorted(seen["questions"].keys()), ["G0", "G1", "G2", "G3", "G4"])
        self.assertEqual(seen["kwargs"].get("model"), "models/gemini-decision-2")
        self.assertEqual(scores["G3"], 0.9)
        self.assertEqual(scores["G4"], 0.9)
        self.assertEqual(failed, [])

    def test_patched_mock_compat_only_g0_g1_g2_sent(self) -> None:
        answers = {g: {"noul": 0.9} for g in ("G0", "G1", "G2")}
        scores, failed, seen = self._run_scores(answers)
        self.assertEqual(sorted(seen["questions"].keys()), ["G0", "G1", "G2"])
        self.assertEqual(failed, [])

    def test_forced_new_axes_missing_answers_skipped_not_failed(self) -> None:
        answers = {g: {"noul": 0.9} for g in ("G0", "G1", "G2")}
        scores, failed, _seen = self._run_scores(answers, include_new_axes=True)
        self.assertNotIn("G3", scores)
        self.assertNotIn("G4", scores)
        self.assertEqual(failed, [])

    def test_forced_new_axes_low_g3_fails(self) -> None:
        answers = {g: {"noul": 0.9} for g in ("G0", "G1", "G2", "G4")}
        answers["G3"] = {"noul": 0.3}
        _scores, failed, _seen = self._run_scores(answers, include_new_axes=True)
        self.assertTrue(any(f.startswith("G3") for f in failed), failed)


class TestVibeShieldDecideTier(IsolatedOmegaTest):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.vibe = _load_exo("vibe_shield_decision2", "vibe_shield.py")

    def _fake_decide(self, scores: dict[str, float]):
        def fake_decide(input_text, questions, **kwargs):
            return {"ok": True, "model": "models/gemini-decision-2",
                    "answers": {k: {"noul": v} for k, v in scores.items()}}

        return fake_decide

    def test_quota_floor_blocks_neon_and_passes_when_healthy(self) -> None:
        scores = {"complexity": 0.8, "risk": 0.3, "frontier_need": 0.9, "free_sufficient": 0.1}
        low = {"min_remaining_pct": 3.0, "metered": True, "action": "FORCE_FREE_POOL", "allow_sparing_neon": False}
        with (
            patch.object(self.vibe, "check_quota_floor", return_value=low),
            patch.object(decisions, "decide", self._fake_decide(scores)),
        ):
            res = self.vibe.decide_tier("design a distributed architecture")
        self.assertNotEqual(res["tier"], "NEON_MAX", res)
        self.assertTrue(res["quota_override"], res)
        self.assertEqual(res["quota_remaining_pct"], 3.0)

        healthy = {"min_remaining_pct": 80.0, "metered": True, "action": "ALLOW_NEON", "allow_sparing_neon": True}
        with (
            patch.object(self.vibe, "check_quota_floor", return_value=healthy),
            patch.object(decisions, "decide", self._fake_decide(scores)),
        ):
            res2 = self.vibe.decide_tier("design a distributed architecture")
        self.assertEqual(res2["tier"], "NEON_MAX", res2)
        self.assertFalse(res2["quota_override"], res2)

    def test_offline_trivial_free_tier(self) -> None:
        unmetered = {"min_remaining_pct": None, "metered": False, "action": "ALLOW_NEON_UNMETERED_FALLBACK_READY"}
        with (
            patch.object(self.vibe, "check_quota_floor", return_value=unmetered),
            patch.object(decisions, "decide", return_value={"ok": False, "error": "offline"}),
        ):
            res = self.vibe.decide_tier("hi")
        self.assertEqual(res["tier"], "FREE_OPENCODE", res)
        self.assertTrue(res["offline"], res)


class TestObservationalSemanticPrune(IsolatedOmegaTest):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.om = _load_exo("om_decision2", "observational_memory.py")

    def test_mocked_prune_passthrough(self) -> None:
        kept = {"ok": True, "items": [{"text": "keep"}], "pruned": True, "model": "models/gemini-decision-2"}
        with patch.object(decisions, "prune_context_batch", return_value=kept) as mock_prune:
            res = self.om.semantic_prune_items("focus", [{"text": "keep"}, {"text": "drop"}], threshold=0.8)
        self.assertEqual(res["items"], [{"text": "keep"}])
        self.assertEqual(mock_prune.call_args.kwargs.get("threshold"), 0.8)

    def test_offline_fallback_fails_closed(self) -> None:
        items = [{"text": "a"}, {"text": "b"}]
        with patch.object(decisions, "prune_context_batch", side_effect=RuntimeError("boom")):
            res = self.om.semantic_prune_items("focus", items)
        self.assertEqual(res["items"], [])
        self.assertFalse(res["ok"])
        self.assertFalse(res["pruned"])

    def test_real_prune_offline_via_decide(self) -> None:
        items = [{"text": "a"}, {"text": "b"}]
        with patch.object(decisions, "decide", return_value={"ok": False, "error": "offline"}):
            res = self.om.semantic_prune_items("focus", items)
        self.assertEqual(res["items"], [])
        self.assertFalse(res["ok"])
        self.assertFalse(res["pruned"])


class TestResearchPruneHelper(IsolatedOmegaTest):
    HITS = [{"title": "t0", "url": "https://x/0"}, {"title": "t1", "url": "https://x/1"}]

    def test_skipped_under_omega_home_isolation(self) -> None:
        self.assertTrue(os.environ.get("OMEGA_HOME"))
        with patch.object(decisions, "prune_context_batch") as mock_prune:
            hits, meta = research.prune_hits_with_decision2("q", self.HITS)
        mock_prune.assert_not_called()
        self.assertEqual(hits, self.HITS)
        self.assertFalse(meta["used"])
        self.assertTrue(meta["skipped"])

    def test_live_prune_when_not_isolated(self) -> None:
        saved = os.environ.pop("OMEGA_HOME", None)
        try:
            kept = {"pruned": True, "items": self.HITS[:1], "model": "models/gemini-decision-2"}
            with patch.object(decisions, "prune_context_batch", return_value=kept):
                hits, meta = research.prune_hits_with_decision2("q", self.HITS)
            self.assertEqual(hits, self.HITS[:1])
            self.assertTrue(meta["used"])
            self.assertEqual(meta["dropped"], 1)
            with patch.object(decisions, "prune_context_batch",
                              return_value={"pruned": True, "items": [], "model": "models/gemini-decision-2"}):
                hits_empty, meta_empty = research.prune_hits_with_decision2("q", self.HITS)
            self.assertEqual(hits_empty, self.HITS)
            self.assertTrue(meta_empty["starvation_guard"])
            with patch.object(decisions, "prune_context_batch",
                              return_value={"pruned": False, "items": self.HITS}):
                hits2, meta2 = research.prune_hits_with_decision2("q", self.HITS)
            self.assertEqual(hits2, self.HITS)
            self.assertFalse(meta2["used"])
        finally:
            if saved is not None:
                os.environ["OMEGA_HOME"] = saved


class TestRouter1000xBar(IsolatedOmegaTest):
    def test_bar_constant_compact_and_anchor_exempt(self) -> None:
        self.assertLess(len(OMEGA_1000X_BAR), 240)
        self.assertIn("root-cause", OMEGA_1000X_BAR)
        self.assertIn("Decision-2", OMEGA_1000X_BAR)
        self.assertIn("unmocked live proof", OMEGA_1000X_BAR)
        self.assertTrue(_is_anchor_part(OMEGA_1000X_BAR, False))
        self.assertTrue(_is_anchor_part("x" * 5000 + OMEGA_1000X_BAR, False))
        self.assertFalse(_is_anchor_part("ordinary volatile text", False))
        self.assertTrue(_is_anchor_part("ordinary volatile text", True))

    def test_bar_injected_on_deep_coding_prompt_not_on_trivial(self) -> None:
        from omega_core import get_paths

        saved_verbose = os.environ.get("OMEGA_VERBOSE_ROUTER")
        os.environ.pop("OMEGA_VERBOSE_ROUTER", None)
        self.addCleanup(lambda: os.environ.pop("OMEGA_VERBOSE_ROUTER", None)
                        if saved_verbose is None else os.environ.__setitem__("OMEGA_VERBOSE_ROUTER", saved_verbose))
        paths = get_paths()
        deep_prompt = (
            "Please build and refactor the apex strategy decision system to monetize clients "
            "with deep research on root cause architecture and debug the distributed design."
        )
        res = route_invocation({"lastUserInput": deep_prompt, "conversationId": "bar1000xdeep1"}, paths=paths)
        self.assertIn("<omega_1000x_bar>", json.dumps(res))
        res_trivial = route_invocation({"lastUserInput": "hi", "conversationId": "bar1000xtrivial1"}, paths=paths)
        self.assertNotIn("<omega_1000x_bar>", json.dumps(res_trivial))


if __name__ == "__main__":
    unittest.main()
