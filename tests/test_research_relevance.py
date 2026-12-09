"""Regression: cross-lingual expansion tokens must never become relevance anchors."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from omega_core.research import _classify_query_domain, _filter_relevant_hits, _score_leverage, _vision_tier


class ResearchRelevanceTests(unittest.TestCase):
    def test_generic_ai_slop_dropped_distinctive_primary_kept(self):
        q = "most capable Android AI coding agent host uncaged anti hooks 2026 Horus TermFold AntiGem PolyDev"
        slop = {"title": "从大模型到智能体，中国电信让AI走进万家灯火 - 人工智能",
                "url": "https://x.cn/a", "snippet": "AI大模型应用入门实战与进阶"}
        real = {"title": "Horus: Run Claude Code, Codex, and OpenCode on Android",
                "url": "https://github.com/scarif-labs/horus",
                "snippet": "no root no termux real Linux terminal"}
        kept = _filter_relevant_hits(q, [dict(slop), dict(real)], _classify_query_domain(q))
        titles = [k["title"] for k in kept]
        self.assertNotIn(slop["title"], titles)
        self.assertIn(real["title"], titles)

    def test_explicit_url_becomes_top_hit(self):
        import subprocess
        r = subprocess.run(
            ["python3", "-m", "omega_core.cli", "research", "Horus TermFold coding agents",
             "--mode", "FAST", "--offline", "--url", "https://github.com/scarif-labs/horus"],
            capture_output=True, text=True, timeout=60,
        )
        d = json.loads(r.stdout)
        urls = [h["url"] for h in d["top_hits"]]
        self.assertIn("https://github.com/scarif-labs/horus", urls)


    def test_vision_ranking_primary_and_hostile_beat_slop(self):
        primary = {"title": "Horus: Run Claude Code on Android",
                   "snippet": "no root no termux, 17ms p50, 4 sessions",
                   "source": "github_repos_en", "lane": "primary", "relevance_hits": 6}
        hostile = {"title": "Android agent failure postmortem",
                   "snippet": "120ms latency regression, 3 crashes",
                   "source": "qiita_jp", "lane": "hostile", "relevance_hits": 3}
        slop = {"title": "2026 Ultimate Guide: You Won't Believe This AI Agent Trick",
                "snippet": "best practices top 10 game changer",
                "source": "dev_to", "lane": "practitioner", "relevance_hits": 4}
        self.assertEqual(_vision_tier(primary), 0)
        self.assertEqual(_vision_tier(hostile), 0)
        self.assertGreater(_vision_tier(slop), 2)
        self.assertGreater(_score_leverage(primary), _score_leverage(slop))
        self.assertGreater(_score_leverage(hostile), _score_leverage(slop))


    def test_hn_stories_single_arg_call_uses_safe_default(self):
        import inspect
        from unittest.mock import patch

        import omega_core.research as R

        sig = inspect.signature(R._discover_hn_stories)
        self.assertEqual(sig.parameters["date_sensitive"].default, False)
        payload = {"hits": [{"url": "https://example.com/a", "title": "T", "points": 9, "created_at": "2026-01-01", "objectID": "1"}]}
        with patch.object(R, "_http_get_json", return_value=payload):
            hits = R._discover_hn_stories("python", limit=3)  # no TypeError
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["url"], "https://example.com/a")

    def test_wikipedia_compliant_user_agent(self):
        from unittest.mock import patch

        import omega_core.research as R

        seen: list = []
        payload = ["Python", ["Python"], ["desc"], ["https://en.wikipedia.org/wiki/Python"]]

        def fake_http(url, timeout=8, ua=None, max_bytes=196608):
            seen.append((url, ua))
            return payload

        with patch.object(R, "_http_get_json", fake_http):
            hits = R._discover_wikipedia("Python programming", limit=2)
            ru_hits = R._discover_ru_wikipedia("Python programming", limit=2)
        expected_ua = "OMEGA-Research/15.0 (+https://github.com/giorgibwork/Absolute-max; contact: research@local)"
        self.assertEqual(len(hits), 1)
        self.assertEqual(len(ru_hits), 1)
        self.assertTrue(seen)
        self.assertTrue(all(ua == expected_ua for _url, ua in seen), seen)

    def test_huggingface_papers_search_endpoint_and_fallback(self):
        from unittest.mock import patch

        import omega_core.research as R

        calls: list = []
        paper_item = {"paper": {"id": "1234.5678", "title": "Paper T", "summary": "summary", "upvotes": 5}}

        def fake_http(url, timeout=8, ua=None, max_bytes=196608):
            calls.append(url)
            if "papers/search" in url:
                return [paper_item]
            return []

        with patch.object(R, "_http_get_json", fake_http):
            hits = R._discover_huggingface_papers("large language model", limit=2)
        self.assertEqual(len(hits), 1)
        self.assertIn("https://huggingface.co/api/papers/search?q=large%20language%20model", calls[0])
        self.assertEqual(hits[0]["url"], "https://huggingface.co/papers/1234.5678")

        calls.clear()

        def fake_fb(url, timeout=8, ua=None, max_bytes=196608):
            calls.append(url)
            return [] if "papers/search" in url else [paper_item]

        with patch.object(R, "_http_get_json", fake_fb):
            hits2 = R._discover_huggingface_papers("large language model", limit=1)
        self.assertEqual(len(hits2), 1)
        self.assertTrue(any("daily_papers" in u for u in calls), calls)

    def test_reddit_arctic_caps_two_subs_with_spacing(self):
        import types
        from unittest.mock import patch

        import omega_core.research as R

        fake_omni = types.ModuleType("omega_core.omni_fetch")
        fake_omni.search_reddit = lambda **kw: {"items": []}
        urls: list = []
        sleeps: list = []

        def fake_http(url, timeout=8, ua=None, max_bytes=196608):
            urls.append(url)
            return {"data": [{"title": "python sqlite hit", "selftext": "benchmark", "permalink": "/r/x/1", "score": 12, "subreddit": "programming"}]}

        import omega_core as _oc
        with patch.dict(sys.modules, {"omega_core.omni_fetch": fake_omni}), patch.object(_oc, "omni_fetch", fake_omni, create=True), patch.object(R, "_http_get_json", fake_http), patch("time.sleep", lambda s: sleeps.append(s)):
            hits = R._discover_reddit_arctic("python sqlite benchmark", limit=2)
        subs_used = {u.split("subreddit=")[1].split("&")[0] for u in urls if "subreddit=" in u}
        self.assertLessEqual(len(subs_used), 2, subs_used)
        self.assertIn(0.8, sleeps)
        self.assertGreaterEqual(len(hits), 1)

    def test_deep_research_bayesian_offline_structure(self):
        import types
        from unittest.mock import patch

        import omega_core.research as R

        fake_hits = [
            {"lane": "primary", "source": "arxiv", "url": "https://arxiv.org/abs/1", "title": "Supports", "snippet": "measured improvement"},
            {"lane": "hostile", "source": "hn_hostile_comment", "url": "https://news.ycombinator.com/item?id=1", "title": "Fails", "snippet": "broken regression"},
        ]
        fake_omni = types.ModuleType("omega_core.omni_fetch")
        fake_omni.fetch_any = lambda url, paths=None: {"ok": True, "status": 200, "title": "T", "text": f"body:{url}", "source": "http"}
        fake_bayes = types.ModuleType("omega_core.bayesian_engine")
        fake_bayes.bayesian_update = lambda hypotheses=None, priors=None, evidence=None, evidence_items=None, **kw: {
            "ok": True, "posteriors": {"H_yes": 0.7, "H_no": 0.3}, "bayes_factor": 2.33, "entropy_reduced_bits": 0.12,
        }
        mods = {"omega_core.omni_fetch": fake_omni, "omega_core.bayesian_engine": fake_bayes}
        env = {"OMEGA_HOME": os.environ.get("TMPDIR") or "/tmp"}
        with patch.object(R, "live_discover_multi_index", return_value=(fake_hits, ["arxiv"])), patch.dict(sys.modules, mods), patch.dict(os.environ, env):
            out = R.deep_research_bayesian("does it work?", fetch_top_bodies=2)
        self.assertTrue(out["ok"])
        self.assertEqual(out["question"], "does it work?")
        self.assertEqual(out["sources_count"], 2)
        self.assertEqual([s["title"] for s in out["supporting"]], ["Supports"])
        self.assertEqual([s["title"] for s in out["contradicting"]], ["Fails"])
        self.assertTrue(out["full_bodies"][0]["text"].startswith("body:"))
        self.assertEqual(out["bayesian"]["posteriors"]["H_yes"], 0.7)
        self.assertIn("bayes_factor", out["bayesian"])
        self.assertIn("ms", out)
        self.assertTrue(out["decision1"]["skipped"])

    def test_deep_research_bayesian_fallback_without_engine(self):
        from unittest.mock import patch

        import omega_core.research as R

        with patch.object(R, "live_discover_multi_index", return_value=([], [])), patch.dict(sys.modules, {"omega_core.bayesian_engine": None}), patch.dict(os.environ, {"OMEGA_HOME": os.environ.get("TMPDIR") or "/tmp"}):
            out = R.deep_research_bayesian("anything?", fetch_top_bodies=0)
        self.assertTrue(out["ok"])
        self.assertEqual(out["sources_count"], 0)
        post = out["bayesian"]["posteriors"]
        self.assertAlmostEqual(sum(post.values()), 1.0, places=5)

    def test_partial_index_sweep_never_claims_verified(self):
        import subprocess
        r = subprocess.run(
            ["python3", "-m", "omega_core.cli", "research", "sqlite wal checkpoint durability",
             "--mode", "FAST", "--offline"],
            capture_output=True, text=True, timeout=60,
        )
        d = json.loads(r.stdout)
        if d.get("indexes_count", 0) < 12:
            self.assertNotEqual(d["readiness_status"], "VERIFIED")
            self.assertNotIn("sufficient_multi_index", d["stop_reason"])


if __name__ == "__main__":
    unittest.main()
