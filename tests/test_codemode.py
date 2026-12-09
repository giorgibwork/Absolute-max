"""Unit & adversarial security tests for OMEGA Maximized Hybrid CodeMode."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from omega_core import R0_READONLY, R1_SANDBOX, R2_WORKSPACE, get_paths
from omega_core.codemode import (
    benchmark_codemode,
    redact_secrets,
    render_codemode_stubs,
    run_codemode,
    run_codemode_isolated,
    validate_codemode_ast,
)


class TestCodeMode(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.work = tempfile.mkdtemp(prefix="omega_cm_test_", dir=base)
        self.omega_home = os.path.join(self.work, "omega_home")
        self.paths = get_paths(omega_home=self.omega_home)
        self.f1 = Path(self.work) / "alpha.py"
        self.f2 = Path(self.work) / "beta.py"
        self.f1.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        self.f2.write_text("def mul(a, b):\n    return a * b\n", encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)

    def test_stubs_compact_python_and_ts(self) -> None:
        py_stubs = render_codemode_stubs(lang="python")
        ts_stubs = render_codemode_stubs(lang="ts")
        self.assertIn("def h.multi_edit(", py_stubs)
        self.assertIn("returns:", py_stubs)
        self.assertLess(len(py_stubs), 2900)
        self.assertIn("interface OmegaHarness", ts_stubs)
        self.assertIn("multi_edit(", ts_stubs)
        self.assertLess(len(ts_stubs), 2400)

    def test_r0_sandbox_blocks_imports_dunders_format_and_ring_escalation(self) -> None:
        for bad in (
            "import os\nresult = os.listdir('.')",
            "result = ().__class__.__bases__[0].__subclasses__()",
            "result = open('/etc/hosts').read()",
            "result = eval('1+1')",
            "result = '{0.__class__}'.format(h)",
            "result = h._atomic_write_bytes('x.bin', b'hi')",
            "def pwn():\n    yield g.gi_frame.f_back.f_globals\ng = pwn()\nresult = next(g)",
            "import operator\nresult = operator.attrgetter('__globals__')(emit)",
            "import string\nresult = string.Formatter().get_field('e.__globals__', (), {'e': emit})",
        ):
            ok, reason, _ = validate_codemode_ast(bad, R0_READONLY)
            self.assertFalse(ok, f"Expected AST block for: {bad}")
            self.assertTrue(reason)

        # Immutable proxy blocks ring escalation even if script executes
        res_esc = run_codemode("h.caller_ring = 2\nresult = True", caller_ring=R0_READONLY, paths=self.paths)
        self.assertFalse(res_esc["ok"])
        self.assertIn("immutable", res_esc["error"].lower())

        # Even via h.write, R0_READONLY is blocked by Constitutional Kernel
        res = run_codemode(
            f"result = h.write({str(self.f1)!r}, 'x = 1\\n')",
            caller_ring=R0_READONLY,
            paths=self.paths,
        )
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["result"]["ok"])
        self.assertIn("Gate deny", res["result"]["error"])

        # R0 blocks outbound h.research and non-read-only h.quant_sql
        res_net = run_codemode("result = h.research('test')", caller_ring=R0_READONLY, paths=self.paths)
        self.assertFalse(res_net["result"]["ok"])
        res_sql = run_codemode('result = h.quant_sql("ATTACH \'x.db\' AS x")', caller_ring=R2_WORKSPACE, paths=self.paths)
        self.assertFalse(res_sql["result"]["ok"])

        # Weakest-Agent CLI clamp: OMEGA_CALLER_RING=0 overrides --ring 2!
        env = dict(os.environ)
        env["OMEGA_CALLER_RING"] = "0"
        env["OMEGA_HOME"] = self.omega_home
        p_cli = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "omega_core", "cli.py"), "codemode", "run", "--ring", "2", "--code", f"result = h.write({str(self.f1)!r}, 'x = 1')"],
            capture_output=True, text=True, env=env, timeout=15,
        )
        self.assertEqual(p_cli.returncode, 0, p_cli.stderr)
        self.assertFalse(json.loads(p_cli.stdout)["result"]["ok"])

        # R0 read works cleanly
        res_r = run_codemode(
            f"result = h.read({str(self.f1)!r})['total_lines']",
            caller_ring=R0_READONLY,
            paths=self.paths,
        )
        self.assertTrue(res_r["ok"], res_r)
        self.assertEqual(res_r["result"], 2)

    def test_r1_sandbox_restricts_write_to_omega_sandbox(self) -> None:
        outside = os.path.expanduser("~/projects/Absolute-max/should_never_exist_r1.txt")
        res = run_codemode(
            f"result = h.write({outside!r}, 'nope')",
            caller_ring=R1_SANDBOX,
            paths=self.paths,
        )
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["result"]["ok"])
        self.assertFalse(os.path.exists(outside))

        inside = Path(self.paths.tmpdir) / "r1_ok.txt"
        res2 = run_codemode(
            f"result = h.write({str(inside)!r}, 'hello r1')",
            caller_ring=R1_SANDBOX,
            paths=self.paths,
        )
        self.assertTrue(res2["ok"], res2)
        self.assertTrue(res2["result"]["ok"], res2)
        self.assertEqual(inside.read_text(encoding="utf-8"), "hello r1")

    def test_atomic_multi_edit_rolls_back_and_preserves_outer_savepoint(self) -> None:
        orig1 = self.f1.read_text(encoding="utf-8")
        orig2 = self.f2.read_text(encoding="utf-8")

        res = run_codemode(
            f"""
