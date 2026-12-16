"""Offline tests for the feral/self-evolve/build/revenue upgrades.

Covers all five upgraded modules with zero network:
  * omega_core/v21_brain.py          dead research model purged
  * exocortex/self_evolve.py         self-hotspot miner + AlphaEvolve self-mutator
  * omega_core/plan_build_loop.py    CodeGraph context slice + feral race
  * exocortex/netcap_ripper.py       Apify PPE monetization defaults
  * exocortex/deal_sniper.py         feral proof audit receipt (never auto-sends)
"""
from __future__ import annotations

import inspect
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_EXO = os.path.join(ROOT, "exocortex")
if _EXO not in sys.path:
    sys.path.insert(0, _EXO)

import deal_sniper  # noqa: E402
import netcap_ripper  # noqa: E402
import self_evolve  # noqa: E402

from omega_core import plan_build_loop, v21_brain  # noqa: E402
from tests._isolation import IsolatedOmegaTest  # noqa: E402

MUSE = "opencode/muse-ember-1.1-free"


class _SharedIso(IsolatedOmegaTest):
    """Isolated OMEGA_HOME (from the base) + isolated OMEGA_SHARED_ROOT."""

    shared: str = ""
    _orig_shared: str | None = None

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        cls.shared = tempfile.mkdtemp(prefix="omega_shared_", dir=base)
        cls._orig_shared = os.environ.get("OMEGA_SHARED_ROOT")
        os.environ["OMEGA_SHARED_ROOT"] = cls.shared

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._orig_shared is None:
            os.environ.pop("OMEGA_SHARED_ROOT", None)
        else:
            os.environ["OMEGA_SHARED_ROOT"] = cls._orig_shared
        shutil.rmtree(cls.shared, ignore_errors=True)
        super().tearDownClass()

    def tmpdir(self, prefix: str = "feral_test_") -> str:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        path = tempfile.mkdtemp(prefix=prefix, dir=base)
        self.addCleanup(shutil.rmtree, path, True)
        return path


# ---------------------------------------------------------------------------
# 1. v21_brain: dead-model purge
# ---------------------------------------------------------------------------
class V21BrainPurgeTests(_SharedIso):
    def test_research_branch_has_no_dead_flint_model(self) -> None:
        models = v21_brain.BRANCH_PROFILES["research"]["models"]
        self.assertFalse([m for m in models if "flint" in m], models)

    def test_research_branch_has_live_opencode_models(self) -> None:
        models = v21_brain.BRANCH_PROFILES["research"]["models"]
        self.assertTrue(
            any("subq-savant-1.4-free" in m or "muse-ember-1.1-free" in m for m in models),
            models,
        )

    def test_research_route_still_yields_live_models(self) -> None:
        routed = v21_brain.route_specialized_branch(
            "compare papers on bayesian scaling research", today_iso="2026-12-16"
        )
        self.assertTrue(routed["ok"])
        self.assertEqual(routed["branch"], "research")
        self.assertTrue(routed["models"])
        self.assertFalse([m for m in routed["models"] if "flint" in m], routed["models"])


