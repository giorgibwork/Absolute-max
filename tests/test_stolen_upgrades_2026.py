"""Ruthless unmocked tests for the 2026 stolen harness upgrades.

Covers clean-artifact relay (outer_loop + ralph_loop), the local SQLite
CodeGraph MCP server (multi-language indexing + both stdio framings), the
CLI power-kit wiring, and the critic blind-spot/structural audit footer.
All filesystem state lives under $TMPDIR-isolated temp directories.
"""
from __future__ import annotations

import inspect
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _make_tempdir(prefix: str) -> tempfile.TemporaryDirectory:
    base = os.environ.get("TMPDIR") or str(pathlib.Path.home() / ".antigem" / "tmp")
    pathlib.Path(base).mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(prefix=prefix, dir=base)


def _git(repo: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, timeout=30, check=True)


def _tool_text(resp: dict):
    return json.loads(resp["result"]["content"][0]["text"])


class TestRelayPromptLeakage(unittest.TestCase):
    def test_build_relay_prompt_carries_only_clean_artifacts(self) -> None:
        from omega_core.outer_loop import build_relay_prompt

        best_code = "VALUE = 7\n\ndef helper():\n    return VALUE\n"
        prompt = build_relay_prompt("pkg/mod.py", best_code, current_score=42.5, stretch_target=90.0)
        self.assertIn("pkg/mod.py", prompt)
        self.assertIn("42.5", prompt)
        self.assertIn("90.0", prompt)
        self.assertIn(best_code, prompt)
        for key in ("hypothesis", "old_str", "new_str"):
            self.assertIn(key, prompt)
        for leak in (
            "Recent candidate history",
            "candidate history",
            "errors.jsonl",
            "Distilled rules",
            "distilled",
            "hook_block",
            "SECRET_HISTORY_MARKER",
        ):
            self.assertNotIn(leak, prompt, prompt)

        no_stretch = build_relay_prompt("pkg/mod.py", best_code, current_score=1)
        self.assertNotIn("stretch_target", no_stretch)

        long_code = "x = 1\n" * 3000
        truncated = build_relay_prompt("m.py", long_code, current_score=1.0)
        self.assertIn(long_code[:6000], truncated)
        self.assertNotIn(long_code[:6000] + "x = 1\n", truncated)

        sig = inspect.signature(build_relay_prompt)
        self.assertEqual(list(sig.parameters)[:4], ["target_rel", "best_code", "current_score", "stretch_target"])


class TestOuterLoopRelayOnTempGitRepo(unittest.TestCase):
    def test_plateau_triggers_relay_then_winning_edit_accepted(self) -> None:
        import omega_core.llm_pool as llm_pool
        from omega_core.outer_loop import run_llm_outer_loop

        sig = inspect.signature(run_llm_outer_loop)
        self.assertTrue(sig.parameters["relay_mode"].default)
        self.assertEqual(sig.parameters["plateau_patience"].default, 2)
        self.assertIsNone(sig.parameters["stretch_target"].default)

        with _make_tempdir("stolen_outer_") as td:
            repo = pathlib.Path(td) / "repo"
            (repo / "tests").mkdir(parents=True)
            (repo / "mod.py").write_text("VALUE = 1\n\n\ndef helper():\n    return VALUE\n", encoding="utf-8")
            (repo / "tests" / "__init__.py").write_text("", encoding="utf-8")
            (repo / "tests" / "test_superagent_upgrades.py").write_text(
                "import unittest\n\nimport mod\n\n\n"
                "class TestValue(unittest.TestCase):\n"
                "    def test_value_is_two(self):\n"
                "        self.assertEqual(mod.VALUE, 2)\n",
                encoding="utf-8",
            )
            _git(repo, "init")
            _git(repo, "config", "user.email", "test@example.invalid")
            _git(repo, "config", "user.name", "Relay Test")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "baseline")

            prompts: list[str] = []

            def fake_llm(prompt, max_tokens=None, timeout_s=None, json_mode=None, **_kw):
                prompts.append(prompt)
                if len(prompts) < 3:
                    payload = {
                        "hypothesis": "stagnant tweak",
                        "old_str": "def helper():\n    return VALUE",
                        "new_str": "def helper():\n    return VALUE + 0",
                    }
                else:
                    payload = {"hypothesis": "winning fix", "old_str": "VALUE = 1", "new_str": "VALUE = 2"}
                return {"ok": True, "text": json.dumps(payload), "provider": "test-stub"}

            candidates = repo / "candidates"
            archive = repo / "archive.json"
            with mock.patch.object(llm_pool, "call_free_llm", fake_llm):
                res = run_llm_outer_loop(
                    "mod.py",
                    iters=3,
                    repo_root=repo,
                    candidates_dir=candidates,
                    archive_path=archive,
                    relay_mode=True,
                    plateau_patience=2,
                    stretch_target=99.0,
                )

            self.assertTrue(res.get("ok"), res)
            self.assertEqual(res.get("relay_resets"), 1, res)
            self.assertEqual(res.get("prompt_modes"), ["history", "history", "relay"], res)
            decisions = [r.get("decision") for r in res.get("iterations", [])]
            self.assertEqual(decisions, ["REJECTED", "REJECTED", "ACCEPTED"], res)
            self.assertEqual(len(prompts), 3, prompts)
            self.assertIn("Recent candidate history", prompts[0])
            self.assertIn("VALUE = 1", prompts[2])
            self.assertIn("99.0", prompts[2])
            for leak in ("Recent candidate history", "Distilled rules", "distilled"):
                self.assertNotIn(leak, prompts[2], prompts[2])
            # Relay tracking must never mutate the live repo file.
            self.assertIn("VALUE = 1", (repo / "mod.py").read_text(encoding="utf-8"))


