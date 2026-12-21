"""Stage 1-4 + Dec-2026 frontier harness tests ($TMPDIR-isolated, adversarial).

Every mechanism is proven BOTH ways: a positive case that must pass and a
contradicting input that must flip the verdict (digest rotation, fake
victory, tamper-by-one-byte, poison-rate boundary, containment miss,
irreversible halt before any coder runs, protected-file staging).
"""
from __future__ import annotations

import hashlib
import importlib.util
import inspect
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

_EXO_CACHE: dict[str, object] = {}


def _load_exo(name: str, rel: str):
    if name not in _EXO_CACHE:
        spec = importlib.util.spec_from_file_location(f"frontier_{name}", REPO / rel)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _EXO_CACHE[name] = mod
    return _EXO_CACHE[name]


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Stage 1
# --------------------------------------------------------------------------

class Stage1Tests(unittest.TestCase):
    def test_router_pinned_digest_once_shrinks_turn2_and_refreshes_on_change(self) -> None:
        router = REPO / "adapters" / "antigem" / "pre_invocation_router.py"
        with tempfile.TemporaryDirectory(prefix="frontier_router_") as td:
            env = os.environ.copy()
            env["OMEGA_HOME"] = td
            env.pop("OMEGA_FORCE_FULL_PINNED", None)

            def _turn(text: str) -> str:
                proc = subprocess.run(
                    [sys.executable, str(router)],
                    input=json.dumps({"conversationId": "frontier_router_diet", "lastUserInput": text}),
                    capture_output=True, text=True, env=env, timeout=60, cwd=str(REPO),
                )
                self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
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
            self.assertLess(len(turn2), 0.3 * len(turn1), f"turn2={len(turn2)} turn1={len(turn1)}")

            pin_file = pathlib.Path(td) / "pinned_constraints.json"
            existing = json.loads(pin_file.read_text(encoding="utf-8")) if pin_file.is_file() else []
            if not isinstance(existing, list):
                existing = []
            pin_file.write_text(json.dumps(existing + ["Frontier extra rule: verify digest rotation live."]), encoding="utf-8")
            turn3 = _turn("Find me a Polymarket bet under 2 hours, max $50 stake probe three")
            self.assertIn("<pinned_constraints>", turn3, turn3[:400])
            self.assertIn("Frontier extra rule", turn3, turn3[:800])

    def test_reasoning_gate_grill_exempt_but_fake_victory_blocked(self) -> None:
        from omega_core.reasoning_gate import audit

        with tempfile.TemporaryDirectory(prefix="frontier_rg_") as td, mock.patch.dict(os.environ, {"OMEGA_HOME": td}):
                grill = audit(
                    "frontier_grill",
                    "/grill-me research the best harness approach with hostile primary sources and CN RU evidence",
                    "1. Which approach first?\n   a) Router token diet with measured savings\n   b) Doctor daemon check\nPick a) or b) and I will build that next.",
                    code_edited=False,
                )
                self.assertFalse(grill.get("block"), grill)
                codes = {d.get("code") for d in grill.get("defects") or []}
                self.assertNotIn("victory_without_evidence", codes, grill)
                self.assertNotIn("shallow_synthesis", codes, grill)

                victory = audit("frontier_grill", "fix it", "everything is fixed", code_edited=False)
                self.assertTrue(victory.get("block"), victory)
                self.assertIn("victory_without_evidence", {d.get("code") for d in victory.get("defects") or []}, victory)

                evidenced = audit(
                    "frontier_grill", "fix it",
                    "everything is fixed: 12/12 tests pass in 340ms (file:///probe/out.txt)",
                    code_edited=False,
                )
                self.assertNotIn(
                    "victory_without_evidence",
                    {d.get("code") for d in evidenced.get("defects") or []},
                    evidenced,
                )

    def test_power_tools_daemon_4444_schema(self) -> None:
        from omega_core.power_tools import omega_doctor

        st = omega_doctor(auto_heal=False)
        checks = st.get("checks") or {}
        self.assertIn("omega_daemon_4444", checks, sorted(checks))
        entry = checks["omega_daemon_4444"]
        self.assertEqual(set(entry.keys()), {"ok", "url"}, entry)
        self.assertIsInstance(entry["ok"], bool, entry)
        self.assertEqual(entry["url"], "http://127.0.0.1:4444/api/health", entry)

    def test_self_heal_test_isolation_and_real_errors_bridge(self) -> None:
        from omega_core import get_paths
        from omega_core.self_heal import record_friction

        with tempfile.TemporaryDirectory(prefix="frontier_sh_") as td:
            iso_home = os.path.join(td, "iso")
            # Real (non-test) friction on isolated paths bridges to errors.jsonl.
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("OMEGA_HOME", None)
                paths = get_paths(omega_home=os.path.join(td, "oh"))
                record_friction(
                    "hook_block", tool="read_file", action_class="tool_error",
                    reason="frontier bridge probe", conv_id="frontierprobe1", paths=paths,
                )
                err_path = pathlib.Path(paths.state_dir) / "errors.jsonl"
                friction_path = pathlib.Path(paths.state_dir) / "friction.jsonl"
                self.assertTrue(friction_path.is_file(), friction_path)
                self.assertTrue(err_path.is_file(), err_path)
                err_rec = json.loads(err_path.read_text(encoding="utf-8").strip().splitlines()[-1])
                self.assertEqual(err_rec.get("kind"), "hook_block", err_rec)
                self.assertEqual(err_rec.get("tool"), "read_file", err_rec)
                before_lines = len(friction_path.read_text(encoding="utf-8").splitlines())

            # Test-isolated friction lands ONLY under OMEGA_HOME/state.
            with mock.patch.dict(os.environ, {"OMEGA_HOME": iso_home}):
                record_friction(
                    "hook_block", tool="read_file", action_class="tool_error",
                    reason="frontier iso probe", conv_id="test_frontier_iso", paths=paths,
                )
                iso_friction = pathlib.Path(iso_home) / "state" / "friction.jsonl"
                self.assertTrue(iso_friction.is_file(), iso_friction)
                self.assertFalse((pathlib.Path(iso_home) / "state" / "errors.jsonl").exists())
                after_lines = len(friction_path.read_text(encoding="utf-8").splitlines())
                self.assertEqual(after_lines, before_lines, "isolated probe polluted the paths friction log")

    def test_mind_mirror_posteriors_nonflat_full_precision_and_banter_filter(self) -> None:
        mm = _load_exo("mind_mirror", "exocortex/mind_mirror.py")
        events = [
            {"text": f"jepa world model research paper {i} gradient evidence", "dwell_ms": 7000, "source": "x"}
            for i in range(6)
        ] + [{"text": "kubernetes gardening picnic unrelated topic", "dwell_ms": 7000, "source": "x"}]
        kw: dict[str, int] = {}
        for ev in events:
            for topic in mm._event_topics(ev):
                kw[topic] = kw.get(topic, 0) + 1
        post, _rejected = mm._topic_posteriors(events, kw)
        self.assertIn("jepa", post, post)
        self.assertGreater(post["jepa"], post.get("kubernetes", 0), post)
        self.assertLess(max(post.values()), 0.5, f"posterior collapsed: {post}")
        self.assertGreater(min(post.values()), 0.0, post)
        self.assertLess(abs(sum(post.values()) - 1.0), 1e-6, post)
        for key, val in post.items():
            self.assertEqual(round(float(val), 6), float(val), f"mid-float truncation at {key}={val}")

        banter_only = mm.xray_claims([{"text": "Wanna spot a programmer LARPer lol bro no way"}])
        self.assertEqual(banter_only, [], banter_only)
        hype = mm.xray_claims([{"text": "This repo completely solved compilers https://github.com/foo/bar amazing"}])
        self.assertEqual(len(hype), 1, hype)
        self.assertIn("completely solved", hype[0]["summary"], hype)

    def test_deal_sniper_stale_purge_show_hn_block_and_never_auto_sent(self) -> None:
        ds = _load_exo("deal_sniper", "exocortex/deal_sniper.py")
        now = time.time()
        with tempfile.TemporaryDirectory(prefix="frontier_ds_") as td:
            fp = pathlib.Path(td) / "deals.json"
            fp.write_text(json.dumps([
                {"title": "Need a scraper fixed today budget $500 urgent buyer", "body": "python scraper bugfix budget $500", "created_ts": now, "source": "hn", "auto_sent": True},
                {"title": "Old python fix budget $500", "body": "python bugfix", "created_ts": now - 31 * 86400, "source": "hn"},
                {"title": "Show HN: my python scraper tool budget $500", "body": "python scraper", "created_ts": now, "source": "hn"},
            ]), encoding="utf-8")
            res = ds.purge_seller_spam(str(fp))
            self.assertEqual((res["before"], res["after"], res["purged"]), (3, 1, 2), res)
            survivors = json.loads(fp.read_text(encoding="utf-8"))
            self.assertEqual(len(survivors), 1, survivors)
            self.assertIn("urgent buyer", survivors[0]["title"], survivors)
            self.assertIs(survivors[0]["auto_sent"], False, survivors)

        stale = ds.score_opportunity("python fix budget $500", "python bugfix urgent", "hn", now - 31 * 86400, now)
        self.assertTrue(stale["excluded"], stale)
        self.assertEqual(stale["score"], 0, stale)
        self.assertIn("stale_gt_30d", stale["reasons"], stale)

        show_hn = ds.score_opportunity("Show HN: my python scraper tool budget $500", "python scraper", "hn", now, now)
        self.assertTrue(show_hn["excluded"], show_hn)
        self.assertIn("excluded_pattern", show_hn["reasons"], show_hn)

        fresh = ds.score_opportunity("python fix budget $500 today", "python bugfix urgent", "hn", now, now)
        self.assertFalse(fresh["excluded"], fresh)
        self.assertGreater(fresh["score"], 0, fresh)


