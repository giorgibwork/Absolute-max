"""Comprehensive regression tests for Team 3 RSI upgrades (offline, isolated)."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from tests._isolation import IsolatedOmegaTest

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from exocortex import (  # noqa: E402
    artifact_sandbox,
    mind_mirror,
    observational_memory,
    self_evolve,
    singularity_hub,
)


def _tmp_dir(test: unittest.TestCase, prefix: str = "rsi-t3-") -> Path:
    base = os.environ.get("TMPDIR") or tempfile.gettempdir()
    td = tempfile.mkdtemp(prefix=prefix, dir=base)
    test.addCleanup(shutil.rmtree, td, ignore_errors=True)
    return Path(td)


class _IsolatedSharedTest(IsolatedOmegaTest):
    def setUp(self) -> None:
        super().setUp()
        self.iso_path = _tmp_dir(self, prefix="rsi-t3-iso-")
        self.shared = str(self.iso_path / "shared")
        os.makedirs(self.shared, exist_ok=True)
        env_patch = mock.patch.dict(os.environ, {
            "OMEGA_SHARED_ROOT": self.shared,
            "OMEGA_QUEUE": str(Path(self.shared) / "queue" / "missions.json"),
            "OMEGA_LEDGER": str(Path(self.shared) / "ledger" / "claims.jsonl"),
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def make_git_repo(self, name: str, files: dict[str, str]) -> str:
        repo = self.iso_path / "repos" / name
        repo.mkdir(parents=True, exist_ok=True)
        for rel, body in files.items():
            target = repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
        return str(repo)


class TestObservationalMemoryUpgrades(IsolatedOmegaTest):
    def test_query_fs_dedups_across_sources_preserves_observations_priority_and_respects_limit(self) -> None:
        td = _tmp_dir(self)
        root = str(td)
        shared_text = "Astra local index synchronization milestone achieved for offline agents"
        observational_memory.observe([
            shared_text,
            "Astra beta benchmark completed cleanly on arm64 hardware",
            "Astra gamma latency stayed under twenty milliseconds",
            "Astra delta storage compaction removed stale entries",
            "Astra epsilon FTS5 index verified across all stores",
        ], root=root, force=True)
        # Seed identical shared_text into mind/events.jsonl too so all 3 FTS sources contain it.
        mind_dir = td / "mind"
        mind_dir.mkdir(parents=True, exist_ok=True)
        (mind_dir / "events.jsonl").write_text(
            json.dumps({"text": shared_text}) + "\n", encoding="utf-8"
        )
        observational_memory._rebuild_fts(root=root)

        res = observational_memory.query_fs("Astra", root=root, limit=5)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["count"], 5, res["hits"])
        texts = [h["text"] for h in res["hits"]]
        self.assertEqual(len(texts), len(set(texts)), f"duplicate hits returned: {texts}")
        astra_hits = [h for h in res["hits"] if h["text"] == shared_text]
        self.assertEqual(len(astra_hits), 1)
        self.assertEqual(astra_hits[0]["source"], "observations")
        self.assertTrue(astra_hits[0]["observed_date"])

        # CLI --limit must be honored by main().
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"OMEGA_SHARED_ROOT": root}), contextlib.redirect_stdout(buf):
            rc = observational_memory.main(["query", "Astra", "--limit", "2"])
        self.assertEqual(rc, 0)
        cli_payload = json.loads(buf.getvalue())
        self.assertEqual(cli_payload["count"], 2, cli_payload)

        # LIKE fallback escapes %, _, and \ safely.
        res_like = observational_memory.query_fs("%_\\", root=root, limit=5)
        self.assertTrue(res_like["ok"])
        self.assertEqual(res_like["count"], 0)

    def test_chrome_browser_sharesheet_and_promoted_ad_rejection(self) -> None:
        td = _tmp_dir(self)
        root = str(td)
        browser_stub = "Go back More options Reader mode Refresh github.com"
        sharesheet = (
            "Bottom sheet\nSend to\nFacebook\nWhatsApp\nCopy link\n"
            "Status\nMessenger\nWrite a message..."
        )
        tiktok_chrome = (
            "Read or add comments.\nAdd or remove this from favorites.\n"
            "Sound: original sound - demo_creator"
        )
        starlink_ad = (
            "@Starlink\nStarlink\nVerified Business\nSpaceX\n"
            "Get fast, reliable home internet wherever you live.\n"
            "Order online in minutes."
        )
        mixed_capture = (
            "OpenClaw 2.1 ships local sandbox trajectory replay for arm64 agents today\n"
            + starlink_ad
        )
        r = observational_memory.observe(
            [browser_stub, sharesheet, tiktok_chrome, starlink_ad, mixed_capture],
            root=root,
            force=True,
        )
        self.assertEqual(r["added"], 1, r)
        obs_text = (td / "om" / "OBSERVATIONS.md").read_text(encoding="utf-8")
        self.assertIn("OpenClaw 2.1", obs_text)
        for bad in ("Go back", "Reader mode", "Bottom sheet", "Starlink", "Order online in minutes", "original sound"):
            self.assertNotIn(bad, obs_text)

        # Even if raw events.jsonl contains pure ads/chrome, _rebuild_fts + sync_sources reject them.
        mind_dir = td / "mind"
        mind_dir.mkdir(parents=True, exist_ok=True)
        (mind_dir / "events.jsonl").write_text(
            "\n".join(json.dumps({"text": x}) for x in (browser_stub, sharesheet, starlink_ad)) + "\n",
            encoding="utf-8",
        )
        s_res = observational_memory.sync_sources(root=root)
        self.assertEqual(s_res["added"], 0, s_res)
        observational_memory._rebuild_fts(root=root)
        q_ad = observational_memory.query_fs("Starlink", root=root)
        self.assertEqual(q_ad["count"], 0, q_ad)
        q_gb = observational_memory.query_fs("Reader", root=root)
        self.assertEqual(q_gb["count"], 0, q_gb)

    def test_multiline_chrome_and_decimal_impressions_no_orphans(self) -> None:
        td = _tmp_dir(self)
        root = str(td)
        dump = (
            "@dev_user\n"
            "Image\n"
            "Verified\n"
            "Post options\n"
            "Impressions\n"
            "3.9K\n"
            "10:14 PM 14 Dec 26 217K Views\n"
            "Released deterministic SQLite FTS5 indexing for local memory agents"
        )
        r = observational_memory.observe([dump], root=root, force=True)
        self.assertEqual(r["added"], 1, r)
        obs_text = (td / "om" / "OBSERVATIONS.md").read_text(encoding="utf-8")
        self.assertIn("Released deterministic SQLite FTS5 indexing", obs_text)
        for orphan in ("Image", "Verified", "Post options", "3.9K", ".9K", "217K Views"):
            self.assertNotIn(orphan, obs_text)

    def test_three_dates_dd_mon_yy_not_misread_as_day_26(self) -> None:
        fixed = time.mktime(datetime(2026, 12, 15, 9, 30).timetuple())
        d = observational_memory.resolve_three_dates("9:41 AM 15 Dec 26 81.1K Views", fixed)
        self.assertEqual(d["referenced_date"], "2026-12-15")
        self.assertEqual(d["relative_label"], "today")
        self.assertEqual(d["inline_expansion"], "")

    def test_sync_sources_merges_scroll_frame_near_duplicates_and_reflect_excerpt(self) -> None:
        td = _tmp_dir(self)
        root = str(td)
        mind_dir = td / "mind"
        mind_dir.mkdir(parents=True, exist_ok=True)
        now = time.time()
        frames = [
            {"ts": now, "text": "Introducing Skydive in ChatGPT for computer use with fast browser agents"},
            {"ts": now + 5, "text": "Introducing Skydive in ChatGPT for computer use with fast browser agents today"},
            {"ts": now + 10, "text": "Introducing Skydive in ChatGPT for computer use with fast browser agents today and full replay"},
        ]
        (mind_dir / "events.jsonl").write_text(
            "\n".join(json.dumps(f) for f in frames) + "\n", encoding="utf-8"
        )
        res = observational_memory.sync_sources(root=root)
        self.assertEqual(res["ingested"], 1, res)
        self.assertEqual(res["added"], 1, res)
        obs_text = (td / "om" / "OBSERVATIONS.md").read_text(encoding="utf-8")
        self.assertIn("full replay", obs_text)

        # Render block with tight max_chars=550 produces deterministic excerpt for long 🔴 lines.
        long_red = "deadline critical " + ("long-context-signal " * 30)
        observational_memory.observe([long_red], root=root, force=True)
        block = observational_memory.render_cache_stable_block(root=root, max_chars=550)
        self.assertTrue(block.startswith("<observational_memory>"), block)
        self.assertIn("deadline critical", block)
        self.assertLessEqual(len(block), 550)


class TestMindMirrorUpgrades(_IsolatedSharedTest):
    def test_no_truncated_slugs_false_subscription_buyer_or_posterior_collapse(self) -> None:
        self.assertEqual(mind_mirror._extract_github_repos("Check out github.com/vanwayplus/ope… today"), [])
        self.assertEqual(mind_mirror._extract_github_repos("Check out github.com/psf/requests today"), ["psf/requests"])

        self.assertNotEqual(mind_mirror.classify_text("I am paying $100 a month for ChatGPT Plus"), "MONEY_BUYER")
        self.assertNotEqual(mind_mirror.classify_text("I am looking for a good coffee shop nearby"), "MONEY_BUYER")
        self.assertEqual(
            mind_mirror.classify_text("[Hiring] Need Python scraper - paying $150 for automation work"),
            "MONEY_BUYER",
        )

        # 120 diverse high-dwell events must not collapse top topic >= 0.85.
        ev_path = Path(self.shared) / "mind" / "events.jsonl"
        ev_path.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        rows = []
        topics = ["openrouter", "sqlite", "arm64", "sandbox", "replay", "bayesian", "python", "memory", "kernel", "agents"]
        for i in range(120):
            t1 = topics[i % len(topics)]
            t2 = topics[(i + 3) % len(topics)]
            txt = f"open model benchmark #{i} exploring {t1} and {t2} deterministic workflows"
            rows.append(json.dumps({
                "id": f"ev{i}", "ts": now + i, "created_ts": now + i,
                "source": "scroll", "package": "com.twitter.android",
                "text": txt, "dwell_ms": 8000, "action": "dwell",
            }))
        # Also include a pure Starlink ad event to prove scout_pending skips it.
        rows.append(json.dumps({
            "id": "ad_starlink", "ts": now + 200, "created_ts": now + 200,
            "source": "scroll", "package": "com.twitter.android",
            "text": "@Starlink\nStarlink\nVerified Business\nGet fast, reliable home internet\nOrder online in minutes.",
            "signal": "MONEY_BUYER", "github_repos": ["vanwayplus/ope"],
            "dwell_ms": 9000, "action": "dwell",
        }))
        ev_path.write_text("\n".join(rows) + "\n", encoding="utf-8")

        distilled = mind_mirror.distill()
        posts = distilled["topic_posteriors"]
        non_other = [float(v) for k, v in posts.items() if k != "H_other"]
        self.assertTrue(non_other)
        self.assertLess(max(non_other), 0.85, posts)
        scout_res = mind_mirror.scout_pending(limit=3, offline=True)
        self.assertEqual(scout_res["cards_created"], 0, scout_res)


class TestArtifactSandboxAndSelfEvolveUpgrades(_IsolatedSharedTest):
    def test_artifact_sandbox_cli_run_idempotency_suppress_and_replay_gt_1(self) -> None:
        td = _tmp_dir(self)
        root = str(td)
        # 1. CLI run --cmd no longer collides with subparser dest="cmd".
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"OMEGA_SHARED_ROOT": root}), contextlib.redirect_stdout(buf):
            rc = artifact_sandbox.main(["run", "--cmd", "echo ok > out.txt"])
        self.assertEqual(rc, 0)
        cli_out = json.loads(buf.getvalue())
        self.assertTrue(cli_out["ok"], cli_out)
        self.assertEqual(cli_out["artifacts"][0]["relpath"], "out.txt")

        # 2. _stage_one preserves relative subdirs for absolute paths inside base_cwd.
        src_base = td / "src_base"
        (src_base / "sub").mkdir(parents=True, exist_ok=True)
        f_sub = src_base / "sub" / "mod.py"
        f_sub.write_text("VAL = 1\n", encoding="utf-8")
        sb_rel = artifact_sandbox.ArtifactSandbox(stage_files=[str(f_sub)], base_cwd=str(src_base), root=root)
        self.assertIn("sub/mod.py", sb_rel.staged_files)
        sb_rel.cleanup()

        # 3. finalize() idempotency after scratch wipe + export_dir error if cleaned.
        sb = artifact_sandbox.ArtifactSandbox(root=root)
        sb.run_step("make", "printf 'hello\n' > data.txt", artifact_globs=["data.txt"])
        h1 = sb.finalize()
        self.assertTrue(h1["scratch_cleaned"])
        h2 = sb.finalize()
        self.assertEqual(h1["artifacts"], h2["artifacts"])
        with self.assertRaises(RuntimeError):
            sb.finalize(export_dir=str(td / "exp"))

        # 4. contextlib.suppress cleans .tmp-*.part on forced os.replace failure.
        sb_err = artifact_sandbox.ArtifactSandbox(root=root)
        sb_err.run_step("make", "echo 1 > x.txt")
        with (
            mock.patch.object(artifact_sandbox.os, "replace", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            sb_err.finalize()
        sb_err.cleanup()
        tdir = Path(artifact_sandbox.trajectory_dir(root))
        leftover_tmps = [p for p in tdir.glob(".tmp-*.part")]
        self.assertEqual(leftover_tmps, [])

        # 5. replay_from_step(start_step=2) preserves step 1 state and aligns indices.
        sb2 = artifact_sandbox.ArtifactSandbox(root=root)
        sb2.run_step("s1", "printf 'VALUE = 1\n' > app.py", artifact_globs=["app.py"])
        sb2.run_step("s2", "python3 -c 'import app; assert app.VALUE == 42'")
        h_fail = sb2.finalize()
        self.assertFalse(h_fail["ok"])
        rep = artifact_sandbox.replay_from_step(
            h_fail["run_id"],
            start_step=2,
            override_cmd="printf 'VALUE = 42\n' > app.py && python3 -c 'import app; assert app.VALUE == 42'",
            root=root,
        )
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["diff"]["first_divergent_step"], 2)

        # 6. diff_trajectories does not claim bit_exact=True for two empty trajectories.
        empty_diff = artifact_sandbox.diff_trajectories({"steps": []}, {"steps": []})
        self.assertFalse(empty_diff["bit_exact_outputs"])

    def test_self_evolve_writes_artifact_sandbox_trajectory_and_replays_cleanly(self) -> None:
        # Repo with nested *_test.py that fails initially, then fix via replay_candidate.
        bad_nested = self.make_git_repo("nestedbad", {
            "app.py": "def val():\n    return 1\n",
            "tests/__init__.py": "",
            "tests/app_test.py": (
                "import unittest\nfrom app import val\n\n"
                "class T(unittest.TestCase):\n"
                "    def test_v(self):\n"
                "        self.assertEqual(val(), 42)\n"
            ),
        })
        cand = self_evolve.normalize_candidate(bad_nested)
        tmp_base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        before_dirs = {d for d in os.listdir(tmp_base) if d.startswith(("omega-sandbox-", "omega-evolve-"))}
        bench = self_evolve.sandbox_benchmark(cand, offline=True)
        after_dirs = {d for d in os.listdir(tmp_base) if d.startswith(("omega-sandbox-", "omega-evolve-"))}
        self.assertEqual(before_dirs, after_dirs)
        self.assertFalse(bench["ok"], bench)
        self.assertTrue(bench["scratch_cleaned"])
        self.assertTrue(os.path.isfile(bench["trajectory_path"]))
        self.assertTrue(bench["artifact_handoff"].get("artifacts"))

        rec = self_evolve.prosecute(cand, bench)
        self.assertEqual(rec["verdict"], "KILL")
        with self.assertRaises(ValueError):
            self_evolve.approve_candidate(rec["id"])

        saved_rows = self_evolve.list_candidates()
        self.assertNotIn("scratch_dir", saved_rows[0]["bench_result"])
        self.assertNotIn("entrypoint_content_preview", saved_rows[0]["bench_result"])

        # Evaluated candidate is filtered out of scout_candidates by default.
        self.assertEqual(self_evolve.scout_candidates(limit=5), [])

        # Replay from step 3 (test_suite) fixing app.py before running tests.
        rep = self_evolve.replay_candidate(
            rec["id"],
            start_step=3,
            override_cmd="cd repo && printf 'def val():\n    return 42\n' > app.py && python3 -m unittest discover -s . -p '*_test.py'",
        )
        self.assertTrue(rep["ok"], rep)


class TestSingularityHubUpgrades(_IsolatedSharedTest):
    def test_connect_triggers_om_reflect_when_above_threshold_or_noisy(self) -> None:
        mind_mirror.ingest_event("manual", "manual", "Introducing DeerFlow for python automation workflows today")
        # Seed contradicted assignments in OBSERVATIONS.md below 40KB.
        observational_memory.observe([
            "primary model is muse-x",
            "primary model is deepseek-y",
        ], root=self.shared, force=True)

        with mock.patch.object(
            observational_memory, "sync_sources", wraps=observational_memory.sync_sources
        ) as sync_spy:
            res = singularity_hub.connect(offline=True)
        self.assertTrue(res["connected"], res.get("steps"))
        self.assertEqual(sync_spy.call_count, 1, "sync_sources must run once per connect(), not twice")
        self.assertIn("om_reflect", res["steps"])
        refl = res["om_reflect"]
        self.assertTrue(refl["triggered"], refl)
        self.assertEqual(refl["trigger_reason"], "contradicted_assignments")
        self.assertGreaterEqual(refl["superseded_count"], 1)
        obs_after = (Path(self.shared) / "om" / "OBSERVATIONS.md").read_text(encoding="utf-8")
        self.assertNotIn("primary model is muse-x", obs_after)
        self.assertIn("deepseek-y", obs_after)

        # Size threshold trigger.
        observational_memory.observe(
            ["routine status note alpha beta gamma " + ("x" * 250)],
            root=self.shared,
            force=True,
        )
        res2 = singularity_hub.connect(offline=True, reflect_threshold_chars=200)
        self.assertTrue(res2["om_reflect"]["triggered"], res2["om_reflect"])
        self.assertEqual(res2["om_reflect"]["trigger_reason"], "above_threshold")

    def test_singularity_hub_zero_silent_exocortex_modules(self) -> None:
        td = Path(self.shared)
        q_path = Path(os.environ["OMEGA_QUEUE"])
        q_path.parent.mkdir(parents=True, exist_ok=True)
        q_path.write_text(
            json.dumps([{"id": "m1", "goal": "Send proposal", "tier": 1, "status": "queued"}]),
            encoding="utf-8",
        )
        l_path = Path(os.environ["OMEGA_LEDGER"])
        l_path.parent.mkdir(parents=True, exist_ok=True)
        l_path.write_text(json.dumps({"id": "c1", "claim": "ok"}) + "\n", encoding="utf-8")

        oc_path = td / "opencode_persist.json"
        oc_path.write_text(json.dumps({"active": True, "goal": "ship"}), encoding="utf-8")
        notes_db = td / "notes_fts5.db"
        notes_db.write_text("", encoding="utf-8")
        mut_state = td / "mutation_status.json"
        mut_state.write_text(json.dumps({"ok": True}), encoding="utf-8")

        with mock.patch.dict(os.environ, {
            "OMEGA_OC_PERSIST_STATE": str(oc_path),
            "OMEGA_NOTES_DB": str(notes_db),
            "OMEGA_MUTATION_STATE": str(mut_state),
        }):
            snap = singularity_hub.get_status()
            brief = singularity_hub.morning_brief()

        mh = snap["module_health"]
        self.assertTrue(mh["ok"], mh)
        self.assertEqual(mh["total"], 18)
        self.assertEqual(mh["healthy"], 18)
        self.assertEqual(mh["silent"], [])
        self.assertEqual(mh["unwired"], [])
        self.assertGreaterEqual(snap["ready_actions_count"], 1)
        self.assertEqual(snap["queue"]["tier1_queued"], 1)
        self.assertEqual(snap["ledger"]["claims"], 1)
        self.assertTrue(snap["persistent"]["oc_persist_active"])

        md = brief["markdown"]
        for needle in ("Observational Memory:", "Sandbox:", "Vibe / Quota:", "Persistent:", "Queue:", "Ledger:", "Module Health: 18/18"):
            self.assertIn(needle, md)

        # Corrupt state marks module degraded and snap['ok'] == False.
        mut_state.write_text("{corrupt json", encoding="utf-8")
        with mock.patch.dict(os.environ, {"OMEGA_MUTATION_STATE": str(mut_state)}):
            bad_snap = singularity_hub.get_status()
        self.assertFalse(bad_snap["ok"])
        self.assertIn("mutation_runner", bad_snap["module_health"]["degraded"])


if __name__ == "__main__":
    unittest.main()
