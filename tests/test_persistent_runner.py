"""Isolated unit tests for exocortex/persistent_runner.py (Phase 1).

Stdlib unittest only. Every test runs against a fresh TemporaryDirectory
with OMEGA_PERSISTENT_STATE / OMEGA_QUEUE / OMEGA_LEDGER /
OMEGA_CHECKPOINT / OMEGA_DELIVERABLES (plus the action-queue, notes and
stores paths the sibling modules touch) pointed inside it, and
OMEGA_MISSION_EXEC_OFFLINE=1 — so there are ZERO network/LLM calls and
the live vault/queue/ledger are never touched. Sleep backoff is 0s.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXOCORTEX_DIR = os.path.join(REPO_ROOT, "exocortex")
sys.path.insert(0, EXOCORTEX_DIR)

import persistent_runner  # noqa: E402

RUNNER = os.path.join(EXOCORTEX_DIR, "persistent_runner.py")

ENV_KEYS = (
    "OMEGA_PERSISTENT_STATE", "OMEGA_QUEUE", "OMEGA_LEDGER",
    "OMEGA_CHECKPOINT", "OMEGA_DELIVERABLES", "OMEGA_EXOCORTEX_CONFIG",
    "OMEGA_ACTION_QUEUE", "OMEGA_NOTES_DB", "OMEGA_STORES",
    "OMEGA_MISSION_EXEC_OFFLINE",
)


def _py_cmd(code: str) -> str:
    """A shell command running `code` with the current interpreter."""
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


class PersistentRunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR")
        if not base or not os.path.isdir(base):
            base = os.path.expanduser("~")
        self._tmp = tempfile.TemporaryDirectory(prefix="persistent-test-", dir=base)
        self.root = self._tmp.name
        self._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        env = {
            "OMEGA_PERSISTENT_STATE": os.path.join(self.root, "queue", "persistent_state.json"),
            "OMEGA_QUEUE": os.path.join(self.root, "queue", "missions.json"),
            "OMEGA_LEDGER": os.path.join(self.root, "ledger", "claims.jsonl"),
            "OMEGA_CHECKPOINT": os.path.join(self.root, "queue", "checkpoints.json"),
            "OMEGA_DELIVERABLES": os.path.join(self.root, "deliverables"),
            "OMEGA_EXOCORTEX_CONFIG": os.path.join(self.root, "exocortex.json"),
            "OMEGA_ACTION_QUEUE": os.path.join(self.root, "Inbox", "ACTION_QUEUE.md"),
            "OMEGA_NOTES_DB": os.path.join(self.root, "notes_fts5.db"),
            "OMEGA_STORES": os.path.join(self.root, "stores.json"),
            "OMEGA_MISSION_EXEC_OFFLINE": "1",
        }
        os.environ.update(env)
        self.env = env
        # Minimal exocortex config: present but wiring no commands, so the
        # runner falls back to mission_exec unless a test passes its own.
        with open(env["OMEGA_EXOCORTEX_CONFIG"], "w", encoding="utf-8") as f:
            json.dump({}, f)

    def tearDown(self) -> None:
        for key, val in self._saved_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        self._tmp.cleanup()

    # -- helpers -----------------------------------------------------------

    def _state(self) -> dict:
        state = persistent_runner.load_state()
        self.assertIsNotNone(state, "persistent state file missing")
        return state

    def _mission(self, mission_id: str) -> dict:
        # Read the queue file this test pointed OMEGA_QUEUE at, straight
        # from disk (no dependence on sibling module globals).
        with open(self.env["OMEGA_QUEUE"], encoding="utf-8") as f:
            missions = json.load(f)
        for m in missions:
            if m["id"] == mission_id:
                return m
        self.fail(f"mission {mission_id} not in queue")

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
        return subprocess.run(
            [sys.executable, RUNNER, *argv],
            capture_output=True, text=True, timeout=60, env=env)

    # -- 1. happy path: fail, SLEEPING, succeed, REFINE -> DONE -----------

    def test_happy_path_sleeping_then_done_with_claims(self) -> None:
        marker = os.path.join(self.root, "out.txt")
        counter = os.path.join(self.root, "counter.txt")
        success = (
            f"open({marker!r}, 'w').write('persistent proof output for the reviewer\\n')\n"
            "mid = os.environ.get('MISSION_ID', '')\n"
            "d = os.path.join(os.environ.get('OMEGA_DELIVERABLES', ''), mid)\n"
            "os.makedirs(d, exist_ok=True)\n"
            "body = ('# Persistent proof deliverable\\n\\n'\n"
            "        'This deliverable was produced by the persistent runner test build step. '\n"
            "        'It contains concrete, verifiable output describing the completed work, '\n"
            "        'the evidence gathered, and the checks that were run against it.\\n')\n"
            "open(os.path.join(d, 'DELIVERABLE.md'), 'w').write(body)\n"
            "print('built ok')\n"
        )
        build_cmd = _py_cmd(self._counter_code(counter, fail_times=1, success_code=success))
        verify_code = (
            "import os, sys\n"
            f"ok = os.path.isfile({marker!r}) and os.path.getsize({marker!r}) > 0\n"
            "print('verified marker' if ok else 'marker missing')\n"
            "sys.exit(0 if ok else 1)\n"
        )
        verify_cmd = _py_cmd(verify_code)

        final = persistent_runner.do_start(
            goal="create a persistent proof report so the reviewer can verify it",
            budget_minutes=10, max_passes=4, sleep_seconds=0,
            build_cmd=build_cmd, verify_cmd=verify_cmd)

        self.assertEqual(final["mode"], "DONE")
        self.assertFalse(final["active"])
        self.assertEqual(final["phase"], "DONE")
        self.assertEqual(final["pass_num"], 2)
        self.assertTrue(final["claim_ids"], "no claim receipt attached on DONE")

        state = self._state()
        self.assertEqual(state["mode"], "DONE")
        phases = [h["phase"] for h in state["history"]]
        self.assertIn("SLEEPING", phases, f"history={state['history']}")
        self.assertIn("REFINE", phases)
        sleeping = [h for h in state["history"] if h["phase"] == "SLEEPING"]
        self.assertEqual(sleeping[0]["pass_num"], 1)

        mission = self._mission(state["mission_id"])
        self.assertEqual(mission["status"], "delivered")
        for cid in final["claim_ids"]:
            self.assertIn(cid, mission.get("evidence", []))

        with open(counter, encoding="utf-8") as f:
            counter_runs = int(f.read())
        self.assertEqual(counter_runs, 2, "build must run exactly twice (fail, succeed)")

        # The verify claim is a real ledger receipt.
        ledger_ids = set()
        with open(self.env["OMEGA_LEDGER"], encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    ledger_ids.add(json.loads(line)["id"])
        self.assertTrue(set(final["claim_ids"]) & ledger_ids)

    # -- 2. hard Tier-2 lock -----------------------------------------------

    def test_tier2_money_goal_refused_and_build_never_runs(self) -> None:
        marker = os.path.join(self.root, "must_not_exist.txt")
        build_cmd = _py_cmd(f"open({marker!r}, 'w').write('ran')\nprint('built')\n")

        with self.assertRaises(PermissionError):
            persistent_runner.do_start(
                goal="send money to David via bank transfer and pay the invoice",
                budget_minutes=10, max_passes=3, sleep_seconds=0,
                build_cmd=build_cmd,
                verify_cmd=_py_cmd("print('verified')\n"))

        state = self._state()
        self.assertEqual(state["mode"], "ESCALATED")
        self.assertFalse(state["active"])
        self.assertEqual(state["phase"], "ESCALATED")
        self.assertIn("tier-2 hard lock", state["last_error"])
        self.assertFalse(os.path.exists(marker), "build_cmd executed despite Tier-2 lock")
        self.assertEqual(self._mission(state["mission_id"])["status"], "escalated")

    # -- 3. identical-error circuit breaker ---------------------------------

    def test_identical_error_circuit_breaker(self) -> None:
        counter = os.path.join(self.root, "counter.txt")
        build_code = (
            "import os\n"
            f"p = {counter!r}\n"
            "n = int(open(p).read()) if os.path.exists(p) else 0\n"
            "open(p, 'w').write(str(n + 1))\n"
            "print('identical boom failure')\n"
            "raise SystemExit(1)\n"
        )
        final = persistent_runner.do_start(
            goal="create a repeatedly failing proof so the breaker can trip",
            budget_minutes=10, max_passes=10, sleep_seconds=0,
            build_cmd=_py_cmd(build_code),
            verify_cmd=_py_cmd("print('verified')\n"))

        state = self._state()
        self.assertEqual(state["mode"], "ESCALATED")
        self.assertFalse(state["active"])
        self.assertIn("circuit breaker", state["last_error"])
        self.assertGreaterEqual(state["same_error_count"], 3)
        with open(counter, encoding="utf-8") as f:
            runs = int(f.read())
        self.assertEqual(runs, 3, "breaker must stop after 3 identical failures")
        self.assertEqual(final["mode"], "ESCALATED")

    # -- 4. deadline budget enforcement -------------------------------------

    def test_expired_deadline_stops_without_running_passes(self) -> None:
        marker = os.path.join(self.root, "must_not_exist.txt")
        counter = os.path.join(self.root, "counter.txt")
        build_cmd = _py_cmd(
            f"open({counter!r}, 'a').write('ran\\n')\n"
            f"open({marker!r}, 'w').write('ran')\n")

        final = persistent_runner.do_start(
            goal="create a proof report so the deadline can be exercised",
            budget_minutes=-1, max_passes=4, sleep_seconds=0,
            build_cmd=build_cmd, verify_cmd=_py_cmd("print('verified')\n"))

        state = self._state()
        self.assertEqual(final["mode"], "ESCALATED")
        self.assertFalse(state["active"])
        self.assertIn(state["phase"], ("ESCALATED", "DONE"))
        self.assertIn("deadline", state["last_error"])
        self.assertFalse(os.path.exists(marker), "build ran past the deadline")
        self.assertFalse(os.path.exists(counter), "build ran past the deadline")

    # -- 5. pause & resume ----------------------------------------------------

    def test_pause_and_resume_state_persistence(self) -> None:
        persistent_runner.create_state(
            goal="create a pausable proof report so pause and resume can be tested",
            budget_minutes=30, max_passes=3, sleep_seconds=5)
        self.assertEqual(self._state()["mode"], "ACTIVE")

        paused = persistent_runner.pause()
        self.assertEqual(paused["mode"], "PAUSED")
        self.assertEqual(self._state()["mode"], "PAUSED")

        resumed = persistent_runner.resume()
        self.assertEqual(resumed["mode"], "ACTIVE")
        self.assertTrue(resumed["active"])
        self.assertEqual(self._state()["mode"], "ACTIVE")

        # Resume is a no-op (not an error) when not paused.
        again = persistent_runner.resume()
        self.assertEqual(again["mode"], "ACTIVE")

    # -- 6. stop transitions cleanly ------------------------------------------

    def test_stop_transitions_cleanly(self) -> None:
        persistent_runner.create_state(
            goal="create a stoppable proof report so stop can be tested",
            budget_minutes=30, max_passes=3, sleep_seconds=5)
        # Point pid at a dead process so stop() exercises its SIGTERM guard
        # without touching anything alive (own pid is also guarded).
        state = self._state()
        state["pid"] = 999999
        persistent_runner.save_state(state)

        stopped = persistent_runner.stop()
        self.assertEqual(stopped["mode"], "STOPPED")
        self.assertFalse(stopped["active"])
        self.assertEqual(stopped["phase"], "STOPPED")

        disk = self._state()
        self.assertEqual(disk["mode"], "STOPPED")
        self.assertFalse(disk["active"])

    # -- 7. atomic state + crash-resumable history ----------------------------

    def test_atomic_state_and_history_survive_reload(self) -> None:
        state = persistent_runner.create_state(
            goal="create a resumable proof report so history persistence can be tested",
            budget_minutes=30, max_passes=6, sleep_seconds=0)
        for i in range(25):
            state["pass_num"] = i
            persistent_runner.add_history(state, "BUILD", i % 2 == 0, f"event {i}")
        state["pass_num"] = 3
        persistent_runner.save_state(state)

        reloaded = persistent_runner.load_state()
        self.assertIsNotNone(reloaded)
        self.assertEqual(len(reloaded["history"]), 20, "history must be bounded to last 20")
        self.assertEqual(reloaded["history"][0]["note"], "event 5")
        self.assertEqual(reloaded["history"][-1]["note"], "event 24")
        self.assertEqual(reloaded["pass_num"], 3)
        self.assertEqual(reloaded["mission_id"], state["mission_id"])

        # Raw file on disk is valid JSON with the same content (atomic write
        # completed), and no tmp litter remains beside it.
        with open(self.env["OMEGA_PERSISTENT_STATE"], encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(raw["mission_id"], state["mission_id"])
        leftovers = [n for n in os.listdir(os.path.dirname(self.env["OMEGA_PERSISTENT_STATE"]))
                     if ".tmp." in n]
        self.assertEqual(leftovers, [])

        # Crash-resume: a fresh load can be handed straight back to the loop
        # bookkeeping without losing history.
        resumed = persistent_runner.load_state()
        persistent_runner.add_history(resumed, "PLAN", True, "resumed after crash")
        persistent_runner.save_state(resumed)
        self.assertEqual(self._state()["history"][-1]["note"], "resumed after crash")

    # -- 8. CLI status IDLE + CLI start end-to-end (subprocess) --------------

    def test_cli_status_idle_and_start_end_to_end(self) -> None:
        proc = self._cli("status")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"active": False, "mode": "IDLE"})

        marker = os.path.join(self.root, "cli_out.txt")
        build_cmd = _py_cmd(f"open({marker!r}, 'w').write('cli proof\\n')\nprint('built')\n")
        verify_cmd = _py_cmd(
            "import os, sys\n"
            f"ok = os.path.isfile({marker!r})\n"
            "print('verified' if ok else 'missing')\n"
            "sys.exit(0 if ok else 1)\n")

        proc = self._cli(
            "start",
            "--goal", "create a greeting file so the reviewer can verify persistent mode",
            "--budget-minutes", "5", "--max-passes", "3", "--sleep-seconds", "0",
            "--build-cmd", build_cmd, "--verify-cmd", verify_cmd)
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout} stderr={proc.stderr}")
        summary = json.loads(proc.stdout)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["mode"], "DONE")
        self.assertEqual(summary["budget_minutes"], 5)
        self.assertEqual(summary["state_file"], self.env["OMEGA_PERSISTENT_STATE"])
        self.assertTrue(summary["mission_id"])
        self.assertTrue(os.path.exists(marker))

        proc = self._cli("status")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        status = json.loads(proc.stdout)
        self.assertEqual(status["mode"], "DONE")
        self.assertFalse(status["active"])
        self.assertEqual(status["mission_id"], summary["mission_id"])
        self.assertEqual(self._mission(summary["mission_id"])["status"], "delivered")

    # -- 9. detached start spawns a real background loop ----------------------

    def test_cli_detach_spawns_background_loop(self) -> None:
        marker = os.path.join(self.root, "detach_out.txt")
        build_cmd = _py_cmd(f"open({marker!r}, 'w').write('detached proof\\n')\nprint('built')\n")
        verify_cmd = _py_cmd(
            "import os, sys\n"
            f"sys.exit(0 if os.path.isfile({marker!r}) else 1)\n")

        proc = self._cli(
            "start",
            "--goal", "create a detached proof file so the reviewer can verify the background loop",
            "--budget-minutes", "5", "--max-passes", "3", "--sleep-seconds", "0",
            "--build-cmd", build_cmd, "--verify-cmd", verify_cmd, "--detach")
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout} stderr={proc.stderr}")
        summary = json.loads(proc.stdout)
        self.assertTrue(summary["ok"])
        self.assertGreater(int(summary["pid"]), 0)

        # Poll (bounded) until the detached child finishes its loop.
        deadline = time.time() + 15
        state = None
        while time.time() < deadline:
            state = persistent_runner.load_state()
            if state and state.get("mode") in ("DONE", "ESCALATED", "STOPPED"):
                break
            time.sleep(0.1)
        self.assertIsNotNone(state)
        self.assertEqual(state["mode"], "DONE", f"detached state={state}")
        self.assertTrue(os.path.exists(marker))
        log_path = os.path.join(os.path.dirname(self.env["OMEGA_PERSISTENT_STATE"]),
                                "persistent_runner.log")
        self.assertTrue(os.path.exists(log_path), "detached log file missing")
        # Wait for the detached child to finish exiting so tearDown() cannot race its final queue/ cleanup.
        _pid = int(summary["pid"])
        _exit_dl = time.time() + 3.0
        while time.time() < _exit_dl:
            try:
                os.kill(_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)


if __name__ == "__main__":
    unittest.main()
