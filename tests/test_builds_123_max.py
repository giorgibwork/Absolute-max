"""Thorough tests for OMEGA Builds #1-#3 (observational memory, artifact
sandbox, vibe shield) + cross-OS wiring. Offline, temp roots only."""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from tests._isolation import IsolatedOmegaTest

REPO = Path(__file__).resolve().parent.parent
EXO = REPO / "exocortex"
_NEEDLE_TMP = "/" + "tmp"  # built indirectly: never write the literal here


def _load(name: str, filename: str):
    path = EXO / filename
    spec = importlib.util.spec_from_file_location(f"_t123_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"_t123_{name}"] = module
    spec.loader.exec_module(module)
    return module


def _tmp_root(test: unittest.TestCase) -> str:
    base = os.environ.get("TMPDIR") or tempfile.gettempdir()
    td = tempfile.mkdtemp(prefix="builds123-", dir=base)
    test.addCleanup(shutil.rmtree, td, ignore_errors=True)
    return td


class TestBuild1ObservationalMemory(IsolatedOmegaTest):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.om = _load("om", "observational_memory.py")

    def test_three_dates_tomorrow_week_and_dec22(self) -> None:
        fixed = time.mktime(datetime(2026, 12, 15, 9, 30).timetuple())
        d1 = self.om.resolve_three_dates("ship tomorrow", fixed)
        self.assertEqual(d1["observed_date"], "2026-12-15")
        self.assertEqual(d1["observed_hm"], "09:30")
        self.assertEqual(d1["referenced_date"], "2026-12-16")
        self.assertEqual(d1["relative_label"], "+1d")
        self.assertEqual(d1["inline_expansion"], "(meaning 2026-12-16)")
        d2 = self.om.resolve_three_dates("launch in 1 week", fixed)
        self.assertEqual(d2["referenced_date"], "2026-12-22")
        self.assertEqual(d2["relative_label"], "+7d")
        d3 = self.om.resolve_three_dates("deadline by Dec 22", fixed)
        self.assertEqual(d3["referenced_date"], "2026-12-22")
        d4 = self.om.resolve_three_dates("due 2027-01-05 officially", fixed)
        self.assertEqual(d4["referenced_date"], "2027-01-05")
        self.assertEqual(d4["inline_expansion"], "")
        d5 = self.om.resolve_three_dates("plain status note", fixed)
        self.assertEqual(d5["referenced_date"], "2026-12-15")
        self.assertEqual(d5["relative_label"], "today")
        d6 = self.om.resolve_three_dates("was due yesterday", fixed)
        self.assertEqual(d6["referenced_date"], "2026-12-14")
        self.assertEqual(d6["relative_label"], "-1d")

    def test_observe_prefix_stability_dedup_and_header(self) -> None:
        td = _tmp_root(self)
        obs_path = Path(td) / "om" / "OBSERVATIONS.md"
        r1 = self.om.observe(["primary model is muse-x", "routine status ok"], root=td, force=True)
        self.assertTrue(r1["ok"], r1)
        self.assertEqual(r1["added"], 2)
        before = obs_path.read_text(encoding="utf-8")
        self.assertTrue(before.startswith("# Observational Memory\nPart of [[OMEGA-APEX]]\n"), before[:80])
        r2 = self.om.observe(["primary model is muse-x", "new blocker crash on boot"], root=td, force=True)
        after = obs_path.read_text(encoding="utf-8")
        self.assertTrue(after.startswith(before), "append-only prefix must be byte-stable")
        self.assertEqual(r2["added"], 1)
        self.assertEqual(r2["duplicates_skipped"], 1)
        self.assertIn("## Date:", after)

    def test_reflect_conflict_superseding_and_ledger(self) -> None:
        td = _tmp_root(self)
        self.om.observe([
            "primary model is muse-x",
            "status is OPEN please",
            "primary model is deepseek-y",
            "status is DONE please",
        ], root=td, force=True)
        refl = self.om.reflect(root=td, force=True)
        self.assertTrue(refl["reflected"], refl)
        self.assertGreaterEqual(refl["superseded_count"], 2)
        text = (Path(td) / "om" / "OBSERVATIONS.md").read_text(encoding="utf-8")
        self.assertNotIn("primary model is muse-x", text)
        self.assertIn("deepseek-y", text)
        self.assertNotIn("status is OPEN", text)
        self.assertIn("status is DONE", text)
        ledger = (Path(td) / "om" / "SUPERSEDED_LEDGER.jsonl").read_text(encoding="utf-8")
        rows = [json.loads(ln) for ln in ledger.splitlines() if ln.strip()]
        self.assertGreaterEqual(len(rows), 2)
        for row in rows:
            self.assertIn("superseded_line", row)
            self.assertIn("superseded_by", row)
            self.assertIn("reason", row)
            self.assertIn("ts", row)
        # Below-threshold reflect is a no-op without force.
        again = self.om.reflect(root=td, force=False)
        self.assertFalse(again["reflected"])

    def test_query_fts5_and_sanitized_syntax(self) -> None:
        td = _tmp_root(self)
        self.om.observe([
            "primary model is deepseek-y zebra",
            "unrelated gym workout note",
        ], root=td, force=True)
        q = self.om.query_fs("deepseek-y", root=td, limit=5)
        self.assertGreaterEqual(q["count"], 1)
        self.assertTrue(any("deepseek" in h["text"] for h in q["hits"]))
        self.assertIn("three_dates", q["hits"][0])
        self.assertIn("source", q["hits"][0])
        q2 = self.om.query_fs('"unclosed (syntax zebra*', root=td, limit=5)
        self.assertTrue(q2["ok"], q2)
        self.assertTrue(any("zebra" in h["text"] for h in q2["hits"]), q2)

    def test_secret_scrubbing_everywhere(self) -> None:
        td = _tmp_root(self)
        self.om.observe([
            "deploy with sk-" + "Ab12" * 6 + " and ghp_" + "Cd34" * 6 + " right now",
            "token Bearer abcdef1234567890 password=hunter2secret here",
        ], root=td, force=True)
        obs = (Path(td) / "om" / "OBSERVATIONS.md").read_text(encoding="utf-8")
        raw = (Path(td) / "om" / "raw_buffer.jsonl").read_text(encoding="utf-8")
        for secret in ("sk-" + "Ab12" * 6, "ghp_" + "Cd34" * 6, "abcdef1234567890", "hunter2secret"):
            self.assertNotIn(secret, obs)
            self.assertNotIn(secret, raw)
        self.assertIn("[REDACTED]", obs)

    def test_sync_sources_idempotent_and_render_block(self) -> None:
        td = _tmp_root(self)
        mind = Path(td) / "mind"
        mind.mkdir(parents=True, exist_ok=True)
        (mind / "events.jsonl").write_text(
            json.dumps({"text": "deadline pay rent tomorrow money due"})
            + "\n"
            + json.dumps({"text": "routine status ping ok"})
            + "\n",
            encoding="utf-8",
        )
        s1 = self.om.sync_sources(root=td)
        self.assertEqual(s1["ingested"], 2, s1)
        s2 = self.om.sync_sources(root=td)
        self.assertEqual(s2["ingested"], 0, s2)
        self.assertEqual(s2["cursor"], s1["cursor"])
        block = self.om.render_cache_stable_block(root=td, max_chars=1200)
        self.assertTrue(block.startswith("<observational_memory>"))
        self.assertIn("deadline", block.lower())
        self.assertTrue(block.endswith("</observational_memory>"))
        empty_block = self.om.render_cache_stable_block(root=_tmp_root(self))
        self.assertEqual(empty_block, "")

    def test_strip_ui_boilerplate_removes_github_and_x_chrome(self) -> None:
        gh = self.om.strip_ui_boilerplate(
            "You must be signed in to fork a repository Star (105) Fork Star About "
            "No description, website, or topics provided. Resources Readme "
            "Cite this repository Custom properties 12 forks watching "
            "Stars Watchers Forks Report repository Latest commit "
            "Real repo implements a fast local FTS5 search index for documents"
        )
        self.assertNotIn("You must be signed in to fork a repository", gh)
        self.assertNotIn("must be signed in", gh.lower())
        self.assertNotIn("Star (105)", gh)
        self.assertNotIn("Latest commit", gh)
        self.assertIn("FTS5 search", gh)

        x = self.om.strip_ui_boilerplate(
            "We shipped a new local model today Video Unmute Impressions 433K "
            "Post options Verified Explain this post with Grok View quotes Show more"
        )
        self.assertNotIn("Explain this post with Grok", x)
        self.assertNotIn("Post options", x)
        self.assertNotIn("Impressions", x)
        self.assertNotIn("Unmute", x)
        self.assertIn("new local model", x)

        emoji, category, _ = self.om.classify_observation(
            "You must be signed in to fork a repository")
        self.assertNotEqual(emoji, "🔴")
        self.assertNotEqual(category, "constraint")

        td = _tmp_root(self)
        res = self.om.observe(
            ["Video Unmute Impressions 433K Post options Verified "
             "Explain this post with Grok"],
            root=td, force=True)
        self.assertEqual(res["added"], 0, res)

    def test_omega_om_selftest_cli(self) -> None:
        omega = shutil.which("omega")
        self.assertIsNotNone(omega, "omega binary required for CLI parity test")
        proc = subprocess.run([omega, "om", "selftest"], capture_output=True, text=True, timeout=120)
        payload = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 0, proc.stdout[-500:] + proc.stderr[-500:])
        self.assertTrue(payload["ok"], payload)
        self.assertTrue(all(payload["checks"].values()), payload["checks"])