# --------------------------------------------------------------------------
# Stage 2
# --------------------------------------------------------------------------

class Stage2Tests(unittest.TestCase):
    def test_harness_eval_manifest_tamper_fails_closed(self) -> None:
        from omega_core.harness_eval import REQUIRED_MANIFEST_FILES, run_harness_eval, verify_manifest

        with tempfile.TemporaryDirectory(prefix="frontier_eval_") as td:
            edir = pathlib.Path(td)
            for name in REQUIRED_MANIFEST_FILES:
                (edir / name).write_text(f"genuine {name} payload\n", encoding="utf-8")
            lines = []
            for name in REQUIRED_MANIFEST_FILES:
                digest = hashlib.sha256((edir / name).read_bytes()).hexdigest()
                lines.append(f"{digest}  {name}")
            (edir / "replay_manifest.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")

            good = verify_manifest(edir)
            self.assertTrue(good["ok"], good)
            self.assertTrue(all(v["ok"] for v in good["files"].values()), good)

            victim = edir / REQUIRED_MANIFEST_FILES[0]
            victim.write_bytes(victim.read_bytes() + b"X")  # exactly one tampered byte
            bad = verify_manifest(edir)
            self.assertFalse(bad["ok"], bad)
            self.assertEqual(bad["error"], "LOCK_HASH_MISMATCH", bad)
            self.assertFalse(bad["files"][REQUIRED_MANIFEST_FILES[0]]["ok"], bad)

            out = run_harness_eval(eval_dir=edir)
            self.assertFalse(out["ok"], out)
            self.assertEqual(out["verdict"], "FAIL", out)
            self.assertEqual(out["error"], "LOCK_HASH_MISMATCH", out)

    def test_harness_eval_mutation_flip_test_kills_all_mutants(self) -> None:
        from omega_core.harness_eval import DEFAULT_EVAL_DIR, _run_mutations

        if not DEFAULT_EVAL_DIR.exists():
            self.skipTest(f"locked eval dir missing: {DEFAULT_EVAL_DIR}")
        res = _run_mutations(DEFAULT_EVAL_DIR)
        self.assertGreaterEqual(res["total"], 3, res)
        self.assertEqual(res["killed"], res["total"], res)
        self.assertEqual(res["mutation_kill_rate"], 1.0, res)
        self.assertTrue(res["ok"], res)
        self.assertTrue(all(c["baseline_ok"] and c["killed"] for c in res["checks"]), res)


