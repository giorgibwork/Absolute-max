"""Fail-closed verification tests for live research lineage, bot-block rejection, TOC lift, and 100Q SHA-256."""
from __future__ import annotations

import hashlib
import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from omega_core.research_institution import (  # noqa: E402
    _DEFAULT_LIVE_OUTPUT_DIR,
    benchmark_toc_vs_flat_on_page,
    check_fetched_content_usefulness,
    deduplicate_evidence_lineage,
)


class TestResearchLiveChallenge(unittest.TestCase):
    def test_ten_reprints_collapse_to_one_family(self) -> None:
        base_claim = (
            "Redmi K70 vermeer touch sampling dropped from 480 Hz to 240 Hz under thermal throttling "
            "at 45 C battery temperature causing 14.2 ms input latency spikes in benchmark runs."
        )
        items = [
            {
                "url": f"https://blog-reprint-{i}.example.com/k70-touch-{i}",
                "title": "Redmi K70 touch latency spikes at 45 C",
                "snippet": base_claim,
                "text": base_claim,
            }
            for i in range(10)
        ]
        res = deduplicate_evidence_lineage(items)
        self.assertEqual(res["total_documents"], 10)
        self.assertEqual(res["independent_family_count"], 1)
        self.assertEqual(res["syndicated_duplicates_collapsed"], 9)
        self.assertEqual(len(res["independent_lines"]), 1)

    def test_cloudflare_200_rejected(self) -> None:
        cf_html = (
            "<!DOCTYPE html><html><head><title>Just a moment...</title></head>"
            "<body><div id='cf-browser-verification'>Checking your browser before accessing example.com. "
            "Please wait while Cloudflare validates your connection. "
            "<script>var cf_chl_opt = {cvId: '3'};</script></div></body></html>"
        )
        chk = check_fetched_content_usefulness(200, cf_html)
        self.assertFalse(chk["useful"])
        self.assertEqual(chk["block_reason"], "cloudflare_challenge")
        self.assertTrue(len(chk["content_sha256"]) == 64)

    def test_structured_toc_vs_flat_with_table_and_exception(self) -> None:
        md = (
            "# Storage Engine Architecture\n\n"
            "Overview paragraph describing write-ahead logging, read snapshots, and checkpoint pacing across systems. " * 4
            + "\n\n## Concurrency Model\n\n"
            "Readers acquire shared snapshots while writers serialize page appends through a single commit coordinator. " * 4
            + "\n\n## Compaction Schedule\n\n"
            "Background compaction merges immutable SST levels once fanout exceeds the configured ratio threshold. " * 4
            + "\n\n### Exception Matrix And Retry Thresholds\n\n"
            "| Error Code | Retries | Backoff ms | Exception Behavior |\n"
            "| --- | ---: | ---: | --- |\n"
            "| SQLITE_BUSY_SNAPSHOT | 0 | 0 | Abort transaction immediately; snapshot invalidated |\n"
            "| SQLITE_PROTOCOL_QUORUM | 2 | 175 | Re-read coordinator epoch before retry |\n"
            "Caveat: never retry SQLITE_BUSY_SNAPSHOT inside an open write transaction because the read view is stale "
            "and triggers permanent deadlock exception storms across concurrent workers.\n"
        )
        res = benchmark_toc_vs_flat_on_page(md, is_html=False, source_url="doc://wal-spec", chunk_chars=240)
        self.assertTrue(res["evaluated"], f"expected evaluated=True, got {res}")
        self.assertTrue(res["structure_hit"])
        self.assertGreaterEqual(res["structure_boundary_integrity"], res["flat_boundary_integrity"])
        self.assertIn("Exception Matrix", res["target_section_title"])

    def test_live_100q_artifact_sha256_verified(self) -> None:
        out_root = Path(_DEFAULT_LIVE_OUTPUT_DIR).expanduser()
        json_path = out_root / "live_100q_results.json"
        sha_path = out_root / "live_100q_results.json.sha256"
        self.assertTrue(json_path.is_file(), f"missing live 100Q artifact: {json_path}")
        self.assertTrue(sha_path.is_file(), f"missing live 100Q sha256 file: {sha_path}")

        raw_bytes = json_path.read_bytes()
        computed_file_sha = hashlib.sha256(raw_bytes).hexdigest()
        recorded_sha_line = sha_path.read_text(encoding="utf-8").strip().split()[0]
        self.assertEqual(computed_file_sha, recorded_sha_line)

        data = json.loads(raw_bytes.decode("utf-8"))
        self.assertGreater(int(data.get("verified", 0)), 0)
        self.assertEqual(int(data.get("attempted", 0)), len(data.get("results") or []))
        out_meta = data.get("output_paths") or {}
        self.assertNotIn("results_sha256", out_meta)
        expected_payload_sha = hashlib.sha256(
            json.dumps(data["results"], sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        self.assertEqual(out_meta.get("results_payload_sha256"), expected_payload_sha)


if __name__ == "__main__":
    unittest.main()
