"""Apex Oracle tests (100x Delusional-Max): 4-engine health, chained apex
pipeline (Alien Space -> Bayesian VOI/EIG + ruin-floor -> VeriHarness),
non_consensus_v2 lottery-ban + CN/RU probes, bayesian_engine clean import,
and the `omega apex` / `omega nc` / `omega bayes` CLI doors.

Real, isolated via OMEGA_HOME + OMEGA_SHARED_ROOT under $TMPDIR; offline
deterministic paths everywhere except CN/RU probe parsers, which are fed
real fixture payloads through the urllib boundary.
Run: python3 -m unittest tests/test_apex_oracle.py -v
"""
from __future__ import annotations

import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_EXO = os.path.join(_ROOT, "exocortex")
for _p in (_ROOT, _EXO):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import omega_arsenal  # noqa: E402
import singularity_hub  # noqa: E402
from omega_core import non_consensus_v2 as nc  # noqa: E402


def _omega_cli(*args: str) -> dict:
    proc = subprocess.run(
        [sys.executable, "-m", "omega_core.cli", *args],
        capture_output=True, text=True, timeout=90, cwd=_ROOT,
    )
    if proc.returncode != 0:
        raise AssertionError(f"omega CLI {args} exited {proc.returncode}: {proc.stderr[-1000:]} {proc.stdout[-500:]}")
    return json.loads(proc.stdout)


def _arsenal_cli(*args: str) -> dict:
    proc = subprocess.run(
        [sys.executable, os.path.join(_EXO, "omega_arsenal.py"), *args],
        capture_output=True, text=True, timeout=90, cwd=_ROOT,
    )
    if proc.returncode != 0:
        raise AssertionError(f"arsenal CLI {args} exited {proc.returncode}: {proc.stderr[-1000:]} {proc.stdout[-500:]}")
    return json.loads(proc.stdout)


class _FakeResp:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def read(self):
        return self._body