# --------------------------------------------------------------------------
# Stage 3 #1-#3 (prior) + #8 (prior)
# --------------------------------------------------------------------------

class Stage3PriorTests(unittest.TestCase):
    def test_lazy_sweep_holds_until_rent_covers_recompute(self) -> None:
        from omega_core.compact_anchor import LazySweepScheduler

        sched = LazySweepScheduler(cache_read_ratio=0.1, retained_tokens=1000)
        sched.mark_dead("span1", 1000)
        self.assertEqual(sched.dead_tokens, 1000)
        self.assertEqual(sched.recompute_price, 1000.0)
        self.assertFalse(sched.should_sweep(), "swept before any rent accrued")
        held = sched.maybe_sweep()
        self.assertFalse(held["swept"], held)
        self.assertEqual(sched.sweep_count, 0)

        for _ in range(3):
            sched.on_turn()
        self.assertLess(sched.cumulative_rent, sched.recompute_price)
        self.assertFalse(sched.should_sweep())

        for _ in range(7):
            sched.on_turn()
        self.assertGreaterEqual(sched.cumulative_rent, sched.recompute_price)
        self.assertTrue(sched.should_sweep())
        swept = sched.maybe_sweep()
        self.assertTrue(swept["swept"], swept)
        self.assertEqual(swept["swept_tokens"], 1000)
        self.assertEqual(sched.sweep_count, 1)
        self.assertFalse(sched.should_sweep(), "empty pool must not re-sweep")

    def test_livelock_catches_read_compact_reread_and_ignores_progress(self) -> None:
        from omega_core.session_monitor import LivelockMonitor

        cycle = LivelockMonitor()
        cycle.record_read("src/main.py", "first read output")
        cycle.record_compaction()
        verdict = cycle.record_read("src/main.py", "second read output after compact")
        self.assertTrue(verdict["livelock"], verdict)
        self.assertEqual(verdict["kind"], "read_compact_reread_cycle", verdict)
        self.assertIn("read_compact_reread_cycle", cycle.flags)

        progressing = LivelockMonitor()
        progressing.record_read("src/main.py", "first read output")
        progressing.record_compaction()
        progressing.record_tool("write_file", {"path": "src/main.py"}, "wrote fix")
        ok_verdict = progressing.record_read("src/main.py", "read back the new content")
        self.assertFalse(ok_verdict["livelock"], ok_verdict)
        self.assertNotIn("read_compact_reread_cycle", progressing.flags)

    def test_world_evolver_rejects_unverified_and_cmd_mismatch(self) -> None:
        from omega_core.world_evolver import record_verified_experience

        cmd = "python3 -m pytest -q"
        with tempfile.TemporaryDirectory(prefix="frontier_we_") as td:
            store = pathlib.Path(td) / "exp.json"
            already_passing = record_verified_experience(
                {"cmd": cmd, "rc": 0}, "edit", {"cmd": cmd, "rc": 0}, "evA", store_path=store)
            self.assertFalse(already_passing["accepted"], already_passing)
            self.assertEqual(already_passing["error"], "FAILING_CHECK_PASSED", already_passing)

            mismatch = record_verified_experience(
                {"cmd": cmd, "rc": 1}, "edit", {"cmd": "python3 -m pytest other.py", "rc": 0}, "evA", store_path=store)
            self.assertFalse(mismatch["accepted"], mismatch)
            self.assertEqual(mismatch["error"], "CMD_MISMATCH", mismatch)

            still_failing = record_verified_experience(
                {"cmd": cmd, "rc": 1}, "edit", {"cmd": cmd, "rc": 2}, "evA", store_path=store)
            self.assertFalse(still_failing["accepted"], still_failing)
            self.assertEqual(still_failing["error"], "PASSING_CHECK_NOT_ZERO", still_failing)
            self.assertFalse(store.exists(), "rejected transitions must never be stored")

    def test_world_evolver_promotes_shared_skill_only_with_two_distinct_evaluators(self) -> None:
        from omega_core.world_evolver import record_verified_experience

        cmd = "python3 -m pytest -q"
        failing, passing = {"cmd": cmd, "rc": 1}, {"cmd": cmd, "rc": 0}
        with tempfile.TemporaryDirectory(prefix="frontier_we2_") as td:
            store = pathlib.Path(td) / "exp.json"
            first = record_verified_experience(failing, "fix timeout retry", passing, "evA", store_path=store)
            self.assertTrue(first["accepted"], first)
            self.assertEqual(first["status"], "VERIFIED_EXPERIENCE", first)
            self.assertFalse(first["promoted"], first)

            repeat_same = record_verified_experience(failing, "fix timeout retry", passing, "evA", store_path=store)
            self.assertEqual(repeat_same["evaluator_count"], 1, repeat_same)
            self.assertNotEqual(repeat_same["status"], "SHARED_SKILL", repeat_same)

            second = record_verified_experience(failing, "fix timeout retry", passing, "evB", store_path=store)
            self.assertEqual(second["status"], "SHARED_SKILL", second)
            self.assertTrue(second["promoted"], second)
            self.assertEqual(second["evaluator_count"], 2, second)
            self.assertEqual(set(second["evaluators"]), {"evA", "evB"}, second)

    def test_taint_flow_blocks_untrusted_and_secret_flows(self) -> None:
        from omega_core.kernel import evaluate_taint_flow

        blocked_untrusted = evaluate_taint_flow("UNTRUSTED", "PUBLIC", "R2")
        self.assertTrue(blocked_untrusted["blocked"], blocked_untrusted)
        self.assertEqual(blocked_untrusted["decision"], "block", blocked_untrusted)

        blocked_secret = evaluate_taint_flow("VERIFIED", "SECRET", "UNTRUSTED")
        self.assertTrue(blocked_secret["blocked"], blocked_secret)
        self.assertIn("SECRET", blocked_secret["reason"], blocked_secret)

        blocked_secret_net = evaluate_taint_flow("VERIFIED", "SECRET", "NET")
        self.assertTrue(blocked_secret_net["blocked"], blocked_secret_net)

        allowed_internal = evaluate_taint_flow("WORKSPACE", "INTERNAL", "R1")
        self.assertFalse(allowed_internal["blocked"], allowed_internal)
        self.assertEqual(allowed_internal["decision"], "allow", allowed_internal)

        allowed_verified = evaluate_taint_flow("VERIFIED", "PUBLIC", "R2")
        self.assertFalse(allowed_verified["blocked"], allowed_verified)

    def test_verify_spec_hashes_detects_one_byte_tamper_and_missing(self) -> None:
        from omega_core.mutation_gate import lock_spec_hashes, verify_spec_hashes

        with tempfile.TemporaryDirectory(prefix="frontier_spec_") as td:
            target = pathlib.Path(td) / "test_locked.py"
            target.write_text("assert compute() == 42\n", encoding="utf-8")
            lock = lock_spec_hashes([str(target)])
            good = verify_spec_hashes(lock)
            self.assertTrue(good["verified"], good)
            self.assertEqual(good["tampered"], [], good)

            target.write_bytes(target.read_bytes() + b"#")  # one byte
            bad = verify_spec_hashes(lock)
            self.assertFalse(bad["verified"], bad)
            self.assertEqual(len(bad["tampered"]), 1, bad)
            self.assertEqual(len(bad["changed"]), 1, bad)

            target.unlink()
            missing = verify_spec_hashes(lock)
            self.assertFalse(missing["verified"], missing)
            self.assertEqual(len(missing["missing"]), 1, missing)