# ---------------------------------------------------------------------------
# 2. self_evolve: hotspot miner
# ---------------------------------------------------------------------------
class SelfHotspotTests(_SharedIso):
    def test_mine_self_hotspots_merges_all_sources(self) -> None:
        from omega_core import self_model
        from omega_core.self_heal import record_friction

        self_model.record_error("AssertionError", "VALUE != 42 in demo.py", "demo.py:1")
        record_friction(
            "verify_timeout", tool="omega-build",
            reason="verify took too long in demo.py", conv_id="hotspot-test",
        )
        spots = self_evolve.mine_self_hotspots(limit=5)
        self.assertIsInstance(spots, list)
        self.assertLessEqual(len(spots), 5)
        sources = {s["source"] for s in spots}
        self.assertIn("self_model", sources)
        self.assertIn("friction", sources)
        for spot in spots:
            self.assertTrue(spot["target"])
            self.assertIn("hint", spot)
            self.assertGreaterEqual(int(spot["count"]), 1)
            json.dumps(spot)  # must stay JSON-safe

    def test_mine_self_hotspots_respects_limit(self) -> None:
        from omega_core import self_model

        for i in range(4):
            self_model.record_error("TimeoutError", f"slow call site {i}", f"mod{i}.py:3")
        self.assertLessEqual(len(self_evolve.mine_self_hotspots(limit=1)), 1)
        self.assertLessEqual(len(self_evolve.mine_self_hotspots(limit=3)), 3)

    def test_mine_self_hotspots_warm_scan_is_fast(self) -> None:
        self_evolve.mine_self_hotspots(limit=5)  # warm imports + sqlite
        started = time.perf_counter()
        for _ in range(3):
            self_evolve.mine_self_hotspots(limit=5)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 1.5, f"3 warm scans took {elapsed * 1000:.1f}ms")

    def test_mine_self_hotspots_guarded_when_sources_missing(self) -> None:
        # Mock submodules too: in a full-suite run they may already sit in
        # sys.modules, and `from omega_core.x import y` would reuse them.
        fake_mods = {
            name: types.ModuleType(name)
            for name in (
                "omega_core", "omega_core.self_model",
                "omega_core.errors", "omega_core.self_heal",
            )
        }
        with mock.patch.dict(sys.modules, fake_mods):
            self.assertEqual(self_evolve.mine_self_hotspots(), [])

    def test_self_hotspots_cli(self) -> None:
        buf = StringIO()
        with mock.patch.object(sys, "argv", ["self_evolve.py", "self-hotspots", "--limit", "2"]), redirect_stdout(buf):
            rc = self_evolve.main()
        payload = json.loads(buf.getvalue())
        self.assertEqual(rc, 0)
        self.assertTrue(payload["ok"])
        self.assertLessEqual(len(payload["hotspots"]), 2)


# ---------------------------------------------------------------------------
# 3. self_evolve: AlphaEvolve self-mutator
# ---------------------------------------------------------------------------
class EvolveSelfPatchTests(_SharedIso):
    def _target(self, body: str = "VALUE = 1\n", name: str = "feral_target_mod.py") -> str:
        directory = self.tmpdir("evolve_target_")
        path = os.path.join(directory, name)
        Path(path).write_text(body, encoding="utf-8")
        return path

    def test_patch_candidate_staged_for_approval_never_merged(self) -> None:
        target = self._target("VALUE = 1\n")
        original = Path(target).read_text(encoding="utf-8")
        verify = f'{sys.executable} -c "import feral_target_mod as m; raise SystemExit(0 if m.VALUE == 2 else 1)"'
        res = self_evolve.evolve_self_patch(
            target, lambda src: src.replace("VALUE = 1", "VALUE = 2"), verify_cmd=verify,
        )
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["staged"])
        self.assertEqual(res["status"], "STAGED_FOR_APPROVAL")
        self.assertFalse(res["auto_merged"])
        self.assertEqual(Path(target).read_text(encoding="utf-8"), original, "original must never be merged")
        stored = {c["id"]: c for c in self_evolve.list_candidates()}
        self.assertIn(res["id"], stored)
        self.assertEqual(stored[res["id"]]["status"], "STAGED_FOR_APPROVAL")
        self.assertIn("ace_bullet", res)

    def test_unified_diff_patch_applies(self) -> None:
        target = self._target("A = 1\nB = 2\n")
        diff = (
            "--- f.py\n+++ f.py\n@@ -1,2 +1,2 @@\n A = 1\n-B = 2\n+B = 3\n"
        )
        res = self_evolve.evolve_self_patch(target, diff)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["staged"])

    def test_syntax_error_patch_is_killed(self) -> None:
        target = self._target()
        res = self_evolve.evolve_self_patch(target, "VALUE = (\n")
        self.assertFalse(res["ok"])
        self.assertFalse(res["staged"])
        self.assertEqual(res["status"], "KILLED")
        self.assertTrue(any("compile_failed" in r for r in res["kill_reasons"]), res["kill_reasons"])

    def test_no_op_patch_is_killed(self) -> None:
        target = self._target("VALUE = 1\n")
        res = self_evolve.evolve_self_patch(target, lambda src: src)
        self.assertFalse(res["ok"])
        self.assertTrue(any("no_op_patch" in r for r in res["kill_reasons"]), res["kill_reasons"])

    def test_latency_regression_is_killed(self) -> None:
        target = self._target("DELAY = 0.002\n")
        bench = f'{sys.executable} -c "import time, feral_target_mod as m; time.sleep(m.DELAY)"'
        res = self_evolve.evolve_self_patch(target, lambda src: "DELAY = 0.12\n", benchmark_cmd=bench)
        self.assertFalse(res["ok"], res)
        self.assertFalse(res["staged"])
        self.assertTrue(any("latency_regressed" in r for r in res["kill_reasons"]), res["kill_reasons"])
        self.assertGreater(res["candidate_ms"], res["baseline_ms"])

    def test_faster_patch_passes_latency_guard(self) -> None:
        target = self._target("DELAY = 0.030\n")
        bench = f'{sys.executable} -c "import time, feral_target_mod as m; time.sleep(m.DELAY)"'
        res = self_evolve.evolve_self_patch(target, lambda src: "DELAY = 0.001\n", benchmark_cmd=bench)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["latency_ok"])

    def test_offline_without_patch_fails(self) -> None:
        target = self._target()
        res = self_evolve.evolve_self_patch(target, None, offline=True)
        self.assertFalse(res["ok"])
        self.assertFalse(res["staged"])
        self.assertTrue(
            any("no_patch_supplied_offline" in r for r in res["kill_reasons"]), res["kill_reasons"]
        )

    def test_missing_target_fails_cleanly(self) -> None:
        res = self_evolve.evolve_self_patch("/nonexistent/nope.py", lambda src: src + "\n# x\n")
        self.assertFalse(res["ok"])
        self.assertTrue(any("target_not_found" in r for r in res["kill_reasons"]), res["kill_reasons"])


