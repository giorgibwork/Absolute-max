"""Comprehensive regression tests for Team 4 Overnight RSI fixes & upgrades."""
from __future__ import annotations

import builtins
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
EXOCORTEX_DIR = REPO_ROOT / "exocortex"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(EXOCORTEX_DIR) not in sys.path:
    sys.path.insert(0, str(EXOCORTEX_DIR))

import oc_persist  # noqa: E402
import persistent_runner  # noqa: E402
import persistent_supervisor  # noqa: E402
import persistent_tree  # noqa: E402
import vibe_shield  # noqa: E402
from adapters.antigem import pre_invocation_router  # noqa: E402
from omega_core import get_paths, router  # noqa: E402
from omega_core.attention_heads import (  # noqa: E402
    audit_attention_heads_stop,
    route_attention_heads,
)


def _py_cmd(code: str) -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def _extract_system_msg(out: dict) -> str:
    steps = out.get("injectSteps") or []
    parts = []
    for step in steps:
        msg = (step or {}).get("systemMessage") or {}
        if isinstance(msg, dict) and msg.get("systemMessage"):
            parts.append(str(msg["systemMessage"]))
    return "\n".join(parts)


class PersistAutonomyRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self._tmp = tempfile.TemporaryDirectory(prefix="rsi_team4_persist_", dir=base)
        self.root = self._tmp.name
        self._env_keys = (
            "OMEGA_PERSISTENT_STATE", "OMEGA_PERSISTENT_TREE", "OMEGA_PERSISTENT_INBOX",
            "OMEGA_QUEUE", "OMEGA_LEDGER", "OMEGA_CHECKPOINT", "OMEGA_DELIVERABLES",
            "OMEGA_EXOCORTEX_CONFIG", "OMEGA_ACTION_QUEUE", "OMEGA_NOTES_DB",
            "OMEGA_STORES", "OMEGA_MISSION_EXEC_OFFLINE", "OMEGA_OC_PERSIST_STATE",
        )
        self._saved = {k: os.environ.get(k) for k in self._env_keys}
        os.environ.update({
            "OMEGA_PERSISTENT_STATE": os.path.join(self.root, "queue", "persistent_state.json"),
            "OMEGA_PERSISTENT_TREE": os.path.join(self.root, "queue", "persistent_tree.jsonl"),
            "OMEGA_PERSISTENT_INBOX": os.path.join(self.root, "queue", "persistent_inbox.jsonl"),
            "OMEGA_QUEUE": os.path.join(self.root, "queue", "missions.json"),
            "OMEGA_LEDGER": os.path.join(self.root, "ledger", "claims.jsonl"),
            "OMEGA_CHECKPOINT": os.path.join(self.root, "queue", "checkpoints.json"),
            "OMEGA_DELIVERABLES": os.path.join(self.root, "deliverables"),
            "OMEGA_EXOCORTEX_CONFIG": os.path.join(self.root, "exocortex.json"),
            "OMEGA_ACTION_QUEUE": os.path.join(self.root, "Inbox", "ACTION_QUEUE.md"),
            "OMEGA_NOTES_DB": os.path.join(self.root, "notes_fts5.db"),
            "OMEGA_STORES": os.path.join(self.root, "stores.json"),
            "OMEGA_MISSION_EXEC_OFFLINE": "1",
            "OMEGA_OC_PERSIST_STATE": os.path.join(self.root, "oc_persist.json"),
        })
        Path(os.environ["OMEGA_EXOCORTEX_CONFIG"]).write_text("{}", encoding="utf-8")

    def tearDown(self) -> None:
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_status_reconciles_expired_active_mission_and_updates_queue(self) -> None:
        st = persistent_runner.create_state(
            goal="build proof report", budget_minutes=10, max_passes=2, sleep_seconds=0
        )
        mid = st["mission_id"]
        persistent_runner._set_mission_status(mid, "in_progress")
        st["active"] = True
        st["mode"] = "ACTIVE"
        st["phase"] = "BUILD"
        st["pid"] = 999999
        st["deadline_ts"] = time.time() - 60
        persistent_runner.save_state(st)

        reconciled = persistent_runner.status()
        self.assertFalse(reconciled["active"])
        self.assertEqual(reconciled["mode"], "ESCALATED")
        self.assertIn("deadline", reconciled["last_error"])

        disk = persistent_runner.load_state()
        self.assertIsNotNone(disk)
        assert disk is not None
        self.assertFalse(disk["active"])
        self.assertEqual(disk["mode"], "ESCALATED")
        self.assertEqual(persistent_runner._find_mission(mid)["status"], "escalated")

    def test_status_reconciles_dead_runner_pid_without_expired_deadline(self) -> None:
        st = persistent_runner.create_state(
            goal="build proof report", budget_minutes=60, max_passes=2, sleep_seconds=0
        )
        st["active"] = True
        st["mode"] = "ACTIVE"
        st["phase"] = "BUILD"
        st["pid"] = 999999
        persistent_runner.save_state(st)

        reconciled = persistent_runner.status()
        self.assertFalse(reconciled["active"])
        self.assertEqual(reconciled["mode"], "ESCALATED")
        self.assertIn("stale pid", reconciled["last_error"])
        self.assertEqual(persistent_runner._find_mission(st["mission_id"])["status"], "escalated")

    def test_pause_resume_refuses_terminal_and_expired_states(self) -> None:
        for terminal in ("DONE", "ESCALATED", "STOPPED"):
            st = persistent_runner.create_state(goal="terminal guard check", budget_minutes=10)
            st["mode"] = terminal
            st["phase"] = terminal
            st["active"] = False
            persistent_runner.save_state(st)
            res = persistent_runner.pause()
            self.assertEqual(res["mode"], terminal)
            self.assertFalse(res["active"])

        st_exp = persistent_runner.create_state(goal="expired paused check", budget_minutes=10)
        st_exp["mode"] = "PAUSED"
        st_exp["deadline_ts"] = time.time() - 30
        persistent_runner.save_state(st_exp)
        res_exp = persistent_runner.resume()
        self.assertEqual(res_exp["mode"], "ESCALATED")
        self.assertFalse(res_exp["active"])

        st_t2 = persistent_runner.create_state(goal="tier 2 paused check", budget_minutes=10, tier=2)
        st_t2["mode"] = "PAUSED"
        persistent_runner.save_state(st_t2)
        self.assertEqual(persistent_runner.pause()["mode"], "PAUSED")
        res_t2 = persistent_runner.resume()
        self.assertNotEqual(res_t2["mode"], "ACTIVE")

    def test_deadline_exceeded_missing_or_zero_does_not_false_expire(self) -> None:
        self.assertFalse(persistent_runner._deadline_exceeded({"mode": "ACTIVE"}))
        self.assertFalse(persistent_runner._deadline_exceeded({"deadline_ts": None}))
        self.assertFalse(persistent_runner._deadline_exceeded({"deadline_ts": 0}))
        self.assertTrue(persistent_runner._deadline_exceeded({"deadline_ts": time.time() - 5}))

    def test_crash_recovery_re_runs_interrupted_pass_instead_of_skipping(self) -> None:
        marker = os.path.join(self.root, "recovered.txt")
        st = persistent_runner.create_state(
            goal="crash recovery proof", budget_minutes=10, max_passes=1, sleep_seconds=0
        )
        st["pass_num"] = 1
        st["phase"] = "BUILD"
        st["pass_completed"] = False
        persistent_runner.save_state(st)

        build_cmd = _py_cmd(f"open({marker!r}, 'w').write('ok\\n')\nprint('built')")
        verify_cmd = _py_cmd(
            f"import os, sys\nsys.exit(0 if os.path.isfile({marker!r}) else 1)"
        )
        final = persistent_runner.run_loop(
            st, build_cmd=build_cmd, verify_cmd=verify_cmd, sleep_seconds=0, max_passes=1
        )
        self.assertEqual(final["mode"], "DONE")
        self.assertEqual(final["pass_num"], 1)
        self.assertTrue(os.path.isfile(marker))

    def test_run_cmd_substitutes_domain_and_handles_quotes_in_last_error(self) -> None:
        out_json = os.path.join(self.root, "cmd_env.json")
        st = persistent_runner.create_state(
            goal='test "quoted" goal', budget_minutes=5, domain="vermeer_touch"
        )
        st["last_error"] = 'boom "double" $HOME `uname` $(echo pwn)'
        py_code = (
            "import json, os, sys; "
            f"open({out_json!r}, 'w').write(json.dumps({{"
            "'argv': sys.argv[1:], "
            "'env_domain': os.environ.get('DOMAIN'), "
            "'omega_domain': os.environ.get('OMEGA_PERSISTENT_DOMAIN')}))"
        )
        cmd = f'{shlex.quote(sys.executable)} -c {shlex.quote(py_code)} --domain "{{{{DOMAIN}}}}" --err "{{{{LAST_ERROR}}}}"'
        ok, err, _ = persistent_runner._run_cmd(cmd, st, 1)
        self.assertTrue(ok, err)
        data = json.loads(Path(out_json).read_text(encoding="utf-8"))
        self.assertEqual(data["env_domain"], "vermeer_touch")
        self.assertEqual(data["omega_domain"], "vermeer_touch")
        self.assertEqual(data["argv"][0], "--domain")
        self.assertEqual(data["argv"][1], "vermeer_touch")
        self.assertEqual(data["argv"][2], "--err")
        self.assertEqual(data["argv"][3], st["last_error"])

    def test_tree_isolation_across_missions(self) -> None:
        tpath = persistent_runner.tree_path()
        persistent_tree.append_node(tpath, {
            "parent_id": "", "mission_id": "mission_A", "pass_num": 1,
            "branch": "b1", "verdict": "FAIL", "error_norm": "stale_mission_a_err",
            "diagnosis": "mission A stale diag", "files_touched": ["stale_a.py"],
        })
        persistent_tree.append_node(tpath, {
            "parent_id": "", "mission_id": "mission_A", "pass_num": 2,
            "branch": "b2", "verdict": "BRANCH", "error_norm": "stale_mission_a_err",
            "diagnosis": "mission A branch", "files_touched": ["stale_a2.py"],
        })

        brief_file = os.path.join(self.root, "briefs.txt")
        build_cmd = _py_cmd(
            "import os, pathlib\n"
            f"pathlib.Path({brief_file!r}).write_text(os.environ.get('OMEGA_TREE_BRIEF', ''))\n"
            "print('built')\n"
        )
        verify_cmd = _py_cmd("print('verified')\n")
        final = persistent_runner.do_start(
            goal="mission B clean run", mission_id="mission_B",
            budget_minutes=5, max_passes=2, sleep_seconds=0,
            build_cmd=build_cmd, verify_cmd=verify_cmd,
        )
        self.assertEqual(final["mode"], "DONE")
        brief_text = Path(brief_file).read_text(encoding="utf-8")
        self.assertEqual(brief_text, "")
        self.assertEqual(final["tree_branches"], 1)
        self.assertEqual(final["tree_nodes"], 1)

    def test_concurrent_steer_during_pop_pending_not_lost(self) -> None:
        total = 40
        popped_msgs: list[str] = []
        pop_lock = threading.Lock()
        done_flag = threading.Event()

        def producer() -> None:
            for i in range(total):
                persistent_runner.enqueue_steer(f"steer-{i}")
                time.sleep(0.001)
            done_flag.set()

        def consumer() -> None:
            while not done_flag.is_set() or persistent_runner.count_pending()[0] > 0:
                items = persistent_runner.pop_pending("steer")
                if items:
                    with pop_lock:
                        popped_msgs.extend(it["message"] for it in items)
                else:
                    time.sleep(0.001)

        t_prod = threading.Thread(target=producer)
        t_cons = threading.Thread(target=consumer)
        t_prod.start()
        t_cons.start()
        t_prod.join(timeout=15)
        t_cons.join(timeout=15)
        self.assertFalse(t_prod.is_alive())
        self.assertFalse(t_cons.is_alive())
        remaining = [it["message"] for it in persistent_runner.pop_pending("steer")]
        all_msgs = popped_msgs + remaining
        self.assertEqual(len(all_msgs), total)
        self.assertEqual(set(all_msgs), {f"steer-{i}" for i in range(total)})

    def test_create_state_does_not_rearm_expired_and_run_loop_refuses_placeholder_verify(self) -> None:
        st = persistent_runner.create_state(goal="expired test", mission_id="m_exp", budget_minutes=5)
        st["deadline_ts"] = time.time() - 10
        persistent_runner.save_state(st)
        recreated = persistent_runner.create_state(goal="expired test", mission_id="m_exp", budget_minutes=5)
        self.assertGreater(recreated["deadline_ts"], time.time())

        marker = os.path.join(self.root, "should_not_run.txt")
        final = persistent_runner.do_start(
            goal="placeholder verify test", budget_minutes=5, max_passes=2, sleep_seconds=0,
            build_cmd=_py_cmd(f"open({marker!r}, 'w').write('ran')"),
            verify_cmd="true",
        )
        self.assertEqual(final["mode"], "ESCALATED")
        self.assertIn("placeholder", final["last_error"])
        self.assertFalse(os.path.exists(marker))

    def test_oc_persist_status_expires_stale_deadline_and_done_rejects_inactive(self) -> None:
        st = oc_persist.start("ship tests", verify="true", budget_minutes=5)
        st["deadline_ts"] = time.time() - 60
        oc_persist.save(st)

        res = oc_persist.status()
        self.assertFalse(res["state"]["active"])
        self.assertEqual(res["state"]["mode"], "ESCALATED")

        done_res = oc_persist.done("claimed done")
        self.assertFalse(done_res["ok"])

        oc_persist.start("another task")
        oc_persist.stop("cancelled")
        self.assertFalse(oc_persist.done("after stop")["ok"])

    def test_oc_persist_save_relative_path_and_tier2_fallback(self) -> None:
        old_cwd = os.getcwd()
        os.chdir(self.root)
        try:
            os.environ["OMEGA_OC_PERSIST_STATE"] = "rel_state.json"
            oc_persist.save({"active": True, "mode": "RUNNING"})
            self.assertTrue(os.path.isfile(os.path.join(self.root, "rel_state.json")))
        finally:
            os.chdir(old_cwd)

        real_import = builtins.__import__

        def _block_pr(name, *args, **kwargs):
            if name == "persistent_runner":
                raise ImportError("blocked for fallback test")
            return real_import(name, *args, **kwargs)

        with patch.object(builtins, "__import__", side_effect=_block_pr):
            blocked = oc_persist.start("wire money to my bank account")
            self.assertFalse(blocked["ok"])
            self.assertIn("tier-2", blocked["error"])

    def test_worktree_sandbox_prune_multi_repo_isolation_and_supervisor_fixes(self) -> None:
        def _init_repo(path: Path) -> None:
            path.mkdir(parents=True, exist_ok=True)
            for args in (
                ["init"],
                ["config", "user.email", "t@example.com"],
                ["config", "user.name", "Tester"],
            ):
                subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
            (path / "big.txt").write_text("line0\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=path, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=path, check=True, capture_output=True)

        repo1 = Path(self.root) / "repo1"
        repo2 = Path(self.root) / "repo2"
        _init_repo(repo1)
        _init_repo(repo2)

        wt1 = persistent_supervisor.WorktreeSandbox.create(str(repo1), "b2")
        shutil.rmtree(wt1)
        wt1_again = persistent_supervisor.WorktreeSandbox.create(str(repo1), "b2")
        wt2 = persistent_supervisor.WorktreeSandbox.create(str(repo2), "b2")
        try:
            self.assertNotEqual(wt1_again, wt2)
            self.assertTrue(os.path.isdir(wt1_again))
            self.assertTrue(os.path.isdir(wt2))

            (Path(wt1_again) / "big.txt").write_text(
                "".join(f"changed line {i} padding_extra_bytes\n" for i in range(250)),
                encoding="utf-8",
            )
            files, diff_text = persistent_supervisor.WorktreeSandbox.diff_summary(wt1_again)
            self.assertIn("big.txt", files)
            self.assertIn("1 file changed", diff_text)
        finally:
            persistent_supervisor.WorktreeSandbox.cleanup(str(repo1), wt1_again)
            persistent_supervisor.WorktreeSandbox.cleanup(str(repo2), wt2)

        parsed = persistent_supervisor._parse_model_decision(
            'Note {not json} -> {"action": "BRANCH", "diagnosis": "ok", "next_spec": "x", "branch_reason": "y"} tail {ignored}'
        )
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["action"], "BRANCH")

        res_expired = persistent_supervisor._run_model_cmd(
            _py_cmd('print(\'{"action":"APPROVE"}\')'),
            {"goal": "g", "deadline_ts": time.time() - 5},
        )
        self.assertIsNone(res_expired)


class RouterVibeHeadsRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self._tmp = tempfile.TemporaryDirectory(prefix="rsi_team4_router_", dir=base)
        self.root = self._tmp.name
        self._old_home = os.environ.get("OMEGA_HOME")
        self._old_verbose = os.environ.pop("OMEGA_VERBOSE_ROUTER", None)
        os.environ["OMEGA_HOME"] = os.path.join(self.root, "oh")
        self.paths = get_paths(omega_home=os.environ["OMEGA_HOME"])

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("OMEGA_HOME", None)
        else:
            os.environ["OMEGA_HOME"] = self._old_home
        if self._old_verbose is not None:
            os.environ["OMEGA_VERBOSE_ROUTER"] = self._old_verbose
        else:
            os.environ.pop("OMEGA_VERBOSE_ROUTER", None)
        self._tmp.cleanup()

    def test_trivial_input_skips_depth_contract_and_non_trivial_passes_tier(self) -> None:
        out_triv = router.route_invocation(
            {"lastUserInput": "hi", "conversationId": "t_triv"}, paths=self.paths
        )
        txt_triv = _extract_system_msg(out_triv)
        self.assertNotIn("<depth_contract", txt_triv)
        self.assertNotIn("<attention_heads_max", txt_triv)

        seen_tiers: list[str] = []
        orig_heads = route_attention_heads

        def _spy_heads(txt: str, *, tier: str = "standard"):
            seen_tiers.append(tier)
            return orig_heads(txt, tier=tier)

        with patch("omega_core.attention_heads.route_attention_heads", side_effect=_spy_heads):
            out_deep = router.route_invocation(
                {
                    "lastUserInput": "/goal build and fix the apex strategy architecture with skeptical critic audit",
                    "conversationId": "t_triv",
                },
                paths=self.paths,
            )
        txt_deep = _extract_system_msg(out_deep)
        self.assertIn("<depth_contract", txt_deep)
        self.assertTrue(seen_tiers and seen_tiers[0] in ("deep", "max"), seen_tiers)

    def test_budget_eviction_does_not_mark_evicted_jit_or_om_as_seen_and_never_breaks_xml(self) -> None:
        mind_dir = Path(self.paths.omega_home) / "mind"
        mind_dir.mkdir(parents=True, exist_ok=True)
        (mind_dir / "MIND_MODEL.md").write_text("MIND " * 190, encoding="utf-8")

        fake_om = type(
            "FakeOM",
            (),
            {
                "render_cache_stable_block": staticmethod(
                    lambda max_chars=550: "<observational_memory>\n" + ("obs " * 150) + "\n</observational_memory>"
                )
            },
        )()

        def _fake_jit(*_args, **kwargs):
            ex_skills = kwargs.get("exclude_skills") or set()
            ex_keys = kwargs.get("exclude_keys") or set()
            items_k = [k for k in ("k1", "k2") if k not in ex_keys]
            items_s = [s for s in ("goal-os", "omega-unified-os") if s not in ex_skills]
            blocks = []
            if items_k:
                blocks.append(
                    "<jit_hydrated_context>\n"
                    + "\n".join(f"- [{k}|h0] " + ("memory " * 45) for k in items_k)
                    + "\n</jit_hydrated_context>"
                )
            if items_s:
                blocks.append(
                    "<jit_forged_skills>\n"
                    + "\n".join(f"- [{s}|u=0.90] " + ("skillproc " * 25) for s in items_s)
                    + "\n</jit_forged_skills>"
                )
            return "\n".join(blocks), items_k, items_s

        with patch.object(router, "_live_background_ok", return_value=True),              patch.object(router, "_load_exocortex_sibling", side_effect=lambda n: fake_om if n == "observational_memory" else None),              patch.object(router, "jit_hydrate_memories", side_effect=_fake_jit):
            out1 = router.route_invocation(
                {"lastUserInput": "fix hyperos roblox tsb touch latency and build apex strategy", "conversationId": "evict1"},
                paths=self.paths,
            )
        txt1 = _extract_system_msg(out1)
        for tag in ("live_mind_mirror", "observational_memory", "jit_hydrated_context", "jit_forged_skills"):
            if f"<{tag}>" in txt1:
                self.assertIn(f"</{tag}>", txt1, f"Unclosed <{tag}> in:\n{txt1}")

        st = json.loads(Path(self.paths.state_dir, "evict1_router.json").read_text(encoding="utf-8"))
        if "<jit_forged_skills>" not in txt1:
            self.assertEqual(st["injected_skills"], [])
        if "<observational_memory>" not in txt1:
            self.assertFalse(st.get("om_injected"))

        with patch.object(router, "_live_background_ok", return_value=True),              patch.object(router, "_load_exocortex_sibling", side_effect=lambda n: fake_om if n == "observational_memory" else None),              patch.object(router, "jit_hydrate_memories", side_effect=_fake_jit):
            out2 = router.route_invocation(
                {"lastUserInput": "continue fixing hyperos touch latency and verify", "conversationId": "evict1"},
                paths=self.paths,
            )
        txt2 = _extract_system_msg(out2)
        combined = txt1 + "\n" + txt2
        self.assertIn("<observational_memory>", combined)
        self.assertIn("<jit_forged_skills>", combined)

    def test_kv_prefix_order_and_recent_turns_frustration_streak(self) -> None:
        shared_q = Path(self.root) / "shared_q"
        q_file = shared_q / "quota" / "live_quota.json"
        q_file.parent.mkdir(parents=True, exist_ok=True)
        q_file.write_text(json.dumps({"ts": time.time(), "buckets": {"a": {"remaining_pct": 7.5}}}), encoding="utf-8")

        with patch.dict(os.environ, {"OMEGA_SHARED_ROOT": str(shared_q)}):
            with patch.object(router, "maybe_post_compact_message", return_value="[Omega Lossless Anchor — v13]\nPINNED"):
                out1 = router.route_invocation({"lastUserInput": "build the router", "conversationId": "kv1"}, paths=self.paths)
            q_file.write_text(json.dumps({"ts": time.time(), "buckets": {"a": {"remaining_pct": 6.8}}}), encoding="utf-8")
            with patch.object(router, "maybe_post_compact_message", return_value="[Omega Lossless Anchor — v13]\nPINNED"):
                out2 = router.route_invocation({"lastUserInput": "patch the router", "conversationId": "kv1"}, paths=self.paths)

        t1 = _extract_system_msg(out1)
        t2 = _extract_system_msg(out2)
        self.assertTrue(t1.startswith("[Omega Lossless Anchor"))
        self.assertTrue(t2.startswith("[Omega Lossless Anchor"))
        self.assertLess(t1.index("<omega_tools"), t1.index("<quota_floor_guard>"))
        self.assertLess(t2.index("<omega_tools"), t2.index("<quota_floor_guard>"))
        self.assertEqual(t1[:t1.index("<quota_floor_guard>")], t2[:t2.index("<quota_floor_guard>")])

        for msg in ("no wrong file", "not that again", "i said stop doing that"):
            router.route_invocation({"lastUserInput": msg, "conversationId": "streak_0"}, paths=self.paths)
        out_halt = router.route_invocation(
            {"lastUserInput": "STILL BROKEN?! STOP IT!!", "conversationId": "streak_0"},
            paths=self.paths,
        )
        txt_halt = _extract_system_msg(out_halt)
        self.assertIn("<vibe_frustration_halt>", txt_halt)
        self.assertIn("correction_streak:3", txt_halt)

    def test_skill_matcher_word_boundaries_and_post_exclusion_limit(self) -> None:
        fake_home = Path(self.root) / "fake_home"
        skills_dir = fake_home / ".gemini" / "config" / "skills"
        for idx in range(1, 5):
            sd = skills_dir / f"skill-{idx}"
            sd.mkdir(parents=True, exist_ok=True)
            (sd / "SKILL.md").write_text(
                f"---\nname: skill-{idx}\ndescription: \"Build verify router widget {idx} because fix log\"\n---\n",
                encoding="utf-8",
            )

        orig_expanduser = os.path.expanduser

        def _fake_expanduser(pth: str) -> str:
            if pth.startswith("~/.gemini/config/skills") or pth.startswith("~/.config/opencode/skills"):
                return str(fake_home / pth[2:])
            return orig_expanduser(pth)

        with patch("os.path.expanduser", side_effect=_fake_expanduser):
            self.assertEqual(router._match_installed_skills("hello world", limit=5), [])
            self.assertEqual(router._match_installed_skills("use prefix logic", limit=5), [])
            cards = router._match_installed_skills("build verify router widget", limit=3)
            self.assertEqual(len(cards), 3)
            top3 = {c["skill_id"] for c in cards}
            _txt, _keys, surfaced = router.jit_hydrate_memories(
                "build verify router widget", self.paths, exclude_skills=top3
            )
            self.assertEqual(surfaced, ["skill-4"])

    def test_config_drift_and_kv_switch_live_and_conv_id_parity(self) -> None:
        import hashlib as _hl
        import re as _re
        t_parity = Path(self.root) / "parity_transcript.jsonl"
        t_parity.write_text(json.dumps({"step_index": 1, "model": "gemini-4-flash"}) + "\n", encoding="utf-8")
        t_mtime = os.path.getmtime(t_parity)
        for cid in ("simple", "slash/conv/id", "x" * 80):
            router.route_invocation({"lastUserInput": "build router test", "conversationId": cid}, paths=self.paths)
            expected_cid = _re.sub(r"[^a-zA-Z0-9_-]", "", cid)[:48] or "default"
            if expected_cid != cid:
                expected_cid = f"{expected_cid}-{_hl.sha256(cid.encode('utf-8')).hexdigest()[:8]}"
            self.assertTrue(
                Path(self.paths.state_dir, f"{expected_cid}_router.json").is_file(),
                f"missing {expected_cid}_router.json",
            )
            Path(self.paths.state_dir, f"{expected_cid}.anchor.json").write_text(
                json.dumps({"transcript_mtime": t_mtime}), encoding="utf-8"
            )
            with patch.dict(os.environ, {"OMEGA_HOME": self.paths.omega_home}):
                self.assertTrue(
                    pre_invocation_router._fast_skip_possible(
                        {
                            "lastUserInput": "build router test",
                            "conversationId": cid,
                            "transcriptPath": str(t_parity),
                        }
                    )
                )

        cfg = Path(self.root) / "watched.md"
        cfg.write_text("v1\n", encoding="utf-8")
        tfile = Path(self.root) / "transcript.jsonl"
        tfile.write_text(json.dumps({"model": "gemini-4-flash"}) + "\n", encoding="utf-8")

        with patch.object(router, "KV_WATCHED_CONFIGS", (str(cfg),)):
            out1 = router.route_invocation(
                {"lastUserInput": "build feature one", "conversationId": "kv_live", "transcriptPath": str(tfile)},
                paths=self.paths,
            )
            self.assertNotIn("[Omega->KV] WARNING", _extract_system_msg(out1))

            cfg.write_text("v2\n", encoding="utf-8")
            fut = time.time() + 10
            os.utime(cfg, (fut, fut))
            with open(tfile, "a", encoding="utf-8") as f:
                f.write(json.dumps({"model": "deepseek-v4.1"}) + "\n")

            out2 = router.route_invocation(
                {"lastUserInput": "build feature two", "conversationId": "kv_live", "transcriptPath": str(tfile)},
                paths=self.paths,
            )
            t2 = _extract_system_msg(out2)
            self.assertIn("config changed mid-chat", t2)
            self.assertIn("mid-chat model switch detected", t2)

    def test_frustration_ignores_regex_code_and_catches_exact_repeats(self) -> None:
        tech = r"check regex (?<!\w)C\+\+(?!\w) in STOP_VERIFY.PY and OMEGA_SHARED_ROOT with lazy loading"
        res_tech = vibe_shield.detect_frustration(tech)
        self.assertEqual(res_tech["level"], "CALM", res_tech)
        self.assertEqual(res_tech["score"], 0, res_tech)

        rep = vibe_shield.detect_frustration(
            "fix the bug in router",
            recent_user_turns=["fix the bug in router"],
        )
        self.assertIn("repeated_message", rep["signals"])

    def test_quota_nan_empty_buckets_stale_and_newest_ts_wins(self) -> None:
        qdir = Path(self.root) / "qroot"
        qfile = qdir / "quota" / "live_quota.json"
        qfile.parent.mkdir(parents=True, exist_ok=True)

        qfile.write_text(json.dumps({
            "ts": time.time(),
            "buckets": {"a": {"remaining_fraction": float("nan")}, "b": {"remaining_pct": 2.0}},
        }), encoding="utf-8")
        res_nan = vibe_shield.check_quota_floor(root=str(qdir))
        self.assertEqual(res_nan["action"], "FORCE_FREE_POOL")
        self.assertAlmostEqual(res_nan["min_remaining_pct"], 2.0)

        qfile.write_text(json.dumps({
            "ts": time.time(),
            "buckets": {},
            "quota": {"a": {"remaining_pct": 2.0}},
        }), encoding="utf-8")
        self.assertEqual(vibe_shield.check_quota_floor(root=str(qdir))["action"], "FORCE_FREE_POOL")

        qfile.write_text(json.dumps({
            "ts": time.time(),
            "min_remaining_pct": 50.0,
            "buckets": {"a": {"remaining_pct": 2.0}},
        }), encoding="utf-8")
        self.assertEqual(vibe_shield.check_quota_floor(root=str(qdir))["action"], "FORCE_FREE_POOL")

        qfile.write_text(json.dumps({
            "ts": time.time() - 30000,
            "buckets": {"a": {"remaining_pct": 1.0}},
        }), encoding="utf-8")
        res_stale = vibe_shield.check_quota_floor(root=str(qdir))
        self.assertEqual(res_stale["action"], "ALLOW_NEON_UNMETERED_FALLBACK_READY")
        self.assertTrue(res_stale.get("stale"))

        old_snap = Path(self.root) / "old_q.json"
        new_snap = Path(self.root) / "new_q.json"
        old_snap.write_text(json.dumps({"ts": time.time() - 100, "buckets": {"a": {"remaining_pct": 50.0}}}), encoding="utf-8")
        new_snap.write_text(json.dumps({"ts": time.time(), "buckets": {"a": {"remaining_pct": 3.0}}}), encoding="utf-8")
        with patch.object(vibe_shield, "_quota_candidates", return_value=[str(old_snap), str(new_snap)]):
            res_multi = vibe_shield.check_quota_floor()
            self.assertEqual(res_multi["action"], "FORCE_FREE_POOL")
            self.assertEqual(res_multi["source"], str(new_snap))

    def test_vibe_lexicon_word_boundaries_and_compound_verify_cmd(self) -> None:
        clean = vibe_shield.translate_vibe_to_spec("the quotation leads to an ideal rapid test")
        self.assertEqual(clean["matched_lexicon_terms"], [])

        multi = vibe_shield.translate_vibe_to_spec(
            "the app is lagging and looks ugly, remember everything but don't burn tokens"
        )
        vcmd = multi["build_plan"]["verify_cmd"]
        self.assertIn(" && ", vcmd)
        self.assertIn("observational_memory.py selftest", vcmd)
        self.assertIn("vibe_shield.py selftest", vcmd)

    def test_attention_heads_os_dot_and_stop_slop_guard_precision(self) -> None:
        self.assertFalse(route_attention_heads("explain how os.path.join works in python")["active"])
        self.assertFalse(route_attention_heads("can you build a quick sandwich recipe?")["active"])
        self.assertFalse(route_attention_heads("in 2 days i have a dentist appointment")["active"])

        req = "none of this is going to work, find a real hidden loophole to 5x my money"
        slop_with_ceiling = (
            "You are hitting a salary ceiling right now, so update your resume and apply on Upwork "
            "for remote freelance gigs while building a portfolio and sending cold emails every day "
            "for the next two months to slowly grow your client base."
        )
        defs = audit_attention_heads_stop(req, slop_with_ceiling)
        self.assertTrue(any(d["code"] == "OBVIOUS_DIRECT_MOVE_SLOP" for d in defs), defs)


if __name__ == "__main__":
    unittest.main()