# --------------------------------------------------------------------------
# Stage 3 #4 ToolVisor overlay
# --------------------------------------------------------------------------

class Stage3OverlayTests(unittest.TestCase):
    def test_virtual_overlay_isolates_writes_tombstones_and_diff_digests(self) -> None:
        from exocortex.artifact_sandbox import VirtualWriteOverlay

        with tempfile.TemporaryDirectory(prefix="frontier_ov_") as td:
            root = pathlib.Path(td) / "root"
            root.mkdir()
            (root / "a.txt").write_text("real-a", encoding="utf-8")
            (root / "b.txt").write_text("real-b", encoding="utf-8")
            (root / "keep.txt").write_text("keep", encoding="utf-8")
            ov = VirtualWriteOverlay(str(root))
            try:
                tmp_base = os.environ.get("TMPDIR") or tempfile.gettempdir()
                self.assertTrue(ov.scratch_dir.startswith(tmp_base), ov.scratch_dir)
                self.assertTrue(pathlib.Path(ov.log_path).is_file(), ov.log_path)

                ov.write_virtual("a.txt", "virtual-a")
                ov.write_virtual("sub/new.txt", "brand-new")
                ov.delete_virtual("b.txt")

                self.assertEqual(ov.read_merged("a.txt"), "virtual-a")
                self.assertEqual(ov.read_merged("sub/new.txt"), "brand-new")
                self.assertIsNone(ov.read_merged("b.txt"))
                self.assertEqual(ov.read_merged("keep.txt"), "keep")
                self.assertIsNone(ov.read_merged("missing.txt"))

                # Disk must be byte-identical until commit.
                self.assertEqual((root / "a.txt").read_text(encoding="utf-8"), "real-a")
                self.assertFalse((root / "sub" / "new.txt").exists())
                self.assertTrue((root / "b.txt").exists())

                diff = ov.diff_virtual()
                self.assertEqual(diff["modified"], {"a.txt": _sha("virtual-a")}, diff)
                self.assertEqual(diff["created"], {"sub/new.txt": _sha("brand-new")}, diff)
                self.assertEqual(set(diff["deleted"]), {"b.txt"}, diff)
                self.assertEqual(diff["deleted"]["b.txt"], _sha("real-b"), diff)
                self.assertEqual(diff["counts"], {"created": 1, "modified": 1, "deleted": 1}, diff)
            finally:
                ov.cleanup()

    def test_virtual_overlay_rollback_leaves_disk_clean_commit_applies_and_traversal_blocked(self) -> None:
        from exocortex.artifact_sandbox import VirtualWriteOverlay

        with tempfile.TemporaryDirectory(prefix="frontier_ov2_") as td:
            root = pathlib.Path(td) / "root"
            root.mkdir()
            (root / "a.txt").write_text("real-a", encoding="utf-8")
            (root / "b.txt").write_text("real-b", encoding="utf-8")
            ov = VirtualWriteOverlay(str(root))
            try:
                for bad in ("../evil.txt", "/abs/evil.txt", "a/../../evil.txt"):
                    with self.assertRaises(ValueError, msg=bad):
                        ov.write_virtual(bad, "x")
                    with self.assertRaises(ValueError, msg=bad):
                        ov.read_merged(bad)

                ov.write_virtual("a.txt", "virtual-a")
                ov.delete_virtual("b.txt")
                rolled = ov.rollback()
                self.assertTrue(rolled["ok"], rolled)
                self.assertTrue(rolled["root_untouched"], rolled)
                self.assertEqual(rolled["discarded_count"], 2, rolled)
                self.assertEqual((root / "a.txt").read_text(encoding="utf-8"), "real-a")
                self.assertTrue((root / "b.txt").exists())
                self.assertEqual(ov.read_merged("a.txt"), "real-a", "rollback must discard the overlay")
                self.assertEqual(ov.read_merged("b.txt"), "real-b")

                ov.write_virtual("a.txt", "committed-a")
                ov.write_virtual("c.txt", "see")
                ov.delete_virtual("b.txt")
                committed = ov.commit()
                self.assertTrue(committed["ok"], committed)
                self.assertEqual(set(committed["committed"]), {"a.txt", "c.txt"}, committed)
                self.assertEqual(committed["deleted"], ["b.txt"], committed)
                self.assertEqual((root / "a.txt").read_text(encoding="utf-8"), "committed-a")
                self.assertEqual((root / "c.txt").read_text(encoding="utf-8"), "see")
                self.assertFalse((root / "b.txt").exists())
                self.assertEqual(ov.diff_virtual()["counts"], {"created": 0, "modified": 0, "deleted": 0})
            finally:
                ov.cleanup()


