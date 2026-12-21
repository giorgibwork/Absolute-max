from __future__ import annotations

import tempfile
import unittest

from omega_core.edge_engine import extract_evidence, run_edge_engine, score_finding
from omega_core.intelligence_scoreboard import run_intelligence_scoreboard


class EdgeEngineTests(unittest.TestCase):
    def test_extracts_mechanisms_numbers_and_contradictions(self) -> None:
        evidence = extract_evidence(
            "SQLite WAL fsync reduced p95 commit latency by 42% because pages remain cached. "
            "However, power loss can still lose 18ms of data."
        )
        self.assertIn("42%", evidence["numbers"])
        self.assertIn("18ms", evidence["numbers"])
        self.assertTrue(evidence["mechanisms"])
        self.assertTrue(evidence["contradictions"])

    def test_primary_mechanism_outranks_seo(self) -> None:
        primary = {
            "url": "https://github.com/example/repo/issues/1",
            "source": "github_issues",
            "title": "SQLite WAL fsync regression",
            "text": "WAL fsync reduced latency by 42% because pages remain cached.",
            "fetch_ok": True,
        }
        seo = {
            "url": "https://medium.com/example/best-sqlite-tips",
            "source": "web_index",
            "title": "Best SQLite tips and tutorials",
            "text": "Best practices and top 10 tips for everyone.",
            "fetch_ok": True,
        }
        primary["edge_lane"] = "github_primary"
        seo["edge_lane"] = "seo"
        self.assertGreater(score_finding(primary, "SQLite WAL latency"), score_finding(seo, "SQLite WAL latency"))

    def test_primary_documentation_is_not_dropped_as_stale(self) -> None:
        from omega_core.tx_gate import audit_research_lanes

        item = {
            "url": "https://www.sqlite.org/wal.html",
            "title": "SQLite WAL documentation 2005",
            "edge_lane": "papers_primary",
        }
        preserved = audit_research_lanes([item], current_year=2026, preserve_primary=True)
        self.assertEqual(preserved["survivor_count"], 1)
        self.assertEqual(preserved["dropped_stale"], 0)

    def test_empty_discovery_is_not_executable(self) -> None:
        from omega_core import ensure_dirs, get_paths

        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            ensure_dirs(paths)
            result = run_edge_engine("SQLite WAL", paths=paths, discovery=[], fetch_bodies=False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["ready_count"], 0)

    def test_unmocked_scoreboard_before_after(self) -> None:
        result = run_intelligence_scoreboard()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["legacy_passed"], 0)
        self.assertEqual(result["edge_passed"], 3)
        tasks = {task["name"]: task for task in result["tasks"]}
        blocked = tasks["blocked_primary_recovery"]
        self.assertIn("/blocked", blocked["edge"]["top_url"])
        self.assertTrue(any(record["ok"] and record["stealth_escalated"] for record in blocked["edge"]["fetch_records"]))
        self.assertTrue(any(
            attempt.get("status") == 403
            for record in blocked["edge"]["fetch_records"]
            for attempt in record["attempts"]
        ))
        native = tasks["orthogonal_cn_ru_contradictions"]
        self.assertGreaterEqual(native["edge"]["hidden_levers"], 2)
        self.assertEqual(native["edge"]["noise_leaks"], 0)
        gate = tasks["deterministic_execution_gate"]
        self.assertEqual(gate["edge"]["gate_blocked"], 1)
        self.assertEqual(gate["edge"]["ready_count"], 0)


if __name__ == "__main__":
    unittest.main()
