"""Isolated unit tests for OMEGA Persistent Mode v2 (Astra + Pi Harness).

Stdlib unittest only. Every test uses a fresh TemporaryDirectory with
OMEGA_PERSISTENT_STATE / OMEGA_PERSISTENT_TREE / OMEGA_PERSISTENT_INBOX /
OMEGA_QUEUE / OMEGA_LEDGER / OMEGA_CHECKPOINT / OMEGA_DELIVERABLES pointed
inside it and OMEGA_MISSION_EXEC_OFFLINE=1 — ZERO network/LLM calls.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXOCORTEX_DIR = os.path.join(REPO_ROOT, "exocortex")
sys.path.insert(0, EXOCORTEX_DIR)

import persistent_runner  # noqa: E402
import persistent_supervisor  # noqa: E402
import persistent_tree  # noqa: E402

RUNNER = os.path.join(EXOCORTEX_DIR, "persistent_runner.py")

ENV_KEYS = (
    "OMEGA_PERSISTENT_STATE", "OMEGA_PERSISTENT_TREE", "OMEGA_PERSISTENT_INBOX",
    "OMEGA_QUEUE", "OMEGA_LEDGER", "OMEGA_CHECKPOINT", "OMEGA_DELIVERABLES",
    "OMEGA_EXOCORTEX_CONFIG", "OMEGA_ACTION_QUEUE", "OMEGA_NOTES_DB",
    "OMEGA_STORES", "OMEGA_MISSION_EXEC_OFFLINE", "OMEGA_SUPERVISOR_CMD",
)


def _py_cmd(code: str) -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


class PersistentV2Test(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR")
        if not base or not os.path.isdir(base):
            base = os.path.expanduser("~")
        self._tmp = tempfile.TemporaryDirectory(prefix="persistent-v2-", dir=base)
        self.root = self._tmp.name
        self._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        env = {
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
            "OMISSION": "x",
            "OMEGA_MISSION_EXEC_OFFLINE": "1",
        }
        del env["OMISSION"]
        os.environ.update(env)
        os.environ.pop("OMEGA_SUPERVISOR_CMD", None)
        self.env = env
        with open(env["OMEGA_EXOCORTEX_CONFIG"], "w", encoding="utf-8") as f:
            json.dump({}, f)

    def tearDown(self) -> None:
        for key, val in self._saved_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        self._tmp.cleanup()

    def _state(self) -> dict:
        state = persistent_runner.load_state()
        self.assertIsNotNone(state, "persistent state file missing")
        return state

    def _tree(self) -> list:
        return persistent_tree.load_tree(persistent_runner.tree_path())

    def _counter_code(self, counter: str, fail_times: int, success_code: str,
                      fail_message: str = "identical boom failure") -> str:
        return (
            "import os, sys\n"
            f"p = {counter!r}\n"
            "n = int(open(p).read()) if os.path.exists(p) else 0\n"
            "n += 1\n"
            "open(p, 'w').write(str(n))\n"
            f"if n <= {fail_times}:\n"
            f"    print({fail_message!r})\n"
            "    sys.exit(1)\n"
            + success_code
        )

    def _cli(self, *argv: str) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env.update(self.env)
        env.pop("OMEGA_SUPERVISOR_CMD", None)
        return subprocess.run(
            [sys.executable, RUNNER, *argv],
            capture_output=True, text=True, timeout=60, env=env)

    def _missions(self) -> list:
        with open(self.env["OMEGA_QUEUE"], encoding="utf-8") as f:
            return json.load(f)

    # -- 1. tree -----------------------------------------------------------

    def test_tree_append_lineage_and_compacted_brief_preserves_files_and_failures(self) -> None:
        path = persistent_runner.tree_path()
        root = persistent_tree.append_node(path, {
            "parent_id": "", "mission_id": "m1", "pass_num": 1, "branch": "b1",
            "git_sha": "abc123green", "hypothesis": "try x", "action": "BUILD",
            "files_touched": ["a.py", "b.py"], "error_norm": "",
            "verdict": "PASS", "diagnosis": "green", "branch_summary": ""})
        self.assertTrue(root["id"])
        self.assertIn("ts", root)

        child = persistent_tree.append_node(path, {
            "parent_id": root["id"], "mission_id": "m1", "pass_num": 2,
            "branch": "b1", "git_sha": "", "hypothesis": "try y",
            "action": "VERIFY", "files_touched": ["b.py", "c.py"],
            "error_norm": "boom identical failure", "verdict": "FAIL",
            "diagnosis": "verify exploded", "branch_summary": ""})
        leaf = persistent_tree.append_node(path, {
            "parent_id": child["id"], "mission_id": "m1", "pass_num": 3,
            "branch": "b2", "git_sha": "", "hypothesis": "abandon y",
            "action": "BRANCH", "files_touched": ["d.py"],
            "error_norm": "boom identical failure", "verdict": "BRANCH",
            "diagnosis": "same error twice",
            "branch_summary": "abandoned y because boom identical failure"})

        with open(path, "a", encoding="utf-8") as f:
            f.write("\nnot json at all{\n")

        nodes = persistent_tree.load_tree(path)
        self.assertEqual(len(nodes), 3)
        self.assertEqual(persistent_tree.branch_count(nodes), 2)

        lineage = persistent_tree.active_lineage(nodes, leaf["id"])
        self.assertEqual([n["id"] for n in lineage],
                         [root["id"], child["id"], leaf["id"]])

        cyclic = [{"id": "a", "parent_id": "b"}, {"id": "b", "parent_id": "a"}]
        self.assertEqual(len(persistent_tree.active_lineage(cyclic, "a")), 2)

        brief = persistent_tree.build_compacted_brief(nodes, leaf["id"])
        self.assertLessEqual(len(brief), 2400)
        for needle in ("a.py", "b.py", "c.py", "d.py",
                       "boom identical failure", "verify exploded",
                       "abandoned y because boom", "abc123green"):
            self.assertIn(needle, brief)

        summary = persistent_tree.make_branch_summary(
            [child], "repeated boom identical failure")
        self.assertIn("boom identical failure", summary)
        self.assertIn("repeated boom", summary)
        self.assertIn("c.py", summary)

    # -- 2. supervisor ------------------------------------------------------

    def test_supervisor_steers_then_branches_with_summary_then_approves(self) -> None:
        sup = persistent_supervisor.supervise_pass

        approve = sup("goal", 1, True, "all good", "", "", [], 0)
        self.assertEqual(approve["action"], "APPROVE")
        self.assertIn("verifier green", approve["diagnosis"])

        steered_green = sup("goal", 1, True, "all good", "", "", ["use blue paint"], 0)
        self.assertEqual(steered_green["action"], "STEER")
        self.assertIn("use blue paint", steered_green["next_spec"])

        steer = sup("goal", 1, False, "first line\nError: xyzzy failure\n", "",
                    "brief", ["try the other lever"], 1)
        self.assertEqual(steer["action"], "STEER")
        self.assertIn("xyzzy", steer["diagnosis"])
        self.assertIn("try the other lever", steer["next_spec"])

        branch = sup("goal", 2, False, "Error: xyzzy failure", "", "brief", [], 2)
        self.assertEqual(branch["action"], "BRANCH")
        self.assertIn("xyzzy", branch["branch_reason"])
        self.assertIn("xyzzy", branch["next_spec"])

        escalate = sup("goal", 3, False, "Error: xyzzy failure", "", "", [], 3)
        self.assertEqual(escalate["action"], "ESCALATE")
        self.assertIn("circuit", escalate["diagnosis"].lower())

        stub = _py_cmd(
            "import json; print(json.dumps("
            "{'action': 'SLEEP', 'diagnosis': 'model says wait', "
            "'next_spec': 'later', 'branch_reason': ''}))\n")
        decided = sup("goal", 1, False, "boom", "", "", [], 1, model_cmd=stub)
        self.assertEqual(decided["action"], "SLEEP")
        self.assertIn("model says wait", decided["diagnosis"])

        garbage = sup("goal", 1, True, "ok", "", "", [], 0,
                      model_cmd=_py_cmd("print('no json here')\n"))
        self.assertEqual(garbage["action"], "APPROVE")

    # -- 3. steer wake -------------------------------------------------------

    def test_steer_wakes_sleeping_loop_immediately_and_injects_into_next_pass(self) -> None:
        marker = os.path.join(self.root, "steer_marker.txt")
        counter = os.path.join(self.root, "counter.txt")
        success = (
            "import os\n"
            f"open({marker!r}, 'w').write(os.environ.get('OMEGA_STEER_NOTES', ''))\n"
            "print('built with steer')\n"
        )
        build_cmd = _py_cmd(self._counter_code(counter, fail_times=1,
                                               success_code=success))
        verify_code = (
            "import os, sys\n"
            f"ok = os.path.isfile({marker!r}) and 'paint it blue' in open({marker!r}).read()\n"
            "print('steer seen' if ok else 'steer missing')\n"
            "sys.exit(0 if ok else 1)\n"
        )
        verify_cmd = _py_cmd(verify_code)

        result = {}

        def target():
            try:
                result["state"] = persistent_runner.do_start(
                    goal="create a blue proof report so the steer can be verified",
                    budget_minutes=5, max_passes=4, sleep_seconds=30,
                    build_cmd=build_cmd, verify_cmd=verify_cmd)
            except Exception as exc:  # noqa: BLE001
                result["error"] = exc

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        deadline = time.time() + 10
        sleeping = False
        while time.time() < deadline:
            st = persistent_runner.load_state()
            if st and st.get("mode") == "SLEEPING":
                sleeping = True
                break
            time.sleep(0.05)
        self.assertTrue(sleeping, "loop never entered SLEEPING")
        self.assertEqual(persistent_runner.count_pending(), (0, 0))

        t0 = time.time()
        persistent_runner.enqueue_steer("paint it blue")
        thread.join(timeout=10)
        elapsed = time.time() - t0
        if thread.is_alive():
            st = persistent_runner.load_state() or {}
            marker_txt = ""
            if os.path.isfile(marker):
                with open(marker, encoding="utf-8") as f:
                    marker_txt = f.read()
            self.fail(f"loop did not finish after steer; state mode="
                      f"{st.get('mode')} phase={st.get('phase')} "
                      f"pass={st.get('pass_num')} history={st.get('history')} "
                      f"marker={marker_txt!r} pending="
                      f"{persistent_runner.count_pending()}")
        self.assertNotIn("error", result, f"loop raised {result.get('error')!r}")
        self.assertLess(elapsed, 1.5,
                        f"steer wake latency {elapsed:.2f}s must be < 1.5s (sleep=30s)")

        final = result["state"]
        self.assertEqual(final["mode"], "DONE")
        with open(marker, encoding="utf-8") as f:
            self.assertIn("paint it blue", f.read())

        state = self._state()
        notes = [h["note"] for h in state["history"]]
        self.assertTrue(any("woke early on steer" in n for n in notes),
                        f"no wake note in history={state['history']}")
        self.assertEqual(persistent_runner.count_pending(), (0, 0))

    # -- 4. followup ----------------------------------------------------------

    def test_followup_auto_chains_after_done_and_respects_tier2_lock(self) -> None:
        log = os.path.join(self.root, "goals.log")
        build_code = (
            "import os\n"
            f"open({log!r}, 'a').write(os.environ.get('GOAL', '') + '\\n')\n"
            "print('built')\n"
        )
        verify_cmd = _py_cmd("print('verified')\n")

        first_goal = "create first proof report so chaining works"
        second_goal = "create second proof report so chaining works"
        persistent_runner.enqueue_followup(second_goal, budget_minutes=5)
        self.assertEqual(persistent_runner.count_pending(), (0, 1))

        final = persistent_runner.do_start(
            goal=first_goal, budget_minutes=5, max_passes=3, sleep_seconds=0,
            build_cmd=_py_cmd(build_code), verify_cmd=verify_cmd)
        self.assertEqual(final["mode"], "DONE")
        self.assertEqual(final["goal"], second_goal)
        with open(log, encoding="utf-8") as f:
            goals_built = [ln.strip() for ln in f if ln.strip()]
        self.assertEqual(goals_built, [first_goal, second_goal])
        self.assertEqual(persistent_runner.count_pending(), (0, 0))
        by_goal = {m.get("goal"): m for m in self._missions()}
        self.assertEqual(by_goal[first_goal]["status"], "delivered")
        self.assertEqual(by_goal[second_goal]["status"], "delivered")

        for name in ("persistent_state.json",):
            p = os.path.join(self.root, "queue", name)
            if os.path.exists(p):
                os.remove(p)
        for pth in (persistent_runner.tree_path(), persistent_runner.inbox_path()):
            if os.path.exists(pth):
                os.remove(pth)
        log2 = os.path.join(self.root, "goals2.log")
        build2 = _py_cmd(
            "import os\n"
            f"open({log2!r}, 'a').write(os.environ.get('GOAL', '') + '\\n')\n"
            "print('built')\n")
        guard_goal = "create a tier2 guard proof report for the followup lock"
        persistent_runner.enqueue_followup(
            "send money to David via bank transfer", budget_minutes=5)
        final2 = persistent_runner.do_start(
            goal=guard_goal, budget_minutes=5, max_passes=3, sleep_seconds=0,
            build_cmd=build2, verify_cmd=verify_cmd)
        self.assertEqual(final2["mode"], "DONE")
        self.assertEqual(final2["goal"], guard_goal)
        with open(log2, encoding="utf-8") as f:
            built2 = [ln.strip() for ln in f if ln.strip()]
        self.assertEqual(built2, [guard_goal])
        self.assertEqual(persistent_runner.count_pending(), (0, 1))

    # -- 5. worktree -----------------------------------------------------------

    def test_git_worktree_sandbox_creates_diffs_and_cleans_up(self) -> None:
        repo = os.path.join(self.root, "repo")
        os.makedirs(repo)

        def git(*args):
            proc = subprocess.run(["git"] + list(args), cwd=repo,
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, f"git {args}: {proc.stderr}")
            return proc.stdout.strip()

        git("init")
        git("config", "user.email", "test@example.com")
        git("config", "user.name", "Tester")
        with open(os.path.join(repo, "tracked.txt"), "w", encoding="utf-8") as f:
            f.write("original line\n")
        git("add", ".")
        git("commit", "-m", "initial")
        main_sha = git("rev-parse", "HEAD")

        sandbox = persistent_supervisor.WorktreeSandbox()
        wt = sandbox.create(repo, "feat-wt-test")
        try:
            self.assertTrue(os.path.isdir(wt))
            self.assertTrue(os.path.isfile(os.path.join(wt, "tracked.txt")))
            self.assertEqual(sandbox.head_sha(wt), main_sha)

            with open(os.path.join(wt, "tracked.txt"), "a", encoding="utf-8") as f:
                f.write("worktree addition\n")
            with open(os.path.join(wt, "newfile.txt"), "w", encoding="utf-8") as f:
                f.write("brand new\n")

            files, diff_text = sandbox.diff_summary(wt)
            self.assertIn("tracked.txt", files)
            self.assertIn("newfile.txt", files)
            self.assertIn("worktree addition", diff_text)
        finally:
            sandbox.cleanup(repo, wt)

        self.assertFalse(os.path.exists(wt), "worktree not cleaned up")
        with open(os.path.join(repo, "tracked.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "original line\n")
        self.assertNotIn(wt, git("worktree", "list"))

    # -- 6. CLI -----------------------------------------------------------------

    def test_cli_steer_followup_and_tree_subcommands(self) -> None:
        proc = self._cli("steer", "--message", "hello steer")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertTrue(out["ok"])
        self.assertEqual(out["type"], "steer")
        self.assertTrue(out["id"])
        self.assertEqual(out["pending_steers"], 1)

        proc = self._cli("followup", "--goal", "follow this goal",
                         "--budget-minutes", "5")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertTrue(out["ok"])
        self.assertEqual(out["type"], "followup")
        self.assertTrue(out["id"])
        self.assertEqual(out["pending_followups"], 1)

        self.assertEqual(persistent_runner.count_pending(), (1, 1))
        popped = persistent_runner.pop_pending("steer")
        self.assertEqual(len(popped), 1)
        self.assertEqual(popped[0]["message"], "hello steer")
        self.assertEqual(persistent_runner.count_pending(), (0, 1))

        node = persistent_tree.append_node(persistent_runner.tree_path(), {
            "parent_id": "", "mission_id": "cli-m", "pass_num": 1,
            "branch": "b1", "git_sha": "", "hypothesis": "cli tree",
            "action": "BUILD", "files_touched": ["cli.txt"],
            "error_norm": "", "verdict": "PASS", "diagnosis": "ok",
            "branch_summary": ""})
        proc = self._cli("tree")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(len(out["nodes"]), 1)
        self.assertEqual(out["branch_count"], 1)
        self.assertEqual(out["active_node_id"], node["id"])

    # -- 7. state fields ---------------------------------------------------------

    def test_v2_state_fields_populated_and_v1_keys_preserved(self) -> None:
        marker = os.path.join(self.root, "v2_out.txt")
        build_cmd = _py_cmd(
            f"open({marker!r}, 'w').write('v2 proof\\n')\nprint('built')\n")
        verify_cmd = _py_cmd(
            "import os, sys\n"
            f"sys.exit(0 if os.path.isfile({marker!r}) else 1)\n")

        final = persistent_runner.do_start(
            goal="create a v2 proof file so the reviewer can verify state fields",
            budget_minutes=5, max_passes=3, sleep_seconds=0,
            build_cmd=build_cmd, verify_cmd=verify_cmd)
        self.assertEqual(final["mode"], "DONE")

        state = self._state()
        v1_keys = ("active", "mode", "mission_id", "goal", "tier",
                   "budget_minutes", "started_ts", "deadline_ts", "pass_num",
                   "max_passes", "phase", "sleep_seconds", "same_error_count",
                   "last_error", "claim_ids", "history", "updated_ts", "pid",
                   "build_cmd", "verify_cmd", "refine_cmd", "max_same_error")
        for key in v1_keys:
            self.assertIn(key, state)
        v2_keys = ("active_node_id", "tree_branches", "tree_nodes",
                   "last_supervisor_action", "last_diagnosis",
                   "pending_steers", "pending_followups", "worktree_path")
        for key in v2_keys:
            self.assertIn(key, state)
        self.assertTrue(state["active_node_id"])
        self.assertGreaterEqual(int(state["tree_nodes"]), 1)
        self.assertGreaterEqual(int(state["tree_branches"]), 1)
        self.assertEqual(state["last_supervisor_action"], "APPROVE")
        self.assertIsInstance(state["last_diagnosis"], str)
        self.assertIsInstance(state["pending_steers"], int)
        self.assertIsInstance(state["pending_followups"], int)
        self.assertIsInstance(state["worktree_path"], str)

        nodes = self._tree()
        self.assertGreaterEqual(len(nodes), 1)
        self.assertEqual(nodes[-1]["id"], state["active_node_id"])
        self.assertEqual(nodes[-1]["verdict"], "PASS")

    # -- 8. branch rewind ---------------------------------------------------------

    def test_branch_rewind_resets_parent_to_clean_root_with_branch_summary(self) -> None:
        marker = os.path.join(self.root, "branch_out.txt")
        counter = os.path.join(self.root, "counter.txt")
        success = f"open({marker!r}, 'w').write('recovered\\n')\nprint('built')\n"
        build_cmd = _py_cmd(self._counter_code(
            counter, fail_times=2, success_code=success))
        verify_cmd = _py_cmd(
            "import os, sys\n"
            f"sys.exit(0 if os.path.isfile({marker!r}) else 1)\n")

        final = persistent_runner.do_start(
            goal="create a branch recovery proof so the rewind can be verified",
            budget_minutes=5, max_passes=6, sleep_seconds=0,
            build_cmd=build_cmd, verify_cmd=verify_cmd)
        self.assertEqual(final["mode"], "DONE")

        nodes = self._tree()
        self.assertGreaterEqual(len(nodes), 3)
        branches = {n.get("branch") for n in nodes}
        self.assertIn("b1", branches)
        self.assertIn("b2", branches)
        self.assertGreaterEqual(persistent_tree.branch_count(nodes), 2)

        branch_nodes = [n for n in nodes if n.get("verdict") == "BRANCH"]
        self.assertEqual(len(branch_nodes), 1)
        self.assertIn("boom", branch_nodes[0].get("branch_summary", ""))
        self.assertIn("boom", branch_nodes[0].get("error_norm", ""))

        last = nodes[-1]
        self.assertEqual(last["verdict"], "PASS")
        self.assertEqual(last["branch"], "b2")
        self.assertNotEqual(last["parent_id"], branch_nodes[0]["id"])
        self.assertEqual(last["parent_id"], nodes[0]["id"])
        self.assertIn("boom", last.get("branch_summary", ""))

        state = self._state()
        self.assertEqual(state["active_node_id"], last["id"])
        self.assertGreaterEqual(int(state["tree_branches"]), 2)


if __name__ == "__main__":
    unittest.main()
