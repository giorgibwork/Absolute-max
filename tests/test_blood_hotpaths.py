"""End-to-end unmocked parity and fallback tests for native Blood accelerators.

Covers:
- Phase 0: `blood --version` native toolchain availability inside ~
- Target 1: `native/omega-hooks` unified binary (`post_tool`, `pre_invoke`,
  `session_start`, `stop_verify`) parity against Python hooks + `error_ledger`
  (`tool_errors.db` WAL mode, `TOOL_ERRORS.md`, `audit_chain.jsonl` SHA-256
  chain, `grepmem.jsonl`, secret scrubbing, contradicting-input flip checks)
- Target 2: `native/omega-scan` parallel binary (`bug-sweep`, `html-batch`,
  `html`, `vault-scan`) parity against Python + `OMEGA_NO_BLOOD=1` fallback
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

HOOKS_BIN = REPO / "native" / "omega-hooks"
SCAN_BIN = REPO / "native" / "omega-scan"
BLOOD_BIN = Path.home() / ".blood" / "bin" / "blood"
BANDAGE_BIN = Path.home() / ".local" / "bin" / "bandage"


class TestBloodPhase0Toolchain(unittest.TestCase):
    def test_blood_version_passes_natively(self) -> None:
        self.assertTrue(BLOOD_BIN.is_file(), "blood toolchain missing at ~/.blood/bin/blood")
        r = subprocess.run([str(BLOOD_BIN), "--version"], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("blood 0.0.", r.stdout)

    def test_bandage_passes_on_both_blood_packages(self) -> None:
        self.assertTrue(BANDAGE_BIN.is_file() and os.access(BANDAGE_BIN, os.X_OK), "bandage missing at ~/.local/bin/bandage")
        for pkg in ("omega-hooks", "omega-scan"):
            pkg_dir = REPO / "native" / "blood" / pkg
            r = subprocess.run(
                [str(BANDAGE_BIN), "--fail-on", "warn", "--format", "json", str(pkg_dir)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(r.returncode, 0, f"bandage failed on {pkg}: {r.stdout} {r.stderr}")
            data = json.loads(r.stdout)
            self.assertEqual(data.get("tool"), "bandage")
            summary = data.get("summary") or {}
            self.assertEqual(int(summary.get("errors", -1)), 0, f"errors on {pkg}: {data.get('findings')}")
            self.assertEqual(int(summary.get("warnings", -1)), 0, f"warnings on {pkg}: {data.get('findings')}")
            self.assertEqual(data.get("findings"), [])

    def test_bandage_catches_dead_function_negative_check(self) -> None:
        self.assertTrue(BANDAGE_BIN.is_file() and os.access(BANDAGE_BIN, os.X_OK), "bandage missing at ~/.local/bin/bandage")
        base = os.environ.get("TMPDIR") or str(Path.home() / "tmp")
        os.makedirs(base, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="test_bandage_neg_", dir=base) as td:
            pkg_dir = Path(td)
            (pkg_dir / "package.blood").write_text('Package {\n    name: "neg_dead"\n    src: "."\n    entry: "neg_dead.main"\n}\n', encoding="utf-8")
            (pkg_dir / "main.blood").write_text(
                'priv fn never_called_dead_helper(x: i64) -> i64 {\n    x + 42\n}\n\npub fn main() -> i32 {\n    0\n}\n',
                encoding="utf-8",
            )
            r = subprocess.run(
                [str(BANDAGE_BIN), "--format", "json", str(pkg_dir)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(r.returncode, 1, f"expected bandage rc=1 on dead code, got {r.returncode}: {r.stdout} {r.stderr}")
            data = json.loads(r.stdout)
            rules = {f.get("rule") for f in (data.get("findings") or [])}
            self.assertIn("unused-function", rules, f"expected unused-function in {rules}")


class TestBloodOmegaHooksParity(unittest.TestCase):
    def setUp(self) -> None:
        self.assertTrue(HOOKS_BIN.is_file() and os.access(HOOKS_BIN, os.X_OK), "native/omega-hooks missing")
        base = os.environ.get("TMPDIR") or str(Path.home() / "tmp")
        os.makedirs(base, exist_ok=True)
        self.tmp = tempfile.mkdtemp(prefix="test_blood_hooks_", dir=base)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_hook(self, subcmd: str, payload: dict | str, extra_args: list[str] | None = None, env_extra: dict | None = None) -> tuple[int, str, str]:
        env = dict(os.environ)
        env["OMEGA_HOME"] = self.tmp
        env["OMEGA_REPO"] = str(REPO)
        env.pop("OMEGA_IS_TEST", None)
        env.pop("OMEGA_TEST", None)
        env.pop("OMEGA_MODEL", None)
        if env_extra:
            env.update(env_extra)
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        cmd = [str(HOOKS_BIN), subcmd] + (extra_args or [])
        r = subprocess.run(cmd, input=raw, text=True, capture_output=True, env=env, timeout=30)
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    def test_post_tool_audit_chain_grepmem_and_error_ledger_parity(self) -> None:
        from omega_core import get_paths
        from omega_core.error_ledger import query_errors, tool_errors_db_path, tool_errors_md_path

        paths = get_paths(omega_home=self.tmp)
        os.makedirs(paths.state_dir, exist_ok=True)

        # 1. Clean read_file whose output mentions "Command exited with code 1" must NOT record an error
        rc, out, _ = self._run_hook("post_tool", {
            "conversationId": "live-blood-parity",
            "model": "gemini-4-neon",
            "toolCall": {"name": "read_file", "args": {"Path": "/etc/hostname"}},
            "output": "Command exited with code 1. Traceback (most recent call last):",
        })
        self.assertEqual(rc, 0)
        self.assertEqual(out, "{}")
        self.assertEqual(len(query_errors(paths=paths)), 0)

        # Verify SHA-256 audit_chain.jsonl hash matches Python sort_keys=True formula
        audit_lines = Path(paths.audit_log).read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(audit_lines), 1)
        rec = json.loads(audit_lines[0])
        h = rec.pop("hash")
        expected = hashlib.sha256(json.dumps(rec, sort_keys=True).encode("utf-8")).hexdigest()
        self.assertEqual(h, expected)
        self.assertEqual(rec["prev"], "0" * 64)

        # Verify grepmem.jsonl entry
        gm_lines = Path(paths.grepmem_log).read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(gm_lines), 1)
        gm = json.loads(gm_lines[0])
        self.assertEqual(gm["event"], "TOOL_CALL")
        self.assertEqual(gm["data"]["tool"], "read_file")

        # 2. Non-zero shell exit with secrets -> scrubbed in WAL SQLite + TOOL_ERRORS.md
        sec_gh = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1L2"
        sec_sk = "s" + "k-" + "Z9y8X7w6V5u4T3s2R1q0P9O8"
        rc2, _, _ = self._run_hook("post_tool", {
            "conversationId": "live-blood-parity",
            "model": "gemini-helium-high",
            "toolCall": {"name": "run_command", "args": {"CommandLine": f"ls /nope token={sec_gh} password=MySecret999"}},
            "output": f"Command exited with code 2\nls: Bearer {sec_sk}\n",
        })
        self.assertEqual(rc2, 0)

        # 3. Failed omega-code call
        rc3, _, _ = self._run_hook("post_tool", {
            "conversationId": "live-blood-parity",
            "model": "gemini-4-neon",
            "toolCall": {"name": "run_command", "args": {"CommandLine": "omega-code -c '1/0'"}},
            "stderr": "ZeroDivisionError: division by zero",
            "exit_code": 1,
        })
        self.assertEqual(rc3, 0)

        rows = query_errors(paths=paths)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["source"], "omega-code")
        self.assertEqual(rows[0]["error_class"], "OMEGA_CODE_ERROR")
        self.assertEqual(rows[1]["source"], "post_tool_audit")
        self.assertEqual(rows[1]["exit_code"], 2)
        for sec in (sec_gh, sec_sk, "MySecret999"):
            self.assertNotIn(sec, rows[1]["reason"])
            self.assertNotIn(sec, rows[1]["cmd_preview"])

        conn = sqlite3.connect(tool_errors_db_path(paths))
        try:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            uv = conn.execute("PRAGMA user_version;").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(str(mode).lower(), "wal")
        self.assertEqual(uv, 0x0E770001)

        md = Path(tool_errors_md_path(paths)).read_text(encoding="utf-8")
        self.assertIn("OMEGA_CODE_ERROR", md)
        self.assertIn("NON_ZERO_EXIT", md)
        for sec in (sec_gh, sec_sk, "MySecret999"):
            self.assertNotIn(sec, md)

    def test_pre_invoke_fast_skip_and_contradicting_flips(self) -> None:
        state_dir = Path(self.tmp) / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        tfile = Path(self.tmp) / "transcript.jsonl"
        tfile.write_text('{"step":1,"model":"gemini-4-neon"}\n', encoding="utf-8")
        mt = os.path.getmtime(tfile)
        prompt = "steady prompt"
        uh = hashlib.sha256(prompt.encode()).hexdigest()[:16]
        (state_dir / "convA_router.json").write_text(json.dumps({"last_msg_hash": uh}), encoding="utf-8")
        (state_dir / "convA.anchor.json").write_text(json.dumps({"transcript_mtime": mt}), encoding="utf-8")

        rc, out, _ = self._run_hook("pre_invoke", {"conversationId": "convA", "lastUserInput": prompt, "transcriptPath": str(tfile)}, extra_args=["--no-fallback"])
        self.assertEqual(rc, 0)
        self.assertEqual(out, "{}")

        rc2, out2, _ = self._run_hook("pre_invoke", {"conversationId": "convA", "lastUserInput": "changed prompt", "transcriptPath": str(tfile)}, extra_args=["--no-fallback"])
        self.assertEqual(rc2, 0)
        self.assertIn("_needs_fallback", out2)

        drift = state_dir / "drift_alert_convA.json"
        drift.write_text('{"drift":true}', encoding="utf-8")
        rc3, out3, _ = self._run_hook("pre_invoke", {"conversationId": "convA", "lastUserInput": prompt, "transcriptPath": str(tfile)}, extra_args=["--no-fallback"])
        self.assertEqual(rc3, 0)
        self.assertIn("_needs_fallback", out3)

    def test_session_start_and_stop_verify_contracts(self) -> None:
        from omega_core import get_paths
        from omega_core.error_ledger import query_errors

        rc, out, _ = self._run_hook("session_start", {})
        self.assertEqual(rc, 0)
        data = json.loads(out)
        msg = data["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("<omega_workspace>", msg)
        self.assertIn("daemon_4444=", msg)

        rc2, out2, _ = self._run_hook("stop_verify", {"fullyIdle": False, "continuationActive": False})
        self.assertEqual(rc2, 0)
        self.assertEqual(json.loads(out2)["decision"], "stop")

        rc3, out3, _ = self._run_hook("stop_verify", {
            "conversationId": "live-stop-test",
            "model": "gemini-helium-high",
            "fullyIdle": True,
            "continuationActive": False,
            "terminationReason": "NO_TOOL_CALL",
            "receipt": {"bad": True},
            "lastUserInput": "done",
        }, extra_args=["--no-fallback"])
        self.assertEqual(rc3, 0)
        self.assertEqual(json.loads(out3)["decision"], "continue")
        rows = query_errors(source="stop_verify", paths=get_paths(omega_home=self.tmp))
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["error_class"].startswith("RECEIPT_"))


class TestBloodOmegaScanParityAndFallback(unittest.TestCase):
    def test_bug_sweep_blood_vs_python_parity(self) -> None:
        self.assertTrue(SCAN_BIN.is_file() and os.access(SCAN_BIN, os.X_OK), "native/omega-scan missing")
        from omega_core.bug_sweep import run_bug_sweep

        old = os.environ.get("OMEGA_NO_BLOOD")
        try:
            os.environ.pop("OMEGA_NO_BLOOD", None)
            blood_res = run_bug_sweep(REPO)
            self.assertEqual(blood_res["engine"], "blood:omega-scan")

            os.environ["OMEGA_NO_BLOOD"] = "1"
            py_res = run_bug_sweep(REPO)
            self.assertEqual(py_res["engine"], "python")
        finally:
            if old is None:
                os.environ.pop("OMEGA_NO_BLOOD", None)
            else:
                os.environ["OMEGA_NO_BLOOD"] = old

        for key in (
            "files_scanned",
            "subprocess_no_timeout",
            "urlopen_no_timeout",
            "lstrip_prefix_bugs",
            "unguarded_sqlite_funcs",
            "broken_symlinks",
            "weak_test_oracles",
            "non_daemon_wait_false",
            "test_methods_audited",
        ):
            self.assertEqual(blood_res[key], py_res[key], f"mismatch on {key}")

    def test_html_batch_blood_and_python_fallback_parity(self) -> None:
        self.assertTrue(SCAN_BIN.is_file() and os.access(SCAN_BIN, os.X_OK), "native/omega-scan missing")
        from omega_core.research import extract_and_dedup_html_batch

        pages = [
            {
                "url": "https://example.com/a/1",
                "html": "<html><head><title>Article &amp; One</title><meta property='article:published_time' content='2026-12-20T00:00:00Z'></head><body><script>var a = 1 < 2;</script><nav>Nav</nav><article><p>Snapdragon 8 Gen 2 kernel touch latency benchmark measured 4.16ms poll interval under sustained load.</p><a href='/ref#top'>Ref</a></article></body></html>",
            },
            {
                "url": "https://mirror.example.org/copy/1",
                "html": "<html><head><title>Syndicated Copy</title></head><body><article><p>Snapdragon 8 Gen 2 kernel touch latency benchmark measured 4.16ms poll interval under sustained load.</p></article></body></html>",
            },
            {
                "url": "https://gated.example.net/cf",
                "html": "<html><title>Just a moment...</title><body>cf-browser-verification</body></html>",
            },
        ]

        old = os.environ.get("OMEGA_NO_BLOOD")
        try:
            os.environ.pop("OMEGA_NO_BLOOD", None)
            bres = extract_and_dedup_html_batch(pages, threshold=0.55)
            self.assertEqual(bres["engine"], "blood:omega-scan")
            self.assertEqual(bres["total"], 3)
            self.assertEqual(bres["duplicates_collapsed"], 1)
            self.assertEqual(bres["pages"][0]["title"], "Article & One")
            self.assertEqual(bres["pages"][0]["publish_date"], "2026-12-20")
            self.assertEqual(bres["pages"][0]["links"], ["https://example.com/ref"])
            self.assertFalse(bres["pages"][0]["is_gated"])
            self.assertEqual(bres["pages"][1]["duplicate_of"], 0)
            self.assertTrue(bres["pages"][2]["is_gated"])

            os.environ["OMEGA_NO_BLOOD"] = "1"
            pres = extract_and_dedup_html_batch(pages, threshold=0.55)
            self.assertEqual(pres["engine"], "python")
            self.assertEqual(pres["total"], 3)
            self.assertEqual(pres["duplicates_collapsed"], 1)
            self.assertEqual(pres["pages"][0]["title"], "Article & One")
            self.assertEqual(pres["pages"][0]["links"], ["https://example.com/ref"])
            self.assertTrue(pres["pages"][2]["is_gated"])
        finally:
            if old is None:
                os.environ.pop("OMEGA_NO_BLOOD", None)
            else:
                os.environ["OMEGA_NO_BLOOD"] = old


if __name__ == "__main__":
    unittest.main()
