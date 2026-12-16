"""Tests for 2026 Research Pro: Stage-Aware RRF Reranking, Passage Extraction, Hop-2 IDs & Citation Verifier."""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from omega_core import get_paths  # noqa: E402
from omega_core.power_tools import repo_map  # noqa: E402
from omega_core.research_pro import (  # noqa: E402
    decompose_query_facets,
    extract_academic_ids,
    extract_best_passages,
    rrf_stage_aware_rerank,
    verify_report_citations,
)


class TestResearchPro(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.work = tempfile.mkdtemp(prefix="omega_rp_test_", dir=base)
        self.paths = get_paths(omega_home=os.path.join(self.work, "oh"))

    def tearDown(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)

    def test_stage_aware_rrf_boosts_multi_index_consensus_and_facet_coverage(self) -> None:
        q = "stage-aware query decomposition reranking deep research 2026"
        facets = decompose_query_facets(q)
        self.assertIn("decomposition", facets)
        self.assertIn("reranking", facets)

        items = [
            {"source": "hn_stories", "url": "https://example.com/single", "title": "Deep research notes", "snippet": "general thoughts on deep research"},
            {"source": "arxiv", "url": "https://arxiv.org/abs/2606.12345", "title": "Stage-Aware Query Decomposition for Reranking", "snippet": "EMNLP 2026 deep research reranking improves recall by 18.4%"},
            {"source": "openalex", "url": "https://arxiv.org/pdf/2606.12345.pdf", "title": "Stage-Aware Query Decomposition for Reranking", "snippet": "Multi-condition reranking study"},
        ]
        ranked = rrf_stage_aware_rerank(q, items)
        self.assertEqual(len(ranked), 2)
        self.assertIn("2606.12345", ranked[0]["url"])
        self.assertEqual(len(ranked[0]["confirmed_by"]), 2)
        self.assertGreater(ranked[0]["facet_coverage"], ranked[1]["facet_coverage"])
        self.assertGreater(ranked[0]["final_score"], ranked[1]["final_score"])

    def test_passage_extraction_skips_boilerplate_and_finds_benchmark_span(self) -> None:
        boilerplate = "Sign in. Subscribe. Cookie settings. Privacy policy. All rights reserved. " * 15
        filler = "Background overview of general machine learning history and datasets. " * 20
        gold = (
            "Our Stage-Aware Decomposition reranker improves multi-condition retrieval "
            "precision by 24.7% and cuts latency to 14.2ms across 200k papers (p < 0.01)."
        )
        doc = boilerplate + filler + gold + " " + filler
        passages = extract_best_passages(doc, "stage-aware decomposition reranker latency", max_passages=2)
        self.assertTrue(passages)
        self.assertIn("24.7%", passages[0]["text"])
        self.assertGreater(passages[0]["offset"], 200)

    def test_extract_academic_ids_and_offline_corpus_citation_verifier(self) -> None:
        ids = extract_academic_ids([
            {"url": "https://arxiv.org/pdf/2606.99999v2.pdf", "snippet": "also see 10.1145/3626772.3657801"}
        ])
        self.assertIn(("arxiv", "2606.99999"), ids)
        self.assertIn(("doi", "10.1145/3626772.3657801"), ids)

        corpus_db = os.path.join(os.path.dirname(self.paths.vault_db), "omega_corpus.db")
        os.makedirs(os.path.dirname(corpus_db), exist_ok=True)
        con = sqlite3.connect(corpus_db)
        con.execute("CREATE TABLE IF NOT EXISTS docs (id INTEGER PRIMARY KEY, url TEXT UNIQUE, source TEXT, title TEXT, published TEXT, text TEXT, fetched_at INTEGER, lane TEXT)")
        con.execute("DELETE FROM docs WHERE url = ?", ("https://arxiv.org/abs/2606.12345",))
        con.execute(
            "INSERT INTO docs(url, source, title, published, text, fetched_at, lane) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("https://arxiv.org/abs/2606.12345", "arxiv", "Stage-Aware Query Decomposition", "2026", "Stage-aware decomposition improves reranking by 18.4% on multi-condition retrieval.", int(time.time()), "academic"),
        )
        con.commit()
        con.close()

        report = (
            "- [Stage-Aware Decomposition](https://arxiv.org/abs/2606.12345) improves reranking on multi-condition retrieval.\n"
            "- [Dead Link](https://example.invalid/missing-paper) claims 999x magic.\n"
        )
        res = verify_report_citations(report, offline=True, paths=self.paths)
        self.assertEqual(res["total_citations"], 2)
        self.assertEqual(res["verified_live"], 1)
        self.assertEqual(res["entailed_count"], 1)
        self.assertEqual(res["citation_accuracy_pct"], 50.0)
        self.assertIn("https://example.invalid/missing-paper", res["dead_urls"])

    def test_repomap_supports_single_file(self) -> None:
        fp = os.path.join(REPO_ROOT, "omega_core", "research_pro.py")
        rm = repo_map(fp)
        self.assertTrue(rm["ok"])
        self.assertEqual(rm["files_mapped"], 1)
        self.assertGreaterEqual(rm["total_symbols"], 6)


if __name__ == "__main__":
    unittest.main()