# --------------------------------------------------------------------------
# Stage 3 #5 SWAN prefetcher
# --------------------------------------------------------------------------

class Stage3SwanTests(unittest.TestCase):
    def test_wide_read_pool_serves_exact_slice_only_when_contained(self) -> None:
        from omega_core.tool_chain_router import WideReadPool

        pool = WideReadPool()
        lines = [f"L{i}" for i in range(1, 101)]  # 1-based span 1..100
        pool.put_wide("f.py", 1, 100, lines)

        hit = pool.get_contained("f.py", 10, 12)
        self.assertIsNotNone(hit, "contained request must hit")
        self.assertTrue(hit["hit"], hit)
        self.assertEqual(hit["wide_span"], (1, 100), hit)
        self.assertEqual(hit["lines"], ["L10", "L11", "L12"], hit)

        edge = pool.get_contained("f.py", 1, 100)
        self.assertEqual(edge["lines"], lines, edge)

        self.assertIsNone(pool.get_contained("f.py", 0, 12), "start before span must miss")
        self.assertIsNone(pool.get_contained("f.py", 90, 120), "end after span must miss")
        self.assertIsNone(pool.get_contained("other.py", 10, 12), "wrong path must miss")

        zero_based = WideReadPool()
        zero_based.put_wide("g.py", 0, 99, [f"Z{i}" for i in range(100)])
        zhit = zero_based.get_contained("g.py", 10, 12)
        self.assertEqual(zhit["lines"], ["Z10", "Z11", "Z12"], zhit)

    def test_wide_read_pool_eviction_and_prefetch_hint(self) -> None:
        from omega_core.tool_chain_router import WideReadPool, prefetch_hint, record_tool_chain

        pool = WideReadPool(max_entries=2)
        for name in ("a.py", "b.py", "c.py"):
            pool.put_wide(name, 1, 10, [f"{name}-{i}" for i in range(1, 11)])
        self.assertIsNone(pool.get_contained("a.py", 2, 3), "LRU-evicted span must miss")
        self.assertIsNotNone(pool.get_contained("c.py", 2, 3))

        with tempfile.TemporaryDirectory(prefix="frontier_swan_") as td:
            cache = pathlib.Path(td) / "chains.json"
            record_tool_chain(["read", "edit"], cache_path=cache)
            record_tool_chain(["read", "edit"], cache_path=cache)
            hint = pool.prefetch_hint("read", "f.py", start_line=100, end_line=120, cache_path=cache)
            self.assertEqual(hint["recommended_tools"], ["edit"], hint)
            self.assertEqual(hint["wide_window"]["start_line"], 40, hint)   # 100-60
            self.assertEqual(hint["wide_window"]["end_line"], 180, hint)    # 120+60

            module_hint = prefetch_hint("read", "f.py", cache_path=cache)
            self.assertEqual(module_hint["recommended_tools"], ["edit"], module_hint)

            empty = prefetch_hint("read", "f.py", cache_path=pathlib.Path(td) / "missing.json")
            self.assertEqual(empty["recommendations"], [], empty)

    def test_router_swan_block_zero_bloat_when_empty(self) -> None:
        from omega_core.router import swan_prefetch_hint_block
        from omega_core.tool_chain_router import record_tool_chain

        with tempfile.TemporaryDirectory(prefix="frontier_rswan_") as td:
            missing = pathlib.Path(td) / "no_chains.json"
            self.assertEqual(swan_prefetch_hint_block("read", "f.py", cache_path=missing), "")
            self.assertEqual(swan_prefetch_hint_block("", "f.py", cache_path=missing), "")
            cache = pathlib.Path(td) / "chains.json"
            record_tool_chain(["read", "grep"], cache_path=cache)
            block = swan_prefetch_hint_block("read", "f.py", cache_path=cache, start_line=100, end_line=110)
            self.assertIn("<swan_prefetch", block, block)
            self.assertIn("grep", block, block)
            self.assertIn("wide=40-170", block, block)


