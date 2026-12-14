"""TDD repair suite — self-improvement loop, run 2026-12-14.

Three live defects found by the loop audit, all $0, all minimal-code, all ranked
by measured effect size (a red proof gate blocks every future run):

  1. one_shot_gate.py reported 5/12: its probes still targeted architecture
     deleted by 6c2cdcd (slim CLI: `omega chat-recall`, `omega recall`,
     `omega suite`) and 6469a35 (archived `omega_core.reasoning_gate`,
     archived `frame_watch` import in power_tools doctor). The acceptance gate
     must prove the LIVE subsystems instead.
  2. `omega mem` was 5/5 dead (AttributeError on every subcommand) since the
     Dec-10 core rebuild: cli.py calls a KnowledgeFabric API that no longer
     exists (add/search/grep/render_context -> add_memory/search_memory/
     grep_history/compile_context/revoke_memory).
  3. KV-cache prefix protection: record the compiled session-prefix SHA-256 so
     cross-run byte-stability (the 2026 research falsifier) is auditable.

Fails-first on the broken tree; green only after the repair lands.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# PICK 2: `omega mem` CLI repair (live API mapping)
# ---------------------------------------------------------------------------
class MemCliIsolatedTests(unittest.TestCase):
    """Full CLI roundtrip inside an isolated OMEGA_HOME (never live vault)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import tempfile

        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        cls._iso = tempfile.mkdtemp(prefix="omega_memcli_", dir=base)
        for sub in ("state", "memory", "omega", "uploads"):
            os.makedirs(os.path.join(cls._iso, sub), exist_ok=True)
        cls._orig = os.environ.get("OMEGA_HOME")
        os.environ["OMEGA_HOME"] = cls._iso

    @classmethod
    def tearDownClass(cls):
        if cls._orig is None:
            os.environ.pop("OMEGA_HOME", None)
        else:
            os.environ["OMEGA_HOME"] = cls._orig
        import shutil

        shutil.rmtree(cls._iso, ignore_errors=True)
        super().tearDownClass()

    def _cli(self, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "omega_core.cli", "mem", *argv],
            capture_output=True, text=True, timeout=60, cwd=REPO,
            env={**os.environ, "OMEGA_HOME": self._iso},
        )

    def test_add_search_roundtrip(self) -> None:
        r = self._cli("add", "probe/mem-cli-20261214", "probe text vermeer pipeline validation")
        self.assertEqual(r.returncode, 0, f"add failed: {r.stderr[-400:]}")
        payload = json.loads(r.stdout)
        self.assertEqual(payload.get("status"), "COMMITTED", payload)
        s = self._cli("search", "vermeer")
        self.assertEqual(s.returncode, 0, f"search failed: {s.stderr[-400:]}")
        hits = json.loads(s.stdout)["hits"]
        self.assertTrue(any(h.get("key") == "probe/mem-cli-20261214" for h in hits), f"probe key not recalled: {hits}")

    def test_grep_returns_hits(self) -> None:
        self._cli("add", "probe/mem-grep-20261214", "grep probe text armwrestling")
        g = self._cli("grep", "armwrestling")
        self.assertEqual(g.returncode, 0, f"grep failed: {g.stderr[-400:]}")
        hits = json.loads(g.stdout)["hits"]
        self.assertTrue(hits, f"grep returned no hits: {g.stdout[:300]}")

    def test_context_returns_compiled_text(self) -> None:
        self._cli("add", "probe/mem-ctx-20261214", "context probe marker bloxflip")
        c = self._cli("context", "general")
        self.assertEqual(c.returncode, 0, f"context failed: {c.stderr[-400:]}")
        self.assertIn("probe", c.stdout.lower(), f"compiled context missing probe text: {c.stdout[:300]}")

    def test_revoke_marks_revoked(self) -> None:
        self._cli("add", "probe/mem-revoke-20261214", "revoke probe text")
        v = self._cli("revoke", "probe/mem-revoke-20261214", "--reason", "loop_probe")
        self.assertEqual(v.returncode, 0, f"revoke failed: {v.stderr[-400:]}")
        payload = json.loads(v.stdout)
        self.assertEqual(payload.get("status"), "REVOKED", payload)
        self.assertTrue(payload.get("ok"), payload)
        # Revoked keys must drop out of default recall (state check, not rowcount —
        # sqlite3 rowcount is unreliable after commit).
        s = self._cli("search", "revoke probe text")
        self.assertFalse(any(h.get("key") == "probe/mem-revoke-20261214" for h in json.loads(s.stdout)["hits"]),
                         "revoked key still recalled")

    def test_cmd_mem_has_no_dead_api_calls(self) -> None:
        src = (REPO / "omega_core" / "cli.py").read_text(encoding="utf-8")
        for dead in ("kf.add(", "kf.search(", "kf.grep(", "kf.render_context("):
            self.assertNotIn(dead, src, f"cmd_mem still calls dead API: {dead}")