class TestRalphLoopRelay(unittest.TestCase):
    def _write_stuck_script(self, work: pathlib.Path) -> pathlib.Path:
        script = work / "script.py"
        script.write_text(
            "import pathlib\nimport sys\n"
            "flag = pathlib.Path('fixed.flag')\n"
            "if flag.exists():\n"
            "    print('DONE_OK')\n"
            "    sys.exit(0)\n"
            "print('stuck_same_output')\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        return script

    def test_relay_on_livelock_recovers_and_logs_relay_reset(self) -> None:
        from omega_core.ralph_loop import run_ralph_loop

        with _make_tempdir("stolen_ralph_ok_") as td:
            root = pathlib.Path(td)
            work = root / "work"
            work.mkdir()
            script = self._write_stuck_script(work)
            clean = [sys.executable, "-c", "import pathlib; pathlib.Path('fixed.flag').write_text('ok')"]
            state = run_ralph_loop(
                "recover_job",
                [sys.executable, str(script)],
                cwd=str(work),
                max_iters=20,
                max_same_state=10,
                max_consecutive_failures=10,
                backoff_s=0,
                done_regex="DONE_OK",
                root=root / "ralph",
                relay_on_livelock=True,
                max_relay_resets=2,
                relay_clean_cmd=clean,
            )
            self.assertEqual(state.get("status"), "COMPLETED", state)
            self.assertEqual(state.get("relay_resets"), 1, state)
            history = (root / "ralph" / "recover_job" / "history.jsonl").read_text(encoding="utf-8")
            self.assertIn("relay_reset", history)
            rows = [json.loads(ln) for ln in history.splitlines() if ln.strip()]
            self.assertTrue(any(r.get("event") == "relay_reset" for r in rows), rows)

    def test_default_without_relay_still_halts_livelock_abort(self) -> None:
        from omega_core.ralph_loop import run_ralph_loop

        with _make_tempdir("stolen_ralph_default_") as td:
            root = pathlib.Path(td)
            work = root / "work"
            work.mkdir()
            script = self._write_stuck_script(work)
            state = run_ralph_loop(
                "default_job",
                [sys.executable, str(script)],
                cwd=str(work),
                max_iters=20,
                max_same_state=10,
                max_consecutive_failures=10,
                backoff_s=0,
                done_regex="DONE_OK",
                root=root / "ralph",
            )
            self.assertEqual(state.get("status"), "LIVELOCK_ABORT", state)
            self.assertEqual(state.get("relay_resets"), 0, state)

    def test_relay_exhaustion_falls_back_to_stuck_loop(self) -> None:
        from omega_core.ralph_loop import run_ralph_loop

        with _make_tempdir("stolen_ralph_exhaust_") as td:
            root = pathlib.Path(td)
            work = root / "work"
            work.mkdir()
            script = self._write_stuck_script(work)
            state = run_ralph_loop(
                "exhaust_job",
                [sys.executable, str(script)],
                cwd=str(work),
                max_iters=20,
                max_same_state=3,
                max_consecutive_failures=10,
                backoff_s=0,
                root=root / "ralph",
                relay_on_livelock=True,
                max_relay_resets=1,
                relay_clean_cmd=[sys.executable, "-c", "pass"],
            )
            self.assertEqual(state.get("status"), "STUCK_LOOP", state)
            self.assertEqual(state.get("relay_resets"), 1, state)

    def test_signature_defaults_preserve_existing_behavior(self) -> None:
        from omega_core.ralph_loop import run_ralph_loop

        sig = inspect.signature(run_ralph_loop)
        self.assertFalse(sig.parameters["relay_on_livelock"].default)
        self.assertEqual(sig.parameters["max_relay_resets"].default, 2)
        self.assertIsNone(sig.parameters["relay_clean_cmd"].default)


class TestCodeGraphMultiLanguageAndMCP(unittest.TestCase):
    def _write_sources(self, src: pathlib.Path) -> dict[str, pathlib.Path]:
        src.mkdir(parents=True, exist_ok=True)
        files = {
            "app.py": src / "app.py",
            "web.ts": src / "web.ts",
            "app.kt": src / "app.kt",
            "lib.rs": src / "lib.rs",
            "script.js": src / "script.js",
        }
        files["app.py"].write_text(
            "def helper_py():\n    return 1\n\n\ndef main_py():\n    return helper_py()\n",
            encoding="utf-8",
        )
        files["web.ts"].write_text(
            "export function helperTs(name: string): string {\n"
            '  return "hi " + name;\n'
            "}\n\n"
            "export function greetTs(name: string): string {\n"
            "  return helperTs(name);\n"
            "}\n\n"
            "export class Greeter {\n"
            "  greet(name: string): string {\n"
            "    return helperTs(name);\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        files["app.kt"].write_text(
            "fun helperKt(): Int {\n    return 42\n}\n\n"
            "fun mainKt(): Int {\n    return helperKt()\n}\n\n"
            "class ServiceKt {\n"
            "    fun runKt(): Int {\n"
            "        return helperKt()\n"
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        files["lib.rs"].write_text(
            "pub fn helper_rs() -> i32 {\n    42\n}\n\n"
            "pub fn main_rs() -> i32 {\n    helper_rs()\n}\n\n"
            "pub struct ThingRs {\n    pub value: i32,\n}\n\n"
            "impl ThingRs {\n"
            "    pub fn run_rs(&self) -> i32 {\n"
            "        helper_rs()\n"
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        files["script.js"].write_text(
            "export function helperJs() {\n  return 1;\n}\n\n"
            "export function mainJs() {\n  return helperJs();\n}\n",
            encoding="utf-8",
        )
        return files

    def test_multilanguage_indexing_in_process(self) -> None:
        from omega_core import get_paths
        from omega_core.codegraph import CodeGraph

        with _make_tempdir("stolen_cg_") as td:
            root = pathlib.Path(td)
            src = root / "src"
            files = self._write_sources(src)
            graph = CodeGraph(get_paths(omega_home=str(root / "dbhome")))
            try:
                out = graph.index_directory(str(src))
                self.assertGreaterEqual(out.get("files_indexed", 0), 5, out)
                self.assertEqual(out.get("errors"), 0, out)
                for query in ("helper_py", "helperTs", "Greeter", "helperKt", "helper_rs", "ThingRs", "helperJs"):
                    hits = graph.find_symbol(query)
                    self.assertTrue(hits, f"no symbol for {query}")
                    self.assertTrue(any(h.get("name") == query for h in hits), (query, hits))
                outline = graph.file_outline(str(files["web.ts"]))
                self.assertTrue(any(s.get("qualname") == "helperTs" for s in outline), outline)
                self.assertTrue(any("Greeter" in s.get("qualname", "") for s in outline), outline)
                path = graph.call_path("greetTs", "helperTs")
                self.assertTrue(path.get("found"), path)
                self.assertIn("helperTs", path.get("path", []))
                blast = graph.blast_radius("helperTs")
                self.assertTrue(
                    any("greetTs" in x.get("symbol", "") for x in blast.get("impacted_symbols", [])),
                    blast,
                )
            finally:
                graph.close()

    def _mcp_messages(self, src: pathlib.Path, ts_path: pathlib.Path, offset: int = 0) -> list[dict]:
        return [
            {"jsonrpc": "2.0", "id": 1 + offset, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            {"jsonrpc": "2.0", "id": 2 + offset, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3 + offset, "method": "tools/call",
             "params": {"name": "codegraph_index", "arguments": {"root_dir": str(src)}}},
            {"jsonrpc": "2.0", "id": 4 + offset, "method": "tools/call",
             "params": {"name": "codegraph_find_symbol", "arguments": {"query": "helperTs"}}},
            {"jsonrpc": "2.0", "id": 5 + offset, "method": "tools/call",
             "params": {"name": "codegraph_file_outline", "arguments": {"file_path": str(ts_path)}}},
            {"jsonrpc": "2.0", "id": 6 + offset, "method": "tools/call",
             "params": {"name": "codegraph_blast_radius", "arguments": {"symbol_name": "helperTs"}}},
            {"jsonrpc": "2.0", "id": 7 + offset, "method": "tools/call",
             "params": {"name": "codegraph_call_path",
                        "arguments": {"src_symbol": "greetTs", "dst_symbol": "helperTs"}}},
            {"jsonrpc": "2.0", "id": 8 + offset, "method": "ping", "params": {}},
        ]

    def _assert_mcp_responses(self, by_id: dict, offset: int = 0) -> None:
        init = by_id[1 + offset]["result"]
        self.assertEqual(init["protocolVersion"], "2024-11-05", init)
        self.assertEqual(init["serverInfo"], {"name": "omega-codegraph", "version": "1.0.0"}, init)
        self.assertEqual(init["capabilities"], {"tools": {}}, init)
        tools = by_id[2 + offset]["result"]["tools"]
        self.assertEqual(
            {t["name"] for t in tools},
            {
                "codegraph_index", "codegraph_find_symbol", "codegraph_file_outline",
                "codegraph_trace_callers", "codegraph_blast_radius", "codegraph_call_path",
                "codegraph_read_symbol", "codegraph_relations", "codegraph_impacted_tests",
                "raw_describe_sessions", "raw_fts_search", "raw_sql_query", "raw_read_event",
            },
            tools,
        )
        for t in tools:
            self.assertEqual(t["inputSchema"].get("type"), "object", t)
        self.assertFalse(by_id[3 + offset]["result"]["isError"], by_id[3 + offset])
        self.assertFalse(by_id[4 + offset]["result"]["isError"], by_id[4 + offset])
        found = _tool_text(by_id[4 + offset])
        self.assertTrue(any(h.get("name") == "helperTs" for h in found), found)
        outline = _tool_text(by_id[5 + offset])
        self.assertTrue(any(s.get("qualname") == "helperTs" for s in outline), outline)
        blast = _tool_text(by_id[6 + offset])
        self.assertTrue(any("greetTs" in x.get("symbol", "") for x in blast.get("impacted_symbols", [])), blast)
        cpath = _tool_text(by_id[7 + offset])
        self.assertTrue(cpath.get("found"), cpath)
        self.assertEqual(by_id[8 + offset]["result"], {})

    def test_stdio_mcp_newline_and_content_length_framing(self) -> None:
        with _make_tempdir("stolen_mcp_") as td:
            root = pathlib.Path(td)
            src = root / "src"
            files = self._write_sources(src)
            db_home = root / "mcpdb"
            server = [sys.executable, str(REPO / "omega_core" / "codegraph_mcp.py"), "--db-home", str(db_home)]

            msgs = self._mcp_messages(src, files["web.ts"])
            newline_input = ("\n".join(json.dumps(m) for m in msgs) + "\n").encode("utf-8")
            proc = subprocess.run(server, input=newline_input, capture_output=True, timeout=60, cwd=str(REPO))
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
            by_id = {}
            for line in proc.stdout.decode("utf-8").splitlines():
                if line.strip():
                    resp = json.loads(line)
                    by_id[resp["id"]] = resp
            self._assert_mcp_responses(by_id)

            framed_input = b""
            for m in msgs:
                body = json.dumps(m).encode("utf-8")
                framed_input += b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
            proc2 = subprocess.run(server, input=framed_input, capture_output=True, timeout=60, cwd=str(REPO))
            self.assertEqual(proc2.returncode, 0, proc2.stderr.decode("utf-8", "replace"))
            data = proc2.stdout
            by_id2: dict = {}
            pos = 0
            while pos < len(data):
                sep = data.find(b"\r\n\r\n", pos)
                self.assertNotEqual(sep, -1, data[pos:pos + 200])
                header = data[pos:sep].decode("utf-8", "replace")
                length = None
                for hline in header.splitlines():
                    if hline.lower().startswith("content-length:"):
                        length = int(hline.split(":", 1)[1].strip())
                self.assertIsNotNone(length, header)
                body = data[sep + 4: sep + 4 + length]
                resp = json.loads(body.decode("utf-8"))
                by_id2[resp["id"]] = resp
                pos = sep + 4 + length
            self._assert_mcp_responses(by_id2)

    def test_handle_jsonrpc_message_direct_and_unknown_tool(self) -> None:
        from omega_core import get_paths
        from omega_core.codegraph import CodeGraph
        from omega_core.codegraph_mcp import handle_jsonrpc_message

        with _make_tempdir("stolen_mcp_direct_") as td:
            graph = CodeGraph(get_paths(omega_home=td))
            try:
                self.assertIsNone(
                    handle_jsonrpc_message({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, graph)
                )
                ping = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 9, "method": "ping", "params": {}}, graph)
                self.assertEqual(ping["result"], {}, ping)
                bad = handle_jsonrpc_message(
                    {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                     "params": {"name": "no_such_tool", "arguments": {}}},
                    graph,
                )
                self.assertTrue(bad["result"]["isError"], bad)
                bad_args = handle_jsonrpc_message(
                    {"jsonrpc": "2.0", "id": 11, "method": "tools/call",
                     "params": {"name": "codegraph_find_symbol", "arguments": {}}},
                    graph,
                )
                self.assertTrue(bad_args["result"]["isError"], bad_args)
                unknown = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 12, "method": "bogus"}, graph)
                self.assertEqual(unknown["error"]["code"], -32601, unknown)
            finally:
                graph.close()


class TestCliCodegraphMcpWiring(unittest.TestCase):
    def test_codegraph_mcp_help_exits_zero_and_top_level_stays_le_30(self) -> None:
        from omega_core import cli as cli_mod

        proc = subprocess.run(
            [sys.executable, "-m", "omega_core.cli", "codegraph-mcp", "--help"],
            capture_output=True, text=True, timeout=30, cwd=str(REPO),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("codegraph-mcp", proc.stdout)
        self.assertIn("--db-home", proc.stdout)

        self.assertIn("codegraph-mcp", cli_mod._POWER_KIT_CMDS)
        parser = cli_mod.build_parser()
        top_choices: set[str] = set()
        for action in parser._actions:
            choices = getattr(action, "choices", None)
            if isinstance(choices, dict) and "status" in choices:
                top_choices = set(choices)
        self.assertLessEqual(len(top_choices), 30, sorted(top_choices))
        self.assertNotIn("codegraph-mcp", top_choices)

        args = cli_mod._build_power_kit_parser().parse_args(["codegraph-mcp", "--db-home", "/some/db"])
        self.assertEqual(args.cmd, "codegraph-mcp", args)
        self.assertIs(args.func, cli_mod.cmd_codegraph_mcp, args)


class TestCriticBlindSpotAudit(unittest.TestCase):
    def test_audit_blind_spots_detects_unchecked_surfaces(self) -> None:
        from omega_core.critic import audit_blind_spots

        res = audit_blind_spots(
            "Fix the security race in the daemon hooks and verify live",
            "Fixed it. This is a structural impossibility: you cannot cut latency without breaking "
            "the ordering invariant. Security work is a trade-off governed by a conservation law.",
            tool_events=["read_file:login.py"],
            failed_tools=["shell:pytest failed"],
        )
        self.assertEqual(set(res), {"blind_spots", "structural_impossibilities"}, res)
        blob = " ".join(res["blind_spots"]).lower()
        self.assertIn("test", blob)
        self.assertIn("verification", blob)
        self.assertIn("failed", blob)
        self.assertTrue(
            any(k in blob for k in ("security", "race", "daemon", "hook", "concurrency")), res["blind_spots"]
        )
        struct_blob = " ".join(res["structural_impossibilities"]).lower()
        self.assertIn("structural impossibility", struct_blob)
        self.assertIn("invariant", struct_blob)
        self.assertIn("trade-off", struct_blob)
        self.assertIn("conservation law", struct_blob)

    def test_audit_blind_spots_clean_when_verified(self) -> None:
        from omega_core.critic import audit_blind_spots, format_audit_footer

        res = audit_blind_spots(
            "Fix a typo in the readme",
            "Fixed the typo in README.md.",
            tool_events=["run:pytest tests -q", "curl -s https://example.invalid live check"],
        )
        self.assertEqual(res["blind_spots"], [], res)
        footer = format_audit_footer(res)
        self.assertIn("Blind Spots:", footer)
        self.assertIn("Structural Limits", footer)
        footer2 = format_audit_footer(
            {"blind_spots": ["no test/verification run observed"], "structural_impossibilities": ["cannot x without breaking y invariant"]}
        )
        self.assertIn("no test/verification run observed", footer2)
        self.assertIn("invariant", footer2)

    def test_deterministic_and_merged_critique_carry_audit_keys(self) -> None:
        from omega_core.critic import (
            CRITIC_JSON_SCHEMA,
            _build_hostile_critic_prompt,
            critique_response,
            deterministic_critique,
        )

        clean = deterministic_critique(
            "Fix a typo in the readme",
            "Fixed the typo in README.md: titel -> title (12 ms).",
            tool_events=["run:pytest tests -q"],
        )
        self.assertIn("blind_spots", clean)
        self.assertIn("structural_impossibilities", clean)
        self.assertIsInstance(clean["blind_spots"], list)
        self.assertEqual(clean["verdict"], "PASS", clean)

        prompt = _build_hostile_critic_prompt("req", "draft", None, None)
        self.assertIn("blind_spots", prompt)
        self.assertIn("structural_impossibilities", prompt)

        self.assertIn("blind_spots", CRITIC_JSON_SCHEMA["properties"])
        self.assertIn("structural_impossibilities", CRITIC_JSON_SCHEMA["properties"])
        self.assertNotIn("blind_spots", CRITIC_JSON_SCHEMA["required"])
        self.assertNotIn("structural_impossibilities", CRITIC_JSON_SCHEMA["required"])
        self.assertEqual(CRITIC_JSON_SCHEMA["properties"]["blind_spots"]["type"], "array")

        def fake_invoker(_model, _prompt, _timeout):
            return {
                "ok": True,
                "structured_output": {
                    "verdict": "PASS",
                    "score": 0.9,
                    "missed_requirements": [],
                    "unverified_claims": [],
                    "defects": [],
                    "critique": "mock clean",
                },
            }

        merged = critique_response(
            "Fix a typo in the readme",
            "Fixed the typo in README.md: titel -> title (12 ms).",
            tool_events=["run:pytest tests -q"],
            use_llm=True,
            invoker=fake_invoker,
        )
        self.assertEqual(merged.get("verdict"), "PASS", merged)
        self.assertIn("blind_spots", merged)
        self.assertIn("structural_impossibilities", merged)


if __name__ == "__main__":
    unittest.main()
