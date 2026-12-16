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
    cluster_syndicated_sources,
    hyperresearch_scholar_search,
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

    def test_cluster_syndicated_sources_deduplicates_reprints(self) -> None:
        empty_items, empty_stats = cluster_syndicated_sources([])
        self.assertEqual(empty_items, [])
        self.assertEqual(empty_stats, {"total": 0, "independent": 0, "syndicated_copies": 0})

        sample = [
            {
                "title": "Acme Launches Quantum Widget",
                "url": "https://wire.example.com/a",
                "snippet": "Acme Corp today announced the launch of its new quantum widget designed for low-power edge devices across global markets.",
            },
            {
                "title": "Acme Launches Quantum Widget - Reprint",
                "url": "https://reprint1.example.com/b",
                "snippet": "Acme Corp today announced the launch of its new quantum widget designed for low-power edge devices across global markets.",
            },
            {
                "title": "Independent Benchmark of Acme Widget",
                "url": "https://lab.example.org/bench",
                "snippet": "We tested the power draw and latency of the new device under sustained thermal load and measured 4.2 watts at peak throughput.",
            },
        ]
        annotated, stats = cluster_syndicated_sources(sample)
        self.assertEqual(stats, {"total": 3, "independent": 2, "syndicated_copies": 1})
        self.assertFalse(annotated[0]["is_syndicated_copy"])
        self.assertTrue(annotated[1]["is_syndicated_copy"])
        self.assertEqual(annotated[0]["independence_cluster_id"], annotated[1]["independence_cluster_id"])
        self.assertFalse(annotated[2]["is_syndicated_copy"])
        self.assertNotEqual(annotated[0]["independence_cluster_id"], annotated[2]["independence_cluster_id"])

    def test_hyperresearch_scholar_search_graceful_and_schema(self) -> None:
        from unittest import mock
        import omega_core.research_pro as rp

        self.assertEqual(hyperresearch_scholar_search("   "), [])
        with mock.patch.object(rp, "_HYPERRESEARCH_SRC", "/nonexistent/hyperresearch/src"):
            self.assertEqual(hyperresearch_scholar_search("algebraic effects"), [])

        class _FakePaper:
            def __init__(self, title, doi, oa_url, year, sources, abstract):
                self.title = title
                self.doi = doi
                self.oa_url = oa_url
                self.url = ""
                self.year = year
                self.sources = sources
                self.abstract = abstract

        class _FakeProv:
            def available(self):
                return True

            def search(self, conn, q, limit):
                return [
                    _FakePaper("Handlers of Algebraic Effects", "10.1000/test1", "https://oa.example.org/p1.pdf", 2009, ["openalex"], "Effect handlers paper."),
                    _FakePaper("Handlers of Algebraic Effects", "10.1000/test1", "https://oa.example.org/p1.pdf", 2009, ["crossref"], "Duplicate URL paper."),
                ]

        fake_reg = mock.Mock()
        fake_reg.all_providers.return_value = [_FakeProv()]
        fake_dedup = mock.Mock()
        fake_dedup.merge_papers.side_effect = lambda xs: xs

        with (
            mock.patch.dict("sys.modules", {"hyperresearch": mock.Mock(), "hyperresearch.scholar": mock.Mock(registry=fake_reg, dedup=fake_dedup), "hyperresearch.scholar.registry": fake_reg, "hyperresearch.scholar.dedup": fake_dedup}),
            mock.patch("os.path.isdir", return_value=True),
        ):
            hits = hyperresearch_scholar_search("algebraic effects", limit=3, timeout_s=5.0)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["source"], "hyperresearch:openalex")
        self.assertEqual(hits[0]["lane"], "academic")
        self.assertEqual(hits[0]["doi"], "10.1000/test1")
        self.assertEqual(hits[0]["oa_url"], "https://oa.example.org/p1.pdf")
        self.assertEqual(hits[0]["year"], 2009)

    def test_rrf_downweights_syndicated_copies(self) -> None:
        items = [
            {
                "title": "Acme Quantum Widget Launch",
                "url": "https://wire.example.com/orig",
                "snippet": "Acme Quantum Widget improves edge latency by 25% under load.",
                "source": "web",
            },
            {
                "title": "Acme Quantum Widget Launch - Reprint",
                "url": "https://mirror.example.com/reprint",
                "snippet": "Acme Quantum Widget improves edge latency by 25% under load.",
                "source": "web",
            },
        ]
        clustered, stats = cluster_syndicated_sources(items)
        self.assertEqual(stats["syndicated_copies"], 1)
        ranked = rrf_stage_aware_rerank("Acme Quantum Widget latency", clustered)
        self.assertEqual(ranked[0]["url"], "https://wire.example.com/orig")
        self.assertGreater(ranked[0]["final_score"], ranked[1]["final_score"] + 5.0)


if __name__ == "__main__":
    unittest.main()