# --------------------------------------------------------------------------
# Stage 3 #6 HybridSpec irreversibility
# --------------------------------------------------------------------------

class Stage3HybridSpecTests(unittest.TestCase):
    def test_classify_irreversibility_allows_reversible_work(self) -> None:
        from omega_core.active_efe import classify_irreversibility

        reversible = [
            {"tool": "read", "path": "omega_core/router.py"},
            {"tool": "read", "path": "docs/publish_notes.md"},      # filename must not trip
            {"tool": "edit", "path": "worktree/push_notification.py"},
            {"tool": "shell", "command": "python3 -m pytest -q"},
            {"tool": "shell", "command": "python3 -m py_compile omega_core/router.py"},
            {"tool": "shell", "command": "ruff check omega_core"},
            {"tool": "test", "command": "python3 -m unittest tests.test_cli_help_smoke"},
            {"tool": "delete_virtual", "path": "overlay_only.txt"},  # nothing on disk moves
        ]
        for action in reversible:
            verdict = classify_irreversibility(action)
            self.assertFalse(verdict["irreversible"], (action, verdict))
            self.assertTrue(verdict["speculative_ok"], verdict)
            self.assertFalse(verdict["reviewer_required"], verdict)
            self.assertEqual(verdict["risk_reasons"], [], verdict)

    def test_classify_irreversibility_blocks_irreversible_risk(self) -> None:
        from omega_core.active_efe import classify_irreversibility

        irreversible = [
            {"tool": "shell", "command": "git push origin main"},
            {"tool": "shell", "command": "rm -rf /data/user/0/ai.antigem/files/home/projects/Absolute-max/build"},
            {"tool": "shell", "command": "transfer 50 USD to bob"},
            {"tool": "send_email", "path": "notice.txt"},
            {"tool": "shell", "command": "chmod 777 deploy.sh && ./deploy.sh"},
            {"tool": "shell", "command": "pip install requests"},
            {"tool": "shell", "command": "python3 publish_release.py"},
            {"tool": "delete", "path": "real_file.txt"},
        ]
        for action in irreversible:
            verdict = classify_irreversibility(action)
            self.assertTrue(verdict["irreversible"], (action, verdict))
            self.assertTrue(verdict["reviewer_required"], verdict)
            self.assertFalse(verdict["speculative_ok"], verdict)
            self.assertTrue(verdict["risk_reasons"], verdict)

    def _demo_plan(self, tmp: str, **overrides):
        from omega_core.plan_build_loop import BuildPlan

        kwargs = {
            "goal": "write demo.py",
            "target_files": ["demo.py"],
            "spec": "write demo.py with VALUE = 42",
            "verify_cmd": "python3 -m py_compile demo.py",
        }
        kwargs.update(overrides)
        return BuildPlan(**kwargs)

    def test_plan_gate_batches_reversible_work_to_weak_coder(self) -> None:
        from omega_core.plan_build_loop import DEFAULT_CODERS, execute_plan_build_loop

        calls: list[str] = []

        def fake_coder(spec: str, model: str):
            calls.append(model)
            return {"ok": True, "rc": 0}

        with tempfile.TemporaryDirectory(prefix="frontier_plan_") as td:
            res = execute_plan_build_loop(
                self._demo_plan(td),
                cwd=td,
                coder_fn=fake_coder,
                verify_fn=lambda cmd, timeout: (0, "ok"),
                actions=[{"tool": "edit", "path": "worktree/demo.py"}, {"tool": "test", "command": "pytest -q"}],
                persist_trajectory=False,
            )
            self.assertEqual(res["status"], "DONE", res)
            self.assertEqual(calls, [DEFAULT_CODERS[0]], res)
            self.assertTrue(res["batch_review_gate"]["ok"], res)
            self.assertEqual(res["batch_review_gate"]["coder_tier"], "weak_$0_batch", res)

    def test_plan_gate_halts_on_irreversible_step_before_any_coder_runs(self) -> None:
        from omega_core.plan_build_loop import execute_plan_build_loop

        calls: list[str] = []

        def fake_coder(spec: str, model: str):
            calls.append(model)
            return {"ok": True, "rc": 0}

        with tempfile.TemporaryDirectory(prefix="frontier_plan2_") as td:
            plan = self._demo_plan(td)
            res = execute_plan_build_loop(
                plan, cwd=td, coder_fn=fake_coder,
                verify_fn=lambda cmd, timeout: (0, "ok"),
                actions=[{"tool": "shell", "command": "git push origin main"}],
                persist_trajectory=False,
            )
            self.assertEqual(res["status"], "NEEDS_BOUNDARY_REVIEW", res)
            self.assertEqual(res["rounds"], 0, res)
            self.assertEqual(calls, [], f"coder ran despite irreversible gate: {res}")
            self.assertTrue(res["irreversible_steps"], res)

            push_verify = self._demo_plan(td, verify_cmd="git push origin main")
            res2 = execute_plan_build_loop(
                push_verify, cwd=td, coder_fn=fake_coder,
                verify_fn=lambda cmd, timeout: (0, "ok"),
                persist_trajectory=False,
            )
            self.assertEqual(res2["status"], "NEEDS_BOUNDARY_REVIEW", res2)
            self.assertEqual(calls, [], res2)