# ---------------------------------------------------------------------------
# 4. plan_build_loop: CodeGraph context slice + feral race
# ---------------------------------------------------------------------------
class CodeGraphSliceTests(_SharedIso):
    def _mini_repo(self) -> str:
        repo = self.tmpdir("cg_repo_")
        Path(repo, "lib.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
        Path(repo, "target.py").write_text(
            "from lib import helper\n\ndef run():\n    return helper()\n", encoding="utf-8"
        )
        Path(repo, "main.py").write_text(
            "from target import run\n\ndef main():\n    return run()\n", encoding="utf-8"
        )
        from omega_core.codegraph import CodeGraph

        graph = CodeGraph()
        try:
            indexed = graph.index_directory(repo)
        finally:
            graph.close()
        self.assertEqual(indexed["files_indexed"], 3)
        return repo

    def test_slice_exposes_upstream_callers_and_downstream_callees(self) -> None:
        repo = self._mini_repo()
        out = plan_build_loop._codegraph_context_slice(["target.py"], repo)
        self.assertIn("CodeGraph context", out)
        self.assertIn("upstream callers", out)
        self.assertIn("main.py:main", out)
        self.assertIn("downstream callees", out)
        self.assertIn("lib.py:helper", out)

    def test_slice_is_cached_and_fast(self) -> None:
        repo = self._mini_repo()
        plan_build_loop._codegraph_context_slice(["target.py"], repo)  # populate cache
        started = time.perf_counter()
        for _ in range(20):
            out = plan_build_loop._codegraph_context_slice(["target.py"], repo)
        elapsed = time.perf_counter() - started
        self.assertIn("main.py:main", out)
        self.assertLess(elapsed, 0.5, f"20 cached slices took {elapsed * 1000:.1f}ms")

    def test_slice_empty_targets_and_missing_file(self) -> None:
        self.assertEqual(plan_build_loop._codegraph_context_slice([], "."), "")
        self.assertEqual(plan_build_loop._codegraph_context_slice(["ghost.py"], self.tmpdir()), "")

    def test_slice_never_raises_on_broken_codegraph(self) -> None:
        repo = self.tmpdir()
        Path(repo, "target.py").write_text("def run():\n    return 1\n", encoding="utf-8")
        with mock.patch("omega_core.codegraph.CodeGraph.file_outline", side_effect=RuntimeError("boom")):
            out = plan_build_loop._codegraph_context_slice(["target.py"], repo)
        self.assertIsInstance(out, str)


class FeralRaceTests(_SharedIso):
    def _plan(self) -> plan_build_loop.BuildPlan:
        return plan_build_loop.BuildPlan(
            goal="race demo.py", target_files=["demo.py"],
            spec="Keep demo.py valid.", verify_cmd="true",
        )

    def _cwd_with_demo(self) -> str:
        cwd = self.tmpdir("feral_race_")
        Path(cwd, "demo.py").write_text("VALUE = 0\n", encoding="utf-8")
        return cwd

    def test_feral_race_default_is_false(self) -> None:
        sig = inspect.signature(plan_build_loop.execute_plan_build_loop)
        self.assertIn("feral_race", sig.parameters)
        self.assertIs(sig.parameters["feral_race"].default, False)

    def test_both_pass_faster_branch_wins_and_copies_back(self) -> None:
        cwd = self._cwd_with_demo()

        def coder_fn(spec: str, model: str) -> dict:
            wd = Path(plan_build_loop.current_feral_workdir())
            if "FERAL_BRANCH: feral" in spec:
                (wd / "demo.py").write_text("VALUE = 42\n# feral\n", encoding="utf-8")
            else:
                (wd / "demo.py").write_text("VALUE = 1\n# strict\n", encoding="utf-8")
            return {"ok": True}

        def verify_fn(cmd: str, timeout: int) -> tuple[int, str]:
            wd = Path(plan_build_loop.current_feral_workdir())
            text = (wd / "demo.py").read_text(encoding="utf-8")
            if "42" in text:
                time.sleep(0.005)
                return 0, "fast-ok"
            time.sleep(0.035)
            return 0, "slow-ok"

        res = plan_build_loop.execute_plan_build_loop(
            self._plan(), cwd=cwd, coder_fn=coder_fn, verify_fn=verify_fn, feral_race=True,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["status"], "DONE")
        info = res["feral_race"]
        self.assertEqual(info["winner_branch"], "B")
        self.assertEqual(info["winner_via"], "verify_ms")
        self.assertEqual(Path(cwd, "demo.py").read_text(encoding="utf-8"), "VALUE = 42\n# feral\n")
        branches = {b["branch"]: b for b in info["branches"]}
        self.assertFalse(branches["A"]["fired"])
        self.assertFalse(branches["B"]["fired"])
        self.assertEqual(len(info["branches"]), 2)

    def test_failing_branch_is_fired_and_other_wins(self) -> None:
        cwd = self._cwd_with_demo()

        def coder_fn(spec: str, model: str) -> dict:
            wd = Path(plan_build_loop.current_feral_workdir())
            if "FERAL_BRANCH: feral" in spec:
                (wd / "demo.py").write_text("VALUE = broken\n", encoding="utf-8")
            else:
                (wd / "demo.py").write_text("VALUE = 42\n", encoding="utf-8")
            return {"ok": True}

        def verify_fn(cmd: str, timeout: int) -> tuple[int, str]:
            wd = Path(plan_build_loop.current_feral_workdir())
            text = (wd / "demo.py").read_text(encoding="utf-8")
            return (0, "ok") if "VALUE = 42" in text else (1, "VALUE broken")

        res = plan_build_loop.execute_plan_build_loop(
            self._plan(), cwd=cwd, coder_fn=coder_fn, verify_fn=verify_fn, feral_race=True,
        )
        self.assertTrue(res["ok"], res)
        info = res["feral_race"]
        self.assertEqual(info["winner_branch"], "A")
        self.assertEqual(info["winner_via"], "sole_survivor")
        branches = {b["branch"]: b for b in info["branches"]}
        self.assertTrue(branches["B"]["fired"])
        self.assertNotEqual(branches["B"]["verify_rc"], 0)
        self.assertEqual(Path(cwd, "demo.py").read_text(encoding="utf-8"), "VALUE = 42\n")

    def test_both_fail_returns_architect_review_and_no_copy_back(self) -> None:
        cwd = self._cwd_with_demo()

        def coder_fn(spec: str, model: str) -> dict:
            wd = Path(plan_build_loop.current_feral_workdir())
            (wd / "demo.py").write_text("VALUE = broken\n", encoding="utf-8")
            return {"ok": True}

        def verify_fn(cmd: str, timeout: int) -> tuple[int, str]:
            return 1, "always broken"

        res = plan_build_loop.execute_plan_build_loop(
            self._plan(), cwd=cwd, coder_fn=coder_fn, verify_fn=verify_fn, feral_race=True,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "NEEDS_ARCHITECT_REVIEW")
        self.assertIsNone(res["feral_race"]["winner_branch"])
        self.assertEqual(Path(cwd, "demo.py").read_text(encoding="utf-8"), "VALUE = 0\n")

    def test_tournament_picks_winner_when_online(self) -> None:
        cwd = self._cwd_with_demo()

        def coder_fn(spec: str, model: str) -> dict:
            wd = Path(plan_build_loop.current_feral_workdir())
            (wd / "demo.py").write_text("VALUE = 42\n", encoding="utf-8")
            return {"ok": True}

        def verify_fn(cmd: str, timeout: int) -> tuple[int, str]:
            return 0, "ok"

        # Warm the slice cache under the isolated OMEGA_HOME, then blank the env
        # so the race takes the tournament path (patched: zero network).
        plan_build_loop._codegraph_context_slice(["demo.py"], cwd)
        with mock.patch.dict(os.environ, {"OMEGA_HOME": ""}), mock.patch(
            "omega_core.decisions.best_of_n_tournament",
            return_value={"ok": True, "winner_index": 0, "model": "mock-decision"},
        ) as tournament:
            res = plan_build_loop.execute_plan_build_loop(
                self._plan(), cwd=cwd, coder_fn=coder_fn, verify_fn=verify_fn, feral_race=True,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["feral_race"]["winner_via"], "tournament")
        self.assertEqual(res["feral_race"]["winner_branch"], "A")
        self.assertTrue(tournament.called)

    def test_cli_feral_flag_forwards(self) -> None:
        cwd = self._cwd_with_demo()
        seen: dict = {}

        def fake_execute(plan, **kwargs):
            seen.update(kwargs)
            return {"ok": True, "status": "DONE"}

        buf = StringIO()
        with mock.patch.object(plan_build_loop, "execute_plan_build_loop", side_effect=fake_execute), redirect_stdout(buf):
            rc = plan_build_loop.main([
                "--feral", "--goal", "g", "--spec", "s", "--verify", "true",
                "--files", "demo.py", "--cwd", cwd,
            ])
        self.assertEqual(rc, 0)
        self.assertTrue(seen.get("feral_race"))
        self.assertTrue(json.loads(buf.getvalue())["ok"])


# ---------------------------------------------------------------------------
# 5. netcap_ripper: Apify PPE monetization defaults
# ---------------------------------------------------------------------------
class NetcapPpeTests(_SharedIso):
    def _flows_path(self) -> str:
        items = [{"id": i, "title": f"Listing {i}"} for i in range(5)]
        flows = [{
            "method": "GET", "url": "https://api.example.com/v1/listings", "status": 200,
            "content_type": "application/json",
            "request_headers": {"Authorization": "Bearer RAWSECRET123", "X-Owner": "tester"},
            "response_body": json.dumps({"items": items, "next": None}),
        }]
        directory = self.tmpdir("netcap_flows_")
        path = os.path.join(directory, "flows.json")
        Path(path).write_text(json.dumps(flows), encoding="utf-8")
        return path

    def test_actor_ppe_defaults_present_and_legacy_keys_preserved(self) -> None:
        res = netcap_ripper.generate_artifacts(self._flows_path(), slug="ppe-check")
        self.assertTrue(res["ok"], res)
        actor_path = os.path.join(res["actor_dir"], "actor.json")
        with open(actor_path, encoding="utf-8") as fh:
            actor = json.load(fh)
        self.assertEqual(actor["pricingModel"], "PAY_PER_EVENT")
        self.assertTrue(actor["agenticPaymentsEnabled"])
        self.assertEqual(actor["minMemoryMbytes"], 512)
        self.assertEqual(actor["maxMemoryMbytes"], 1024)
        self.assertEqual(actor["name"], "ppe-check")
        self.assertIn("buildTags", actor)
        events = actor["payPerEvent"]["events"]
        self.assertAlmostEqual(events["apify-actor-start"]["unitPriceUsd"], 0.00005)
        self.assertIn("result-item", events)
        # Return payload exposes the same PPE metadata for programmatic consumers.
        self.assertEqual(res["pricingModel"], "PAY_PER_EVENT")
        self.assertTrue(res["agenticPaymentsEnabled"])
        self.assertEqual(res["minMemoryMbytes"], 512)
        self.assertEqual(res["maxMemoryMbytes"], 1024)

    def test_pay_per_event_config_carries_start_event(self) -> None:
        res = netcap_ripper.generate_artifacts(self._flows_path(), slug="ppe-config")
        with open(os.path.join(res["actor_dir"], "pay_per_event.json"), encoding="utf-8") as fh:
            ppe = json.load(fh)
        self.assertEqual(ppe["pricingModel"], "PAY_PER_EVENT")
        self.assertTrue(ppe["agenticPaymentsEnabled"])
        self.assertAlmostEqual(ppe["actorChargeEvents"]["apify-actor-start"]["unitPriceUsd"], 0.00005)
        # Same content is mirrored to the canonical ppe_config.json name.
        with open(os.path.join(res["actor_dir"], "ppe_config.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), ppe)
        with open(os.path.join(res["actor_dir"], ".actor", "actor.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["pricingModel"], "PAY_PER_EVENT")


# ---------------------------------------------------------------------------
# 6. deal_sniper: feral proof factory
# ---------------------------------------------------------------------------
class DealSniperFeralProofTests(_SharedIso):
    def _feral(self, **kwargs) -> dict:
        return deal_sniper.build_feral_proof(
            "", custom_title="Landing page for a bakery",
            custom_body="landing page website with menu and order button budget $300 this week",
            offline=True, **kwargs,
        )

    def test_feral_proof_writes_bonus_receipt_and_never_autosends(self) -> None:
        res = self._feral()
        self.assertTrue(res["ok"], {k: res.get(k) for k in ("ok", "error", "status", "feral_ok")})
        self.assertIs(res["auto_sent"], False)
        self.assertTrue(res["feral_ok"])
        receipt_path = res["feral_bonus_receipt_path"]
        self.assertTrue(os.path.isfile(receipt_path))
        self.assertEqual(os.path.dirname(receipt_path), res["demo_dir"])
        with open(receipt_path, encoding="utf-8") as fh:
            receipt = json.load(fh)
        self.assertIs(receipt["auto_sent"], False)
        self.assertTrue(receipt["ok"])
        self.assertTrue(receipt["checks"]["html_ok"])
        self.assertTrue(receipt["checks"]["starter_compiles"])
        self.assertGreaterEqual(len(receipt["steps"]), 2)
        self.assertTrue(os.path.isfile(os.path.join(res["demo_dir"], "index.html")))

    def test_standard_proof_unchanged_and_three_line_draft(self) -> None:
        res = deal_sniper.build_proof(
            "", custom_title="Scraper for listings",
            custom_body="python scraper for listings budget $200", offline=True,
        )
        self.assertTrue(res["ok"], res)
        self.assertIs(res["auto_sent"], False)
        self.assertNotIn("feral_bonus_receipt", res)
        draft_lines = [ln for ln in res["reply_draft"].splitlines() if ln.strip()]
        self.assertEqual(len(draft_lines), 3)

    def test_feral_proof_with_bad_deal_id_still_safe(self) -> None:
        res = deal_sniper.build_feral_proof("../escape", custom_title="Demo",
                                            custom_body="landing page budget $100", offline=True)
        self.assertIs(res["auto_sent"], False)
        if res.get("ok"):
            real = os.path.realpath(deal_sniper.demos_dir())
            self.assertTrue(os.path.realpath(res["demo_dir"]).startswith(real + os.sep))

    def test_feral_proof_cli(self) -> None:
        buf = StringIO()
        argv = [
            "deal_sniper.py", "build-feral-proof", "--title", "Landing page for gym",
            "--body", "landing page website budget $350", "--offline",
        ]
        with mock.patch.object(sys, "argv", argv), redirect_stdout(buf):
            rc = deal_sniper.main()
        payload = json.loads(buf.getvalue())
        self.assertEqual(rc, 0)
        self.assertIs(payload["auto_sent"], False)
        self.assertTrue(payload["ok"], payload.get("error"))


if __name__ == "__main__":
    unittest.main()