class TestBuild2ArtifactSandbox(IsolatedOmegaTest):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.sb = _load("sb", "artifact_sandbox.py")

    def _make_seed(self, test: unittest.TestCase, name: str, content: str) -> str:
        td = _tmp_root(test)
        seed_dir = Path(td) / "seed"
        seed_dir.mkdir(parents=True, exist_ok=True)
        path = seed_dir / name
        path.write_text(content, encoding="utf-8")
        return str(path)

    def test_sandbox_isolation_and_handoff_receipts(self) -> None:
        td = _tmp_root(self)
        seed = Path(td) / "seed" / "in.txt"
        seed.parent.mkdir(parents=True, exist_ok=True)
        seed.write_text("hello sandbox\n", encoding="utf-8")
        sandbox = self.sb.ArtifactSandbox(
            stage_files=[str(seed)], base_cwd=str(seed.parent), root=td)
        rec = sandbox.run_step("copy-out", "cat in.txt > out.txt; echo done", artifact_globs=["out.txt"])
        self.assertEqual(rec["rc"], 0, rec)
        self.assertIn("out.txt", rec["changed_files"])
        scratch = sandbox.scratch_dir
        handoff = sandbox.finalize()
        self.assertTrue(handoff["ok"], handoff)
        self.assertEqual(handoff["steps_count"], 1)
        self.assertEqual(len(handoff["artifacts"]), 1)
        art = handoff["artifacts"][0]
        self.assertEqual(art["relpath"], "out.txt")
        self.assertEqual(art["sha256"], hashlib.sha256(b"hello sandbox\n").hexdigest())
        self.assertTrue(Path(handoff["trajectory_path"]).is_file())
        self.assertTrue(handoff["scratch_cleaned"])
        self.assertFalse(os.path.exists(scratch))
        # Isolation: the seed dir gained no out.txt.
        self.assertFalse((seed.parent / "out.txt").exists())

    def test_diff_first_divergent_and_bit_exact(self) -> None:
        td = _tmp_root(self)
        verify = 'python3 -c "from app import VALUE; assert VALUE == 42"'
        buggy = self._make_seed(self, "seed_buggy.txt", "VALUE = 1\n")
        good = self._make_seed(self, "seed_good.txt", "VALUE = 42\n")
        a = self.sb.ArtifactSandbox(stage_files=[buggy], base_cwd=os.path.dirname(buggy), root=td)
        a.run_step("stage", "cp seed_buggy.txt app.py", artifact_globs=["app.py"])
        a.run_step("verify", verify)
        ha = a.finalize()
        b = self.sb.ArtifactSandbox(stage_files=[good], base_cwd=os.path.dirname(good), root=td)
        b.run_step("stage", "cp seed_good.txt app.py", artifact_globs=["app.py"])
        b.run_step("verify", verify)
        hb = b.finalize()
        diff = self.sb.diff_trajectories(ha["run_id"], hb["run_id"], root=td)
        self.assertEqual(diff["first_divergent_step"], 1)
        self.assertFalse(diff["bit_exact_outputs"])
        self.assertTrue(any(d["a_rc"] == 1 and d["b_rc"] == 0 for d in diff["rc_deltas"]), diff)
        self.assertTrue(any(d["path"] == "app.py" for d in diff["hash_deltas"]), diff)
        self.assertIn("speedup_ratio", diff)
        self.assertIn("rc", diff["failure_to_fix_summary"])

    def test_replay_from_step_with_override_fix(self) -> None:
        td = _tmp_root(self)
        verify = 'python3 -c "from app import VALUE; assert VALUE == 42"'
        buggy = self._make_seed(self, "seed_buggy.txt", "VALUE = 1\n")
        good = self._make_seed(self, "seed_good.txt", "VALUE = 42\n")
        a = self.sb.ArtifactSandbox(stage_files=[buggy], base_cwd=os.path.dirname(buggy), root=td)
        a.run_step("stage", "cp seed_buggy.txt app.py", artifact_globs=["app.py"])
        a.run_step("verify", verify)
        ha = a.finalize()
        b = self.sb.ArtifactSandbox(stage_files=[good], base_cwd=os.path.dirname(good), root=td)
        b.run_step("stage", "cp seed_good.txt app.py", artifact_globs=["app.py"])
        b.run_step("verify", verify)
        hb = b.finalize()
        replay = self.sb.replay_from_step(
            ha["run_id"], start_step=1,
            override_cmd="printf 'VALUE = 42\\n' > app.py", root=td)
        self.assertTrue(replay["ok"], replay)
        self.assertTrue(replay["replay_handoff"]["ok"])
        diff_b = self.sb.diff_trajectories(replay["run_id"], hb["run_id"], root=td)
        self.assertTrue(diff_b["bit_exact_outputs"], diff_b)
        replay_arts = {x["relpath"]: x["sha256"] for x in replay["replay_handoff"]["artifacts"]}
        b_arts = {x["relpath"]: x["sha256"] for x in hb["artifacts"]}
        self.assertEqual(replay_arts, b_arts)

    def test_plan_build_loop_trajectory_diff(self) -> None:
        from omega_core.plan_build_loop import BuildPlan, execute_plan_build_loop

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            calls: list[str] = []

            def coder_fn(spec: str, model: str) -> dict:
                calls.append(model)
                value = 1 if len(calls) == 1 else 42
                (base / "demo.py").write_text(f"VALUE = {value}\n", encoding="utf-8")
                return {"ok": True}

            def verify_fn(cmd: str, timeout_s: int):
                text = (base / "demo.py").read_text(encoding="utf-8") if (base / "demo.py").exists() else ""
                return (0, "ok") if "VALUE = 42" in text else (1, "AssertionError VALUE != 42")

            plan = BuildPlan(
                goal="write demo.py with VALUE = 42",
                target_files=["demo.py"],
                spec="Create demo.py containing VALUE = 42.",
                verify_cmd='python3 -c "from demo import VALUE; assert VALUE == 42"',
            )
            result = execute_plan_build_loop(plan, cwd=td, coder_fn=coder_fn, verify_fn=verify_fn)
            self.assertTrue(result["ok"], result)
            self.assertEqual(len(result["trajectory_snapshots"]), 2)
            self.assertEqual(result["trajectory_snapshots"][0]["verify_rc"], 1)
            self.assertIn("duration_ms", result["trajectory_snapshots"][0])
            td_diff = result["trajectory_diff"]
            self.assertEqual(td_diff["rc_transition"], "1->0")
            self.assertIn("demo.py", td_diff["fixed_files"])
            self.assertIn("summary", td_diff)

    def test_omega_sandbox_selftest_cli(self) -> None:
        omega = shutil.which("omega")
        self.assertIsNotNone(omega)
        proc = subprocess.run([omega, "sandbox", "selftest"], capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout[-500:] + proc.stderr[-500:])
        payload = json.loads(proc.stdout[: proc.stdout.rfind("}") + 1]) if proc.stdout.strip() else {}
        self.assertTrue(payload["ok"], payload)