class IsolatedApexTest(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("TMPDIR") or os.path.expanduser("~")
        self.iso = tempfile.mkdtemp(prefix="apex-oracle-test-", dir=base)
        self.shared = os.path.join(self.iso, "shared")
        self.omega_home = os.path.join(self.iso, "omega_home")
        self.tmpdir = os.path.join(self.iso, "tmpdir")
        for d in (self.shared, self.omega_home, self.tmpdir, os.path.join(self.iso, "queue")):
            os.makedirs(d, exist_ok=True)
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("OMEGA_SHARED_ROOT", "OMEGA_QUEUE", "OMEGA_HOME", "TMPDIR")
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

    def read_history(self) -> list:
        path = os.path.join(self.shared, "arsenal", "history.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]


class HealthTests(IsolatedApexTest):
    def test_health_4_of_4_fused_engines(self):
        result = omega_arsenal.health()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["healthy"], 4)
        self.assertEqual(result["total"], 4)
        self.assertEqual(
            [e["name"] for e in result["engines"]],
            ["alien_space", "bayesian_engine", "decision_engines", "veriharness"])
        for engine in result["engines"]:
            self.assertTrue(engine["ok"], engine)

    def test_health_writes_health_json_4_of_4(self):
        omega_arsenal.health()
        with open(os.path.join(self.shared, "arsenal", "health.json"), encoding="utf-8") as f:
            stored = json.load(f)
        self.assertEqual((stored["healthy"], stored["total"], stored["ok"]), (4, 4, True))

    def test_hub_arsenal_4_after_health(self):
        omega_arsenal.health()
        snap = singularity_hub.get_status()
        self.assertEqual(snap["arsenal"]["healthy"], 4)
        self.assertEqual(snap["arsenal"]["total"], 4)
        self.assertTrue(snap["arsenal"]["ok"])

    def test_arsenal_cli_health_4(self):
        result = _arsenal_cli("health")
        self.assertEqual((result["healthy"], result["total"]), (4, 4))


class ApexChainTests(IsolatedApexTest):
    GOAL = "turn 2000 GEL into 10000 GEL in 60 days from Georgia"

    def test_apex_offline_full_chain_structure(self):
        result = omega_arsenal.apex(self.GOAL, offline=True)
        self.assertTrue(result["ok"], result)
        self.assertGreaterEqual(len(result["banned_consensus"]), 3)
        self.assertEqual(len(result["axes"]), 4)
        self.assertTrue(result["survivors"])
        self.assertTrue(result["kill_log"])
        self.assertIn("H_other", result["posteriors"])
        self.assertAlmostEqual(sum(result["posteriors"].values()), 1.0, places=5)
        self.assertTrue(result["eig"]["best_test"])
        self.assertTrue(result["winning_play"]["move"])
        self.assertIn("<24h", result["falsification_test_lt24h"])

    def test_apex_persists_history_and_last_runs(self):
        omega_arsenal.apex(self.GOAL, offline=True)
        kinds = [h["kind"] for h in self.read_history()]
        self.assertEqual(kinds.count("apex"), 1)
        with open(os.path.join(self.shared, "arsenal", "last_runs.json"), encoding="utf-8") as f:
            last = json.load(f)
        self.assertEqual(last["runs"]["apex"]["result"]["goal"], self.GOAL)

    def test_apex_scores_every_survivor_with_eig_and_posterior(self):
        result = omega_arsenal.apex("make my android kernel benchmark faster", offline=True)
        scored = result["scored_survivors"]
        self.assertEqual(len(scored), len(result["survivors"]))
        for row in scored:
            self.assertGreater(float(row["posterior"]), 0.0)
            self.assertIsNotNone(row["eig_bits"])
            self.assertIn(row["ruin_flag"], ("SAFE", "RUIN_VETO"))

    def test_apex_ruin_veto_helper_safe_and_risky(self):
        risky = omega_arsenal._ruin_check_for_survivor("all-in gamble with principal leverage", 0.5)
        self.assertEqual(risky["flag"], "RUIN_VETO")
        self.assertTrue(risky["RUIN_VETO"])
        self.assertEqual(risky["ruin_floor"], 2000.0)
        safe = omega_arsenal._ruin_check_for_survivor("ship a small python prototype proof", 0.5)
        self.assertEqual(safe["flag"], "SAFE")
        self.assertFalse(safe["RUIN_VETO"])

    def test_apex_scoring_flags_risky_survivor_ruin_veto(self):
        survivors = [{
            "move": "all-in gamble the whole principal on leverage",
            "mechanism": "borrowed margin bet", "url": "", "prior_p": 0.1,
            "first_48h_test": "probe",
        }]
        scoring = omega_arsenal._score_survivors_with_bayes(survivors, "test goal")
        self.assertEqual(len(scoring["scored_survivors"]), 1)
        self.assertTrue(scoring["scored_survivors"][0]["RUIN_VETO"])
        self.assertTrue(scoring["ruin_vetoed"])

    def test_apex_bs_check_extracts_claims_and_lt24h_test(self):
        result = omega_arsenal.apex(
            "Fix omega_core/non_consensus_v2.py so all 42 tests pass in 30 ms with a 100% guarantee",
            offline=True)
        self.assertTrue(result["ok"], result)
        bs = result["bs_check"]
        self.assertGreaterEqual(bs["claim_count"], 1)
        self.assertIn("claims", bs)
        self.assertIn("<24h", bs["cheapest_falsification_test_lt24h"])
        self.assertEqual(result["veriharness"]["claim_count"], bs["claim_count"])

    def test_apex_empty_goal_rejected(self):
        result = omega_arsenal.apex("  ", offline=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "goal_required")

    def test_arsenal_cli_apex_offline(self):
        result = _arsenal_cli("apex", "--goal", self.GOAL, "--offline")
        self.assertTrue(result["ok"], result)
        self.assertIn("apex", [h["kind"] for h in self.read_history()])


class NonConsensusLotteryBanTests(IsolatedApexTest):
    def test_probe_live_source_has_no_lottery_polling(self):
        src = inspect.getsource(nc._probe_live_grant_and_hackathon_apis)
        self.assertNotIn("superteam", src.lower())
        self.assertNotIn("devpost", src.lower())
        self.assertNotIn("earn.superteam.fun", src)
        self.assertIn("api.github.com/search/repositories", src)
        self.assertIn("api.github.com/search/issues", src)
        self.assertIn("arctic-shift.photon-reddit.com", src)
        self.assertIn("forhire", src)
        self.assertIn("timeout_s=6", src)

    def test_probe_live_nonmoney_goal_returns_empty(self):
        self.assertEqual(nc._probe_live_grant_and_hackathon_apis("meditation breathing exercise"), [])

    def test_decompose_money_axes_use_github_arctic_not_lottery(self):
        dec = nc.decompose_move37_axes("turn 2000 GEL into 10000 GEL in 60 days from Georgia", use_llm=False)
        blob = json.dumps(dec["axes"]).lower()
        self.assertNotIn("superteam", blob)
        self.assertNotIn("devpost", blob)
        self.assertTrue(any("github" in a.get("query_en", "").lower() or "forhire" in a.get("query_en", "").lower()
                            for a in dec["axes"]))


class CnRuProbeTests(IsolatedApexTest):
    def test_cn_probe_present_post_endpoint_timeout6(self):
        src = inspect.getsource(nc._probe_juejin_cn)
        self.assertIn("https://api.juejin.cn/search_api/v1/search", src)
        self.assertIn('method="POST"', src)
        self.assertIn("timeout=6", src)
        self.assertTrue(callable(nc._probe_juejin_cn))

    def test_cn_probe_malformed_json_resilience(self):
        with mock.patch.object(urllib.request, "urlopen", return_value=_FakeResp(b"not json {{{")):
            self.assertEqual(nc._probe_juejin_cn("python automation"), [])

    def test_cn_probe_good_payload_parses(self):
        payload = json.dumps({"data": [{
            "title": "Python automation实测", "url": "https://juejin.cn/post/123",
            "content": "real juejin content here",
        }]}).encode("utf-8")
        with mock.patch.object(urllib.request, "urlopen", return_value=_FakeResp(payload)):
            rows = nc._probe_juejin_cn("python automation")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "juejin_cn")
        self.assertIn("Python automation", rows[0]["title"])

    def test_ru_probe_present_get_endpoint_timeout6(self):
        src = inspect.getsource(nc._probe_habr_ru)
        self.assertIn("https://habr.com/ru/rss/search/?q=", src)
        self.assertIn("order_by=relevance", src)
        self.assertIn("timeout=6", src)
        self.assertTrue(callable(nc._probe_habr_ru))

    def test_ru_probe_malformed_xml_resilience(self):
        with mock.patch.object(urllib.request, "urlopen", return_value=_FakeResp(b"<notxml")):
            self.assertEqual(nc._probe_habr_ru("python automation"), [])

    def test_ru_probe_good_rss_parses(self):
        xml = (
            b"<rss><channel><item><title>Habr Python Post</title>"
            b"<link>https://habr.com/ru/post/42/</link>"
            b"<description>habr description text</description>"
            b"<pubDate>Mon, 01 Jan 2024 00:00:00 GMT</pubDate></item></channel></rss>"
        )
        with mock.patch.object(urllib.request, "urlopen", return_value=_FakeResp(xml)):
            rows = nc._probe_habr_ru("python automation")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "habr_ru")
        self.assertEqual(rows[0]["url"], "https://habr.com/ru/post/42/")
        self.assertEqual(rows[0]["date"], "2024-01-01")

    def test_run_non_consensus_wires_cn_ru_for_tech_goal(self):
        calls: list[str] = []

        def fake_cn(query, limit=3):
            calls.append(f"cn:{query[:20]}")
            return []

        def fake_ru(query, limit=3):
            calls.append(f"ru:{query[:20]}")
            return []

        with mock.patch.object(nc, "_probe_juejin_cn", side_effect=fake_cn), \
                mock.patch.object(nc, "_probe_habr_ru", side_effect=fake_ru), \
                mock.patch.object(nc, "_probe_hn_live", return_value=[]), \
                mock.patch.object(nc, "_probe_github_primary", return_value=[]), \
                mock.patch.object(nc, "_probe_arxiv_recent", return_value=[]), \
                mock.patch.object(nc, "_probe_live_grant_and_hackathon_apis", return_value=[]):
            result = nc.run_non_consensus_v2("optimize my android kernel AI benchmark", use_llm=False)
        self.assertTrue(result["ok"], result)
        self.assertTrue(any(c.startswith("cn:") for c in calls), calls)
        self.assertTrue(any(c.startswith("ru:") for c in calls), calls)


