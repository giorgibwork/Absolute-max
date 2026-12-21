from __future__ import annotations

import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from omega_core import ensure_dirs, get_paths
from omega_core.edge_engine import run_edge_engine
from omega_core.organism import _truth_receipt, closed_loop_run, routing_directive, verify_play

_PAGE = """<!doctype html><html><head><title>SQLite WAL fsync regression</title></head><body>
<p>SQLite WAL fsync reduced p95 commit latency by 42% because pages remain cached in memory.</p>
<p>However, power loss can still lose 18ms of data. This is a primary measured mechanism.</p>
</body></html>"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/verify/fail":
            status, body = 500, b"verification failed"
        elif path in ("/fail", "/win", "/verify/win"):
            status, body = 200, _PAGE.encode("utf-8")
        else:
            status, body = 404, b"not found"
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return None


class OrganismLoopTests(unittest.TestCase):
    def test_unseen_run_one_failure_changes_run_two_ranking(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                paths = get_paths(omega_home=td)
                ensure_dirs(paths)
                base = f"http://127.0.0.1:{server.server_address[1]}"
                discovery = [
                    {
                        "url": f"{base}/fail",
                        "verification_url": f"{base}/verify/fail",
                        "title": "SQLite WAL fsync regression",
                        "source": "github_issues",
                        "lane": "primary_code",
                    },
                    {
                        "url": f"{base}/win",
                        "verification_url": f"{base}/verify/win",
                        "title": "SQLite WAL fsync regression",
                        "source": "github_issues",
                        "lane": "primary_code",
                    },
                ]
                first = closed_loop_run(
                    "SQLite WAL fsync latency",
                    paths=paths,
                    discovery=discovery,
                    fetch_timeout=2,
                    run_id="run-1",
                )
                first_directive = routing_directive("research SQLite WAL", paths)
                stateless = run_edge_engine(
                    "SQLite WAL fsync latency",
                    paths=paths,
                    discovery=discovery,
                    fetch_timeout=2,
                )
                second = closed_loop_run(
                    "SQLite WAL fsync latency",
                    paths=paths,
                    discovery=discovery,
                    fetch_timeout=2,
                    run_id="run-2",
                )
                second_directive = routing_directive("research SQLite WAL", paths)
                from omega_core.router import route_invocation

                routed = route_invocation(
                    {"conversationId": "organism-loop", "lastUserInput": "research SQLite WAL"},
                    paths=paths,
                )
                routed_message = str(routed.get("injectSteps") or "")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertFalse(first["ok"], first)
        self.assertIn("/fail", first["selected_play"]["evidence_urls"][0])
        self.assertEqual(first["execution"]["outcome"], "failure")
        self.assertIn("/fail", stateless["plays"][0]["evidence_urls"][0])
        self.assertTrue(second["ok"], second)
        self.assertIn("/win", second["selected_play"]["evidence_urls"][0])
        ranked = {play["signal_key"]: play for play in second["ranked_plays"]}
        fail_key = next(key for key in ranked if key.endswith("/fail"))
        win_key = next(key for key in ranked if key.endswith("/win"))
        self.assertLess(ranked[fail_key]["historical_utility"], ranked[win_key]["historical_utility"])
        self.assertEqual(ranked[fail_key]["history_source"], "episodes")
        self.assertGreaterEqual(second["memory"]["episodes_recalled"], 1)
        self.assertIn("/fail", first_directive)
        self.assertIn("failure", first_directive)
        self.assertIn("/win", second_directive)
        self.assertIn("omega_organism_routing", routed_message)

    def test_math_lie_is_blocked_before_execution(self) -> None:
        receipt = _truth_receipt({"description": "Throughput gain: 19 * 27 = 999 requests/sec."})
        self.assertFalse(receipt["ok"])

    def test_missing_verification_target_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            ensure_dirs(paths)
            receipt = verify_play({"evidence_urls": []}, paths)
        self.assertFalse(receipt["ok"])
        self.assertEqual(receipt["status"], "missing_verification_url")


if __name__ == "__main__":
    unittest.main()