class TestBuild3VibeShield(IsolatedOmegaTest):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.vibe = _load("vibe", "vibe_shield.py")

    def test_detect_frustration_calm_vs_critical(self) -> None:
        calm = self.vibe.detect_frustration("please add a small settings button, thanks!")
        self.assertEqual(calm["level"], "CALM")
        self.assertFalse(calm["halt_blind_edits"])
        self.assertLess(calm["score"], 35)
        hot = self.vibe.detect_frustration(
            "WHAT THE FUCK IS THIS?!? IT IS STILL BROKEN!! YOU BROKE EVERYTHING, STOP BUILDING!!",
            recent_user_turns=["no do it differently", "wrong again", "i said stop"],
        )
        self.assertEqual(hot["level"], "CRITICAL_HALT")
        self.assertTrue(hot["halt_blind_edits"])
        self.assertGreaterEqual(hot["score"], 70)
        self.assertTrue(hot["signals"])
        mid = self.vibe.detect_frustration("this is still broken?! why are you not fixing it")
        self.assertIn(mid["level"], ("FRICTION", "CRITICAL_HALT"))
        self.assertGreater(mid["score"], calm["score"])

    def test_translate_vibe_to_spec_contract_and_buildplan(self) -> None:
        tr = self.vibe.translate_vibe_to_spec(
            "the app is lagging and ugly, remember everything but don't burn tokens")
        self.assertIn("lagging", tr["matched_lexicon_terms"])
        self.assertIn("ugly", tr["matched_lexicon_terms"])
        contract = tr["goal_os_contract"]
        self.assertEqual(set(contract), {"target_outcome", "hard_boundaries", "yes_no_proof_check"})
        self.assertTrue(all(contract[k] for k in contract))
        plan = tr["build_plan"]
        self.assertEqual(plan["coders"], [
            "opencode/muse-ember-1.1-free", "opencode/deepseek-v4.1-flash-free"])
        self.assertTrue(plan["target_files"])
        self.assertTrue(plan["verify_cmd"])
        self.assertTrue(plan["invariants"])
        self.assertGreaterEqual(tr["estimated_token_burn_saved_pct"], 70)
        self.assertGreaterEqual(len(self.vibe.VIBE_LEXICON), 20)

    def test_quota_floor_force_vs_allow(self) -> None:
        td = _tmp_root(self)
        self.vibe.record_quota_snapshot(
            {"buckets": {"a": {"remaining_fraction": 0.045}, "b": {"remaining_fraction": 0.9}}},
            root=td)
        forced = self.vibe.check_quota_floor(root=td)
        self.assertEqual(forced["action"], "FORCE_FREE_POOL")
        self.assertFalse(forced["allow_sparing_neon"])
        self.assertAlmostEqual(float(forced["min_remaining_pct"]), 4.5, places=1)
        self.assertTrue(forced["router_banner"])
        self.assertEqual(forced["free_pool"][0], "opencode/muse-ember-1.1-free")
        self.vibe.record_quota_snapshot({"buckets": {"a": {"remaining_pct": 42.0}}}, root=td)
        allowed = self.vibe.check_quota_floor(root=td)
        self.assertEqual(allowed["action"], "ALLOW_NEON")
        self.assertTrue(allowed["allow_sparing_neon"])
        self.assertEqual(allowed["router_banner"], "")
        self.vibe.record_quota_snapshot({"buckets": {"a": {"remaining_pct": 7.0}}}, root=td)
        warned = self.vibe.check_quota_floor(root=td)
        self.assertEqual(warned["action"], "WARN_CONSERVE")
        self.assertTrue(warned["allow_sparing_neon"])
        self.assertIn("quota_floor_guard", warned["router_banner"])

    def test_routing_pick_diverted_by_quota_floor(self) -> None:
        td = _tmp_root(self)
        routing = _load("routing", "routing.py")
        saved_config, saved_spend = routing.CONFIG, routing.SPEND
        routing.CONFIG = os.path.join(td, "exocortex.json")
        routing.SPEND = os.path.join(td, "spend.json")
        self.addCleanup(setattr, routing, "CONFIG", saved_config)
        self.addCleanup(setattr, routing, "SPEND", saved_spend)
        self.vibe.record_quota_snapshot({"buckets": {"a": {"remaining_pct": 4.5}}}, root=td)
        with patch.dict(os.environ, {"OMEGA_SHARED_ROOT": td}):
            routing._VIBE_MODULE = None
            picked = routing.pick("synth")
            self.assertTrue(picked["ok"], picked)
            self.assertEqual(picked["engine"], "opencode/deepseek-v4.1-flash-free")
            self.assertTrue(picked["quota_shield_triggered"])
            self.assertFalse(picked["sparing"])
            with self.assertRaises(SystemExit) as ctx:
                routing.spend("synth")
            self.assertEqual(ctx.exception.code, 3)
            self.vibe.record_quota_snapshot({"buckets": {"a": {"remaining_pct": 42.0}}}, root=td)
            allowed = routing.pick("synth")
            self.assertFalse(allowed.get("quota_shield_triggered"))
            self.assertTrue(str(allowed.get("engine", "")).startswith("agy/"), allowed)

    def test_statusline_persists_live_quota_snapshot(self) -> None:
        home_td = _tmp_root(self)
        shared_q = Path("/sdcard/Documents/OmegaVault/omega_shared/quota/live_quota.json")
        had_shared = shared_q.is_file()
        saved_shared = shared_q.read_bytes() if had_shared else b""
        payload = {
            "model": {"id": "Gemini-Test"},
            "context_window": {
                "used_percentage": 12.5,
                "current_usage": {"input_tokens": 1000, "cache_read_tokens": 900},
            },
            "quota": {
                "default": {"remaining_fraction": 0.042},
                "other": {"remaining_fraction": 0.5},
            },
        }
        env = dict(os.environ)
        env["HOME"] = home_td
        try:
            proc = subprocess.run(
                [sys.executable, str(Path.home() / ".gemini" / "antigravity-cli" / "statusline.py")],
                input=json.dumps(payload), capture_output=True, text=True, timeout=30, env=env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr[-400:])
            self.assertIn("OMEGA", proc.stdout)
            snap_path = Path(home_td) / ".antigem" / "state" / "live_quota.json"
            self.assertTrue(snap_path.is_file(), "statusline must persist live_quota.json")
            snap = json.loads(snap_path.read_text(encoding="utf-8"))
            self.assertAlmostEqual(float(snap["min_remaining_pct"]), 4.2, places=1)
            self.assertEqual(snap["cache_pct"], 90)
            self.assertIn("buckets", snap)
        finally:
            if had_shared:
                shared_q.write_bytes(saved_shared)
            elif shared_q.is_file():
                shared_q.unlink()

    def test_omega_vibe_selftest_and_quota_cli(self) -> None:
        omega = shutil.which("omega")
        self.assertIsNotNone(omega)
        proc = subprocess.run([omega, "vibe", "selftest"], capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout[-500:] + proc.stderr[-500:])
        td = _tmp_root(self)
        env = dict(os.environ)
        env["OMEGA_SHARED_ROOT"] = td
        qproc = subprocess.run(
            [omega, "vibe", "quota", "--record-pct", "3.0"],
            capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(qproc.returncode, 0, qproc.stdout[-400:] + qproc.stderr[-400:])
        payload = json.loads(qproc.stdout)
        self.assertEqual(payload["action"], "FORCE_FREE_POOL")
        self.assertFalse(payload["allow_sparing_neon"])

    def test_singularity_hub_status_blocks(self) -> None:
        td = _tmp_root(self)
        mind = Path(td) / "mind"
        mind.mkdir(parents=True, exist_ok=True)
        (mind / "events.jsonl").write_text(
            json.dumps({"text": "deadline submit taxes tomorrow"}) + "\n", encoding="utf-8")
        hub = _load("hub", "singularity_hub.py")
        with patch.dict(os.environ, {"OMEGA_SHARED_ROOT": td}):
            snap = hub.get_status()
        for key in ("om", "sandbox", "vibe", "quota"):
            self.assertIn(key, snap, snap.keys())
        self.assertGreaterEqual(int(snap["om"].get("observations") or 0), 1)
        self.assertIn("sandbox_trajectories", snap["sandbox"])
        self.assertIn("quota", snap["vibe"])

    def test_router_frustration_halt_injected(self) -> None:
        from omega_core.router import route_invocation

        payload = {
            "lastUserInput": "WHAT THE FUCK IS THIS?!? STILL BROKEN!! YOU BROKE EVERYTHING STOP BUILDING!!",
            "conversationId": "vibetest123",
        }
        result = route_invocation(payload)
        steps = result.get("injectSteps") or []
        self.assertTrue(steps, result)
        text = json.dumps(steps)
        self.assertIn("<vibe_frustration_halt>", text)

    def test_tool_manifest_new_weapons_under_900(self) -> None:
        import dataclasses

        from omega_core import get_paths
        from omega_core.tool_manifest import get_live_tool_manifest

        with tempfile.TemporaryDirectory() as td:
            p = dataclasses.replace(get_paths(), state_dir=td)
            manifest = get_live_tool_manifest(p, force=True)
        self.assertLess(len(manifest.encode("utf-8")), 900, manifest)
        self.assertIn("omega-code", manifest)
        self.assertIn("omega vibe quota", manifest)
        for cmd in ("om", "sandbox", "vibe"):
            self.assertIn(cmd, manifest)

    def test_hard_invariants_no_literal_tmp_and_timeouts(self) -> None:
        for filename in (
            "observational_memory.py", "artifact_sandbox.py", "vibe_shield.py",
        ):
            src = (EXO / filename).read_text(encoding="utf-8")
            self.assertNotIn(_NEEDLE_TMP, src, filename)
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr == "run" and isinstance(node.func.value, ast.Name) \
                            and node.func.value.id == "subprocess":
                        self.assertIn("timeout", {k.arg for k in node.keywords},
                                      f"{filename}:{node.lineno} subprocess.run without timeout")
                    if node.func.attr == "urlopen":
                        self.assertTrue(
                            "timeout" in {k.arg for k in node.keywords} or len(node.args) >= 3,
                            f"{filename}:{node.lineno} urlopen without timeout")


if __name__ == "__main__":
    unittest.main()