# ---------------------------------------------------------------------------
# PICK 1: one_shot_gate 12/12 against the live architecture
# ---------------------------------------------------------------------------
class GateLiveChecks(unittest.TestCase):
    """Every gate check function must pass against the LIVE subsystems."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._had = os.environ.pop("OMEGA_HOME", None)
        # Warm the live daemon first: SQLite lock contention during daemon boot
        # makes probes flake (compile_context -> "{}"), which is environment, not code.
        subprocess.run(["omega", "prewarm"], capture_output=True, timeout=60)

    @classmethod
    def tearDownClass(cls):
        if cls._had is not None:
            os.environ["OMEGA_HOME"] = cls._had
        super().tearDownClass()

    @staticmethod
    def _load_gate():
        import importlib.util

        spec = importlib.util.spec_from_file_location("one_shot_gate_under_test", REPO / "tools" / "one_shot_gate.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_gate_check_functions_all_green(self) -> None:
        """All LIVE gate checks must pass. _check_tests is excluded here on purpose:
        it reruns this suite (recursion) — the outer parallel runner IS that exact
        proof, and the daily loop's PROVE step runs the full gate --fresh end-to-end."""
        gate = self._load_gate()
        results: dict = {}
        for fn in gate.CHECK_FUNCS:
            if fn is gate._check_tests:
                continue
            results.update(fn())
        failed = [k for k, v in results.items() if not v]
        self.assertEqual(failed, [], f"gate checks red: {failed}")
        self.assertGreaterEqual(len(results), 11, f"gate lost checks: {sorted(results)}")

    def test_gate_source_targets_live_architecture(self) -> None:
        src = (REPO / "tools" / "one_shot_gate.py").read_text(encoding="utf-8")
        # Dead INVOCATIONS (comments explaining the archive are allowed).
        for dead in ('"chat-recall"', '"recall"', '"suite"', "from omega_core.reasoning_gate import"):
            self.assertNotIn(dead, src, f"gate still probes deleted architecture: {dead}")

    def test_recall_probe_term_hits_chat_and_vault(self) -> None:
        from omega_core.power_tools import unified_recall

        r = unified_recall("impulse vermeer")
        self.assertTrue(r["ok"])
        self.assertGreater(r["sources_hit"].get("vault", 0), 0, "chat-archive (chats_fts) recall empty")
        self.assertGreater(r["sources_hit"].get("memory", 0), 0, "vault memory (memories_fts) recall empty")

    def test_cognitive_kernel_blocks_confirmation_waste(self) -> None:
        from omega_core.cognitive_kernel import audit_draft_cognition

        draft = (
            "I audited the repo and found three failing checks. Do you want me to apply these fixes now? "
            "Say go and I will apply them immediately and verify everything end to end with fresh evidence."
        )
        r = audit_draft_cognition("fix all this", draft)
        self.assertEqual(r["verdict"], "REVISE")
        self.assertIn("CONFIRMATION_WASTE", [d["code"] for d in r["defects"]])

    def test_exocortex_selftest_full_pass(self) -> None:
        r = subprocess.run([sys.executable, "-I", "exocortex/selftest.py"], capture_output=True, text=True, timeout=120, cwd=REPO)
        self.assertEqual(r.returncode, 0, r.stderr[-400:])
        self.assertIn("SUMMARY: 44/44 checks passed", r.stdout)

    def test_daemon_socket_live(self) -> None:
        from omega_core.daemon import daemon_status

        st = daemon_status()
        self.assertTrue(st.get("running"), f"omegactld dead: {st}")

    def test_doctor_reports_live_frame_watch(self) -> None:
        """power_tools must load the archived watcher and report/auto-heal it."""
        from omega_core.power_tools import omega_doctor

        st = omega_doctor()
        fw = (st.get("checks") or {}).get("frame_watch") or {}
        self.assertTrue(fw.get("running"), f"frame_watch not live: {fw}")

    def test_power_tools_no_dead_frame_watch_import(self) -> None:
        src = (REPO / "omega_core" / "power_tools.py").read_text(encoding="utf-8")
        self.assertNotIn("from . import frame_watch as _fw", src, "power_tools still uses the dead in-package frame_watch import")


