"""End-to-end compounding ascension audit for the 12 OS organs (a-l).

Every test is hermetic: a TemporaryDirectory holds all state, and all
OMEGA_* storage roots are redirected into it. Nothing touches /sdcard or
the user's live ~/.antigem state.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXO = os.path.join(REPO, "exocortex")
if EXO not in sys.path:
    sys.path.insert(0, EXO)

import oc_persist  # noqa: E402

_ENV_KEYS = (
    "OMEGA_HOME",
    "OMEGA_SHARED_ROOT",
    "OMEGA_OC_PERSIST_STATE",
    "OMEGA_PERSIST_SHARED_STATE",
    "OMEGA_STORES",
    "OMEGA_NOTES_DB",
    "OMEGA_OFFLINE",
)


class IsolatedCase(unittest.TestCase):
    def setUp(self) -> None:
        self._saved_env = {k: os.environ.get(k) for k in _ENV_KEYS}
        tmp_kwargs = {}
        base_tmp = os.environ.get("TMPDIR")
        if base_tmp and os.path.isdir(base_tmp):
            tmp_kwargs["dir"] = base_tmp
        self._tmp = tempfile.TemporaryDirectory(prefix="omega_asc_", **tmp_kwargs)
        self.root = Path(self._tmp.name)
        self.home = self.root / "omega_home"
        self.shared = self.root / "shared"
        self.state_file = self.root / "state" / "opencode_persist.json"
        self.shared_state = self.shared / "queue" / "persistent_state.json"
        self.stores = self.root / "stores.json"
        self.notes = self.root / "notes.db"
        for d in (self.home, self.shared, self.state_file.parent):
            d.mkdir(parents=True, exist_ok=True)
        os.environ["OMEGA_HOME"] = str(self.home)
        os.environ["OMEGA_SHARED_ROOT"] = str(self.shared)
        os.environ["OMEGA_OC_PERSIST_STATE"] = str(self.state_file)
        os.environ["OMEGA_PERSIST_SHARED_STATE"] = str(self.shared_state)
        os.environ["OMEGA_STORES"] = str(self.stores)
        os.environ["OMEGA_NOTES_DB"] = str(self.notes)
        os.environ["OMEGA_OFFLINE"] = "1"
        md = sys.modules.get("memory_door")
        if md is not None:
            md.STORES = str(self.stores)
            md.NOTES_DB = str(self.notes)

    def tearDown(self) -> None:
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()


class TestDaemonGovernor(IsolatedCase):
    def test_is_foreground_gaming_detects_roblox(self) -> None:
        from omega_core import daemon

        self.assertTrue(daemon.is_foreground_gaming("1234 9000 com.roblox.client\n"))
        self.assertTrue(daemon.is_foreground_gaming("com.roblox.client:service"))
        self.assertFalse(daemon.is_foreground_gaming("1234 9000 com.android.chrome\n"))
        self.assertFalse(daemon.is_foreground_gaming(""))

    def test_reap_injected_keeps_newest_zygote_and_oldest_dbus(self) -> None:
        from omega_core import daemon

        ps = "\n".join([
            "  PID   RSS COMMAND",
            "100 10000 /opt/chrome/chrome --type=zygote",
            "200 12000 /opt/chrome/chrome --type=zygote",
            "300 15000 /opt/chromium/chromium --type=zygote",
            "50 5000 /usr/bin/dbus-daemon --session --fork",
            "60 6000 /usr/bin/dbus-daemon --session --fork",
            "70 7000 /usr/bin/dbus-daemon --fork",
            "999 9000 com.roblox.client",
        ])
        res = daemon.reap_runtime_bloat(dry_run=True, ps_output=ps, max_zygotes=1)
        self.assertTrue(res["ok"])
        self.assertTrue(res["dry_run"])
        self.assertEqual(set(res["reaped_pids"]), {100, 200, 60, 70})
        self.assertEqual(res["freed_rss_mb"], round((10000 + 12000 + 6000 + 7000) / 1024.0, 2))
        self.assertTrue(res["gaming_active"])
        self.assertNotIn(300, res["reaped_pids"])
        self.assertNotIn(50, res["reaped_pids"])
        self.assertNotIn(999, res["reaped_pids"])

    def test_reap_injected_never_signals_even_when_not_dry_run(self) -> None:
        from omega_core import daemon

        ps = "\n".join([
            "PID RSS COMMAND",
            "101 2048 /opt/chrome/chrome --type=zygote",
            "102 4096 /opt/chrome/chrome --type=zygote",
            "201 1024 /usr/bin/dbus-daemon --session",
            "202 2048 /usr/bin/dbus-daemon --session",
        ])
        res = daemon.reap_runtime_bloat(dry_run=False, ps_output=ps, max_zygotes=1)
        self.assertFalse(res["dry_run"])
        self.assertEqual(set(res["reaped_pids"]), {101, 202})
        self.assertEqual(res["freed_rss_mb"], round((2048 + 2048) / 1024.0, 2))
        self.assertFalse(res["gaming_active"])

    def test_reap_skips_self_parent_and_honors_max_zygotes(self) -> None:
        from omega_core import daemon

        me, parent = os.getpid(), os.getppid()
        rows = [
            f"{me} 5000 /opt/chrome/chrome --type=zygote",
            f"{parent} 5001 /opt/chrome/chrome --type=zygote",
            "101 1000 /opt/chrome/chrome --type=zygote",
            "102 2000 /opt/chrome/chrome --type=zygote",
            "103 3000 /opt/chrome/chrome --type=zygote",
            "104 4000 /opt/chrome/chrome --type=zygote",
        ]
        ps = "PID RSS COMMAND\n" + "\n".join(rows)
        res = daemon.reap_runtime_bloat(dry_run=True, ps_output=ps, max_zygotes=2)
        self.assertNotIn(me, res["reaped_pids"])
        self.assertNotIn(parent, res["reaped_pids"])
        self.assertEqual(set(res["reaped_pids"]), {101, 102})
        self.assertEqual(res["freed_rss_mb"], round((1000 + 2000) / 1024.0, 2))

    def test_daemon_cli_reap_dry_run_emits_json(self) -> None:
        env = os.environ.copy()
        env["OMEGA_HOME"] = str(self.home)
        proc = subprocess.run(
            [sys.executable, "omega_core/daemon.py", "reap", "--dry-run"],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(data["dry_run"])
        self.assertIsInstance(data["reaped_pids"], list)
        self.assertIsInstance(data["gaming_active"], bool)
        self.assertIsInstance(data["freed_rss_mb"], float)


class TestCrossSurfacePersistentBus(IsolatedCase):
    def test_shared_state_path_override_and_default(self) -> None:
        os.environ["OMEGA_PERSIST_SHARED_STATE"] = "/x/y/state.json"
        self.assertEqual(oc_persist._shared_state_path(), "/x/y/state.json")
        os.environ.pop("OMEGA_PERSIST_SHARED_STATE", None)
        self.assertEqual(
            oc_persist._shared_state_path(),
            "/sdcard/Documents/OmegaVault/omega_shared/queue/persistent_state.json",
        )

    def test_should_mirror_shared_truth_table(self) -> None:
        self.assertTrue(oc_persist._should_mirror_shared())
        os.environ.pop("OMEGA_PERSIST_SHARED_STATE", None)
        self.assertFalse(oc_persist._should_mirror_shared())
        os.environ.pop("OMEGA_OC_PERSIST_STATE", None)
        self.assertFalse(oc_persist._should_mirror_shared())
        os.environ.pop("OMEGA_HOME", None)
        self.assertEqual(
            oc_persist._should_mirror_shared(),
            os.path.isdir("/sdcard/Documents/OmegaVault/omega_shared"),
        )

    def test_save_mirrors_exact_payload_when_enabled(self) -> None:
        self.assertTrue(oc_persist._should_mirror_shared())
        state = {
            "active": True,
            "mode": "RUNNING",
            "goal": "ship the verified bus",
            "verify_cmd": "python3 -m unittest tests.test_os_compounding_ascension",
            "pass_num": "3",
            "max_passes": "9",
            "session_id": "not-mirrored",
        }
        before = __import__("time").time()
        out = oc_persist.save(state)
        after = __import__("time").time()
        self.assertIs(out, state)
        self.assertEqual(json.loads(self.state_file.read_text(encoding="utf-8")), state)
        payload = json.loads(self.shared_state.read_text(encoding="utf-8"))
        self.assertEqual(
            set(payload.keys()),
            {"active", "mode", "goal", "verify_cmd", "pass_num", "max_passes", "updated_ts", "source"},
        )
        self.assertIs(payload["active"], True)
        self.assertEqual(payload["mode"], "RUNNING")
        self.assertEqual(payload["goal"], "ship the verified bus")
        self.assertEqual(payload["verify_cmd"], state["verify_cmd"])
        self.assertEqual(payload["pass_num"], 3)
        self.assertEqual(payload["max_passes"], 9)
        self.assertEqual(payload["source"], "opencode")
        self.assertGreaterEqual(payload["updated_ts"], before)
        self.assertLessEqual(payload["updated_ts"], after)

    def test_load_merges_active_shared_state_with_schema_defaults(self) -> None:
        shared = {
            "active": True,
            "mode": "RUNNING",
            "goal": "resume across surfaces",
            "verify_cmd": "true",
            "pass_num": 2,
            "max_passes": 7,
            "updated_ts": 12345.5,
            "source": "opencode",
        }
        self.shared_state.parent.mkdir(parents=True, exist_ok=True)
        self.shared_state.write_text(json.dumps(shared), encoding="utf-8")
        self.assertFalse(self.state_file.exists())
        merged = oc_persist.load()
        self.assertIs(merged["active"], True)
        self.assertEqual(merged["goal"], "resume across surfaces")
        self.assertEqual(merged["verify_cmd"], "true")
        self.assertEqual(merged["mode"], "RUNNING")
        self.assertEqual(merged["pass_num"], 2)
        self.assertEqual(merged["max_passes"], 7)
        self.assertEqual(merged["source"], "opencode")
        self.assertEqual(merged["updated_ts"], 12345.5)
        self.assertEqual(merged["max_same_error"], 3)
        self.assertEqual(merged["same_error_count"], 0)
        self.assertEqual(merged["last_error_norm"], "")
        self.assertFalse(merged["done_marker"])
        self.assertIsInstance(merged["history"], list)
        self.assertEqual(merged["started_ts"], 12345.5)
        self.state_file.write_text(json.dumps({"active": False, "mode": "STOPPED", "cwd": "/keep"}), encoding="utf-8")
        merged2 = oc_persist.load()
        self.assertTrue(merged2["active"])
        self.assertEqual(merged2["cwd"], "/keep")
        self.assertEqual(merged2["goal"], "resume across surfaces")

    def test_local_active_wins_and_inactive_shared_is_ignored(self) -> None:
        local = {"active": True, "goal": "local wins", "mode": "RUNNING", "pass_num": 1, "max_passes": 5}
        self.state_file.write_text(json.dumps(local), encoding="utf-8")
        self.shared_state.parent.mkdir(parents=True, exist_ok=True)
        self.shared_state.write_text(
            json.dumps({"active": True, "goal": "shared loses", "updated_ts": 1.0}),
            encoding="utf-8",
        )
        self.assertEqual(oc_persist.load(), local)
        stopped = {"active": False, "goal": "stopped local", "mode": "STOPPED"}
        self.state_file.write_text(json.dumps(stopped), encoding="utf-8")
        self.shared_state.write_text(json.dumps({"active": False, "goal": "also stopped"}), encoding="utf-8")
        self.assertEqual(oc_persist.load(), stopped)
        self.shared_state.unlink()
        self.state_file.unlink()
        self.assertEqual(oc_persist.load(), {})

    def test_start_stop_roundtrip_mirrors_both_transitions(self) -> None:
        started = oc_persist.start("compound the bus", "true", max_passes=4, budget_minutes=7)
        self.assertTrue(started["ok"])
        shared = json.loads(self.shared_state.read_text(encoding="utf-8"))
        self.assertTrue(shared["active"])
        self.assertEqual(shared["mode"], "RUNNING")
        self.assertEqual(shared["goal"], "compound the bus")
        self.assertEqual(shared["verify_cmd"], "true")
        self.assertEqual(shared["pass_num"], 0)
        self.assertEqual(shared["max_passes"], 4)
        self.assertEqual(shared["source"], "opencode")
        stopped = oc_persist.stop("manual halt")
        self.assertTrue(stopped["ok"])
        self.assertFalse(stopped["active"])
        shared2 = json.loads(self.shared_state.read_text(encoding="utf-8"))
        self.assertFalse(shared2["active"])
        self.assertEqual(shared2["mode"], "STOPPED")
        self.assertEqual(oc_persist.load()["mode"], "STOPPED")


class TestNativeHookHomeResolution(IsolatedCase):
    def _run_hook_without_home(self, binary: str, script_name: str, payload: str) -> str:
        fake_home = self.root / "fake" / "files" / "home"
        bin_dir = fake_home / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        src_bin = os.path.join(REPO, "native", binary)
        if not os.path.exists(src_bin):
            self.skipTest(f"native binary not present: {src_bin}")
        copied = bin_dir / binary
        shutil.copy2(src_bin, copied)
        copied.chmod(0o755)
        stub_dir = self.root / "stubbin"
        stub_dir.mkdir(exist_ok=True)
        capture = self.root / f"{binary}.capture"
        stub = stub_dir / "python3"
        stub.write_text(
            "#!/bin/sh\n"
            'printf "%s" "$2" > "$CAPTURE"\n'
            "cat >/dev/null\n"
            "printf '{}\\n'\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        env = os.environ.copy()
        env.pop("HOME", None)
        env.pop("OMEGA_HOME", None)
        env.pop("OMEGA_AUDIT_SCRIPT", None)
        env.pop("OMEGA_NATIVE_HOOK_DELEGATED", None)
        env["CAPTURE"] = str(capture)
        env["PATH"] = str(stub_dir) + os.pathsep + env.get("PATH", "")
        proc = subprocess.run(
            [str(copied)],
            input=payload,
            cwd=str(self.root),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(capture.exists(), "hook did not delegate to python3")
        captured = capture.read_text(encoding="utf-8").strip()
        expected = str(fake_home / "projects" / "Absolute-max" / "adapters" / "antigem" / script_name)
        self.assertEqual(captured, expected)
        self.assertNotEqual(fake_home, Path(os.path.expanduser("~")))
        return captured

    def test_pre_invoke_derives_home_from_exe_path(self) -> None:
        path = self._run_hook_without_home(
            "omega-pre-invoke",
            "pre_invocation_router.py",
            '{"conversationId":"homeprobe","lastUserInput":"final turn"}',
        )
        self.assertTrue(path.endswith("/files/home/projects/Absolute-max/adapters/antigem/pre_invocation_router.py"))

    def test_post_tool_derives_home_from_exe_path(self) -> None:
        path = self._run_hook_without_home(
            "omega-post-tool",
            "post_tool_audit.py",
            '{"toolCall":{"name":"shell","args":{"command":"echo hi"}}}',
        )
        self.assertTrue(path.endswith("/files/home/projects/Absolute-max/adapters/antigem/post_tool_audit.py"))

    def test_stop_verify_derives_home_from_exe_path(self) -> None:
        path = self._run_hook_without_home(
            "omega-stop-verify",
            "stop_verify.py",
            '{"fullyIdle":true}',
        )
        self.assertTrue(path.endswith("/files/home/projects/Absolute-max/adapters/antigem/stop_verify.py"))


class TestPowerKitTools(IsolatedCase):
    def test_power_kit_parser_registers_all_five_commands(self) -> None:
        from omega_core.cli import _build_power_kit_parser

        parser = _build_power_kit_parser()
        ns = parser.parse_args(["translate", "hello", "--to", "ru,fr", "--source", "en"])
        self.assertEqual(ns.cmd, "translate")
        self.assertEqual(ns.text, "hello")
        self.assertEqual(ns.to, "ru,fr")
        self.assertEqual(ns.source, "en")
        self.assertTrue(callable(ns.func))
        ns = parser.parse_args(["lang", "hello", "--to", "ka", "--speak", "out.mp3"])
        self.assertEqual((ns.cmd, ns.to, ns.speak), ("lang", "ka", "out.mp3"))
        ns = parser.parse_args(["yt", "https://youtu.be/abc", "--langs", "en,ru", "--to", "fr", "--json"])
        self.assertEqual((ns.cmd, ns.url, ns.langs, ns.to, ns.json), ("yt", "https://youtu.be/abc", "en,ru", "fr", True))
        ns = parser.parse_args(["doc2md", "doc.pdf", "-o", "doc.md", "--json"])
        self.assertEqual((ns.cmd, ns.target, ns.output, ns.json), ("doc2md", "doc.pdf", "doc.md", True))
        ns = parser.parse_args(["critic", "--request", "r", "--draft", "d", "--llm"])
        self.assertEqual((ns.cmd, ns.request, ns.draft, ns.llm), ("critic", "r", "d", True))

    def test_translate_accepts_positional_and_keyword_offline(self) -> None:
        from omega_core.translate import translate_text

        a = translate_text("hello world", "ru", source_lang="en")
        b = translate_text("hello world", target="ru", source="en")
        for res in (a, b):
            self.assertFalse(res["ok"])
            self.assertEqual(res["text"], "hello world")
            self.assertEqual(res["provider"], "offline")
            self.assertFalse(res["cached"])
            self.assertEqual(res["ms"], 0)
        empty = translate_text("   ")
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["provider"], "empty")

    def test_cli_translate_offline_emits_translation_json(self) -> None:
        env = os.environ.copy()
        env["OMEGA_OFFLINE"] = "1"
        env["OMEGA_HOME"] = str(self.home)
        proc = subprocess.run(
            [sys.executable, "-m", "omega_core.cli", "translate", "hello world", "--to", "ru"],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertFalse(data["ok"])
        self.assertEqual(data["query"], "hello world")
        ru = data["translations"]["ru"]
        self.assertEqual(ru["provider"], "offline")
        self.assertEqual(ru["text"], "hello world")


class TestRouterNegationAndIntentRouting(IsolatedCase):
    def test_negated_clause_extraction_and_stripping(self) -> None:
        from omega_core.router import _negated_terms, strip_negated_clauses

        text = "write a scraper and not just random stuff like apify"
        terms = _negated_terms(text)
        self.assertIn("apify", terms)
        self.assertIn("random", terms)
        stripped = strip_negated_clauses(text)
        self.assertIn("write a scraper", stripped)
        self.assertNotIn("apify", stripped.lower())
        self.assertNotIn("not just", stripped.lower())

    def test_jit_hydration_honors_negation_and_isolated_vault(self) -> None:
        from omega_core import get_paths
        from omega_core.memory import KnowledgeFabric
        from omega_core.router import _EXOCORTEX_CACHE, jit_hydrate_memories

        p = get_paths(omega_home=str(self.home))
        kf = KnowledgeFabric(p)
        r1 = kf.add_memory("mem_clean_scraper", "clean scraper workflow with playwright because robust", tags="scraper")
        r2 = kf.add_memory("mem_apify", "apify actor pricing scraper flow", tags="scraper")
        self.assertEqual(r1["status"], "COMMITTED")
        self.assertEqual(r2["status"], "COMMITTED")
        _EXOCORTEX_CACHE.pop("memory_door", None)
        txt, keys, _skills = jit_hydrate_memories("write a scraper and not just random stuff like apify", p)
        self.assertIn("mem_clean_scraper", keys)
        self.assertNotIn("mem_apify", keys)
        self.assertIn("clean scraper workflow", txt)
        self.assertNotIn("apify", txt.lower())

    def test_long_prompt_tail_intent_is_sorted_first(self) -> None:
        from omega_core.router import classify_user_intent

        header = "optimize android system with quant polymarket backtest and biomech bar path research web search scrape debug code. " * 10
        filler = "the quick brown fox jumps over the lazy dog. " * 15
        tail = "what strategy should we use to monetize this business and get clients and deals?"
        prompt = header + filler + tail
        self.assertGreater(len(prompt), 900)
        routes = classify_user_intent(prompt)
        intents = [r["intent"] for r in routes]
        self.assertGreaterEqual(len(intents), 3)
        self.assertEqual(intents[0], "APEX_STRATEGY")
        self.assertIn("CODING", intents)
        self.assertIn("BULK_CRAWL", intents)
        self.assertGreater(len(routes[0]["directive"]), 20)


class TestCompoundingOrgans(IsolatedCase):
    def test_synthesis_extract_findings_strips_bullets(self) -> None:
        from omega_core.synthesis_ledger import extract_findings

        raw = (
            "- - **The root cause is the parser swallowing markdown bullets.**\n"
            "- The verified fix removes duplicate bullet prefixes and passes all tests."
        )
        out = extract_findings(raw)
        self.assertGreaterEqual(len(out), 1)
        self.assertFalse(out[0].startswith("-"))
        self.assertFalse(out[0].startswith("*"))
        self.assertIn("root cause", out[0].lower())
        self.assertNotIn("\n", out[0])
        clean = extract_findings("- The root cause is verified because the new regression test passes.")
        self.assertEqual(clean, ["The root cause is verified because the new regression test passes."])

    def test_obsidian_action_queue_pairs_heading_id_and_checkbox(self) -> None:
        from omega_core.obsidian import read_action_queue

        vault = self.root / "vault"
        inbox = vault / "Inbox"
        inbox.mkdir(parents=True)
        (inbox / "ACTION_QUEUE.md").write_text(
            "## [TIER-1 one-tap] Fix X\n"
            "- id: abc123\n"
            "- [ ] Approve - [ ] Reject\n"
            "## Errands\n"
            "- [ ] Pay invoice before Friday\n"
            "- [x] Already finished\n",
            encoding="utf-8",
        )
        tasks = read_action_queue(str(vault))
        self.assertEqual(
            tasks,
            ["[TIER-1 one-tap] Fix X (`abc123`)", "Pay invoice before Friday"],
        )
        self.assertEqual(read_action_queue(str(vault), limit=1), ["[TIER-1 one-tap] Fix X (`abc123`)"])
        self.assertEqual(read_action_queue(str(self.root / "missing_vault")), [])

    def test_veriharness_binds_symbols_to_nearest_file(self) -> None:
        from omega_core.veriharness import extract_claims, verify_output

        ws = self.root / "ws"
        (ws / "omega_core").mkdir(parents=True)
        (ws / "omega_core" / "foo.py").write_text("def compute_score(x):\n    return x + 1\n", encoding="utf-8")
        (ws / "omega_core" / "bar.py").write_text("def render_widget(z):\n    return z\n", encoding="utf-8")
        text = (
            f"Updated [omega_core/foo.py](file://{ws}/omega_core/foo.py) (`compute_score`) and "
            f"[omega_core/bar.py](file://{ws}/omega_core/bar.py) (`render_widget`) in the same change."
        )
        claims = [c for c in extract_claims(text) if c.get("kind") == "symbol"]
        self.assertEqual({(c["symbol"], c["file_path"]) for c in claims}, {
            ("compute_score", "omega_core/foo.py"),
            ("render_widget", "omega_core/bar.py"),
        })
        res = verify_output(text, workspace=str(ws), run_probes=True, use_llm=False)
        self.assertEqual(res["refuted_claims"], [])
        verified_symbols = {(c["symbol"], c["file_path"]) for c in res["verified_claims"] if c.get("kind") == "symbol"}
        self.assertIn(("compute_score", "omega_core/foo.py"), verified_symbols)
        self.assertIn(("render_widget", "omega_core/bar.py"), verified_symbols)

    def test_veriharness_refutes_missing_symbol_in_second_file(self) -> None:
        from omega_core.veriharness import verify_output

        ws = self.root / "ws_bad"
        (ws / "omega_core").mkdir(parents=True)
        (ws / "omega_core" / "foo.py").write_text("def compute_score(x):\n    return x + 1\n", encoding="utf-8")
        (ws / "omega_core" / "bar.py").write_text("def render_widget(z):\n    return z\n", encoding="utf-8")
        text = (
            f"Updated [omega_core/foo.py](file://{ws}/omega_core/foo.py) (`compute_score`) and "
            f"[omega_core/bar.py](file://{ws}/omega_core/bar.py) (`missing_symbol`)."
        )
        res = verify_output(text, workspace=str(ws), run_probes=True, use_llm=False)
        self.assertEqual(res["verdict"], "REFUTED")
        self.assertEqual(len(res["refuted_claims"]), 1)
        bad = res["refuted_claims"][0]
        self.assertEqual(bad["kind"], "symbol")
        self.assertEqual(bad["symbol"], "missing_symbol")
        self.assertEqual(bad["file_path"], "omega_core/bar.py")

    def test_session_monitor_infer_suite_key_handles_heredoc(self) -> None:
        from omega_core.session_monitor import infer_suite_key

        cmd = (
            "python3 - <<'PY'\n"
            "import unittest\n"
            "suite = unittest.defaultTestLoader.loadTestsFromName('tests.test_cli_help_smoke')\n"
            "runner = unittest.TextTestRunner()\n"
            "raise SystemExit(0 if runner.run(suite).wasSuccessful() else 1)\n"
            "PY"
        )
        self.assertEqual(infer_suite_key(cmd), "mod:tests.test_cli_help_smoke")
        self.assertEqual(infer_suite_key("python3 -m unittest discover -s tests -q"), "discover")
        self.assertEqual(infer_suite_key("python3 -m unittest tests/test_foo.py tests/test_bar.py"), "file:test_bar.py,test_foo.py")

    def test_compounding_self_evolve_memory_door_and_router(self) -> None:
        import importlib
        import time

        err_log = self.root / "auto_intent_errors.jsonl"
        rows = [
            {"intent": "deep_build", "error_type": "TimeoutError", "error": "subprocess timed out after 30s"},
            {"intent": "deep_build", "error_type": "TimeoutError", "error": "subprocess timed out after 30s"},
        ]
        err_log.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        md = importlib.import_module("memory_door")
        md.STORES = str(self.stores)
        md.NOTES_DB = str(self.notes)
        from exocortex import self_evolve

        distilled = self.root / "distilled_rules.jsonl"
        res = self_evolve.evolve_from_os_telemetry(str(err_log), distilled_out_path=str(distilled))
        self.assertTrue(res["ok"])
        self.assertEqual(res["clusters"], 1)
        self.assertEqual(res["rules_distilled"], 1)
        self.assertEqual(len(res["staged_ids"]), 1)
        rule_rows = [json.loads(line) for line in distilled.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(rule_rows), 1)
        rule = rule_rows[0]
        self.assertEqual((rule["intent"], rule["error_type"], rule["count"]), ("deep_build", "TimeoutError", 2))
        self.assertIn("explicit timeout", rule["remediation"])
        self.assertEqual(rule["red_queen_adversarial_test"]["intent"], "deep_build")
        cands_path = Path(self_evolve.candidates_path())
        self.assertTrue(cands_path.is_file())
        self.assertTrue(str(cands_path).startswith(str(self.shared)))
        cands = json.loads(cands_path.read_text(encoding="utf-8"))
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["id"], res["staged_ids"][0])
        self.assertEqual(cands[0]["status"], "STAGED_FOR_APPROVAL")
        self.assertFalse(cands[0]["auto_merged"])

        hits = md.search("deep_build TimeoutError", limit=5)
        self.assertGreaterEqual(len(hits), 1)
        self.assertEqual(hits[0]["store"], "notes")
        self.assertEqual(hits[0]["source"], "self_evolve")
        self.assertIn("[self_evolve_distilled]", hits[0]["snippet"])
        self.assertIn("explicit timeout", hits[0]["snippet"])

        from omega_core import get_paths
        from omega_core.router import _EXOCORTEX_CACHE, jit_hydrate_memories

        _EXOCORTEX_CACHE.pop("memory_door", None)
        p = get_paths(omega_home=str(self.home))
        txt, keys, _skills = jit_hydrate_memories(
            "fix deep_build TimeoutError deterministic remediation",
            p,
            max_chars=1200,
        )
        self.assertIn("self_evolve_distilled", txt)
        self.assertIn("explicit timeout", txt)
        self.assertTrue(any(k.startswith("door/notes:") for k in keys))
        self.assertGreater(time.time(), 0)

    def test_mind_mirror_topics_and_xray_claim_classification(self) -> None:
        from exocortex import mind_mirror as mm

        ev = {
            "text": "We study JEPA world models and a meta harness for agents with kv cache and workflows.",
            "dwell_ms": 7000,
            "ts": 1000,
            "source": "twitter",
        }
        topics = mm._event_topics(ev)
        self.assertIn("jepa_world_model", topics)
        self.assertIn("meta_harness", topics)
        self.assertIn("kv_cache", topics)
        self.assertIn("workflows", topics)
        xray = mm.xray_claims([
            {"text": "OpenAI math repo github.com/openai/math completely solved reasoning", "urls": ["https://github.com/openai/math"]},
            {"text": "This revolutionary 100x passive income system completely solved everything!!!"},
            {"text": "Paper arxiv.org/abs/2601.12345 shows results"},
        ])
        self.assertEqual(len(xray), 3)
        self.assertEqual(xray[0]["verdict"], "PRIMARY_BACKED")
        self.assertIn("completely solved", xray[0]["hype_signals"])
        self.assertEqual(xray[1]["verdict"], "UNVERIFIED_HYPE_RISK")
        self.assertIn("100x", xray[1]["hype_signals"])
        self.assertEqual(xray[2]["verdict"], "PRIMARY_BACKED")
        self.assertEqual(xray[2]["hype_signals"], [])

    def test_deal_sniper_purge_removes_seller_spam_only(self) -> None:
        from exocortex import deal_sniper as ds

        path = Path(ds.deals_path())
        self.assertTrue(str(path).startswith(str(self.shared)))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([
            {"title": "[For Hire] I build scrapers", "body": "hire me cheap", "auto_sent": True},
            {"title": "[Offering] Cheap automation", "body": "offering my services", "auto_sent": True},
            {"title": "[Hiring] Need a Python scraper for leads", "body": "budget $500", "auto_sent": True},
        ]), encoding="utf-8")
        res = ds.purge_seller_spam()
        self.assertEqual(res, {"ok": True, "before": 3, "after": 1, "purged": 2})
        rows = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "[Hiring] Need a Python scraper for leads")
        self.assertFalse(rows[0]["auto_sent"])


if __name__ == "__main__":
    unittest.main()