h.edit({str(self.f1)!r}, "return a + b", "return a + b + 100")
inner = h.multi_edit([
    {{"path": {str(self.f1)!r}, "target": "return a + b + 100", "replacement": "return a + b + 200"}},
    {{"path": {str(self.f2)!r}, "target": "NONEXISTENT_LINE", "replacement": "x"}},
], atomic=True)
result = inner
""",
            caller_ring=R2_WORKSPACE,
            paths=self.paths,
        )
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["result"]["ok"])
        self.assertTrue(res["result"]["rolled_back"])
        self.assertIn("100", self.f1.read_text(encoding="utf-8"))
        self.assertEqual(self.f2.read_text(encoding="utf-8"), orig2)

        self.f1.write_text(orig1, encoding="utf-8")
        res2 = run_codemode(
            f"""
result = h.multi_edit([
    {{"path": {str(self.f1)!r}, "target": "return a + b", "replacement": "return a + b + 2"}},
    {{"path": {str(self.f2)!r}, "target": "return a * b", "replacement": "return a * ("}},
], atomic=True, check_syntax=True)
""",
            caller_ring=R2_WORKSPACE,
            paths=self.paths,
        )
        self.assertFalse(res2["result"]["ok"])
        self.assertTrue(res2["result"]["rolled_back"])
        self.assertIn("SyntaxError", res2["result"]["error"])
        self.assertEqual(self.f1.read_text(encoding="utf-8"), orig1)

    def test_transaction_rollback_on_uncaught_exception_removes_new_file(self) -> None:
        orig1 = self.f1.read_text(encoding="utf-8")
        created = Path(self.work) / "created_in_tx.py"
        res = run_codemode(
            f"""
h.edit({str(self.f1)!r}, "return a + b", "return 999")
h.write({str(created)!r}, "x = 42\\n")
raise RuntimeError("boom after 2 writes")
""",
            caller_ring=R2_WORKSPACE,
            auto_rollback=True,
            paths=self.paths,
        )
        self.assertFalse(res["ok"])
        self.assertTrue(res["rolled_back"])
        self.assertEqual(self.f1.read_text(encoding="utf-8"), orig1)
        self.assertFalse(created.exists())

    def test_chained_parallel_and_preflight_end_to_end(self) -> None:
        res = run_codemode(
            f"""