# --------------------------------------------------------------------------
# Stage 3 #7 MUG gate
# --------------------------------------------------------------------------

class Stage3MugTests(unittest.TestCase):
    def test_marginal_utility_gate_drops_duplicate_and_query_echoes(self) -> None:
        from omega_core.belief_calibrator import marginal_utility_gate

        novel = "retry limit must stay at 3 attempts max 1200 ms backoff"
        snippets = [
            {"text": novel},
            {"text": novel},  # exact echo of a higher-ranked kept snippet
            {"text": "timeout retry limit 3"},  # only tokens already in the query
            {"text": "new constraint: never exceed 4 parallel workers token_budget 8000"},
        ]
        out = marginal_utility_gate("fix timeout retry limit 3", snippets, max_keep=3)
        self.assertEqual(out["kept_indices"], [0, 3], out)
        self.assertEqual(out["kept_count"], 2, out)
        dropped = {d["index"]: d["reason"] for d in out["dropped"]}
        self.assertEqual(dropped, {1: "redundant_echo", 2: "redundant_echo"}, out)
        self.assertFalse(out["reliability_warning"], out)
        self.assertGreater(out["scored"][0]["marginal_utility"], 0, out)
        self.assertEqual(out["scored"][1]["marginal_utility"], 0, out)

    def test_marginal_utility_gate_poison_wall_boundary(self) -> None:
        from omega_core.belief_calibrator import marginal_utility_gate

        novel = {"text": "totally novel identifier alpha_627 committed sha abc123 max 9"}
        at_wall = marginal_utility_gate("q", [dict(novel)], poison_rate_est=0.49)
        self.assertTrue(at_wall["reliability_warning"], at_wall)
        self.assertEqual(at_wall["kept"], [], at_wall)
        self.assertEqual(at_wall["dropped"][0]["reason"], "poison_wall_untrusted", at_wall)

        trusted_at_wall = marginal_utility_gate("q", [{**novel, "trusted": True}], poison_rate_est=0.49)
        self.assertTrue(trusted_at_wall["reliability_warning"], trusted_at_wall)
        self.assertEqual(trusted_at_wall["kept_count"], 1, trusted_at_wall)

        below_wall = marginal_utility_gate("q", [dict(novel)], poison_rate_est=0.48)
        self.assertFalse(below_wall["reliability_warning"], below_wall)
        self.assertEqual(below_wall["kept_count"], 1, below_wall)

    def test_marginal_utility_gate_max_keep_budget(self) -> None:
        from omega_core.belief_calibrator import marginal_utility_gate

        snippets = [
            {"text": f"novel_alpha_{i} unique_{i} token_budget_{1000 + i} max_{i}"}
            for i in range(4)
        ]
        out = marginal_utility_gate("q", snippets, max_keep=2)
        self.assertEqual(out["kept_indices"], [0, 1], out)
        self.assertEqual([d["reason"] for d in out["dropped"]], ["max_keep_exceeded"] * 2, out)


# --------------------------------------------------------------------------
# Stage 4
# --------------------------------------------------------------------------

_CLEAN_DIFF = "--- a/omega_core/router.py\n+++ b/omega_core/router.py\n@@ -1 +1 @@\n-old\n+new\n"
_PROTECTED_DIFF = "--- a/omega_core/superagent_policy.py\n+++ b/omega_core/superagent_policy.py\n@@ -1 +1 @@\n-old\n+new\n"
_WIN_EVAL = {"fitness": 90.0, "baseline_fitness": 80.0, "regressions": 0, "held_out_ok": True, "run_id": "run_042"}


