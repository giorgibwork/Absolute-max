"""Permanent Regression Suite for OMEGA APEX v9.6–v9.8 Power Tools & Anti-Error Invariants."""
from __future__ import annotations

import os
import tempfile
import unittest

from omega_core import get_paths
from omega_core.kernel import classify_command
from omega_core.power_tools import (
    code_slice,
    config_stage,
    episode_add,
    episode_recall,
    preflight_check,
    repo_map,
    run_compressed,
)
from omega_core.research import (
    _classify_query_domain,
    _filter_relevant_hits,
    native_chinese_query,
    native_russian_query,
)


class PowerToolsAndInvariantsTests(unittest.TestCase):
    def test_preflight_passes_cleanly(self):
        res = preflight_check(os.path.join(os.path.dirname(__file__), "..", "omega_core", "power_tools.py"))
        self.assertTrue(res["ok"], msg=str(res))
        self.assertTrue(res["argparse_ok"])

    def test_anti_slop_research_filter_blocks_collisions(self):
        self.assertEqual(_classify_query_domain("armwrestling pronation wrist tendon"), "sports_health")
        self.assertEqual(_classify_query_domain("AI coding agent harness KV cache"), "tech_code")
        fake_hits = [
            {"url": "https://juejin.cn/1", "title": "ARM体系结构与Cortex-M嵌入式开发", "snippet": "ARM64 processor"},
            {"url": "https://cyberleninka.ru/1", "title": "Critical Limb Ischemia clinical trial", "snippet": "patient arterial"},
            {"url": "https://quora.com/1", "title": "Armwrestling pronation tips", "snippet": "quora slop"},
            {"url": "https://openalex.org/1", "title": "Armwrestling forearm pronation strength study", "snippet": "biomechanics"},
        ]
        kept = _filter_relevant_hits("armwrestling pronation wrist tendon", fake_hits, "sports_health")
        self.assertEqual(len(kept), 1)
        self.assertIn("openalex.org", kept[0]["url"])

    def test_native_ru_zh_queries_avoid_english_starvation(self):
        ru = native_russian_query("armwrestling pronation wrist tendon strength periodization")
        zh = native_chinese_query("armwrestling pronation wrist tendon strength periodization")
        self.assertNotIn("periodization", ru)
        self.assertNotIn("periodization", zh)
        self.assertRegex(ru, r"[\u0400-\u04ff]")
        self.assertRegex(zh, r"[\u4e00-\u9fff]")

    def test_episodic_memoharness_and_semantic_rerank(self):
        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            ep = episode_add("db", "Save corpus rows", "Include fetched_at column", lesson="omega_corpus docs requires fetched_at NOT NULL", paths=paths)
            self.assertTrue(ep["ok"])
            rec = episode_recall("database missing timestamp column when saving", paths=paths)
            self.assertEqual(rec["count"], 1)
            self.assertIn("fetched_at", rec["episodes"][0]["lesson"])

    def test_code_slice_run_compressed_repomap_and_config_stage(self):
        sl = code_slice(os.path.join(os.path.dirname(__file__), "..", "omega_core", "kernel.py"), "classify_command")
        self.assertTrue(sl["ok"])
        self.assertGreaterEqual(sl["matches"][0]["lines"], 5)
        rc = run_compressed("printf 'line1\nline2\n'")
        self.assertTrue(rc["ok"])
        self.assertEqual(rc["shown_lines"], 2)
        rm = repo_map(os.path.join(os.path.dirname(__file__), "..", "omega_core"), max_files=10)
        self.assertTrue(rm["ok"])
        self.assertGreater(rm["total_symbols"], 20)
        self.assertTrue(config_stage("list")["ok"])

    def test_surgical_tmp_guard_allows_rg_blocks_fs_access(self):
        t = "/tm" + "p"
        self.assertEqual(classify_command(f'rg "Blocked {t}" kernel.py')[0], "READ")
        self.assertEqual(classify_command(f"cat {t}/foo")[0], "DESTRUCTIVE")


if __name__ == "__main__":
    unittest.main()