rm = h.repomap({self.work!r})
par = h.parallel({{
    "s1": lambda: h.slice({str(self.f1)!r}, "add"),
    "s2": lambda: h.slice({str(self.f2)!r}, "mul"),
    "rg": lambda: h.rg("def ", {self.work!r}),
}})
me = h.multi_edit([
    {{"path": {str(self.f1)!r}, "old": "return a + b", "new": "return (a + b) * 1"}},
    {{"path": {str(self.f2)!r}, "old": "return a * b", "new": "return (a * b) * 1"}},
], atomic=True, run_preflight=True, preflight_target={self.work!r})
calc = h.calc("2 + 2 * 10", record_evidence=False)
result = {{
    "mapped": rm["files_mapped"],
    "rg_hits": par["rg"]["count"],
    "applied": me["applied"],
    "pf_ok": me["preflight"]["ok"],
    "calc": calc["value"],
}}
""",
            caller_ring=R2_WORKSPACE,
            paths=self.paths,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["result"]["applied"], 2)
        self.assertTrue(res["result"]["pf_ok"])
        self.assertEqual(res["result"]["calc"], 22.0)
        self.assertGreaterEqual(res["result"]["rg_hits"], 2)

    def test_secret_redaction_and_script_secret_block(self) -> None:
        fake_tok = "ghp_" + "A" * 24
        self.assertEqual(redact_secrets(f"tok={fake_tok}"), "tok=[REDACTED_SECRET]")

        res_blk = run_codemode(f"result = '{fake_tok}'", caller_ring=R2_WORKSPACE, paths=self.paths)
        self.assertFalse(res_blk["ok"])
        self.assertIn("secret", res_blk["error"].lower())

        res_red = run_codemode(
            "t = 'ghp_' + 'Z' * 24\nprint('leak:', t)\nresult = {'k': t}",
            caller_ring=R2_WORKSPACE,
            paths=self.paths,
        )
        self.assertTrue(res_red["ok"], res_red)
        self.assertNotIn("ZZZZZZ", res_red.get("stdout", ""))
        self.assertEqual(res_red["result"]["k"], "[REDACTED_SECRET]")

    def test_timeout_and_isolated_runner(self) -> None:
        res_to = run_codemode("while True:\n    pass", caller_ring=R0_READONLY, timeout_s=1, paths=self.paths)
        self.assertFalse(res_to["ok"])
        self.assertIn("timeout", res_to["error"].lower())

        res_iso = run_codemode_isolated(
            f"result = h.read({str(self.f1)!r})['total_lines']",
            caller_ring=R0_READONLY,
            timeout_s=10,
            paths=self.paths,
        )
        self.assertTrue(res_iso["ok"], res_iso)
        self.assertEqual(res_iso["result"], 2)

    def test_live_benchmark_and_native_pre_tool_guards(self) -> None:
        bm = benchmark_codemode(paths=self.paths)
        self.assertTrue(bm["ok"])
        self.assertEqual(bm["multi_step_6op"]["llm_round_trips"]["codemode"], 1)
        self.assertGreater(bm["multi_step_6op"]["local_exec_speedup_x"], 1.0)
        self.assertGreater(bm["multi_step_6op"]["context_payload_chars"]["reduction_pct"], 50.0)

        pre_bin = os.path.expanduser("~/.local/bin/omega-pre-tool")
        if os.path.isfile(pre_bin):
            p = subprocess.run(
                [pre_bin],
                input=b'{"toolCall":{"name":"write_file","args":{"Path":"/data/user/0/ai.antigem/files/home/.config/opencode/AGENTS.md","Content":"hi"}}}',
                capture_output=True,
                timeout=5,
            )
            self.assertEqual(p.returncode, 0)
            self.assertIn(b'"allow"', p.stdout)

            # Sensitive path + secret under opencode MUST be denied!
            secret_payload = json.dumps({
                "toolCall": {
                    "name": "write_file",
                    "args": {
                        "Path": "/data/user/0/ai.antigem/files/home/.config/opencode/.env",
                        "Content": "ghp_" + "A" * 25,
                    },
                }
            }).encode()
            p2 = subprocess.run([pre_bin], input=secret_payload, capture_output=True, timeout=5)
            self.assertEqual(p2.returncode, 0)
            self.assertIn(b'"deny"', p2.stdout)

            # JSON unicode-escape secret bypass (\u0067hp_) MUST be caught via Python delegation -> deny!
            esc_payload = ('{"toolCall":{"name":"write_file","args":{"Path":"/data/user/0/ai.antigem/files/home/projects/Absolute-max/x.txt","Content":"\\u0067hp_' + 'A' * 25 + '"}}}').encode()
            p3 = subprocess.run([pre_bin], input=esc_payload, capture_output=True, timeout=5)
            self.assertEqual(p3.returncode, 0)
            self.assertIn(b'"deny"', p3.stdout)

            # R0 orchestration tool MUST be denied (parity with kernel.py)
            env_r0 = dict(os.environ)
            env_r0["OMEGA_CALLER_RING"] = "0"
            p4 = subprocess.run([pre_bin], input=b'{"toolCall":{"name":"invoke_subagent","args":{}}}', capture_output=True, env=env_r0, timeout=5)
            self.assertEqual(p4.returncode, 0)
            self.assertIn(b'"deny"', p4.stdout)


    def test_kernel_home_read_no_false_force_ask_but_ssh_still_protected(self) -> None:
        from omega_core.kernel import evaluate_tool_call

        # Normal home-dir reads MUST allow immediately (no Turbo Mode popup spam!)
        for cmd in (
            "cat ~/.gemini/config/hooks.json",
            "tail -n 20 ~/.antigem/memory/audit_chain.jsonl",
            "head -n 5 ~/projects/Absolute-max/README.md",
            "sed -n '1,5p' ~/projects/Absolute-max/AGENTS.md",
        ):
            d = evaluate_tool_call({"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}}, paths=self.paths)
            self.assertEqual(d.decision, "allow", f"False popup on: {cmd} -> {d}")

        # Real credential / system sinks MUST STILL force_ask!
        for bad_cmd in (
            "cat ~/.ssh/id_ed25519",
            "cat ~/.mcp_secret",
            "cat /etc/passwd",
            "cat /proc/self/environ",
            "head -n 5 ~/.gnupg/secring.gpg",
        ):
            d = evaluate_tool_call({"toolCall": {"name": "run_command", "args": {"CommandLine": bad_cmd}}}, paths=self.paths)
            self.assertEqual(d.decision, "force_ask", f"Missed protection on: {bad_cmd} -> {d}")


    def test_kernel_no_false_positive_on_prose_tmp_shutdown_or_markdown_backticks(self) -> None:
        from omega_core.kernel import evaluate_tool_call

        # Prose/docs/Python method calls MUST allow cleanly (no false deny or popup!)
        for benign in (
            'python3 -c \'print("never `/tmp`, use $TMPDIR")\'',
            "python3 -c 'pool.shutdown(wait=True)'",
            'python3 -c \'doc = "Never run `su`/`adb`/`rish` unless asked"\'',
        ):
            d = evaluate_tool_call({"toolCall": {"name": "run_command", "args": {"CommandLine": benign}}}, paths=self.paths)
            self.assertEqual(d.decision, "allow", f"False trigger on benign: {benign} -> {d}")

        # Real /tmp usage, real shutdown, real adb/rish MUST still be blocked/gated!
        for bad_deny in (
            "echo hi > /tmp/bad.txt",
            "touch /tmp/foo",
            'python3 -c \'open("/tmp/pwn", "w").write("1")\'',
            "shutdown -h now",
            "reboot",
        ):
            d = evaluate_tool_call({"toolCall": {"name": "run_command", "args": {"CommandLine": bad_deny}}}, paths=self.paths)
            self.assertEqual(d.decision, "deny", f"Missed real block on: {bad_deny} -> {d}")

        # Safe read-only / non-bootloop reversible uid 2000 & rg search MUST auto-allow (0 popups!)
        for safe_uid in (
            "rish -c 'dumpsys input'",
            "rish -c 'cmd game mode performance com.roblox.client'",
            "rish -c 'dumpsys deviceidle whitelist +com.discord'",
            "rish -c 'device_config put input_native_boot velocitytracker_strategy impulse'",
            "rg -n 'setprop|pm uninstall' ~/projects/Absolute-max/omega_core",
        ):
            d = evaluate_tool_call({"toolCall": {"name": "run_command", "args": {"CommandLine": safe_uid}}}, paths=self.paths)
            self.assertEqual(d.decision, "allow", f"Unnecessary popup on safe command: {safe_uid} -> {d}")

        for bad_priv in (
            "su -c id",
            "rish -c 'pm disable-user com.android.systemui'",
            "rish -c 'device_config set_sync_disabled_for_tests persistent'",
            "rish -c 'setprop persist.sys.boot_test 0'",
            "rish -c 'wm density 999'",
            "rish -c 'cmd overlay disable android'",
        ):
            d = evaluate_tool_call({"toolCall": {"name": "run_command", "args": {"CommandLine": bad_priv}}}, paths=self.paths)
            self.assertEqual(d.decision, "force_ask", f"Missed real privilege gate on: {bad_priv} -> {d}")



    def test_zero_loss_superpowers_try_patch_bench_kv_http(self) -> None:
        # 1. h.try_patch rolls back byte-exact when verify fails, commits when verify passes
        bad_script = f"""
