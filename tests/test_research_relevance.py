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


def _rss_fixture(title: str, link: str, desc: str = "desc") -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        f"<item><title>{title}</title><link>{link}</link><description>{desc}</description>"
        "<pubDate>Mon, 01 Jan 2024 00:00:00 GMT</pubDate></item>"
        "</channel></rss>"
    )


class RevivedResearchLaneTests(unittest.TestCase):
    """Offline mocked coverage for the 6 revived lanes + venv mount + Hop2."""

    def test_ensure_venv_site_packages_mounts_once_and_plain_python_imports(self):
        import subprocess
        from unittest.mock import patch

        import omega_core

        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sp = os.path.join(repo, ".venv", "lib", f"python{sys.version_info.major}.{sys.version_info.minor}", "site-packages")
        self.assertTrue(os.path.isdir(sp), sp)
        if sp in sys.path:
            sys.path.remove(sp)
        try:
            with patch.object(omega_core, "_VENV_SITE_PACKAGES_MOUNTED", False):
                self.assertTrue(omega_core.ensure_venv_site_packages())
                self.assertEqual(sys.path.count(sp), 1)
                self.assertTrue(omega_core.ensure_venv_site_packages())  # idempotent
                self.assertEqual(sys.path.count(sp), 1)
        finally:
            if sp not in sys.path:
                sys.path.append(sp)
        # Plain python3 (NOT .venv/bin/python) proof: mount makes the stack importable.
        r = subprocess.run(
            ["python3", "-c", "import omega_core; import curl_cffi, trafilatura, pypdf; from scrapling.parser import Selector; print('imports-ok')"],
            cwd=repo, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stderr[-600:])
        self.assertIn("imports-ok", r.stdout)

    def test_ddg_lite_scrapling_parse_and_uddg_unwrap(self):
        from unittest.mock import patch

        import omega_core.research as R

        html = (
            "<table>"
            "<tr><td><a rel=\"nofollow\" href=\"//duckduckgo.com/l/?uddg=https%3A%2F%2Fsqlite.org%2Ffts5.html&amp;rut=abc\" class='result-link'>SQLite FTS5</a></td></tr>"
            "<tr><td>&nbsp;</td><td class='result-snippet'>Overview of <b>FTS5</b> virtual table</td></tr>"
            "<tr><td><a href=\"//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fdocs&amp;rut=x\" class=\"result-link\">Docs</a></td></tr>"
            "<tr><td class=\"result-snippet\">second snippet</td></tr>"
            "</table>"
        )
        hits = R._parse_ddg_lite_html(html, limit=4)
        self.assertEqual([h["url"] for h in hits], ["https://sqlite.org/fts5.html", "https://example.com/docs"])
        self.assertIn("FTS5 virtual table", hits[0]["snippet"])
        self.assertEqual(R._unwrap_ddg_redirect("//duckduckgo.com/l/?uddg=https%3A%2F%2Fx.com%2Fa&rut=z"), "https://x.com/a")
        # Wire path (curl_cffi seam) + Instant-Answer JSON fallback.
        with patch.object(R, "_http_get_text", return_value=(200, html)):
            lite = R._discover_ddg("sqlite fts5", limit=2)
        self.assertEqual(len(lite), 2)
        self.assertEqual(lite[0]["source"], "ddg_lite")
        with patch.object(R, "_http_get_text", return_value=(0, "")), patch.object(
            R, "_http_get_json", return_value={"AbstractURL": "https://example.com/abs", "Heading": "Abs", "AbstractText": "t"}
        ):
            fb = R._discover_ddg("sqlite fts5", limit=2)
        self.assertEqual(fb[0]["source"], "ddg_instant")

    def test_sov2ex_parse_and_hot_latest_fallback(self):
        from unittest.mock import patch

        import omega_core.research as R

        calls: list = []

        def fake(url, timeout=8, ua=None, max_bytes=196608):
            calls.append(url)
            if "sov2ex" in url:
                return {"hits": [{"_id": "42", "_source": {"id": 42, "title": "SQLite thread", "content": "body text", "replies": 9}}]}
            return []

        with patch.object(R, "_http_get_json", fake):
            hits = R._discover_v2ex_cn("sqlite", limit=2)
        self.assertTrue(calls[0].startswith("https://www.sov2ex.com/api/search?q="), calls)
        self.assertIn("size=2", calls[0])
        self.assertEqual(hits[0]["url"], "https://www.v2ex.com/t/42")
        self.assertIn("replies=9", hits[0]["snippet"])

        def fake2(url, timeout=8, ua=None, max_bytes=196608):
            if "sov2ex" in url:
                return {"hits": []}
            if "hot.json" in url:
                return [{"id": 7, "title": "python sqlite wal", "content": "x", "replies": 3, "url": "https://www.v2ex.com/t/7"}]
            return []

        with patch.object(R, "_http_get_json", fake2):
            hits2 = R._discover_v2ex_cn("python sqlite", limit=2)
        self.assertEqual(hits2[0]["url"], "https://www.v2ex.com/t/7")
        self.assertEqual(hits2[0]["source"], "v2ex_cn")

    def test_semantic_scholar_openalex_failover_and_crossref_last_resort(self):
        from unittest.mock import patch

        import omega_core.research as R

        def fake(url, timeout=8, ua=None, max_bytes=196608):
            if "semanticscholar" in url:
                return None  # simulated live HTTP 429
            if "openalex" in url:
                return {"results": [{
                    "title": "Adam paper", "id": "https://openalex.org/W1", "doi": None,
                    "cited_by_count": 42, "publication_year": 2020,
                    "primary_location": {"landing_page_url": None},
                    "abstract_inverted_index": {"Hello": [0], "world": [1]},
                }]}
            return {}

        with patch.object(R, "_http_get_json", fake):
            hits = R._discover_semantic_scholar("large language model", limit=2)
        self.assertEqual(hits[0]["url"], "https://openalex.org/W1")
        self.assertIn("Hello world", hits[0]["snippet"])
        self.assertIn("cites=42", hits[0]["snippet"])

        def fake2(url, timeout=8, ua=None, max_bytes=196608):
            if "semanticscholar" in url:
                return None
            if "openalex" in url:
                return {"results": []}
            if "crossref" in url:
                return {"message": {"items": [{"URL": "https://doi.org/10.1/x", "title": ["CR paper"], "is-referenced-by-count": 5}]}}
            return {}

        with patch.object(R, "_http_get_json", fake2):
            hits2 = R._discover_semantic_scholar("large language model", limit=2)
        self.assertEqual(hits2[0]["source"], "crossref")

    def test_bing_ru_fails_over_to_habr_then_google_news_ru(self):
        from unittest.mock import patch

        import omega_core.research as R

        habr_rss = _rss_fixture("Habr Title", "https://habr.com/ru/articles/1/")
        gnews_rss = _rss_fixture("GNews RU", "https://news.google.com/rss/articles/x")

        def fake_habr(url, timeout=7, **kw):
            if "bing.com" in url:
                return (200, "<html>interstitial, not xml</html>")
            if "habr.com" in url:
                return (200, habr_rss)
            return (0, "")

        with patch.object(R, "_http_get_text", fake_habr):
            hits = R._discover_bing_news_ru("языковые модели", limit=2)
        self.assertEqual(hits[0]["source"], "habr_ru")
        self.assertEqual(hits[0]["url"], "https://habr.com/ru/articles/1/")

        def fake_gnews(url, timeout=7, **kw):
            if "bing.com" in url:
                return (200, "<html>interstitial</html>")
            if "habr.com" in url:
                return (200, "not xml at all")
            if "news.google.com" in url:
                return (200, gnews_rss)
            return (0, "")

        with patch.object(R, "_http_get_text", fake_gnews):
            hits2 = R._discover_bing_news_ru("языковые модели", limit=2)
        self.assertEqual(hits2[0]["source"], "google_news_ru")

    def test_bing_zh_fails_over_to_juejin_then_google_news_zh(self):
        from unittest.mock import patch

        import omega_core.research as R

        gnews_rss = _rss_fixture("GNews ZH", "https://news.google.com/rss/articles/y")
        juejin_payload = {"data": [{"result_model": {"article_info": {"article_id": "123", "title": "JTitle", "brief_content": "brief", "digg_count": 10}}}]}
        captured: dict = {}

        def fake_juejin(url, payload, timeout=7):
            captured.update(payload)
            return juejin_payload

        def fake_text(url, timeout=7, **kw):
            if "bing.com" in url:
                return (200, "<html>bing html interstitial</html>")
            if "news.google.com" in url:
                return (200, gnews_rss)
            return (0, "")

        with patch.object(R, "_http_get_text", fake_text), patch.object(R, "_http_post_json", fake_juejin):
            hits = R._discover_bing_news_zh("large language model", limit=2)
        self.assertEqual(hits[0]["url"], "https://juejin.cn/post/123")
        self.assertEqual(hits[0]["source"], "juejin_cn")
        self.assertEqual(captured.get("id_type"), 0)
        self.assertEqual(captured.get("cursor"), "0")

        with patch.object(R, "_http_get_text", fake_text), patch.object(R, "_http_post_json", return_value=None):
            hits2 = R._discover_bing_news_zh("large language model", limit=2)
        self.assertEqual(hits2[0]["source"], "google_news_zh")

    def test_gitee_fails_over_to_github_cn_then_juejin(self):
        from unittest.mock import patch

        import omega_core.research as R

        calls: list = []

        def fake_json(url, timeout=8, ua=None, max_bytes=196608):
            calls.append((url, timeout))
            if "gitee.com" in url:
                return None  # simulated live 403/timeout
            if "api.github.com" in url:
                return {"items": [{"html_url": "https://github.com/x/y", "full_name": "x/y", "description": "cn repo", "stargazers_count": 12, "pushed_at": "2024-01-01"}]}
            return {}

        with patch.object(R, "_http_get_json", fake_json):
            hits = R._discover_gitee_cn("sqlite", limit=2)
        gitee_timeouts = [t for u, t in calls if "gitee.com" in u]
        self.assertEqual(gitee_timeouts, [4])
        self.assertEqual(hits[0]["url"], "https://github.com/x/y")
        self.assertIn("github_cn_fallback", hits[0]["source"])
        self.assertEqual(hits[0]["lane"], "chinese")

        def fake_json2(url, timeout=8, ua=None, max_bytes=196608):
            if "gitee.com" in url:
                return None
            if "api.github.com" in url:
                return {"items": []}
            return {}

        juejin_payload = {"data": [{"result_model": {"article_info": {"article_id": "999", "title": "JT", "brief_content": "b", "digg_count": 1}}}]}
        with patch.object(R, "_http_get_json", fake_json2), patch.object(R, "_http_post_json", return_value=juejin_payload):
            hits2 = R._discover_gitee_cn("sqlite", limit=2)
        self.assertEqual(hits2[0]["url"], "https://juejin.cn/post/999")

    def test_deep_research_defaults_to_eight_parallel_bodies(self):
        import inspect
        import types
        from unittest.mock import patch

        import omega_core.research as R

        sig = inspect.signature(R.deep_research_bayesian)
        self.assertEqual(sig.parameters["fetch_top_bodies"].default, 8)
        self.assertEqual(sig.parameters["max_bodies"].default, 8)
        fake_hits = [
            {"lane": "primary", "source": "arxiv", "url": f"https://example.com/{i}", "title": f"T{i}", "snippet": "measured improvement"}
            for i in range(8)
        ]
        seen: list = []

        def fake_fetch(url, paths=None, timeout=12):
            seen.append((url, timeout))
            return {"ok": True, "status": 200, "title": "T", "text": f"body:{url}", "source": "http"}

        fake_omni = types.ModuleType("omega_core.omni_fetch")
        fake_omni.fetch_any = fake_fetch
        fake_bayes = types.ModuleType("omega_core.bayesian_engine")
        fake_bayes.bayesian_update = lambda hypotheses=None, priors=None, evidence=None, evidence_items=None, **kw: {
            "ok": True, "posteriors": {"H_yes": 0.7, "H_no": 0.3}, "bayes_factor": 2.33, "entropy_reduced_bits": 0.12,
        }
        mods = {"omega_core.omni_fetch": fake_omni, "omega_core.bayesian_engine": fake_bayes}
        env = {"OMEGA_HOME": os.environ.get("TMPDIR") or "/tmp"}
        with patch.object(R, "live_discover_multi_index", return_value=(fake_hits, ["arxiv"])), patch.dict(sys.modules, mods), patch.dict(os.environ, env):
            out = R.deep_research_bayesian("does it work at eight?")
        self.assertEqual(len(out["full_bodies"]), 8)
        self.assertTrue(all(b["ok"] for b in out["full_bodies"]))
        self.assertEqual([b["requested_url"] for b in out["full_bodies"]], [f"https://example.com/{i}" for i in range(8)])
        self.assertTrue(all(t == 5 for _u, t in seen), seen)


if __name__ == "__main__":
    unittest.main()
