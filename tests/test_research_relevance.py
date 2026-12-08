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