r_fail = h.try_patch(
    [{{"path": {str(self.f1)!r}, "target": "return a + b", "replacement": "return a + b + 999"}}],
    verify=lambda: False,
)
after_fail = h.read({str(self.f1)!r})["text"]
r_ok = h.try_patch(
    [{{"path": {str(self.f1)!r}, "target": "return a + b", "replacement": "return (a + b)"}}],
    verify=lambda: "(a + b)" in h.read({str(self.f1)!r})["text"],
)
after_ok = h.read({str(self.f1)!r})["text"]
result = {{"r_fail": r_fail, "after_fail": after_fail, "r_ok": r_ok, "after_ok": after_ok}}
"""
        res = run_codemode(bad_script, caller_ring=R2_WORKSPACE, paths=self.paths)
        self.assertTrue(res["ok"], res)
        d = res["result"]
        self.assertFalse(d["r_fail"]["ok"])
        self.assertTrue(d["r_fail"]["rolled_back"])
        self.assertIn("return a + b", d["after_fail"])
        self.assertTrue(d["r_ok"]["ok"])
        self.assertFalse(d["r_ok"]["rolled_back"])
        self.assertIn("return (a + b)", d["after_ok"])

        # 2. h.bench measures ms + deterministic output_sha256
        b_res = run_codemode(
            "result = h.bench(lambda: sum(range(200)), runs=4, warmup=1)",
            caller_ring=R0_READONLY,
            paths=self.paths,
        )
        self.assertTrue(b_res["ok"], b_res)
        self.assertTrue(b_res["result"]["ok"])
        self.assertEqual(len(b_res["result"]["output_sha256"]), 16)

        # 3. h.kv persistent WAL cache + R0 write gate
        r0_kv = run_codemode("result = h.kv('k1', {'v': 1})", caller_ring=R0_READONLY, paths=self.paths)
        self.assertFalse(r0_kv["result"]["ok"])
        r2_kv = run_codemode(
            "s = h.kv('k1', {'n': 7}, ttl=60); g = h.kv('k1'); d = h.kv('k1', delete=True); m = h.kv('k1'); result = (s, g, d, m)",
            caller_ring=R2_WORKSPACE,
            paths=self.paths,
        )
        self.assertTrue(r2_kv["ok"], r2_kv)
        s, g, dl, m_res = r2_kv["result"]
        self.assertTrue(s["ok"] and g["hit"] and g["value"]["n"] == 7 and dl["deleted"] and not m_res["hit"])

        # 4. h.http blocks R0_READONLY & invalid non-http schemes
        r0_http = run_codemode("result = h.http('https://example.com')", caller_ring=R0_READONLY, paths=self.paths)
        self.assertFalse(r0_http["result"]["ok"])
        bad_scheme = run_codemode("result = h.http('file:///etc/hosts')", caller_ring=R2_WORKSPACE, paths=self.paths)
        self.assertFalse(bad_scheme["result"]["ok"])

        # 5. h.chat_recall works cleanly against real (conv_id, title, heading, body) FTS5 schema
        import sqlite3
        con = sqlite3.connect(self.paths.vault_db)
        con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chats_fts USING fts5(conv_id, title, heading, body)")
        con.execute("INSERT INTO chats_fts(conv_id, title, heading, body) VALUES (?, ?, ?, ?)", ("c1", "Demo Chat", "voice:clip.ogg", "unique_omega_recall_token"))
        con.commit()
        con.close()
        cr = run_codemode("result = h.chat_recall('unique_omega_recall_token')", caller_ring=R0_READONLY, paths=self.paths)
        self.assertTrue(cr["ok"] and cr["result"]["ok"], cr)
        self.assertEqual(cr["result"]["count"], 1)
        self.assertEqual(cr["result"]["hits"][0]["heading"], "voice:clip.ogg")

    def test_muse_ring_gating_mocked_subprocess_and_spec_size(self) -> None:
        from unittest.mock import patch

        from omega_core.codemode import CODEMODE_TOOLS_SPEC, OmegaHarness
        from omega_core.router import classify_user_intent

        self.assertLess(len(CODEMODE_TOOLS_SPEC), 2800)
        self.assertLess(len(render_codemode_stubs()), 2800)
        self.assertLess(len(render_codemode_stubs(lang="ts")), 2800)

        coding = [r for r in classify_user_intent("fix and refactor the build") if r["intent"] == "CODING"]
        self.assertEqual(len(coding), 1)
        self.assertLess(len(coding[0]["directive"]), 160)
        self.assertIn("Gemini 4", coding[0]["directive"])
        self.assertIn("Muse Ember", coding[0]["directive"])
        self.assertIn("h.muse()", coding[0]["directive"])
        self.assertIn("opencode/muse-ember-1.1-free", coding[0]["directive"])

        fake = subprocess.CompletedProcess(
            args=["opencode", "run", "-m", "opencode/muse-ember-1.1-free", "write code"],
            returncode=0, stdout="muse-ok", stderr="",
        )
        for ring in (R0_READONLY, R1_SANDBOX):
            h = OmegaHarness(caller_ring=ring, paths=self.paths, cwd=self.work)
            with patch("omega_core.codemode.subprocess.run", return_value=fake) as mock_run:
                res = h.muse("write code")
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["model"], "opencode/muse-ember-1.1-free")
                mock_run.assert_not_called()

        h2 = OmegaHarness(caller_ring=R2_WORKSPACE, paths=self.paths, cwd=self.work)
        with patch("omega_core.codemode.subprocess.run", return_value=fake) as mock_run:
            res2 = h2.muse("write code", cwd=self.work)
            self.assertTrue(res2["ok"], res2)
            self.assertEqual(res2["rc"], 0)
            self.assertEqual(res2["stdout"], "muse-ok")
            self.assertEqual(res2["model"], "opencode/muse-ember-1.1-free")
            self.assertIn("ms", res2)
            args, kwargs = mock_run.call_args
            self.assertEqual(
                args[0],
                ["opencode", "run", "-m", "opencode/muse-ember-1.1-free", "write code"],
            )
            self.assertEqual(kwargs.get("cwd"), os.path.normpath(self.work))

        with patch("omega_core.codemode.subprocess.run", return_value=fake):
            res_cm = run_codemode(
                "result = h.muse('hi')", caller_ring=R2_WORKSPACE, paths=self.paths, cwd=self.work
            )
            self.assertTrue(res_cm["ok"], res_cm)
            self.assertTrue(res_cm["result"]["ok"], res_cm)
        res_r0 = run_codemode(
            "result = h.muse('hi')", caller_ring=R0_READONLY, paths=self.paths, cwd=self.work
        )
        self.assertTrue(res_r0["ok"], res_r0)
        self.assertFalse(res_r0["result"]["ok"], res_r0)

    def test_depth_gate_ignores_antigem_expansion_blocks(self) -> None:
        from omega_core.depth_gate import assess_depth

        crisp = (
            "Fixed omega_core/codemode.py because the subprocess ran outside the lock, "
            "which means rollback stays atomic. Verified 12/12 tests PASS in 42 ms at "
            "omega_core/codemode.py. This implies the gate holds, so the leverage is "
            "keeping specs compact. It would fail if the lock were held during subprocess."
        )
        expansion = (
            '<antigem-expansion command="">\n'
            + ("- filler coverage item\n" * 40)
            + "```\nraw dump payload\n```\n</antigem-expansion>"
        )
        with_exp = assess_depth(crisp + expansion)
        without = assess_depth(crisp)
        self.assertEqual(with_exp["chars"], without["chars"])
        self.assertEqual(with_exp["signals"], without["signals"])
        self.assertEqual(with_exp["coverage_only"], without["coverage_only"])
        self.assertLess(with_exp["chars"], len(crisp + expansion))

    def test_goal_drive_load_missing_no_error_log(self) -> None:
        from unittest.mock import patch

        from omega_core import goal_drive

        dp = goal_drive.drive_path(self.paths)
        if os.path.exists(dp):
            os.unlink(dp)
        calls: list[tuple] = []
        with patch.object(goal_drive, "_omega_swallow", lambda *a, **k: calls.append(a)):
            d = goal_drive.load(self.paths)
        self.assertEqual(d, {"active": False, "objective": "", "until": "", "attempts": 0})
        self.assertEqual(calls, [])

    def test_corpus_connect_importable_callable(self) -> None:
        from omega_core.corpus_store import _corpus_conn, corpus_connect

        self.assertIs(corpus_connect, _corpus_conn)
        db = os.path.join(self.work, "sub", "test_corpus.db")
        con = corpus_connect(db)
        try:
            names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn("docs", names)
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
