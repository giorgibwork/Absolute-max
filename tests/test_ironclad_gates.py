"""Ironclad gates: wiring audit, mutation gate, liveness, critic, chronology.

Metalayer contract (pytest/unittest):
- ``wiring_audit.scan_dead_null_calls`` catches a synthetic ``Foo = None;
  Foo()`` dead call, passes guarded calls, and is clean on the real repo.
- ``audit_producer_consumer_contracts`` reports zero broken contracts on
  the real repo (every critical artifact has a live producer + caller).
- ``mutation_gate.run_mutation_gate`` kills synthetic mutants in an
  isolated ``$TMPDIR`` farm (100% kill rate) without touching disk source.
- ``check_state_machine_liveness`` proves DONE + bounded ESCALATED for both
  ``plan_build_loop`` and ``omega-persist.js``.
- ``plan_build_loop(critic=True, critic_fn=...)`` attaches ``critic_report``;
  with ``critic=False`` (default) no report appears and nothing changes.
- ``session_monitor`` harvest never regresses ``last_passed`` when an older
  log is replayed after a newer peak, and transcript order decides within
  a single file.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _tmpdir() -> str:
    return os.environ.get("TMPDIR") or tempfile.gettempdir()


class WiringAuditTests(unittest.TestCase):
    def test_dead_null_call_caught_and_guarded_call_passes(self) -> None:
        from omega_core.wiring_audit import scan_dead_null_calls

        with tempfile.TemporaryDirectory(prefix="omega_wire_bad_", dir=_tmpdir()) as td:
            core = Path(td) / "omega_core"
            core.mkdir()
            (core / "bad.py").write_text(
                "Foo = None\n\n\ndef run_thing():\n    return Foo()\n",
                encoding="utf-8",
            )
            (core / "guarded.py").write_text(
                "Bar = None\n\n\ndef run_other():\n    if Bar is not None:\n        return Bar()\n    return None\n",
                encoding="utf-8",
            )
            hits = scan_dead_null_calls(td)
        bad_hits = [h for h in hits if h["symbol"] == "Foo" and h["kind"] == "dead_null_call"]
        self.assertTrue(bad_hits, f"synthetic Foo=None; Foo() not caught: {hits}")
        self.assertEqual(bad_hits[0]["severity"], "error")
        self.assertFalse(
            [h for h in hits if h["symbol"] == "Bar"],
            f"guarded Bar() call must not be flagged: {hits}",
        )

    def test_real_repo_scan_clean(self) -> None:
        from omega_core.wiring_audit import scan_dead_null_calls

        hits = scan_dead_null_calls(str(REPO))
        self.assertEqual(hits, [], f"real repo must scan clean, first hits: {hits[:5]}")

    def test_producer_consumer_contracts_real_repo(self) -> None:
        from omega_core.wiring_audit import audit_producer_consumer_contracts

        broken = audit_producer_consumer_contracts(str(REPO))
        self.assertEqual(broken, [], f"broken producer/consumer contracts: {broken}")

    def test_audit_wiring_ok(self) -> None:
        from omega_core.wiring_audit import audit_wiring

        res = audit_wiring(str(REPO))
        self.assertTrue(res["ok"], f"audit_wiring not ok: dead={res['dead_null_calls'][:3]} broken={res['broken_contracts']}")
        self.assertGreaterEqual(res["files_scanned"], 50)


class MutationGateTests(unittest.TestCase):
    def test_generate_line_mutants_kinds(self) -> None:
        from omega_core.mutation_gate import generate_line_mutants

        src = (
            "import os\n"
            "\n"
            "def gate(n):\n"
            "    if os.environ.get('X', '1') == '1':\n"
            "        return True\n"
            "    return n <= 3\n"
        )
        mutants = generate_line_mutants(src, None, max_mutants=8)
        kinds = {m["kind"] for m in mutants}
        self.assertIn("env_default_flip", kinds)
        self.assertIn("bool_flip", kinds)
        self.assertIn("boundary_flip", kinds)
        self.assertGreaterEqual(len(mutants), 3)
        for m in mutants:
            self.assertNotEqual(m["before"], m["after"])
            self.assertIn(m["after"].strip().split("#")[0].strip()[:12], m["mutated_source"])

    def test_run_mutation_gate_kills_and_preserves_source(self) -> None:
        from omega_core.mutation_gate import run_mutation_gate

        proj = Path(tempfile.mkdtemp(prefix="omega_mut_proj_", dir=_tmpdir()))
        self.addCleanup(lambda: __import__("shutil").rmtree(proj, ignore_errors=True))
        target = proj / "calc.py"
        target.write_text(
            "def is_ready(n):\n    return n <= 3\n\n\ndef flag():\n    return True\n",
            encoding="utf-8",
        )
        (proj / "test_calc.py").write_text(
            "import unittest\n"
            "from calc import flag, is_ready\n"
            "\n"
            "class CalcTests(unittest.TestCase):\n"
            "    def test_ready_boundary(self):\n"
            "        self.assertTrue(is_ready(2))\n"
            "        self.assertFalse(is_ready(9))\n"
            "    def test_flag(self):\n"
            "        self.assertTrue(flag())\n"
            "\n"
            "if __name__ == '__main__':\n"
            "    unittest.main()\n",
            encoding="utf-8",
        )
        before = hashlib.sha256(target.read_bytes()).hexdigest()
        res = run_mutation_gate(
            str(target),
            f"{sys.executable} -m unittest test_calc -v",
            max_mutants=4,
            timeout_s=30,
            cwd=str(proj),
        )
        after = hashlib.sha256(target.read_bytes()).hexdigest()
        self.assertEqual(before, after, "mutation gate must never modify the real source file")
        self.assertGreaterEqual(res["total"], 1, f"no mutants generated: {res}")
        self.assertEqual(res["survived"], 0, f"surviving mutants (blind suite): {res['survivors']}")
        self.assertTrue(res["ok"], f"mutation gate not ok: {res}")
        self.assertEqual(res["kill_rate_pct"], 100.0)
        leftovers = list(Path(_tmpdir()).glob(f"omega_mut_mut_*_{os.getpid()}"))
        self.assertEqual(leftovers, [], f"mutation scratch farms leaked: {leftovers[:3]}")

    def test_docstring_and_comment_lines_produce_zero_mutants(self) -> None:
        from omega_core.mutation_gate import generate_line_mutants

        src = (
            '"""<conv_id> return True x <= 3"""\n'
            "# return True x <= 3\n"
            "def f():\n"
            '    """<conv_id>"""\n'
            "    return 42\n"
        )
        self.assertEqual(generate_line_mutants(src, None, max_mutants=8), [])
        # Even when the caller explicitly targets the docstring/comment lines.
        self.assertEqual(generate_line_mutants(src, {1, 2, 4}, max_mutants=8), [])

    def test_multiline_is_anchor_produces_compilable_mutant(self) -> None:
        from omega_core.mutation_gate import generate_line_mutants

        src = (
            "def check(a, b):\n"
            "    is_anchor = (\n"
            "        a\n"
            "        or b\n"
            "    )\n"
            "    return is_anchor\n"
        )
        mutants = generate_line_mutants(src, None, max_mutants=8)
        anchor_mutants = [m for m in mutants if m["kind"] == "is_anchor_flip"]
        self.assertTrue(anchor_mutants, f"no is_anchor mutant generated: {mutants}")
        for m in mutants:
            compile(m["mutated_source"], "<mutant>", "exec")
        for m in anchor_mutants:
            self.assertIn("is_anchor = False", m["mutated_source"])
            self.assertIn("is_anchor", m["before"])
            self.assertIn("or b", m["before"])
            self.assertNotIn("or b", m["mutated_source"])

    def test_run_mutation_gate_leaves_pycache_untouched(self) -> None:
        import time

        from omega_core.mutation_gate import run_mutation_gate

        proj = Path(tempfile.mkdtemp(prefix="omega_mut_cache_", dir=_tmpdir()))
        self.addCleanup(lambda: __import__("shutil").rmtree(proj, ignore_errors=True))
        target = proj / "calc.py"
        target.write_text(
            "def is_ready(n):\n    return n <= 3\n\n\ndef flag():\n    return True\n",
            encoding="utf-8",
        )
        (proj / "test_calc.py").write_text(
            "import unittest\n"
            "from calc import flag, is_ready\n"
            "\n"
            "class CalcTests(unittest.TestCase):\n"
            "    def test_ready_boundary(self):\n"
            "        self.assertTrue(is_ready(2))\n"
            "        self.assertFalse(is_ready(9))\n"
            "    def test_flag(self):\n"
            "        self.assertTrue(flag())\n"
            "\n"
            "if __name__ == '__main__':\n"
            "    unittest.main()\n",
            encoding="utf-8",
        )
        cache = proj / "__pycache__"
        cache.mkdir()
        sentinel = cache / "sentinel.txt"
        sentinel.write_text("keep me\n", encoding="utf-8")
        old = time.time() - 3600
        os.utime(sentinel, (old, old))

        def _snapshot() -> dict:
            return {
                str(p.relative_to(proj)): (
                    p.stat().st_mtime_ns,
                    hashlib.sha256(p.read_bytes()).hexdigest(),
                )
                for p in sorted(cache.rglob("*"))
                if p.is_file()
            }

        before = _snapshot()
        res = run_mutation_gate(
            str(target),
            f"{sys.executable} -m unittest test_calc -v",
            max_mutants=2,
            timeout_s=30,
            cwd=str(proj),
        )
        after = _snapshot()
        self.assertGreaterEqual(res["total"], 1, f"no mutants generated: {res}")
        self.assertEqual(before, after, "__pycache__ inside target project was created or modified")
        self.assertEqual(list(proj.rglob("*.pyc")), [], "mutation gate wrote bytecode into target project")


class StateMachineLivenessTests(unittest.TestCase):
    def test_both_machines_live_and_bounded(self) -> None:
        from omega_core.mutation_gate import check_state_machine_liveness

        res = check_state_machine_liveness()
        self.assertTrue(res["ok"], f"liveness failed: {json.dumps(res, default=str)[:800]}")
        machines = res["machines"]
        self.assertTrue(machines["plan_build_loop"]["ok"], machines["plan_build_loop"])
        self.assertEqual(machines["plan_build_loop"]["done_status"], "DONE")
        self.assertEqual(machines["plan_build_loop"]["escalated_status"], "NEEDS_ARCHITECT_REVIEW")
        self.assertTrue(machines["omega_persist_js"]["ok"], machines["omega_persist_js"])
        self.assertTrue(machines["omega_persist_js"]["verify_cmd_nonempty"], machines["omega_persist_js"])
        self.assertEqual(machines["omega_persist_js"]["done_mode"], "DONE")
        self.assertEqual(machines["omega_persist_js"]["esc_mode"], "ESCALATED")


class CriticGateTests(unittest.TestCase):
    def _plan_and_fakes(self, td: str):
        from omega_core.plan_build_loop import BuildPlan

        base = Path(td)
        plan = BuildPlan(
            goal="critic gate probe",
            target_files=["demo.py"],
            spec="Create demo.py containing VALUE = 42.",
            verify_cmd="probe-verify",
        )

        def coder_fn(spec_text: str, model: str) -> dict:
            (base / "demo.py").write_text("VALUE = 42\n", encoding="utf-8")
            return {"ok": True, "model": model}

        def verify_fn(cmd: str, timeout: int) -> tuple[int, str]:
            return 0, "ok: VALUE = 42"

        return plan, coder_fn, verify_fn

    def test_critic_true_attaches_report(self) -> None:
        from omega_core.plan_build_loop import execute_plan_build_loop

        with tempfile.TemporaryDirectory(prefix="omega_critic_", dir=_tmpdir()) as td:
            plan, coder_fn, verify_fn = self._plan_and_fakes(td)

            def critic_fn(p, r) -> dict:
                return {"verdict": "PASS", "summary": "wired and verified", "model": "test-critic", "ok": True}

            res = execute_plan_build_loop(
                plan, cwd=td, coder_fn=coder_fn, verify_fn=verify_fn,
                critic=True, critic_fn=critic_fn,
            )
        self.assertTrue(res["ok"], res)
        self.assertIn("critic_report", res)
        self.assertEqual(res["critic_report"]["verdict"], "PASS")
        self.assertEqual(res["critic_report"]["model"], "test-critic")
        self.assertTrue(res["critic_report"]["ok"])

    def test_critic_false_is_inert(self) -> None:
        from omega_core.plan_build_loop import execute_plan_build_loop

        with tempfile.TemporaryDirectory(prefix="omega_critic_off_", dir=_tmpdir()) as td:
            plan, coder_fn, verify_fn = self._plan_and_fakes(td)
            res = execute_plan_build_loop(
                plan, cwd=td, coder_fn=coder_fn, verify_fn=verify_fn, critic=False,
            )
        self.assertTrue(res["ok"], res)
        self.assertNotIn("critic_report", res)


class SessionMonitorChronologyTests(unittest.TestCase):
    """Stale-log replay must never regress a newer completed peak."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        from tests._isolation import IsolatedOmegaTest

        IsolatedOmegaTest.setUpClass()
        cls._iso = IsolatedOmegaTest

    @classmethod
    def tearDownClass(cls) -> None:
        cls._iso.tearDownClass()
        super().tearDownClass()

    def _write_transcript(self, td: str, name: str, runs: list[int]) -> str:
        path = Path(td) / name
        lines = []
        for passed in runs:
            lines.append(json.dumps({
                "cmd": "python3 -m unittest discover -s tests",
                "output": f"Ran {passed} tests in 1.0s\n\nOK\n",
                "ok": True,
            }))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return str(path)

    def test_older_log_does_not_regress_newer_peak(self) -> None:
        import time

        from omega_core import get_paths
        from omega_core.session_monitor import (
            harvest_transcript_test_runs,
            load_monitor_state,
            record_test_run,
        )

        paths = get_paths()
        conv = "ironclad_chrono_old"
        entry = record_test_run(
            conv,
            "python3 -m unittest discover -s tests",
            "Ran 563 tests in 1.0s\n\nOK\n",
            ok=True,
            paths=paths,
        )
        self.assertIsNotNone(entry)
        self.assertEqual(entry["last_passed"], 563)
        with tempfile.TemporaryDirectory(prefix="omega_chrono_", dir=_tmpdir()) as td:
            stale = self._write_transcript(td, "stale_task.jsonl", [550])
            old = time.time() - 3600
            os.utime(stale, (old, old))
            harvest_transcript_test_runs(conv, stale, paths=paths)
            peak = load_monitor_state(conv, paths)["test_peaks"]["discover"]
            self.assertEqual(peak["last_passed"], 563, f"stale 550 run regressed the peak: {peak}")
            self.assertEqual(peak["peak_passed"], 563)
            # A genuinely newer run (future mtime, larger count) DOES advance last_*.
            fresh = self._write_transcript(td, "fresh_task.jsonl", [570])
            future = time.time() + 3600
            os.utime(fresh, (future, future))
            harvest_transcript_test_runs(conv, fresh, paths=paths)
            peak2 = load_monitor_state(conv, paths)["test_peaks"]["discover"]
            self.assertEqual(peak2["last_passed"], 570, f"newer run must advance last_passed: {peak2}")

    def test_transcript_order_decides_within_one_file(self) -> None:
        from omega_core import get_paths
        from omega_core.session_monitor import harvest_transcript_test_runs, load_monitor_state

        paths = get_paths()
        conv = "ironclad_chrono_order"
        with tempfile.TemporaryDirectory(prefix="omega_chrono2_", dir=_tmpdir()) as td:
            both = self._write_transcript(td, "both.jsonl", [550, 563])
            harvest_transcript_test_runs(conv, both, paths=paths)
            peak = load_monitor_state(conv, paths)["test_peaks"]["discover"]
        self.assertEqual(peak["last_passed"], 563, f"later transcript line must win: {peak}")
        self.assertEqual(peak["peak_passed"], 563)


if __name__ == "__main__":
    unittest.main()
