"""OpenCode Persistent Mode: state CLI + deterministic idle-hook decision logic (via node)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "exocortex"))
import oc_persist  # noqa: E402

PLUGIN = os.path.expanduser("~/.config/opencode/plugins/omega-persist.js")

HARNESS = r"""
import { decide, autoArmFromPrompt } from "__PLUGIN__";
const now = 1000;
const ev = { sessionID: "s1", background: [] };
const ok = (rc, out) => () => ({ rc, out });
const base = { active: true, goal: "g", verify_cmd: "x", max_passes: 3, pass_num: 0, max_same_error: 3 };
const out = {
  inactive: decide({ ...base, active: false }, ev, now, ok(1, "")).action,
  other_session: decide({ ...base, session_id: "zzz" }, ev, now, ok(1, "")).action,
  subagent_wait: decide(base, { ...ev, background: [{ kind: "subagent", sessionID: "child-sub-1" }] }, now, ok(1, "")).action,
  verified: decide(base, ev, now, ok(0, "")),
  failing: decide(base, ev, now, ok(2, "boom 42")),
  deadline: decide({ ...base, deadline_ts: 5 }, ev, now, ok(1, "")),
  max_passes: decide({ ...base, pass_num: 3 }, ev, now, ok(1, "")),
  breaker: decide({ ...base, last_error_norm: "boom #", same_error_count: 2 }, ev, now, ok(2, "boom 77")),
  done_marker: decide({ ...base, done_marker: true }, ev, now, ok(1, "")),
  empty_out: decide(base, ev, now, ok(1, "")),
  arm_slash: autoArmFromPrompt("/persist fix the build and tests", "s9", now),
  arm_natural: autoArmFromPrompt("use persistent mode to finish everything", "s9", now),
  arm_stop: autoArmFromPrompt("stop persistent mode", "s9", now),
  arm_tier2: autoArmFromPrompt("/persist transfer money to my bank", "s9", now),
  arm_normal: autoArmFromPrompt("what is 2 + 2?", "s9", now),
  arm_tests_cwd: autoArmFromPrompt("/persist fix the build", "s9", now, "__TESTS_CWD__"),
  arm_pkg_cwd: autoArmFromPrompt("/persist fix the build", "s9", now, "__PKG_CWD__"),
};
console.log(JSON.stringify(out));
""".replace("__PLUGIN__", PLUGIN)


class TestOcPersistState(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.dir = tempfile.mkdtemp(prefix="oc_persist_", dir=base)
        self._old = os.environ.get("OMEGA_OC_PERSIST_STATE")
        os.environ["OMEGA_OC_PERSIST_STATE"] = os.path.join(self.dir, "state.json")

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("OMEGA_OC_PERSIST_STATE", None)
        else:
            os.environ["OMEGA_OC_PERSIST_STATE"] = self._old
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_start_arms_bounded_state(self) -> None:
        r = oc_persist.start("ship the thing", "true", max_passes=99, budget_minutes=5)
        self.assertTrue(r["ok"])
        self.assertTrue(r["active"])
        self.assertEqual(r["max_passes"], 25)  # hard cap
        self.assertAlmostEqual(r["deadline_ts"] - r["started_ts"], 300, delta=1)
        self.assertEqual(oc_persist.load()["goal"], "ship the thing")

    def test_empty_goal_refused(self) -> None:
        self.assertFalse(oc_persist.start("  ")["ok"])

    def test_tier2_money_goal_refused(self) -> None:
        r = oc_persist.start("transfer the funds to my bank wallet")
        self.assertFalse(r["ok"])
        self.assertIn("tier-2", r["error"])
        self.assertEqual(oc_persist.load(), {})

    def test_stop_and_done_markers(self) -> None:
        oc_persist.start("fix the parser")
        self.assertTrue(oc_persist.done("tests green")["done_marker"])
        self.assertTrue(oc_persist.load()["done_marker"])
        out = oc_persist.stop("manual")
        self.assertFalse(out["active"])
        self.assertEqual(oc_persist.load()["mode"], "STOPPED")

    def test_status_reports_hook_fire_counter(self) -> None:
        self.assertIn("idle_hook_fires", oc_persist.status())

    def test_cli_main_start_status(self) -> None:
        import contextlib
        import io

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(oc_persist.main(["start", "--goal", "g", "--verify", "true"]), 0)
            self.assertEqual(oc_persist.main(["status"]), 0)
            self.assertEqual(oc_persist.main(["start", "--goal", "wire money to my bank"]), 2)


class TestIdleDecision(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        assert shutil.which("node"), "node is required for the OpenCode persist plugin"
        assert os.path.isfile(PLUGIN), f"missing plugin: {PLUGIN} (run osync)"
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        cls.dir = tempfile.mkdtemp(prefix="oc_persist_js_", dir=base)
        tests_cwd = os.path.join(cls.dir, "pyproj")
        os.makedirs(os.path.join(tests_cwd, "tests"), exist_ok=True)
        pkg_cwd = os.path.join(cls.dir, "jsproj")
        os.makedirs(pkg_cwd, exist_ok=True)
        with open(os.path.join(pkg_cwd, "package.json"), "w", encoding="utf-8") as f:
            f.write('{"name":"x"}\n')
        path = os.path.join(cls.dir, "h.mjs")
        harness = HARNESS.replace("__TESTS_CWD__", tests_cwd).replace("__PKG_CWD__", pkg_cwd)
        with open(path, "w", encoding="utf-8") as f:
            f.write(harness)
        r = subprocess.run(["node", path], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        cls.out = json.loads(r.stdout)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_skips(self) -> None:
        self.assertEqual(self.out["inactive"], "skip")
        self.assertEqual(self.out["other_session"], "skip")
        self.assertEqual(self.out["subagent_wait"], "skip")

    def test_verified_finishes_done(self) -> None:
        self.assertEqual(self.out["verified"]["action"], "finish")
        self.assertEqual(self.out["verified"]["mode"], "DONE")

    def test_failure_continues_with_output(self) -> None:
        f = self.out["failing"]
        self.assertEqual(f["action"], "continue")
        self.assertEqual(f["pass"], 1)
        self.assertIn("boom 42", f["text"])
        self.assertIn("pass 1/3", f["text"])

    def test_hard_bounds_escalate(self) -> None:
        self.assertEqual(self.out["deadline"]["mode"], "ESCALATED")
        self.assertEqual(self.out["max_passes"]["mode"], "ESCALATED")
        self.assertEqual(self.out["breaker"]["mode"], "ESCALATED")
        self.assertIn("circuit breaker", self.out["breaker"]["note"])

    def test_done_marker_finishes(self) -> None:
        self.assertEqual(self.out["done_marker"]["mode"], "DONE")

    def test_empty_gate_output_is_explained(self) -> None:
        self.assertIn("gate printed nothing", self.out["empty_out"]["text"])

    def test_prompt_hook_auto_arms_disarms_and_locks_tier2(self) -> None:
        self.assertEqual(self.out["arm_slash"]["action"], "arm")
        self.assertEqual(self.out["arm_slash"]["state"]["session_id"], "s9")
        self.assertEqual(self.out["arm_natural"]["action"], "arm")
        self.assertEqual(self.out["arm_stop"]["action"], "stop")
        self.assertEqual(self.out["arm_tier2"]["action"], "refuse_tier2")
        self.assertEqual(self.out["arm_normal"]["action"], "none")

    def test_auto_arm_derives_verify_cmd_from_session_cwd(self) -> None:
        tests_arm = self.out["arm_tests_cwd"]
        self.assertEqual(tests_arm["action"], "arm")
        self.assertEqual(tests_arm["state"]["verify_cmd"], "python3 -m unittest discover -s tests -q")
        self.assertTrue(tests_arm["state"]["cwd"].endswith("pyproj"))
        pkg_arm = self.out["arm_pkg_cwd"]
        self.assertEqual(pkg_arm["action"], "arm")
        self.assertEqual(pkg_arm["state"]["verify_cmd"], "pnpm test")


if __name__ == "__main__":
    unittest.main()