# ---------------------------------------------------------------------------
# PICK 3: KV-cache prefix drift ledger (research falsifier: hash the prefix)
# ---------------------------------------------------------------------------
class SessionPrefixAuditTests(unittest.TestCase):
    """The compiled session prefix must be byte-stable across runs, and the
    drift ledger must record each compiled prefix's SHA-256 so any mutation
    (timestamps, tool lists, memory recall order) becomes detectable."""

    def _session_start_module(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("session_start_under_test", REPO / "adapters" / "antigem" / "session_start.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_same_prefix_hashes_identically(self) -> None:
        # Isolated ledger path: never write test entries into the live audit trail.
        mod = self._session_start_module()
        import tempfile

        mod._PREFIX_AUDIT_PATH = os.path.join(tempfile.mkdtemp(prefix="omega_prefixunit_", dir=os.environ.get("TMPDIR")), "ledger.json")
        e1 = mod.record_prefix_audit("alpha prefix block")
        e2 = mod.record_prefix_audit("alpha prefix block")
        e3 = mod.record_prefix_audit("mutated prefix block")
        self.assertEqual(e1["sha256"], e2["sha256"], "identical prefix must hash identically")
        self.assertNotEqual(e1["sha256"], e3["sha256"], "mutated prefix must hash differently")
        self.assertEqual(e1["len"], len("alpha prefix block"))

    def test_live_verbose_prefix_is_byte_stable_and_recorded(self) -> None:
        # Live HOME + live daemon required: an isolated OMEGA_HOME compiles an EMPTY
        # prefix (fresh vault), which proves nothing. Run against the real system.
        os.environ.pop("OMEGA_HOME", None)
        subprocess.run(["omega", "daemon", "status"], capture_output=True, timeout=60)  # self-healing warm path
        mod = self._session_start_module()
        ledger = mod._PREFIX_AUDIT_PATH
        before = 0
        if os.path.isfile(ledger):
            with open(ledger, encoding="utf-8") as f:
                before = len(json.load(f)["entries"])
        env = {**os.environ, "OMEGA_VERBOSE_SESSION": "1"}
        texts = []
        for _ in range(2):
            r = subprocess.run([sys.executable, "adapters/antigem/session_start.py"], input="{}",
                               capture_output=True, text=True, timeout=60, cwd=REPO, env=env)
            self.assertEqual(r.returncode, 0, r.stderr[-300:])
            payload = json.loads(r.stdout)
            texts.append(((payload.get("injectSteps") or [{}])[0].get("systemMessage") or {}).get("systemMessage") or "")
        self.assertTrue(texts[0] and texts[0] == texts[1], "verbose prefix not byte-stable across runs")
        self.assertTrue(os.path.isfile(ledger), "prefix audit ledger not written")
        with open(ledger, encoding="utf-8") as f:
            entries = json.load(f)["entries"]
        # The ledger is capped at 50 and other sessions append concurrently: verify the
        # runs were RECORDED (count grew unless capped) and hashes match, not an exact count.
        if before < 50:
            self.assertGreaterEqual(len(entries), before + 2, "ledger missing run entries")
        self.assertEqual(entries[-1]["sha256"], entries[-2]["sha256"], "ledger hashes diverged for identical prefixes")


if __name__ == "__main__":
    unittest.main()