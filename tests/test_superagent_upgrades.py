"""Tests for DeepSeek Super-Agent upgrades (auto-bg detach, watchdog, off/observe/auto policy)."""
from __future__ import annotations

import os
import sys
import time
import unittest
from tempfile import TemporaryDirectory

from omega_core import get_paths
from omega_core.bg_supervisor import run_auto_bg, stop_job, watchdog_check
from omega_core.superagent_policy import (
    evaluate_trigger,
    filter_events,
    is_ticket_still_valid,
    load_policy,
    read_observe_log,
    set_rule_mode,
)


class TestSuperagentPolicy(unittest.TestCase):
    def test_observe_auto_off_and_version_revocation(self) -> None:
        with TemporaryDirectory() as td:
            p = get_paths(td)
            pol = load_policy(p)
            self.assertEqual(pol["rules"]["repo_autofix"]["mode"], "observe")

            # Inferred trigger under observe logs would_accept without executing
            r1 = evaluate_trigger("repo_autofix", source="inferred", summary="ci failed", paths=p)
            self.assertEqual(r1["decision"], "would_accept")
            logs = read_observe_log(paths=p)
            self.assertEqual(len(logs), 1)
            self.assertEqual(logs[0]["summary"], "ci failed")

            # Explicit user request always executes
            r2 = evaluate_trigger("repo_autofix", source="explicit", summary="user asked", paths=p)
            self.assertEqual(r2["decision"], "execute")

            # Bots cannot make explicit requests
            r3 = evaluate_trigger("repo_autofix", source="explicit", is_bot=True, paths=p)
            self.assertEqual(r3["decision"], "deny")
            self.assertEqual(r3["reason"], "bot_not_allowed")

            # Flip to auto, verify versioned ticket validity, then revoke to off
            upd = set_rule_mode("repo_autofix", "auto", paths=p)
            r4 = evaluate_trigger("repo_autofix", source="inferred", paths=p)
            self.assertEqual(r4["decision"], "execute")
            self.assertTrue(is_ticket_still_valid("repo_autofix", upd["rule_version"], paths=p))

            set_rule_mode("repo_autofix", "off", paths=p)
            self.assertFalse(is_ticket_still_valid("repo_autofix", upd["rule_version"], paths=p))
            r5 = evaluate_trigger("repo_autofix", source="inferred", paths=p)
            self.assertEqual(r5["decision"], "deny")

    def test_code_first_event_filter(self) -> None:
        events = [
            {"text": "heartbeat ok"},
            {"text": "ping"},
            {"text": ""},
            {"text": "real bug in parser", "ignore": False},
            {"text": "dependabot bump", "ignore": False},
            {"text": "user asked for deploy"},
        ]
        passed, dropped = filter_events(events)
        self.assertEqual(dropped, 4)
        self.assertEqual(len(passed), 2)
        self.assertEqual(passed[0]["text"], "real bug in parser")


class TestAutoBgAndWatchdog(unittest.TestCase):
    def test_fast_command_completes_foreground(self) -> None:
        res = run_auto_bg("test_fast_fg", [sys.executable, "-c", "print('fast_ok')"], detach_after_sec=3.0)
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["returncode"], 0)
        self.assertIn("fast_ok", res["output"])

    def test_slow_command_auto_detaches_and_watchdog_detects(self) -> None:
        name = f"test_slow_bg_{os.getpid()}"
        res = run_auto_bg(name, [sys.executable, "-c", "import time; time.sleep(10)"], detach_after_sec=0.3)
        try:
            self.assertEqual(res["status"], "backgrounded")
            self.assertGreater(res["pid"], 0)
            time.sleep(0.2)
            wd = watchdog_check(stall_sec=0.1, auto_recover=False)
            stalled_names = [j["name"] for j in wd["stalled"]]
            self.assertIn(name, stalled_names)
        finally:
            stop_job(name, grace_sec=1.0)



class TestKeylessReplayHarness(unittest.TestCase):
    def test_record_and_replay_deterministic_zero_api(self) -> None:
        from omega_core.replay_harness import record_fixture, replay_fixture

        with TemporaryDirectory() as td:
            p = get_paths(td)
            fixture = os.path.join(td, "policy_replay.jsonl")
            turns = [
                {"rule": "repo_autofix", "source": "inferred", "summary": "lint"},
                {"rule": "repo_autofix", "source": "explicit", "summary": "user_go"},
                {"rule": "unknown_x", "source": "inferred", "summary": "noise"},
            ]

            def _handler(t: dict) -> dict:
                return evaluate_trigger(t["rule"], source=t["source"], summary=t["summary"], paths=p)

            rows = record_fixture(fixture, turns, _handler)
            self.assertEqual(len(rows), 3)
            rep = replay_fixture(fixture, _handler)
            self.assertTrue(rep["ok"], f"Replay mismatches: {rep['mismatches']}")
            self.assertEqual(rep["total"], 3)


if __name__ == "__main__":
    unittest.main()
