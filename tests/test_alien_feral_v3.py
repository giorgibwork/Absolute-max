"""Alien Space v3 tests: Feral Recombinator + Cold Guillotine + /feral CLI.

Covers the Decision-2 / 45-word verbalized upgrade, offline deterministic
swarm (<50ms), mocked-online 4-worker fan-out, every guillotine firing
reason, the research-pro 2-hop bridge, and the omega_arsenal / CLI doors
(no new top-level subcommand: <= 30 enforced).

Run: python3 -m unittest tests.test_alien_feral_v3 -v
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_EXO = os.path.join(_ROOT, "exocortex")
for _p in (_ROOT, _EXO):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import omega_arsenal  # noqa: E402
from omega_core import non_consensus_v2 as nc  # noqa: E402
from omega_core import research_pro  # noqa: E402

UNASKED_TAG = "[UNASKED 100x LEAP — SURVIVED GUILLOTINE]"
GOAL = "speed up kernel benchmark latency on the phone"


class IsolatedFeralTest(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("TMPDIR") or os.path.expanduser("~")
        self.iso = tempfile.mkdtemp(prefix="alien-feral-test-", dir=base)
        self.shared = os.path.join(self.iso, "shared")
        self.omega_home = os.path.join(self.iso, "omega_home")
        self.tmpdir = os.path.join(self.iso, "tmpdir")
        for d in (self.shared, self.omega_home, self.tmpdir, os.path.join(self.iso, "queue")):
            os.makedirs(d, exist_ok=True)
        self._saved_env = {
            k: os.environ.get(k)
            for k in (
                "OMEGA_SHARED_ROOT", "OMEGA_QUEUE", "OMEGA_HOME", "TMPDIR",
                "OMEGA_FERAL_SANDBOX",
            )
        }
        os.environ["OMEGA_SHARED_ROOT"] = self.shared
        os.environ["OMEGA_QUEUE"] = os.path.join(self.iso, "queue", "missions.json")
        os.environ["OMEGA_HOME"] = self.omega_home
        os.environ["TMPDIR"] = self.tmpdir

    def tearDown(self):
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.iso, ignore_errors=True)


def _good_payload(gen: str) -> dict:
    return {
        "label": f"{gen} move",
        "mechanism": f"concrete feral mechanism for {gen} with a measured effect on the goal",
        "prior_p": 0.08,
        "falsifier": "fails the 48h microbenchmark",
        "probe_py": None,
        "url": "",
    }


def _dispatch_llm(overrides: dict | None = None):
    overrides = overrides or {}

    def _fake(prompt, **_kw):
        gen = next(g for g in nc._FERAL_GENERATORS if g in prompt)
        payload = dict(overrides.get(gen) or _good_payload(gen))
        payload.setdefault("label", f"{gen} move")
        payload.setdefault("prior_p", 0.08)
        return json.dumps(payload)

    return _fake


def _fake_tournament(winner_index: int):
    def _fake(goal, cands, **kw):
        return {
            "ok": True,
            "winner_index": winner_index,
            "winner": cands[winner_index],
            "model": kw.get("model"),
            "scoreboard": [],
        }

    return _fake


class VerbalizedUpgradeTests(IsolatedFeralTest):
    def test_decision2_model_and_45_word_mechanism(self):
        long_mech = " ".join(["word"] * 30) + " measured concrete causal mechanism here"
        self.assertGreater(len(long_mech.split()), 14)
        payload = {
            "candidates": [
                {
                    "id": "c1",
                    "label": "tail move",
                    "axis": "substrate_subsidy",
                    "prior_p": 0.08,
                    "mechanism": long_mech,
                    "falsifier": "48h benchmark fails",
                }
            ]
        }
        seen: dict = {}

        def fake_llm(prompt, **kw):
            seen["prompt"] = prompt
            return json.dumps(payload)

        def fake_decide(_text, questions, **kw):
            seen["model"] = kw.get("model")
            answers = {k: {"noul": 0.9} for k in questions}
            return {"ok": True, "answers": answers, "model": kw.get("model")}

        with mock.patch.object(nc, "_call_free_gemini", side_effect=fake_llm), \
                mock.patch.object(nc, "decide", side_effect=fake_decide):
            res = nc.verbalized_sample_candidates(GOAL, k=1, use_llm=True)
        self.assertEqual(seen.get("model"), "models/gemini-decision-2")
        self.assertIn("<=45 words concrete mechanism", seen.get("prompt") or "")
        self.assertNotIn("<=14 words", seen.get("prompt") or "")
        self.assertTrue(res["ok"], res)
        mech = res["candidates"][0]["mechanism"]
        self.assertEqual(mech, long_mech)
        self.assertGreater(len(mech.split()), 14)


class FeralOfflineTests(IsolatedFeralTest):
    def test_offline_fast_deterministic_four_generators(self):
        nc.run_feral_100x_swarm(GOAL, offline=True)  # warm imports
        t0 = time.perf_counter()
        res = nc.run_feral_100x_swarm(GOAL, offline=True)
        wall_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(wall_ms, 50.0, f"offline feral too slow: {wall_ms:.1f}ms")
        self.assertLess(float(res["ms"]), 50.0, res)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["mode"], "offline")
        self.assertEqual(
            [c["generator"] for c in res["survivors"]],
            ["substrate_physics", "mind_hybridizer", "middleman_dissolver", "unasked_100x_wildcard"],
        )
        wildcard = res["unasked_100x_leap"]
        self.assertIsNotNone(wildcard)
        self.assertLessEqual(float(wildcard["prior_p"]), 0.12)
        self.assertEqual(wildcard.get("tag"), UNASKED_TAG)
        self.assertIsNotNone(res["proven_winner"])
        self.assertEqual(res["fired_count"], 0)
        self.assertEqual(res["fired_graveyard"], [])
        self.assertEqual(res["hop2_citations"], [])

    def test_offline_mind_hybridizer_uses_live_hybrids(self):
        res = nc.run_feral_100x_swarm(GOAL, offline=True)
        self.assertTrue(res["mind_hybrids_used"], "mind hybrids must be non-empty (file or episodes)")
        mind = next(c for c in res["survivors"] if c["generator"] == "mind_hybridizer")
        self.assertIn(res["mind_hybrids_used"][0].split(":")[0][:20], mind["mechanism"])


class FeralOnlineTests(IsolatedFeralTest):
    def test_mocked_online_fanout_and_tournament_winner(self):
        env_before = os.environ.get("OMEGA_FERAL_SANDBOX")
        fake_tourney = mock.Mock(side_effect=_fake_tournament(3))
        with mock.patch.object(nc, "_call_free_gemini", side_effect=_dispatch_llm()) as llm, \
                mock.patch.object(nc, "best_of_n_tournament", fake_tourney):
            res = nc.run_feral_100x_swarm(GOAL, offline=False, max_workers=4)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["mode"], "online")
        self.assertEqual(llm.call_count, 4)
        self.assertEqual(fake_tourney.call_count, 1)
        _args, kwargs = fake_tourney.call_args
        self.assertEqual(kwargs.get("model"), "models/gemini-decision-2")
        self.assertEqual(res["proven_winner"]["generator"], "unasked_100x_wildcard")
        self.assertEqual(res["proven_winner"].get("tag"), UNASKED_TAG)
        self.assertEqual((res["unasked_100x_leap"] or {}).get("tag"), UNASKED_TAG)
        self.assertEqual(len(res["survivors"]), 4)
        # Feral env is scoped to the call: prior value restored on exit.
        self.assertEqual(os.environ.get("OMEGA_FERAL_SANDBOX"), env_before)

    def test_research_pro_two_hop_bridge(self):
        overrides = {
            "substrate_physics": {
                **_good_payload("substrate_physics"),
                "url": "https://arxiv.org/abs/2401.00001",
                "mechanism": "concrete mechanism citing arXiv:2401.00001 with measured effect",
            }
        }
        hop2 = [{"url": "https://example.org/citing", "title": "Citing work"}]
        with mock.patch.object(nc, "_call_free_gemini", side_effect=_dispatch_llm(overrides)), \
                mock.patch.object(nc, "best_of_n_tournament", side_effect=_fake_tournament(0)), \
                mock.patch.object(research_pro, "extract_academic_ids", return_value=[("arxiv", "2401.00001")]) as extract, \
                mock.patch.object(research_pro, "hop2_citation_expand", return_value=hop2) as expand, \
                mock.patch.object(
                    research_pro, "verify_report_citations",
                    return_value={"ok": True, "dead_urls": [], "total_citations": 1},
                ):
            res = nc.run_feral_100x_swarm(GOAL, offline=False)
        self.assertEqual(extract.call_count, 1)
        self.assertEqual(expand.call_count, 1)
        self.assertEqual(res["hop2_citations"], hop2)


class GuillotineTests(IsolatedFeralTest):
    def _run(self, overrides=None, *, neg=None, gen_patch=None):
        patches = [
            mock.patch.object(nc, "_call_free_gemini", side_effect=_dispatch_llm(overrides)),
        ]
        if neg is not None:
            patches.append(mock.patch.object(nc, "match_negative_constraints", return_value=neg))
        for name, fn in (gen_patch or {}).items():
            patches.append(mock.patch.object(nc, name, fn))
        for p in patches:
            p.start()
        try:
            return nc.run_feral_100x_swarm(GOAL, offline=False)
        finally:
            for p in patches:
                p.stop()

    def _fired_reasons(self, res):
        return {f["generator"]: f["reason"] for f in res["fired_graveyard"]}

    def test_negative_constraint_fired(self):
        overrides = {
            "substrate_physics": {
                **_good_payload("substrate_physics"),
                "mechanism": "EZ-bar curls forever with a concrete measured mechanism",
            }
        }
        neg = [{"banned": "EZ-bar curls forever", "domain": "gym", "reason": "user rejected"}]
        res = self._run(overrides, neg=neg)
        reasons = self._fired_reasons(res)
        self.assertEqual(reasons.get("substrate_physics"), "negative_constraint")
        self.assertNotIn("substrate_physics", [c["generator"] for c in res["survivors"]])

    def test_consensus_wildcard_fired(self):
        overrides = {"unasked_100x_wildcard": {**_good_payload("unasked_100x_wildcard"), "prior_p": 0.9}}
        res = self._run(overrides)
        reasons = self._fired_reasons(res)
        self.assertEqual(reasons.get("unasked_100x_wildcard"), "too_consensus_for_wildcard")
        self.assertIsNone(res["unasked_100x_leap"])

    def test_failing_sandbox_probe_fired(self):
        overrides = {
            "mind_hybridizer": {
                **_good_payload("mind_hybridizer"),
                "probe_py": "import sys; sys.exit(3)",
            }
        }
        res = self._run(overrides)
        reasons = self._fired_reasons(res)
        self.assertEqual(reasons.get("mind_hybridizer"), "sandbox_rc_3")

    def test_math_lie_fired(self):
        overrides = {
            "middleman_dissolver": {
                **_good_payload("middleman_dissolver"),
                "mechanism": "delete the middleman because 2 + 2 = 5 is the proven speedup law",
            }
        }
        res = self._run(overrides)
        reasons = self._fired_reasons(res)
        self.assertEqual(reasons.get("middleman_dissolver"), "math_refuted")

    def test_ruin_play_fired(self):
        overrides = {
            "substrate_physics": {
                **_good_payload("substrate_physics"),
                "mechanism": "bet all 2500 GEL leveraged gamble: all-in wager on one spin",
            }
        }
        res = self._run(overrides)
        reasons = self._fired_reasons(res)
        self.assertEqual(reasons.get("substrate_physics"), "ruin_floor_2000_gel")


class ArsenalAndCliTests(IsolatedFeralTest):
    def _cli(self, *args: str) -> dict:
        proc = subprocess.run(
            [sys.executable, "-m", "omega_core.cli", *args],
            capture_output=True, text=True, timeout=120, cwd=_ROOT,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"omega CLI {args} exited {proc.returncode}: {proc.stderr[-800:]} {proc.stdout[-400:]}"
            )
        return json.loads(proc.stdout)

    def test_arsenal_feral_and_apex_feral_mode(self):
        res = omega_arsenal.feral(GOAL, offline=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["survivors"]), 4)
        self.assertEqual((res["unasked_100x_leap"] or {}).get("tag"), UNASKED_TAG)

        apex_res = omega_arsenal.apex(GOAL, offline=True, feral_mode=True)
        self.assertTrue(apex_res["ok"], apex_res)
        self.assertTrue(apex_res["feral_mode"])
        self.assertEqual(len(apex_res["feral_survivors"]), 4)
        self.assertEqual((apex_res["unasked_100x_leap"] or {}).get("tag"), UNASKED_TAG)
        self.assertIn("fired_count", apex_res)
        self.assertEqual(apex_res["fired_graveyard"], apex_res["feral"]["fired_graveyard"])

    def test_arsenal_cli_feral_subcommand(self):
        proc = subprocess.run(
            [sys.executable, os.path.join(_EXO, "omega_arsenal.py"), "feral", GOAL, "--offline"],
            capture_output=True, text=True, timeout=120, cwd=_ROOT,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        res = json.loads(proc.stdout)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["survivors"]), 4)

    def test_prescreen_mocked_prune_keep_drop_and_hash(self):
        calls = []

        def fake_prune(query, items, **kw):
            calls.append((query, items, kw))
            if "keepme" in items[0].lower():
                return {"kept_count": 1, "scores": [0.91], "all_scores": [0.91],
                        "model": "models/gemini-decision-2", "threshold": 0.7}
            return {"kept_count": 0, "scores": [], "all_scores": [0.2],
                    "model": "models/gemini-decision-2", "threshold": 0.7}

        with mock.patch("omega_core.decisions.prune_context_batch", side_effect=fake_prune):
            kept = omega_arsenal.prescreen("  KeepMe   NOW ")
            dropped = omega_arsenal.prescreen("generic filler text")
        self.assertTrue(kept["kept"], kept)
        self.assertEqual(kept["score"], 0.91)
        # Hash matches the Kotlin Contract.textHash normalization.
        self.assertEqual(
            kept["text_hash"], hashlib.sha256(b"keepme now").hexdigest()
        )
        self.assertFalse(dropped["kept"], dropped)
        self.assertEqual(dropped["score"], 0.2)
        self.assertEqual(calls[0][2].get("threshold"), 0.70)

    def test_prescreen_cli_keyless_fail_open(self):
        env = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
        env["HOME"] = self.iso  # no ~/.omega_env fallback key
        proc = subprocess.run(
            [sys.executable, os.path.join(_EXO, "omega_arsenal.py"), "prescreen",
             "--text", "https://github.com/foo/bar repo"],
            capture_output=True, text=True, timeout=60, cwd=_ROOT, env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        res = json.loads(proc.stdout)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["kept"], res)  # keyless -> skipped fail-open
        self.assertTrue(res["skipped"], res)

    def test_cli_nc_feral_and_apex_feral(self):
        nc_res = self._cli("nc", "--feral", "--offline", GOAL)
        self.assertTrue(nc_res["ok"], nc_res)
        self.assertEqual(nc_res["mode"], "offline")
        self.assertEqual((nc_res["unasked_100x_leap"] or {}).get("tag"), UNASKED_TAG)

        apex_res = self._cli("apex", "--feral", "--offline", GOAL)
        self.assertTrue(apex_res["ok"], apex_res)
        self.assertTrue(apex_res["feral_mode"])
        self.assertEqual(len(apex_res["feral_survivors"]), 4)

        arsenal_res = self._cli("arsenal", "feral", GOAL, "--offline")
        self.assertTrue(arsenal_res["ok"], arsenal_res)

    def test_top_level_subcommand_count_at_most_30(self):
        from omega_core.cli import build_parser

        parser = build_parser()
        sub = next(a for a in parser._actions if a.dest == "cmd")
        self.assertLessEqual(len(sub.choices), 30)
        self.assertNotIn("feral", sub.choices)

    def test_opencode_feral_command_file(self):
        path = os.path.expanduser("~/.config/opencode/commands/feral.md")
        self.assertTrue(os.path.isfile(path), path)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("omega apex --feral", text)


if __name__ == "__main__":
    unittest.main()
