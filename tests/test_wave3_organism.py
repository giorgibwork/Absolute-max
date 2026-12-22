from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_EXO = os.path.join(_ROOT, "exocortex")
for _path in (_EXO, _ROOT):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import mind_mirror  # noqa: E402
import omega_arsenal  # noqa: E402
import persistent_runner  # noqa: E402
import routing  # noqa: E402
import self_evolve  # noqa: E402
from omega_core import get_paths  # noqa: E402
from omega_core import non_consensus_v2 as nc  # noqa: E402
from omega_core import outer_loop  # noqa: E402
from omega_core import session_monitor as sm  # noqa: E402
from omega_core import self_heal  # noqa: E402
from omega_core.harness import route_model  # noqa: E402
from omega_core.omni_fetch import StealthFetcher, _host_of  # noqa: E402
from omega_core.organism import (  # noqa: E402
    failure_hotspots,
    model_priors_for,
    priors_for,
    record_subsystem_outcome,
    record_subsystem_outcomes,
    record_truth_outcome,
    source_priors_for,
)
from omega_core.veriharness import verify_output  # noqa: E402
from scripts import moss_evolve  # noqa: E402


class _PrimaryHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = (
            b"<html><head><title>Primary local evidence</title></head><body><p>"
            + b"verified primary mechanism and concrete measurement " * 8
            + b"</p></body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        return


class TestWave3Organism(unittest.TestCase):
    def test_fetch_tier_priors_change_real_fallback_execution(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _PrimaryHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("OMEGA_HOME", None)
                paths = get_paths(omega_home=td)
                url = f"http://127.0.0.1:{server.server_port}/article"
                host = _host_of(url)
                fetcher = StealthFetcher(paths=paths, max_attempts=1, timeout=2)
                fetcher._scrapling_checked = True
                fetcher._scrapling = None
                fetcher._cr_checked = True
                fetcher._cr = None
                tiers = ("httpx", "openalex_oa", "ego_chrome_cdp", "urllib")
                self.assertEqual(fetcher._rank_tiers(host, tiers)[0], "httpx")
                for tier in ("httpx", "openalex_oa", "ego_chrome_cdp"):
                    for _ in range(2):
                        record_subsystem_outcome("fetch_tier", tier, "failure", scope=host, paths=paths)
                record_subsystem_outcome("fetch_tier", "urllib", "win", scope=host, paths=paths)
                self.assertEqual(fetcher._rank_tiers(host, tiers)[0], "urllib")
                result = fetcher.get(url)
                self.assertTrue(result.ok, result.error)
                self.assertEqual(result.engine, "urllib")
                self.assertEqual(result.attempts[-1]["tier"], "urllib")
                self.assertNotIn("httpx", [attempt.get("tier") for attempt in result.attempts])
                self.assertGreaterEqual(
                    priors_for("fetch_tier", ["urllib"], scope=host, paths=paths)["urllib"]["wins"], 1,
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_discovery_lanes_share_priors_and_rerank_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            domain = "cashflow"
            for _ in range(2):
                record_subsystem_outcome("discovery_lane", "hn_live", "failure", scope=domain, paths=paths)
            record_subsystem_outcome("discovery_lane", "github_primary", "win", scope=domain, paths=paths)
            lane_priors = priors_for(
                "discovery_lane", ["hn_live", "github_primary"], scope=domain, paths=paths,
            )
            tasks = [("hn:axis", lambda: []), ("gh:axis", lambda: [])]
            self.assertEqual(nc._rank_discovery_tasks(tasks, lane_priors)[0][0], "gh:axis")
            evidence = [
                {"source": "hn_live", "url": "https://hn.example/old"},
                {"source": "github_primary", "url": "https://github.com/example/new"},
            ]
            self.assertEqual(nc._rank_discovery_evidence(evidence, lane_priors)[0]["source"], "github_primary")
            record_subsystem_outcomes(
                "source", [{"key": "https://github.com/example/new", "outcome": "win"}], paths=paths,
            )
            self.assertEqual(
                source_priors_for(["https://github.com/example/new"], paths=paths)[
                    "https://github.com/example/new"
                ]["source"],
                "state",
            )

    def test_truth_catchers_demote_models_and_quarantine_test_regressions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            result = verify_output(
                "Throughput gain: 19 * 27 = 999 requests/sec.",
                run_probes=True, use_llm=False, model="bad-model",
                source="https://bad.example/page", paths=paths,
            )
            self.assertEqual(result["verdict"], "REFUTED")
            self.assertGreaterEqual(model_priors_for(["bad-model"], paths=paths)["bad-model"]["failures"], 1)
            self.assertGreaterEqual(
                source_priors_for(["https://bad.example/page"], paths=paths)["https://bad.example/page"]["failures"], 1,
            )
            self.assertNotEqual(route_model("bad-model", "goal", paths=paths)["model"], "bad-model")

            sm.record_test_run(
                "live_conv", "python3 -m unittest discover -s tests",
                "Ran 20 tests in 0.1s\n\nOK\n", ok=True, paths=paths,
                model="bad-model", source="https://bad.example/page",
            )
            sm.record_test_run(
                "live_conv", "python3 -m unittest discover -s tests",
                "Ran 10 tests in 0.1s\n\nFAILED (failures=2)\n", ok=False, paths=paths,
                model="bad-model", source="https://bad.example/page",
            )
            self.assertFalse(sm.check_peak_regression("live_conv", paths=paths)["ok"])
            self.assertGreaterEqual(model_priors_for(["bad-model"], paths=paths)["bad-model"]["failures"], 2)

            for output, ok in (("Ran 20 tests in 0.1s\n\nOK\n", True), ("Ran 10 tests in 0.1s\n\nFAILED (failures=2)\n", False)):
                sm.record_test_run(
                    "e2e_guard_test", "python3 -m unittest discover -s tests", output,
                    ok=ok, paths=paths, model="synthetic-model",
                )
            sm.check_peak_regression("e2e_guard_test", paths=paths)
            self.assertEqual(model_priors_for(["synthetic-model"], paths=paths)["synthetic-model"]["source"], "default")

    def test_shared_hotspots_and_promotion_gate_reach_all_evolution_engines(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            record_subsystem_outcome("research", "bad-source", "failure", question="q", paths=paths)
            self.assertEqual(failure_hotspots(paths=paths, limit=1)[0]["target"], "omega_core/research.py")
            goal, hotspot = moss_evolve._resolve_goal(None, paths)
            self.assertIsNotNone(hotspot)
            self.assertIn("omega_core/research.py", goal)
            with mock.patch.dict(os.environ, {"OMEGA_HOME": td}):
                spots = self_evolve.mine_self_hotspots(limit=10)
            self.assertTrue(any(s.get("source") == "organism" and s.get("file") == "omega_core/research.py" for s in spots))
            digest = outer_loop._build_history_digest(Path(td) / "candidates", organism_paths=paths)
            self.assertIn("omega_core/research.py", digest)

            baseline = {"ruff_errors": 0, "tests_passed": 10, "tests_failed": 0}
            candidate = {**baseline, "immutable_violations": 0, "oversized_skills": 0, "changed_files": 1, "changed_lines": 1}
            gate = moss_evolve.evaluate_dimension_gate(
                baseline, candidate, changed_paths=[".github/workflows/ci.yml"],
            )
            self.assertFalse(gate["passed"])
            self.assertTrue(any("protected_path" in reason for reason in gate["regressions"]))

            diff = "--- a/omega_core/router.py\n+++ b/omega_core/router.py\n@@ -1 +1 @@\n-old\n+new\n"
            verdict = outer_loop.classify_promotion(
                diff,
                {"fitness": 90.0, "baseline_fitness": 80.0, "regressions": 0,
                 "held_out_ok": True, "ruff_errors": 1, "run_id": "run_wave3"},
                cold_verdict="PASS",
            )
            self.assertEqual(verdict["action"], "REJECT")
            self.assertIn("organism_gate", verdict["reason"])

            run_dir = Path(td) / "candidates" / "run_001"
            run_dir.mkdir(parents=True)
            (run_dir / "manifest.json").write_text(
                json.dumps({"decision": "ACCEPTED", "safety": {}}), encoding="utf-8",
            )
            (run_dir / "score.json").write_text(
                json.dumps({"regressions": 0, "held_out_ok": True}), encoding="utf-8",
            )
            (run_dir / "diff.patch").write_text(
                "--- a/tx_gate.py\n+++ b/tx_gate.py\n@@ -1 +1 @@\n-old\n+new\n", encoding="utf-8",
            )
            promoted = outer_loop.promote_run("run_001", repo_root=Path(td), candidates_dir=Path(td) / "candidates")
            self.assertFalse(promoted["ok"])
            self.assertIn("organism_promotion_gate", promoted["error"])

    def test_persistent_runner_outcome_demotes_next_exocortex_route(self) -> None:
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OMEGA_HOME", None)
            paths = get_paths(omega_home=td)
            state = {"goal": "goal", "domain": "general", "model": "bad-model", "mission_id": ""}
            persistent_runner._record_runner_outcome(
                state, "VERIFY", False, "failed https://bad.example/page", "false", paths,
            )
            self.assertGreaterEqual(model_priors_for(["bad-model"], paths=paths)["bad-model"]["failures"], 1)
            self.assertGreaterEqual(
                source_priors_for(["https://bad.example/page"], paths=paths)["https://bad.example/page"]["failures"], 1,
            )
            config = Path(td) / "routing.json"
            config.write_text(json.dumps({"stages": {"gather": ["bad-model", "good-model"]}, "sparing_daily_caps": {}}), encoding="utf-8")
            with mock.patch.object(routing, "CONFIG", str(config)), mock.patch.object(routing, "SPEND", str(Path(td) / "spend.json")):
                self.assertEqual(routing.pick("gather", paths=paths)["engine"], "good-model")

    def test_mind_mirror_and_arsenal_consume_source_outcomes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            root = Path(td) / "mind-root"
            good = "https://good.example/article"
            bad = "https://bad.example/article"
            with mock.patch.object(mind_mirror, "singularity_root", return_value=str(root)):
                mind_mirror.ingest_event(
                    "clipboard", "com.android.chrome", "good primary technical mechanism with concrete evidence",
                    url=good, organism_paths=paths,
                )
                mind_mirror.ingest_event(
                    "clipboard", "com.android.chrome", "bad primary source produces contradictory evidence",
                    url=bad, organism_paths=paths,
                )
                mind_mirror.ingest_event(
                    "clipboard", "com.android.chrome", "rejected contradictory technical claim with evidence",
                    url=bad, action="reject", organism_paths=paths,
                )
                distilled = mind_mirror.distill(organism_paths=paths)
            recent = distilled["taste_graph"]["recent_high_signal"]
            good_weight = next(row["weight"] for row in recent if "good primary" in row["text"])
            bad_weight = next(row["weight"] for row in recent if "bad primary" in row["text"])
            self.assertGreater(good_weight, bad_weight)

            record_truth_outcome(source=bad, outcome="failure", paths=paths)
            record_truth_outcome(source=good, outcome="win", paths=paths)
            result = omega_arsenal._score_survivors_with_bayes(
                [
                    {"move": "bad play", "mechanism": "bad", "url": bad, "prior_p": 0.1},
                    {"move": "good play", "mechanism": "good", "url": good, "prior_p": 0.1},
                ],
                "goal", organism_paths=paths,
            )
            rows = {row["move"]: row for row in result["scored_survivors"]}
            self.assertLess(rows["bad play"]["posterior"], rows["good play"]["posterior"])
            self.assertLess(rows["bad play"]["organism_source_utility"], rows["good play"]["organism_source_utility"])

    def test_live_telemetry_excludes_synthetic_noise_from_moss(self) -> None:
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OMEGA_HOME", None)
            os.environ["HOME"] = td
            with mock.patch.object(self_heal, "HOME", td):
                paths = get_paths()
                self_heal.record_friction(
                    "tool_error", tool="boom", reason="synthetic boom", conv_id="e2e_guard_test", paths=paths,
                )
                self_heal._omega_swallow("e2e_test", RuntimeError("boom"))
                self.assertFalse((Path(paths.state_dir) / "friction.jsonl").exists())
                self.assertFalse((Path(paths.state_dir) / "errors.jsonl").exists())
                self.assertTrue((Path(paths.state_dir) / "synthetic_friction.jsonl").exists())
                self.assertTrue((Path(paths.state_dir) / "synthetic_errors.jsonl").exists())
                self.assertEqual(moss_evolve._resolve_goal(None, paths), ("", None))

                explicit_paths = get_paths(omega_home=str(Path(td) / "explicit-home"))
                self_heal.record_friction(
                    "tool_error", tool="explicit_boom", reason="synthetic explicit path",
                    conv_id="e2e_guard_test", paths=explicit_paths,
                )
                self.assertTrue((Path(explicit_paths.state_dir) / "synthetic_friction.jsonl").exists())
                self.assertFalse((Path(explicit_paths.state_dir) / "friction.jsonl").exists())

                self_heal.record_friction(
                    "tool_error", tool="real_tool", reason="real production failure", conv_id="live_conv", paths=paths,
                )
                goal, hotspot = moss_evolve._resolve_goal(None, paths)
                self.assertIsNotNone(hotspot)
                self.assertNotIn("boom", goal)
                self.assertIn("real_tool", goal)


if __name__ == "__main__":
    unittest.main()
