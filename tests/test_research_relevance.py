"""Regression: cross-lingual expansion tokens must never become relevance anchors."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from omega_core.research import _classify_query_domain, _filter_relevant_hits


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


if __name__ == "__main__":
    unittest.main()
