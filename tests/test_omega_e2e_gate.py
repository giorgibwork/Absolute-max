#!/usr/bin/env python3
"""OMEGA Ruthless 5-Test End-to-End Functional Gate.

Zero mocks. Zero JSON/typo vanity checks.
Proves the 5 load-bearing real-world workflows operate together in harmony:
  1. Live Rust omega-daemon (:4444) + 4/4 managed services healthy + MOSS dry-run gate.
  2. AST wiring audit (0 dead null calls, 0 broken producer-consumer contracts).
  3. Hard deterministic pre-execution constraint filter (blocks 2-year market on <=2h
     bound, missing expiry, principal-floor breach, out-of-bounds workspace, forbidden terms;
     allows valid <=2h candidate).
  4. Live omega_core.research.deep_research_bayesian wired end-to-end with
     tx_gate.audit_research_lanes (real discovery + live lane audit receipt).
  5. Live veriharness math lie-detector + tx_gate.py_compile_dirty syntax check.
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import unittest
import urllib.request
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _http_json(url: str, *, method: str = "GET", payload: dict[str, Any] | None = None, timeout: int = 12) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": "omega-e2e-gate/1.0"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8", errors="replace"))


class OmegaRuthlessE2EGate(unittest.TestCase):
    def test_e2e_01_daemon_services_and_moss_gate_live(self) -> None:
        status, health = _http_json("http://127.0.0.1:4444/api/health", timeout=6)
        self.assertEqual(status, 200)
        self.assertEqual(health.get("engine"), "rust")
        self.assertTrue(health.get("ok"), f"daemon unhealthy: {health}")
        services = health.get("services") or []
        self.assertGreaterEqual(len(services), 4, f"expected >=4 services, got {services}")
        down = [s["name"] for s in services if not s.get("up") or s.get("circuit_open")]
        self.assertEqual(down, [], f"services down or circuit-open: {down}")

        if os.environ.get("OMEGA_MOSS_NESTED") == "1":
            evo_status, evo = _http_json("http://127.0.0.1:4444/api/evolve/status", timeout=8)
        else:
            evo_status, evo = _http_json(
                "http://127.0.0.1:4444/api/evolve/start",
                method="POST",
                payload={"goal": "e2e-dry-run-gate", "dry_run": True},
                timeout=45,
            )
        self.assertEqual(evo_status, 200)
        self.assertTrue(evo.get("ok"), f"moss dry-run failed: {evo}")

    def test_e2e_02_wiring_audit_zero_dead_stubs_or_broken_contracts(self) -> None:
        from omega_core.wiring_audit import audit_wiring

        report = audit_wiring(str(REPO))
        self.assertTrue(
            report["ok"],
            f"wiring audit failed: dead={report['dead_null_calls']} broken={report['broken_contracts']}",
        )
        self.assertGreaterEqual(report["files_scanned"], 100)
        self.assertEqual(report["dead_null_calls"], [])
        self.assertEqual(report["broken_contracts"], [])

    def test_e2e_03_hard_deterministic_constraint_gate(self) -> None:
        from omega_core.tx_gate import enforce_action_constraints, filter_candidates_deterministic

        now = datetime.datetime(2026, 12, 19, 12, 0, 0, tzinfo=datetime.UTC)
        constraints = {
            "max_hours_to_close": 2.0,
            "min_hours_to_close": 0.1,
            "max_stake": 50.0,
            "principal_floor": 2000.0,
            "allowed_workspace_prefixes": [str(REPO)],
            "forbidden_terms": ["ez-bar", "cold-email"],
        }

        candidates = [
            # Valid: closes in 90 min, stake 25, capital stays above floor, inside repo
            {
                "id": "valid_90m",
                "title": "BTC > 100k by 13:30 UTC",
                "close_time": "2026-12-19T13:30:00Z",
                "stake": 25.0,
                "remaining_capital": 2100.0,
                "workspace_path": str(REPO / "omega_core" / "tx_gate.py"),
            },
            # Bug reproduction: 2-year market when user specified <= 2h
            {
                "id": "polymarket_2yr_bug",
                "title": "Election 2028 market",
                "close_time": "2028-12-19T12:00:00Z",
                "stake": 25.0,
                "remaining_capital": 2100.0,
                "workspace_path": str(REPO / "omega_core" / "tx_gate.py"),
            },
            # Fail-closed: missing expiry
            {
                "id": "missing_expiry",
                "title": "Mystery close market",
                "stake": 10.0,
                "remaining_capital": 2100.0,
                "workspace_path": str(REPO / "omega_core" / "tx_gate.py"),
            },
            # Principal floor breach
            {
                "id": "floor_breach",
                "title": "Short market breaching floor",
                "hours_to_close": 1.0,
                "stake": 40.0,
                "remaining_capital": 2020.0,
                "workspace_path": str(REPO / "omega_core" / "tx_gate.py"),
            },
            # Wrong workspace path
            {
                "id": "wrong_workspace",
                "title": "Edit outside repo",
                "hours_to_close": 1.0,
                "stake": 10.0,
                "remaining_capital": 2100.0,
                "workspace_path": "/etc/passwd",
            },
            # Forbidden term
            {
                "id": "banned_slop",
                "title": "Cold-email local businesses agency",
                "hours_to_close": 1.0,
                "stake": 10.0,
                "remaining_capital": 2100.0,
                "workspace_path": str(REPO / "omega_core" / "tx_gate.py"),
            },
        ]

        res = filter_candidates_deterministic(candidates, constraints, now_utc=now)
        self.assertEqual([c["id"] for c in res["allowed"]], ["valid_90m"])
        self.assertEqual(res["blocked_count"], 5)

        codes_by_id = {
            c["id"]: {v["code"] for v in c["_gate"]["violations"]}
            for c in res["blocked"]
        }
        self.assertIn("EXPIRY_EXCEEDS_MAX_HOURS", codes_by_id["polymarket_2yr_bug"])
        self.assertIn("MISSING_OR_UNPARSEABLE_EXPIRY", codes_by_id["missing_expiry"])
        self.assertIn("PRINCIPAL_FLOOR_BREACH", codes_by_id["floor_breach"])
        self.assertIn("WORKSPACE_OUT_OF_BOUNDS", codes_by_id["wrong_workspace"])
        self.assertIn("FORBIDDEN_TERM_MATCH", codes_by_id["banned_slop"])

        # Direct single-call fail-closed check
        already_closed = enforce_action_constraints(
            {"hours_to_close": -0.5},
            {"max_hours_to_close": 2.0},
            now_utc=now,
        )
        self.assertEqual(already_closed["decision"], "BLOCK")

    def test_e2e_04_live_research_pipeline_with_tx_lane_audit(self) -> None:
        from omega_core.research import deep_research_bayesian

        out = deep_research_bayesian(
            "rust async runtime tokio vs smol benchmark 2026",
            mode="FAST",
            fetch_top_bodies=0,
            max_bodies=0,
        )
        self.assertTrue(out.get("ok"), f"deep_research_bayesian failed: {out}")
        self.assertGreaterEqual(int(out.get("sources_count", 0)), 2, "live research returned <2 sources")
        self.assertIn("lane_audit", out, "tx_gate.audit_research_lanes is not wired into deep_research_bayesian")
        la = out["lane_audit"]
        self.assertIn("status", la)
        self.assertIn("lanes", la)
        self.assertIn("dropped_seo", la)

    def test_e2e_05_veriharness_and_repo_py_compile_clean(self) -> None:
        from omega_core.tx_gate import py_compile_dirty
        from omega_core.veriharness import verify_math_claims

        lie = verify_math_claims("Throughput gain: 19 * 27 = 999 requests/sec.")
        truth = verify_math_claims("Throughput gain: 19 * 27 = 513 requests/sec.")
        lie_failed = lie.get("failed", lie.get("mismatches", lie.get("errors", [])))
        truth_failed = truth.get("failed", truth.get("mismatches", []))
        self.assertTrue((lie.get("ok") is False) or len(lie_failed) >= 1, f"veriharness missed math lie: {lie}")
        self.assertTrue((truth.get("ok") is True) or len(truth_failed) == 0, f"veriharness rejected math truth: {truth}")

        chk = py_compile_dirty(str(REPO))
        self.assertTrue(chk["ok"], f"syntax error in dirty repo files: {chk['errors']}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