class Stage4Tests(unittest.TestCase):
    def test_classify_promotion_stages_protected_and_writes_staged_patch(self) -> None:
        from omega_core.outer_loop import classify_promotion, stage_protected_patch

        verdict = classify_promotion(_PROTECTED_DIFF, dict(_WIN_EVAL), cold_verdict="PASS")
        self.assertEqual(verdict["action"], "STAGE_FOR_APPROVAL", verdict)
        self.assertIsNone(verdict["branch"], verdict)
        self.assertEqual(verdict["reason"], "protected_file", verdict)

        with tempfile.TemporaryDirectory(prefix="frontier_stage_") as td:
            state_dir = pathlib.Path(td) / "state"
            patch_path = stage_protected_patch("run_999", _PROTECTED_DIFF, {"why": "protected policy"}, state_dir=state_dir)
            patch_file = pathlib.Path(patch_path)
            self.assertEqual(patch_file.parent, state_dir / "staged", patch_path)
            self.assertEqual(patch_file.name, "run_999.patch", patch_path)
            self.assertEqual(patch_file.read_text(encoding="utf-8"), _PROTECTED_DIFF)
            meta = json.loads((state_dir / "staged" / "run_999.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["sha256"], hashlib.sha256(_PROTECTED_DIFF.encode("utf-8")).hexdigest(), meta)
            self.assertEqual(meta["summary"], {"why": "protected policy"}, meta)
            self.assertTrue(meta["staged_for_approval"], meta)

            sneaky = stage_protected_patch("../evil_run", _PROTECTED_DIFF, "x", state_dir=state_dir)
            self.assertEqual(pathlib.Path(sneaky).parent, state_dir / "staged", sneaky)
            self.assertTrue(pathlib.Path(sneaky).is_file(), sneaky)

    def test_classify_promotion_rejects_without_cold_pass_or_gain(self) -> None:
        from omega_core.outer_loop import classify_promotion

        no_cold = classify_promotion(_CLEAN_DIFF, dict(_WIN_EVAL))
        self.assertEqual(no_cold["action"], "REJECT", no_cold)
        self.assertEqual(no_cold["reason"], "cold_audit_not_pass", no_cold)
        self.assertIsNone(no_cold["branch"], no_cold)

        flat = classify_promotion(
            _CLEAN_DIFF,
            {"fitness": 80.0, "baseline_fitness": 80.0, "regressions": 0, "run_id": "run_1"},
            cold_verdict="PASS",
        )
        self.assertEqual((flat["action"], flat["reason"]), ("REJECT", "no_fitness_improvement"), flat)

        regressed = classify_promotion(
            _CLEAN_DIFF,
            {"fitness": 90.0, "baseline_fitness": 80.0, "regressions": 2, "run_id": "run_1"},
            cold_verdict="PASS",
        )
        self.assertEqual((regressed["action"], regressed["reason"]), ("REJECT", "regressions_detected"), regressed)

        empty = classify_promotion("", dict(_WIN_EVAL), cold_verdict="PASS")
        self.assertEqual((empty["action"], empty["reason"]), ("REJECT", "empty_patch"), empty)

    def test_classify_promotion_auto_branches_clean_verified_win(self) -> None:
        from omega_core.outer_loop import classify_promotion

        verdict = classify_promotion(_CLEAN_DIFF, dict(_WIN_EVAL), cold_verdict="PASS")
        self.assertEqual(verdict["action"], "AUTO_BRANCH", verdict)
        self.assertEqual(verdict["branch"], "omega-auto/run_042", verdict)
        self.assertEqual(verdict["reason"], "verified_win", verdict)

        candidate_shaped = classify_promotion(
            _CLEAN_DIFF,
            {"decision": "ACCEPTED", "baseline_fitness": 10.0, "candidate_fitness": 12.5, "run_id": "run_777"},
            cold_verdict="PASS",
        )
        self.assertEqual(candidate_shaped["action"], "AUTO_BRANCH", candidate_shaped)
        self.assertEqual(candidate_shaped["branch"], "omega-auto/run_777", candidate_shaped)

    def test_history_digest_clusters_real_errors_jsonl(self) -> None:
        from omega_core.outer_loop import _build_history_digest

        with tempfile.TemporaryDirectory(prefix="frontier_hist_") as td:
            base = pathlib.Path(td)
            candidates = base / "candidates"
            run_dir = candidates / "run_001"
            (run_dir / "traces").mkdir(parents=True)
            (run_dir / "manifest.json").write_text(json.dumps({"decision": "REJECTED", "reason": "probe"}), encoding="utf-8")
            (run_dir / "score.json").write_text(json.dumps({"fitness": 42.0, "weaknesses": ["probe"]}), encoding="utf-8")

            err = base / "errors.jsonl"
            rows = (
                [{"kind": "hook_block", "action_class": "tool_error", "tool": "read"}] * 3
                + [{"kind": "hook_slow", "action_class": "", "tool": "shell"}] * 2
                + [{"kind": "hook_block", "action_class": "tool_error", "tool": "edit"}]
            )
            err.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot-json-garbage\n", encoding="utf-8")

            digest = _build_history_digest(candidates, errors_path=err)
            self.assertIn("run_001", digest, digest)
            self.assertIn("kind=hook_block action_class=tool_error tool=read count=3", digest, digest)
            self.assertIn("kind=hook_slow action_class= tool=shell count=2", digest, digest)
            self.assertLess(digest.index("tool=read count=3"), digest.index("tool=shell count=2"), digest)

            missing = _build_history_digest(candidates, errors_path=base / "absent.jsonl")
            self.assertIn("none (errors.jsonl missing or empty)", missing, missing)

            no_candidates = _build_history_digest(base / "nope", errors_path=err)
            self.assertIn("tool=read count=3", no_candidates, no_candidates)

    def test_evaluate_worktree_locked_judge_wiring(self) -> None:
        from omega_core.outer_loop import evaluate_worktree

        sig = inspect.signature(evaluate_worktree)
        self.assertIn("use_locked_judge", sig.parameters, sig)
        self.assertIs(sig.parameters["use_locked_judge"].default, False, sig)
        src = inspect.getsource(evaluate_worktree)
        self.assertIn("run_harness_eval(ablate=True, mutate=False, cold_audit=False)", src, src[:2000])

    def test_cli_keeps_top_level_le_30_and_harness_eval_in_power_kit(self) -> None:
        from omega_core import cli as cli_mod

        parser = cli_mod.build_parser()
        top_choices: set[str] = set()
        for action in parser._actions:  # argparse subparsers carry the choice map
            choices = getattr(action, "choices", None)
            if isinstance(choices, dict) and "status" in choices:
                top_choices = set(choices)
        self.assertGreaterEqual(len(top_choices), 25, sorted(top_choices))
        self.assertLessEqual(len(top_choices), 30, sorted(top_choices))
        self.assertNotIn("harness-eval", top_choices, sorted(top_choices))

        self.assertIn("harness-eval", cli_mod._POWER_KIT_CMDS, sorted(cli_mod._POWER_KIT_CMDS))
        args = cli_mod._build_power_kit_parser().parse_args(
            ["harness-eval", "--ablate", "--mutate", "--cold-audit"])
        self.assertEqual(args.cmd, "harness-eval", args)
        self.assertTrue(args.ablate and args.mutate and args.cold_audit, args)
        self.assertIs(args.func, cli_mod.cmd_harness_eval, args)

        bare = cli_mod._build_power_kit_parser().parse_args(["harness-eval"])
        self.assertFalse(bare.ablate or bare.mutate or bare.cold_audit, bare)


if __name__ == "__main__":
    unittest.main(verbosity=2)