class BayesianEngineCleanTests(IsolatedApexTest):
    def test_bayesian_engine_clean_import_and_h_other_update(self):
        from omega_core import bayesian_engine as be

        self.assertTrue(callable(be.bayesian_update))
        res = be.bayesian_update(
            [{"id": "H1", "label": "route a", "prior": 0.6}, {"id": "H2", "label": "route b", "prior": 0.4}],
            [{"evidence": "primary signal", "likelihoods": {"H1": 0.9, "H2": 0.1}}],
            use_decision1=False, topic="apex-oracle-test",
        )
        self.assertTrue(res["ok"], res)
        self.assertIn("H_other", res["posteriors"])
        self.assertAlmostEqual(sum(res["posteriors"].values()), 1.0, places=6)

    def test_bayesian_engine_ruff_zero_errors(self):
        proc = subprocess.run(
            ["ruff", "check", os.path.join(_ROOT, "omega_core", "bayesian_engine.py")],
            capture_output=True, text=True, timeout=60, cwd=_ROOT)
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))


class OmegaCliDoorTests(IsolatedApexTest):
    def test_omega_cli_apex_goal_flag_offline(self):
        result = _omega_cli("apex", "--offline", "--goal", "grow revenue from Georgia")
        self.assertTrue(result["ok"], result)
        self.assertIn("winning_play", result)

    def test_omega_cli_apex_positional_goal(self):
        result = _omega_cli("apex", "--offline", "grow", "revenue", "from", "Georgia")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["goal"], "grow revenue from Georgia")

    def test_omega_cli_nc_offline(self):
        result = _omega_cli("nc", "--offline", "turn", "2000", "GEL", "into", "10000", "GEL")
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["axes"]), 4)

    def test_omega_cli_bayes_topic(self):
        result = _omega_cli("bayes", "--topic", "quick apex oracle topic")
        self.assertTrue(result["ok"], result)
        self.assertIn("H_other", result["posteriors"])


if __name__ == "__main__":
    unittest.main()
