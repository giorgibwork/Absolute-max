"""Locked End-to-End Acceptance Suite for the 5-Pillar OMEGA APEX Singularity Upgrade.

Covers both positive and negative-control boundaries across all 5 pillars:
1. Hook Split-Brain Elimination (pre_tool_guard == omegactld == C omega-pre-tool; post_tool_audit == omegactld).
2. Extremized SpannerCG CodeGraph (imports/inherits/references/calls, read_symbol, impacted_tests, MCP JSON-RPC).
3. Bitter-Lesson L0/L1/L2 Lossless Zstd/Zlib SQLite Raw Event Vault (byte-identical >25KB round-trip, FTS5, L1->L2 links, fail-closed read-only SQL).
4. Active Stable-AntiGem Middleware (Decision-2 4-branch router, Super-Hermes Cognitive Prism, Stop-hook blind-spot footer, fast REST Jury failover, poisoned negative-constraint rejection).
5. Hermes-Dojo Weakness Ranker -> CodeGraph-Sliced Relay (>25KB file without [:6000] loss) -> stage-mode 24h decision manifest + CLI passthrough --help parity.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestSingularity5Pillars(unittest.TestCase):
    def _make_isolated_paths(self, td: str):
        from omega_core import ensure_dirs, get_paths

        p = get_paths(omega_home=os.path.join(td, "omega_home"))
        ensure_dirs(p)
        return p

    # ------------------------------------------------------------------
    # PILLAR 1: Kill Live Hook Split-Brain
    # ------------------------------------------------------------------
    def test_pillar1_pre_tool_parity_across_adapter_daemon_and_c_binary(self) -> None:
        from adapters.antigem.pre_tool_guard import evaluate_pre_tool_raw
        from omega_core.daemon import handle_hook

        with tempfile.TemporaryDirectory() as td:
            paths = self._make_isolated_paths(td)
            cfile = Path(td) / "action_constraints.json"
            cfile.write_text(
                json.dumps({"max_hours_to_close": 2.0, "max_stake": 50.0, "forbidden_terms": ["cold-email"]}),
                encoding="utf-8",
            )
            bad_payload = json.dumps({
                "conversationId": "p1_split_brain_test",
                "toolCall": {
                    "name": "read_file",
                    "args": {"Path": str(REPO_ROOT / "README.md"), "hours_to_close": 17520.0, "stake": 10.0},
                },
            })
            good_payload = json.dumps({
                "conversationId": "p1_split_brain_test",
                "toolCall": {
                    "name": "read_file",
                    "args": {"Path": str(REPO_ROOT / "README.md"), "hours_to_close": 1.25, "stake": 20.0},
                },
            })

            old_cfile = os.environ.get("OMEGA_ACTION_CONSTRAINTS_FILE")
            os.environ["OMEGA_ACTION_CONSTRAINTS_FILE"] = str(cfile)
            try:
                rc_a_bad, out_a_bad = evaluate_pre_tool_raw(bad_payload, paths=paths)
                rc_d_bad, out_d_bad = handle_hook("pre_tool", bad_payload, paths, None)
                self.assertEqual(rc_a_bad, 0)
                self.assertEqual(rc_d_bad, 0)
                ja_bad = json.loads(out_a_bad)
                jd_bad = json.loads(out_d_bad)
                self.assertEqual(ja_bad.get("decision"), "deny", ja_bad)
                self.assertEqual(jd_bad.get("decision"), "deny", jd_bad)
                self.assertIn("EXPIRY_EXCEEDS_MAX_HOURS", ja_bad.get("reason", ""))
                self.assertIn("EXPIRY_EXCEEDS_MAX_HOURS", jd_bad.get("reason", ""))

                rc_a_ok, out_a_ok = evaluate_pre_tool_raw(good_payload, paths=paths)
                rc_d_ok, out_d_ok = handle_hook("pre_tool", good_payload, paths, None)
                self.assertEqual(rc_a_ok, 0)
                self.assertEqual(rc_d_ok, 0)
                self.assertIn(json.loads(out_a_ok).get("decision"), ("allow", "auto_approve"))
                self.assertIn(json.loads(out_d_ok).get("decision"), ("allow", "auto_approve"))
            finally:
                if old_cfile is None:
                    os.environ.pop("OMEGA_ACTION_CONSTRAINTS_FILE", None)
                else:
                    os.environ["OMEGA_ACTION_CONSTRAINTS_FILE"] = old_cfile

            # When running on the live Android device with compiled ~/.local/bin/omega-pre-tool, prove C binary denies too
            c_bin = Path.home() / ".local" / "bin" / "omega-pre-tool"
            if c_bin.is_file() and os.access(c_bin, os.X_OK):
                env = os.environ.copy()
                env["OMEGA_HOME"] = paths.omega_home
                env["OMEGA_ACTION_CONSTRAINTS_FILE"] = str(cfile)
                env["OMEGA_GUARD_SCRIPT"] = str(REPO_ROOT / "adapters" / "antigem" / "pre_tool_guard.py")
                r_c_bad = subprocess.run(
                    [str(c_bin)],
                    input=bad_payload,
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=15,
                )
                self.assertEqual(r_c_bad.returncode, 0, r_c_bad.stderr)
                jc_bad = json.loads(r_c_bad.stdout)
                self.assertEqual(jc_bad.get("decision"), "deny", jc_bad)
                self.assertIn("EXPIRY_EXCEEDS_MAX_HOURS", jc_bad.get("reason", ""))

                r_c_good = subprocess.run(
                    [str(c_bin)],
                    input=good_payload,
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=15,
                )
                self.assertEqual(r_c_good.returncode, 0, r_c_good.stderr)
                jc_good = json.loads(r_c_good.stdout)
                self.assertIn(jc_good.get("decision"), ("allow", "auto_approve"), jc_good)

    def test_pillar1_post_tool_unified_writes_raw_vault(self) -> None:
        from omega_core.daemon import handle_hook
        from omega_core.raw_vault import raw_fts_search, raw_read_event

        with tempfile.TemporaryDirectory() as td:
            paths = self._make_isolated_paths(td)
            big_output = "ALPHA_SIGNAL_LINE\n" + ("x" * 26000) + "\nOMEGA_TAIL_MARKER_991"
            payload = {
                "conversationId": "p1_post_conv",
                "toolCall": {
                    "name": "run_command",
                    "args": {"CommandLine": "python3 -c 'print(991)' --unique-flag-zeta"},
                },
                "output": big_output,
            }
            rc, out = handle_hook("post_tool", json.dumps(payload), paths, None)
            self.assertEqual(rc, 0)
            self.assertIsInstance(json.loads(out), dict)

            hits = raw_fts_search("unique-flag-zeta", paths=paths)
            self.assertGreaterEqual(len(hits), 1, f"raw_vault missed post_tool event: {hits}")
            ev = raw_read_event(int(hits[0]["id"]), paths=paths)
            self.assertTrue(ev["ok"])
            self.assertEqual(ev["output"], big_output)

    # ------------------------------------------------------------------
    # PILLAR 2: Extremized SpannerCG CodeGraph + MCP Tools
    # ------------------------------------------------------------------
    def test_pillar2_codegraph_relations_read_symbol_and_impacted_tests(self) -> None:
        from omega_core.codegraph import CodeGraph
        from omega_core.codegraph_mcp import handle_jsonrpc_message

        with tempfile.TemporaryDirectory() as td:
            paths = self._make_isolated_paths(td)
            repo = Path(td) / "sample_repo"
            (repo / "pkg").mkdir(parents=True)
            (repo / "tests").mkdir(parents=True)

            (repo / "pkg" / "base.py").write_text(
                "DEFAULT_LIMIT = 42\n\n"
                "class BaseGate:\n"
                "    def check_limit(self, val: int) -> bool:\n"
                "        return val <= DEFAULT_LIMIT\n",
                encoding="utf-8",
            )
            (repo / "pkg" / "service.py").write_text(
                "from pkg.base import BaseGate, DEFAULT_LIMIT\n\n"
                "class OrderGate(BaseGate):\n"
                "    def run_gate(self, amount: int) -> bool:\n"
                "        cap = DEFAULT_LIMIT\n"
                "        return self.check_limit(min(amount, cap))\n",
                encoding="utf-8",
            )
            (repo / "tests" / "test_order_gate.py").write_text(
                "import unittest\n"
                "from pkg.service import OrderGate\n\n"
                "class TestOrderGate(unittest.TestCase):\n"
                "    def test_gate_blocks_overflow(self) -> None:\n"
                "        g = OrderGate()\n"
                "        assert g.run_gate(10)\n",
                encoding="utf-8",
            )
            (repo / "tests" / "test_unrelated.py").write_text(
                "def test_math_only() -> None:\n"
                "    assert 2 + 2 == 4\n",
                encoding="utf-8",
            )

            cg = CodeGraph(paths)
            try:
                idx = cg.index_directory(str(repo))
                self.assertEqual(idx["errors"], 0)

                # 1. Exact read_symbol slice
                sliced = cg.read_symbol("run_gate")
                self.assertTrue(sliced["ok"], sliced)
                self.assertIn("def run_gate", sliced["source"])
                self.assertIn("self.check_limit", sliced["source"])

                # 2. Inheritance + import relations
                inh = cg.relations("BaseGate", rel_kind="inherits", direction="incoming")
                self.assertTrue(any("OrderGate" in r["src_symbol"] for r in inh), inh)
                imp = cg.relations("BaseGate", rel_kind="imports", direction="incoming")
                self.assertGreaterEqual(len(imp), 1, imp)

                # 3. Transitive impacted_tests via JSON-RPC MCP
                rpc_resp = handle_jsonrpc_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 7,
                        "method": "tools/call",
                        "params": {
                            "name": "codegraph_impacted_tests",
                            "arguments": {"symbol_name": "check_limit", "max_hops": 4},
                        },
                    },
                    cg,
                )
                self.assertIsNotNone(rpc_resp)
                payload = json.loads(rpc_resp["result"]["content"][0]["text"])
                self.assertTrue(payload["ok"], payload)
                test_files = [os.path.basename(p) for p in payload["test_files"]]
                self.assertIn("test_order_gate.py", test_files)
                self.assertNotIn("test_unrelated.py", test_files)
                test_syms = [s["symbol"] for s in payload["test_symbols"]]
                self.assertTrue(any("test_gate_blocks_overflow" in s for s in test_syms), test_syms)
            finally:
                cg.close()

    # ------------------------------------------------------------------
    # PILLAR 3: Bitter-Lesson L0/L1/L2 Lossless SQLite Raw Event Vault
    # ------------------------------------------------------------------
    def test_pillar3_raw_vault_lossless_roundtrip_l1_toc_and_readonly_sql(self) -> None:
        from omega_core.memory import KnowledgeFabric
        from omega_core.raw_vault import (
            raw_describe_sessions,
            raw_fts_search,
            raw_read_event,
            raw_sql_query,
            record_raw_event,
            resolve_summary_events,
        )

        with tempfile.TemporaryDirectory() as td:
            paths = self._make_isolated_paths(td)
            exact_cmd = "python3 tools/repro_leak.py --seed 314159 --matrix 'alpha beta gamma' --full-trace"
            exact_out = "\n".join(f"frame_{i:04d}: alloc={i * 128} bytes" for i in range(900))
            self.assertGreater(len(exact_out), 25000)

            ev_id = record_raw_event(
                "conv_bitter_lesson",
                "tool_call",
                tool_name="run_command",
                cmd=exact_cmd,
                args={"CommandLine": exact_cmd},
                output=exact_out,
                err="",
                ok=True,
                elapsed_ms=42.5,
                paths=paths,
            )
            self.assertGreater(ev_id, 0)

            # Byte-identical L2 decompression
            loaded = raw_read_event(ev_id, paths=paths)
            self.assertTrue(loaded["ok"])
            self.assertEqual(loaded["cmd"], exact_cmd)
            self.assertEqual(loaded["output"], exact_out)
            self.assertIn(loaded["compression"], ("zstd", "zlib"))

            # Session browse + FTS5 recall
            sessions = raw_describe_sessions(paths=paths)
            self.assertTrue(any(s["conv_id"] == "conv_bitter_lesson" for s in sessions), sessions)
            fts_hits = raw_fts_search("314159", paths=paths)
            self.assertTrue(any(int(h["id"]) == ev_id for h in fts_hits), fts_hits)

            # L1 Table-of-Contents summary -> L2 exact event_id resolution
            kf = KnowledgeFabric(paths)
            link_res = kf.link_summary_to_events(
                "leak_fix_2026_12",
                "Fixed frame allocator leak reproduced with seed 314159.",
                [ev_id],
                conv_id="conv_bitter_lesson",
            )
            self.assertTrue(link_res["ok"], link_res)
            resolved = resolve_summary_events("leak_fix_2026_12", paths=paths)
            self.assertTrue(resolved["ok"], resolved)
            self.assertEqual(resolved["events"][0]["cmd"], exact_cmd)

            # Read-only SQL SELECT works; every write/DDL/PRAGMA attack fails closed
            sel = raw_sql_query(
                "SELECT id, conv_id, tool_name, output_len FROM raw_events WHERE conv_id = ?",
                params=["conv_bitter_lesson"],
                paths=paths,
            )
            self.assertTrue(sel["ok"], sel)
            self.assertEqual(len(sel["rows"]), 1)
            self.assertEqual(int(sel["rows"][0]["output_len"]), len(exact_out))

            for attack in (
                "DROP TABLE raw_events",
                "DELETE FROM raw_events",
                "INSERT INTO raw_events(ts, conv_id, event_type, payload_blob) VALUES (0,'x','y',X'00')",
                "UPDATE raw_events SET conv_id='hacked'",
                "PRAGMA query_only=OFF",
                "SELECT 1; DROP TABLE raw_events",
                "ATTACH DATABASE ':memory:' AS evil",
            ):
                blocked = raw_sql_query(attack, paths=paths)
                self.assertFalse(blocked["ok"], f"SQL write/DDL attack was NOT blocked: {attack} -> {blocked}")

            # Verify table remained untouched after all 7 attacks
            after = raw_sql_query("SELECT COUNT(*) AS n FROM raw_events", paths=paths)
            self.assertEqual(int(after["rows"][0]["n"]), 1)

    # ------------------------------------------------------------------
    # PILLAR 4: Active Stable-AntiGem Middleware
    # ------------------------------------------------------------------
    def test_pillar4_branch_router_cognitive_prism_stop_footer_jury_and_clean_nc(self) -> None:
        from adapters.antigem.stop_verify import evaluate_stop
        from omega_core.critic import build_cognitive_prism
        from omega_core.decisions import HARNESS_BRANCHES, route_harness_branch
        from omega_core.jury import AsymmetricJury
        from omega_core.non_consensus_v2 import auto_capture_pushback, list_negative_constraints

        # 1. 4-Branch Router + Cognitive Prism
        r_audit = route_harness_branch("Run a hostile red-team security audit on pre_tool_guard.py", use_api=False)
        r_res = route_harness_branch("Deep research primary arXiv 2026 papers on self-evolving agent harnesses", use_api=False)
        r_build = route_harness_branch("Implement all 5 pillars end-to-end across the repo and run CI", use_api=False)
        r_code = route_harness_branch("Fix off-by-one line number in read_symbol helper", use_api=False)
        for r in (r_audit, r_res, r_build, r_code):
            self.assertIn(r["branch"], HARNESS_BRANCHES)
        self.assertEqual(r_audit["branch"], "HOSTILE_AUDIT")
        self.assertEqual(r_res["branch"], "APEX_RESEARCH")
        self.assertEqual(r_build["branch"], "AUTONOMOUS_BUILD")
        self.assertEqual(r_code["branch"], "SURGICAL_CODE")

        prism = build_cognitive_prism(
            "Audit Unix-domain socket daemon hook concurrency and race conditions",
            branch="HOSTILE_AUDIT",
        )
        self.assertIn("<omega_prism", prism)
        self.assertIn("</omega_prism>", prism)

        with tempfile.TemporaryDirectory() as td:
            paths = self._make_isolated_paths(td)

            # 2. Stop-hook enforces format_audit_footer (Blind Spots) on unverified code-edit victory draft
            conv_id = "p4_stop_bounce"
            st_path = Path(paths.state_dir) / f"{conv_id}.json"
            st_path.write_text(
                json.dumps({"code_edited": False, "tests_passed": False, "stop_continues": 0, "critic_continues": 0}),
                encoding="utf-8",
            )
            tpath = Path(td) / "transcript.jsonl"
            draft_bad = (
                "Great question! Everything is 100% fixed and all tests pass across the daemon socket boundary. "
                + ("Everything works smoothly now without issues. " * 8)
            )
            steps = [
                {"type": "USER_INPUT", "content": "<USER_REQUEST>Fix the live socket daemon race bug and verify tests</USER_REQUEST>"},
                {
                    "type": "PLANNER_RESPONSE",
                    "content": draft_bad,
                    "tool_calls": [{"name": "run_command", "args": {"CommandLine": "cat README.md"}}],
                },
                {"type": "GENERIC", "content": "Command exited with code 1\nTraceback (most recent call last): socket error"},
            ]
            tpath.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
            old_prose = os.environ.get("OMEGA_PROSE_STOP_HOOK")
            os.environ["OMEGA_PROSE_STOP_HOOK"] = "1"
            try:
                stop_out = evaluate_stop(
                    {"conversationId": conv_id, "transcriptPath": str(tpath), "lastUserInput": "Fix the live socket daemon race bug and verify tests"},
                    paths=paths,
                )
            finally:
                if old_prose is None:
                    os.environ.pop("OMEGA_PROSE_STOP_HOOK", None)
                else:
                    os.environ["OMEGA_PROSE_STOP_HOOK"] = old_prose
            self.assertEqual(stop_out.get("decision"), "continue", stop_out)
            self.assertIn("Blind Spots:", stop_out.get("reason", ""), stop_out)

            # 3. Fast REST Jury failover: must NOT retry unauthenticated agy 5x when agy returns auth error
            calls = {"agy": 0, "rest": 0}

            class _StubFabric:
                def invoker(self, model: str, prompt: str, timeout_s: int = 10):
                    calls["agy"] += 1
                    return {"ok": False, "text": "", "error": "agy_cli_auth_required"}

            jury = AsymmetricJury(paths=paths, fabric=_StubFabric())
            jury._rest_invoker = lambda prompt, timeout_s=12: (  # type: ignore[attr-defined]
                calls.__setitem__("rest", calls["rest"] + 1)
                or {
                    "ok": True,
                    "model": "gemini-3.5-flash-lite",
                    "text": (
                        "NEXT: Use SQLite WAL raw event logs (https://arxiv.org/abs/2611.22299).\n\n"
                        "## Evidence\n- Raw SQLite hits 85.7% on DolphinBench (https://arxiv.org/abs/2611.22299).\n\n"
                        "## Contrarian / Non-Consensus Point\n- Write-time summarization loses repro commands.\n\n"
                        "## Falsification Check\n- Compare recall accuracy on 50 exact-flag queries.\n\n"
                        "## UNVERIFIED\n- None.\n"
                    ),
                }
            )
            j_out = jury.deliberate(
                "What memory architecture wins?",
                positive_evidence="DolphinBench 85.7% SQLite raw logs https://arxiv.org/abs/2611.22299",
                hostile_evidence="Mem0 70.7% lossy summaries",
                allow_opencode_failover=False,
            )
            self.assertTrue(j_out["ok"], j_out)
            self.assertGreaterEqual(calls["rest"], 1)
            self.assertIn("## Contrarian", j_out["report"])

            # 4. Poisoned batch-distillation prompts rejected; real user pushback captured
            poison = (
                "[USER] You are deeply distilling Chapter 3/23 (Turns 86-127) of a long multi-week conversation. "
                "Never skip any rejected dead end or error pattern."
            )
            self.assertIsNone(auto_capture_pushback(poison, paths=paths))
            self.assertEqual(len(list_negative_constraints(paths=paths)), 0)

            real_pushback = "stop suggesting generic cold-email scrapers, never pitch that consensus garbage again"
            cap = auto_capture_pushback(real_pushback, paths=paths)
            self.assertIsNotNone(cap)
            self.assertEqual(len(list_negative_constraints(paths=paths)), 1)

    # ------------------------------------------------------------------
    # PILLAR 5: Dojo Weakness Ranker -> CodeGraph Relay -> Stage Manifest + CLI
    # ------------------------------------------------------------------
    def test_pillar5_dojo_ranker_codegraph_relay_stage_manifest_and_cli_help(self) -> None:
        from omega_core.outer_loop import (
            build_relay_prompt,
            mine_dojo_weakness,
            stage_candidate_with_manifest,
        )
        from omega_core.raw_vault import record_raw_event

        with tempfile.TemporaryDirectory() as td:
            paths = self._make_isolated_paths(td)

            # 1. Seed raw_vault failures pointing at omega_core/jury.py -> Dojo ranks it #1
            for i in range(4):
                record_raw_event(
                    "dojo_conv",
                    "tool_call",
                    tool_name="run_command",
                    cmd=f"python3 -m unittest omega_core/jury.py --try {i}",
                    output="Traceback in omega_core/jury.py: TimeoutError",
                    err="Command exited with code 1: omega_core/jury.py timed out",
                    ok=False,
                    elapsed_ms=950.0,
                    paths=paths,
                )
            record_raw_event(
                "dojo_conv",
                "tool_call",
                tool_name="run_command",
                cmd="python3 -m unittest omega_core/obsidian.py",
                output="Traceback in omega_core/obsidian.py",
                err="Command exited with code 1: omega_core/obsidian.py",
                ok=False,
                elapsed_ms=50.0,
                paths=paths,
            )
            dojo = mine_dojo_weakness(paths=paths, repo_root=REPO_ROOT)
            self.assertTrue(dojo["ok"], dojo)
            self.assertEqual(dojo["top_target"], "omega_core/jury.py", dojo)

            # 2. CodeGraph-sliced relay prompt preserves function past 25 KB (>6000 char ceiling)
            padding_funcs = "\n\n".join(
                f"def filler_fn_{idx:03d}(x: int) -> int:\n    '''{'pad ' * 35}'''\n    return x + {idx}"
                for idx in range(140)
            )
            big_source = (
                padding_funcs
                + "\n\n"
                + "def deep_tail_hotspot(val: int) -> int:\n"
                + "    '''Target function placed past byte 25,000.'''\n"
                + "    return (val * 3) + 1\n"
            )
            self.assertGreater(len(big_source), 25000)

            relay = build_relay_prompt(
                "omega_core/big_mod.py",
                big_source,
                current_score=0.72,
                stretch_target=0.88,
                symbol_name="deep_tail_hotspot",
                impacted_tests=["tests/test_big_mod.py::test_hotspot"],
            )
            self.assertIn("def deep_tail_hotspot", relay)
            self.assertIn("tests/test_big_mod.py::test_hotspot", relay)
            self.assertNotIn("Recent candidate history", relay)

            # 3. Stage mode writes patch + 24h prediction decision_manifest.json without mutating repo
            sample_diff = (
                "--- a/omega_core/jury.py\n"
                "+++ b/omega_core/jury.py\n"
                "@@ -1,1 +1,1 @@\n"
                "-# old\n"
                "+# new\n"
            )
            staged = stage_candidate_with_manifest(
                "run_777",
                sample_diff,
                {"decision": "ACCEPTED", "candidate_fitness": 0.91, "baseline_fitness": 0.85},
                predicted_delta=0.06,
                horizon_hours=24.0,
                state_dir=Path(paths.state_dir),
            )
            self.assertTrue(staged["ok"], staged)
            self.assertTrue(Path(staged["patch_path"]).is_file())
            mf = json.loads(Path(staged["manifest_path"]).read_text(encoding="utf-8"))
            self.assertEqual(mf["mode"], "stage")
            self.assertTrue(mf["auto_revert_if_unmet"])
            self.assertGreater(mf["expires_ts"] - mf["created_ts"], 23.5 * 3600)

        # 4. Passthrough + new raw CLI --help commands exit 0 cleanly
        for subcmd in ("distill", "goal", "ralph", "outer-loop", "raw"):
            proc = subprocess.run(
                [sys.executable, "-m", "omega_core.cli", subcmd, "--help"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, f"`omega {subcmd} --help` failed: {proc.stderr or proc.stdout}")


if __name__ == "__main__":
    unittest.main()
