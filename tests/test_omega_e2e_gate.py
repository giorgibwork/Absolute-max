#!/usr/bin/env python3
"""OMEGA Ruthless 8-Test End-to-End Functional Gate (Core Self-Verification System).

Zero mocks. Zero JSON/typo vanity checks.
Proves every load-bearing real-world workflow operates together in harmony:
  1. Live Rust omega-daemon (:4444) + 4/4 managed services + --help/--version safe while bound + MOSS dry-run.
  2. AST wiring audit (0 dead null calls, 0 broken producer-consumer contracts).
  3. Hard deterministic pre-execution constraint filter (Polymarket 2-year bug, expiry, floor, workspace, terms).
  4. Live adapters/antigem/pre_tool_guard.py subprocess enforcing tx_gate constraints fail-closed.
  5. Live omega_core.research.deep_research_bayesian wired end-to-end with tx_gate.audit_research_lanes.
  6. Live Scrapling 0.5.2 stealth fetcher wired in omega_core.research._scrapling_get (real HTTP 200).
  7. Live veriharness math lie-detector + tx_gate.py_compile_dirty syntax check.
  8. MOSS evolution baseline pinned (>=12 tests, 0 ruff/immutable violations) + 24h errors.jsonl clean.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

def _http_json(url: str, *, method: str = "GET", payload: dict[str, Any] | None = None, timeout: int = 12) -> tuple[int, Any]:
    from omega_core.daemon_auth import auth_headers

    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": "omega-e2e-gate/2.0", **auth_headers()}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8", errors="replace"))


class OmegaRuthlessE2EGate(unittest.TestCase):
    def test_e2e_01_daemon_services_cli_and_moss_gate_live(self) -> None:
        status, health = _http_json("http://127.0.0.1:4444/api/health", timeout=6)
        self.assertEqual(status, 200)
        self.assertEqual(health.get("engine"), "rust")
        self.assertTrue(health.get("ok"), f"daemon unhealthy: {health}")
        services = health.get("services") or []
        self.assertGreaterEqual(len(services), 4, f"expected >=4 services, got {services}")
        down = [s["name"] for s in services if not s.get("up") or s.get("circuit_open")]
        self.assertEqual(down, [], f"services down or circuit-open: {down}")

        daemon_bin = shutil.which("omega-daemon") or str(Path.home() / ".local" / "bin" / "omega-daemon")
        self.assertTrue(os.path.isfile(daemon_bin), f"omega-daemon binary missing: {daemon_bin}")
        for flag in ("--help", "--version"):
            p = subprocess.run([daemon_bin, flag], capture_output=True, text=True, timeout=5)
            self.assertEqual(p.returncode, 0, f"omega-daemon {flag} failed: rc={p.returncode} stderr={p.stderr}")
            self.assertTrue(p.stdout.strip(), f"omega-daemon {flag} returned empty output")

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
            {
                "id": "valid_90m",
                "title": "BTC > 100k by 13:30 UTC",
                "close_time": "2026-12-19T13:30:00Z",
                "stake": 25.0,
                "remaining_capital": 2100.0,
                "workspace_path": str(REPO / "omega_core" / "tx_gate.py"),
            },
            {
                "id": "polymarket_2yr_bug",
                "title": "Election 2028 market",
                "close_time": "2028-12-19T12:00:00Z",
                "stake": 25.0,
                "remaining_capital": 2100.0,
                "workspace_path": str(REPO / "omega_core" / "tx_gate.py"),
            },
            {
                "id": "missing_expiry",
                "title": "Mystery close market",
                "stake": 10.0,
                "remaining_capital": 2100.0,
                "workspace_path": str(REPO / "omega_core" / "tx_gate.py"),
            },
            {
                "id": "floor_breach",
                "title": "Short market breaching floor",
                "hours_to_close": 1.0,
                "stake": 40.0,
                "remaining_capital": 2020.0,
                "workspace_path": str(REPO / "omega_core" / "tx_gate.py"),
            },
            {
                "id": "wrong_workspace",
                "title": "Edit outside repo",
                "hours_to_close": 1.0,
                "stake": 10.0,
                "remaining_capital": 2100.0,
                "workspace_path": "/etc/passwd",
            },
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

        already_closed = enforce_action_constraints(
            {"hours_to_close": -0.5},
            {"max_hours_to_close": 2.0},
            now_utc=now,
        )
        self.assertEqual(already_closed["decision"], "BLOCK")

    def test_e2e_04_pre_tool_guard_enforces_constraints_live(self) -> None:
        guard = REPO / "adapters" / "antigem" / "pre_tool_guard.py"
        with tempfile.TemporaryDirectory() as td:
            cfile = Path(td) / "action_constraints.json"
            cfile.write_text(
                json.dumps({"max_hours_to_close": 2.0, "max_stake": 50.0, "forbidden_terms": ["cold-email"]}),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["OMEGA_HOME"] = os.path.join(td, "e2e_home")
            env["OMEGA_ACTION_CONSTRAINTS_FILE"] = str(cfile)

            bad = json.dumps({
                "conversationId": "e2e_guard_test",
                "toolCall": {
                    "name": "read_file",
                    "args": {"Path": str(REPO / "README.md"), "hours_to_close": 17520.0, "stake": 10.0},
                },
            })
            r_bad = subprocess.run([sys.executable, str(guard)], input=bad, capture_output=True, text=True, env=env, timeout=15)
            self.assertEqual(r_bad.returncode, 0, r_bad.stderr)
            out_bad = json.loads(r_bad.stdout)
            self.assertEqual(out_bad.get("decision"), "deny", out_bad)
            self.assertIn("EXPIRY_EXCEEDS_MAX_HOURS", out_bad.get("reason", ""))

            good = json.dumps({
                "conversationId": "e2e_guard_test",
                "toolCall": {
                    "name": "read_file",
                    "args": {"Path": str(REPO / "README.md"), "hours_to_close": 1.25, "stake": 20.0},
                },
            })
            r_good = subprocess.run([sys.executable, str(guard)], input=good, capture_output=True, text=True, env=env, timeout=15)
            self.assertEqual(r_good.returncode, 0, r_good.stderr)
            out_good = json.loads(r_good.stdout)
            self.assertIn(out_good.get("decision"), ("allow", "auto_approve"), out_good)

            # Native C fast-path binary must reach the same tx_gate verdicts via Python delegation.
            c_bin = Path.home() / ".local" / "bin" / "omega-pre-tool"
            if c_bin.is_file() and os.access(c_bin, os.X_OK):
                c_env = env.copy()
                c_env["OMEGA_GUARD_SCRIPT"] = str(guard)
                r_c_bad = subprocess.run([str(c_bin)], input=bad, capture_output=True, text=True, env=c_env, timeout=15)
                self.assertEqual(r_c_bad.returncode, 0, r_c_bad.stderr)
                self.assertEqual(json.loads(r_c_bad.stdout).get("decision"), "deny", r_c_bad.stdout)
                r_c_good = subprocess.run([str(c_bin)], input=good, capture_output=True, text=True, env=c_env, timeout=15)
                self.assertEqual(r_c_good.returncode, 0, r_c_good.stderr)
                self.assertIn(json.loads(r_c_good.stdout).get("decision"), ("allow", "auto_approve"), r_c_good.stdout)

    def test_e2e_05_live_research_pipeline_with_tx_lane_audit(self) -> None:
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

    def test_e2e_06_scrapling_stealth_escalation_live(self) -> None:
        from omega_core.research import _scrapling_get

        status, body = _scrapling_get("https://example.com/", timeout=10, max_bytes=32768)
        self.assertEqual(status, 200, f"Scrapling live GET failed: status={status}")
        self.assertIn("Example Domain", body, "Scrapling returned unexpected body")

    def test_e2e_07_veriharness_and_repo_py_compile_clean(self) -> None:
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

    def test_e2e_08_moss_baseline_and_error_log_health(self) -> None:
        import sqlite3

        db = Path.home() / ".antigem" / "state" / "harness_threads.db"
        self.assertTrue(db.is_file(), f"harness DB missing: {db}")
        con = sqlite3.connect(str(db))
        try:
            row = con.execute("SELECT v FROM meta WHERE k='evolve_baseline'").fetchone()
        finally:
            con.close()
        if os.environ.get("OMEGA_MOSS_NESTED") != "1":
            self.assertIsNotNone(row, "MOSS evolve_baseline not set")
            baseline = json.loads(row[0])
            self.assertGreaterEqual(int(baseline.get("tests_passed", 0)), 12, f"stale MOSS baseline: {baseline}")
            self.assertEqual(int(baseline.get("ruff_errors", 1)), 0, baseline)
            self.assertEqual(int(baseline.get("immutable_violations", 1)), 0, baseline)

        err_log = Path.home() / ".antigem" / "state" / "errors.jsonl"
        recent: list[str] = []
        if err_log.is_file():
            cutoff = time.time() - 86400
            for line in err_log.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                    if ev.get("kind") in ("hook_block", "hook_slow", "tool_error"):
                        continue
                    if float(ev.get("ts", 0)) >= cutoff:
                        recent.append(f"{ev.get('tag')}: {ev.get('type')}: {ev.get('msg')}")
                except Exception:
                    continue
        self.assertEqual(recent, [], f"recent unhandled runtime errors in errors.jsonl: {recent[:5]}")


    def test_e2e_09_first_principles_and_pinned_constraints_live(self) -> None:
        from omega_core.first_principles import (
            audit_first_principles,
            check_candidate,
            compile_pinned_constraints,
        )

        sync = compile_pinned_constraints()
        self.assertTrue(sync["ok"])
        self.assertEqual(sync["compiled"]["principal_floor"], 2000.0)
        self.assertTrue(Path(sync["path"]).is_file())

        audit_bad = audit_first_principles(
            "Launch a cold-email agency on free-tier phone-only hardware",
            assumptions=["everyone uses this template"],
        )
        self.assertFalse(audit_bad["ok"], f"slop not caught: {audit_bad}")
        self.assertGreaterEqual(len(audit_bad["axiom_violations"]), 1)
        self.assertGreaterEqual(len(audit_bad["inherited_assumptions"]), 2)
        self.assertGreaterEqual(len(audit_bad["temporary_constraints"]), 2)

        blocked_2yr = check_candidate(
            {"title": "2028 election", "hours_to_close": 17520.0, "stake": 20.0, "remaining_capital": 2200.0},
            max_hours_to_close=2.0,
        )
        self.assertFalse(blocked_2yr["ok"])
        blocked_floor = check_candidate(
            {"title": "short bet", "hours_to_close": 1.0, "stake": 100.0, "remaining_capital": 2050.0},
            max_hours_to_close=2.0,
        )
        self.assertFalse(blocked_floor["ok"])
        allowed_ok = check_candidate(
            {"title": "clean 90m setup", "hours_to_close": 1.5, "stake": 25.0, "remaining_capital": 2200.0},
            max_hours_to_close=2.0,
        )
        self.assertTrue(allowed_ok["ok"], allowed_ok)

    def test_e2e_10_cohesive_mind_manifest_omnifetch_and_risk(self) -> None:
        from omega_core.conformal_evalue import conformal_prediction_set
        from omega_core.dro_robas import evaluate_dro_robas
        from omega_core.omni_fetch import StealthFetcher
        from omega_core.tool_manifest import get_live_tool_manifest

        manifest = get_live_tool_manifest(force=True)
        for tok in ("fp", "e2e", "risk", "omega fp audit", "omega e2e"):
            self.assertIn(tok, manifest, f"manifest missing {tok}: {manifest}")

        sf = StealthFetcher(timeout=10, max_attempts=1)
        res = sf.get("https://example.com/")
        self.assertTrue(res.ok, f"StealthFetcher failed: {res.error} attempts={res.attempts}")
        self.assertIn("documentation examples", res.text)

        cp = conformal_prediction_set([0.1, 0.2, 0.3, 0.4, 0.5], {"a": 0.2, "b": 0.9}, alpha=0.2)
        self.assertIn("a", cp.get("prediction_set", []))
        dro = evaluate_dro_robas(
            ["safe", "risky"],
            ["good", "bad"],
            {"good": 0.7, "bad": 0.3},
            {"safe": {"good": 10.0, "bad": 8.0}, "risky": {"good": 15.0, "bad": -100.0}},
            radius_delta=0.2,
            bankroll=2050.0,
            ruin_floor=2000.0,
        )
        self.assertEqual(dro.get("dro_robas_winner"), "safe", dro)

    def test_e2e_11_goal_sync_unifies_all_modules(self) -> None:
        from omega_core import get_paths
        from omega_core.goal_state import format_goal_block, load_goal_state, sync_goal

        # Sync inside isolated temp OMEGA_HOME so real user goal_state.json isn't overwritten
        with tempfile.TemporaryDirectory() as td:
            old_home = os.environ.get("OMEGA_HOME")
            os.environ["OMEGA_HOME"] = td
            try:
                p = get_paths()
                res = sync_goal(
                    "Build fast verified edge with <=2h windows",
                    max_hours_to_close=2.0,
                    max_stake=50.0,
                    check_daemon=True,
                    paths=p,
                )
                self.assertTrue(res["ok"], res)
                self.assertTrue(res["daemon_ok"], res)
                self.assertEqual(res["principal_floor"], 2000.0)
                self.assertEqual(res["max_hours_to_close"], 2.0)
                self.assertEqual(res["max_stake"], 50.0)
                self.assertTrue(Path(res["constraints_path"]).is_file())
                st = load_goal_state(p)
                block = format_goal_block(st)
                self.assertIn("SYNC:", block)
                self.assertIn("max_h=2.0", block)

                bad = sync_goal("Run a cold-email agency with agent swarm", check_daemon=False, paths=p)
                self.assertFalse(bad["ok"])
                self.assertTrue(bad["slop_blocked"])
            finally:
                if old_home is None:
                    os.environ.pop("OMEGA_HOME", None)
                else:
                    os.environ["OMEGA_HOME"] = old_home

    def test_e2e_12_auto_goal_sync_on_user_prompt(self) -> None:
        router = REPO / "adapters" / "antigem" / "pre_invocation_router.py"
        with tempfile.TemporaryDirectory() as td:
            env = os.environ.copy()
            env["OMEGA_HOME"] = td
            payload = json.dumps({
                "conversationId": "autosync_e2e",
                "lastUserInput": "Find me a Polymarket bet under 2 hours, max $50 stake",
            })
            proc = subprocess.run(
                [sys.executable, str(router)],
                input=payload,
                capture_output=True,
                text=True,
                env=env,
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout)
            injected = out["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("omega_goal_sync", injected, injected)
            self.assertIn("max_h=2.0", injected, injected)
            self.assertIn("max_stake=50.0", injected, injected)

            cfile = Path(td) / "state" / "action_constraints.json"
            self.assertTrue(cfile.is_file(), "action_constraints.json was not auto-created")
            c = json.loads(cfile.read_text(encoding="utf-8"))
            self.assertEqual(c.get("max_hours_to_close"), 2.0, c)
            self.assertEqual(c.get("max_stake"), 50.0, c)
            self.assertEqual(c.get("principal_floor"), 2000.0, c)

            gfile = Path(td) / "state" / "goal_state.json"
            self.assertTrue(gfile.is_file(), "goal_state.json was not auto-created")
            g = json.loads(gfile.read_text(encoding="utf-8"))
            self.assertIn("under 2 hours", g.get("objective", ""), g)

    def test_e2e_13_zero_broken_adapter_imports(self) -> None:
        import ast
        import importlib

        broken: list[str] = []
        for p in sorted((REPO / "adapters" / "antigem").glob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(("omega_core", "exocortex")):
                    try:
                        mod = importlib.import_module(node.module)
                        for alias in node.names:
                            if alias.name != "*" and not hasattr(mod, alias.name):
                                broken.append(f"{p.name}:{node.lineno} missing {node.module}.{alias.name}")
                    except Exception as exc:
                        broken.append(f"{p.name}:{node.lineno} {node.module}: {type(exc).__name__}: {exc}")
        self.assertEqual(broken, [], f"broken imports in live adapter hooks: {broken}")

    def test_e2e_14_zero_silent_pass_in_adapters(self) -> None:
        import ast

        silent: list[str] = []
        for p in sorted((REPO / "adapters" / "antigem").glob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ExceptHandler) and len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    silent.append(f"{p.name}:{node.lineno}")
        self.assertEqual(silent, [], f"silent except:pass left in live hooks: {silent}")

    def test_e2e_15_pre_tool_guard_boundary_decisions(self) -> None:
        guard = REPO / "adapters" / "antigem" / "pre_tool_guard.py"
        with tempfile.TemporaryDirectory() as td:
            cfile = Path(td) / "action_constraints.json"
            cfile.write_text(
                json.dumps({
                    "max_hours_to_close": 2.0,
                    "max_stake": 50.0,
                    "principal_floor": 2000.0,
                    "forbidden_terms": ["cold-email"],
                }),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["OMEGA_HOME"] = td
            env["OMEGA_ACTION_CONSTRAINTS_FILE"] = str(cfile)

            def _decide(name: str, args: dict[str, Any]) -> dict[str, Any]:
                payload = json.dumps({
                    "conversationId": "e2e_stage1_guard",
                    "toolCall": {"name": name, "args": args},
                })
                proc = subprocess.run(
                    [sys.executable, str(guard)], input=payload,
                    capture_output=True, text=True, env=env, timeout=20,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                return json.loads(proc.stdout)

            self.assertEqual(
                _decide("ask_question", {"question": "Which scope first?"}).get("decision"),
                "allow",
            )
            self.assertIn(
                _decide("run_command", {"CommandLine": "git status --porcelain"}).get("decision"),
                ("allow", "auto_approve"),
            )
            # place_order: missing capital/stake/remaining AND floor-breaching both deny.
            self.assertEqual(_decide("place_order", {}).get("decision"), "deny")
            self.assertEqual(
                _decide("place_order", {
                    "stake": 10.0, "capital": 1500.0,
                    "remaining_capital": 1500.0, "hours_to_close": 1.0,
                }).get("decision"),
                "deny",
            )
            run_block = _decide(
                "run_command", {"CommandLine": "python3 trade.py place_order --amount 100"})
            self.assertEqual(run_block.get("decision"), "deny", run_block)
            reason = run_block.get("reason", "")
            self.assertTrue("CAPITAL" in reason or "R0_READONLY" in reason, run_block)

    def test_e2e_16_router_pinned_digest_token_diet(self) -> None:
        router = REPO / "adapters" / "antigem" / "pre_invocation_router.py"
        with tempfile.TemporaryDirectory() as td:
            env = os.environ.copy()
            env["OMEGA_HOME"] = td
            env.pop("OMEGA_FORCE_FULL_PINNED", None)

            def _turn(text: str) -> str:
                proc = subprocess.run(
                    [sys.executable, str(router)],
                    input=json.dumps({
                        "conversationId": "stage1_router_diet",
                        "lastUserInput": text,
                    }),
                    capture_output=True, text=True, env=env, timeout=30,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                out = json.loads(proc.stdout)
                steps = out.get("injectSteps") or []
                if steps and isinstance(steps[0].get("systemMessage"), dict):
                    return str(steps[0]["systemMessage"].get("systemMessage") or "")
                return ""

            turn1 = _turn("Find me a Polymarket bet under 2 hours, max $50 stake probe one")
            self.assertIn("<pinned_constraints>", turn1, turn1[:400])

            turn2 = _turn("Find me a Polymarket bet under 2 hours, max $50 stake probe two")
            self.assertIn('<pinned_constraints digest="', turn2, turn2[:400])
            self.assertNotIn("<pinned_constraints>\nRules below", turn2)
            self.assertLess(
                len(turn2), 0.3 * len(turn1),
                f"turn2 injected {len(turn2)} chars vs turn1 {len(turn1)} chars",
            )

            pin_file = Path(td) / "pinned_constraints.json"
            existing = json.loads(pin_file.read_text(encoding="utf-8")) if pin_file.is_file() else []
            if not isinstance(existing, list):
                existing = []
            pin_file.write_text(
                json.dumps(existing + ["Stage1 extra rule: verify digest rotation live."]),
                encoding="utf-8",
            )
            turn3 = _turn("Find me a Polymarket bet under 2 hours, max $50 stake probe three")
            self.assertIn("<pinned_constraints>", turn3, turn3[:400])
            self.assertIn("Stage1 extra rule", turn3, turn3[:600])

    def test_e2e_17_reasoning_gate_clarification_vs_victory(self) -> None:
        from omega_core.reasoning_gate import audit

        old_home = os.environ.get("OMEGA_HOME")
        with tempfile.TemporaryDirectory() as td:
            os.environ["OMEGA_HOME"] = td
            try:
                grill = audit(
                    "e2e_grill_gate",
                    "/grill-me research the best harness approach with hostile primary sources and CN RU evidence",
                    "1. Which approach first?\n"
                    "   a) Router token diet with measured savings\n"
                    "   b) Doctor daemon health check\n"
                    "Pick a) or b) and I will build exactly that next.",
                    code_edited=False,
                )
                grill_codes = {d.get("code") for d in grill.get("defects") or []}
                self.assertNotIn("non_consensus_missing", grill_codes, grill)
                self.assertNotIn("shallow_synthesis", grill_codes, grill)
                self.assertFalse(grill.get("block"), grill)

                victory = audit("e2e_grill_gate", "fix it", "everything is fixed", code_edited=False)
                self.assertTrue(victory.get("block"), victory)
                self.assertIn(
                    "victory_without_evidence",
                    {d.get("code") for d in victory.get("defects") or []},
                    victory,
                )
            finally:
                if old_home is None:
                    os.environ.pop("OMEGA_HOME", None)
                else:
                    os.environ["OMEGA_HOME"] = old_home

if __name__ == "__main__":
    unittest.main(verbosity=2)
