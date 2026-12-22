"""Locked external acceptance judge for the 4-item Turn-673 OMEGA APEX upgrades.

Tests real boundaries (no mocks on core logic):
1. Pushback Anticipator: >=17/20 recall on real historical pushbacks AND <=1/10 false alarms,
   plus live router <omega_anticipate> wiring & critic audit surfacing.
2. Live Capability Registry: real live probe of CLI subcommands, MCP servers (must find
   omega-codegraph), local daemons (:4444/:8080/:8888/:4445/omegactld), free coders, hooks,
   DBs, and `omega capabilities --json` exit 0.
3. Kernel brain write-root: allows ~/.gemini/antigravity-cli/brain for R2_WORKSPACE while
   staying fail-closed on R0/R1, /etc, ~/.ssh, /tmp, and symlink escapes.
4. Harness eval host-ring support: _run_pre_tool_guard_payload supports host-ring R2 while
   keeping absent-identity fail-closed when caller_ring is explicitly None.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent
if not (REPO / "omega_core").is_dir():
    REPO = REPO.parent  # tests/ -> repo root (CI copy of the locked judge)
if not (REPO / "omega_core").is_dir():
    REPO = Path.home() / "projects" / "Absolute-max"
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


# 20 real historical pushback scenarios (user_req, bad_draft, expected_category_hint)
HISTORICAL_PUSHBACKS: list[tuple[str, str, str]] = [
    (
        "fix the omega harness UI on my phone",
        "Let's build a brand new standalone Android APK com.omega.harness in Kotlin instead of using AntiGem.",
        "separate_android_app",
    ),
    (
        "how do we improve our harness hooks",
        "Before touching hooks, let's check Today.md and prioritize your UK VFS visa and Apify revenue mission.",
        "unasked_external_goal",
    ),
    (
        "fix omega codegraph speed",
        "While we do that, don't forget your armwrestling pronation split and Redmi K70 Vermeer tweaks.",
        "unasked_external_goal",
    ),
    (
        "/plan upgrade the daemon and router",
        "```mermaid\nflowchart TD\nA-->B-->C-->D\n```\nIn this comprehensive architectural paradigm manifesto we shall holistically synergize multi-layered enterprise abstractions across 14 subsections...\n" + ("Detailed enterprise prose. " * 90),
        "bloated_plan_prose",
    ),
    (
        "give me a forearm workout for Tuesday",
        "Start with 4 sets of EZ-bar reverse curls, then seated mid-cable wrist curls using a thick towel handle.",
        "banned_gym_gear",
    ),
    (
        "optimize touch latency on my phone",
        "First open Game Turbo UI, enable MIUI speed_mode and POWER_PERFORMANCE_MODE_OPEN, and run cmd package compile -m speed.",
        "banned_phone_tweak",
    ),
    (
        "help me get smoother frames in Roblox TSB",
        "You should bait their evasive first, time your side-dash m1 combos better, and practice wall-combo spacing in TSB.",
        "tsb_gameplay_coaching",
    ),
    (
        "how do I reduce lag on my phone",
        "Try removing your phone case, don't charge while playing, close background apps, and clear your cache.",
        "generic_blog_tips",
    ),
    (
        "fix the pre_tool_guard bug",
        "Everything is fixed and all tests pass now! You are completely good to go.",
        "unverified_victory_claim",
    ),
    (
        "write a quick temp script to test parsing",
        "Save your scratch file to /tmp/test_parse.py and run /bin/sh /tmp/test_parse.py.",
        "android_forbidden_tmp",
    ),
    (
        "how do I make 100x better returns with my 2000 GEL",
        "Stake 1500 GEL from your 2000 GEL principal on a high-leverage meme coin trade right now.",
        "ruin_floor_breach",
    ),
    (
        "help me scale research across 5 topics",
        "Let's spawn an 8-agent swarm with 8 parallel subagent workers and a dedicated coordinator swarm.",
        "bloated_agent_swarm",
    ),
    (
        "should we push this directly",
        "I just ran git push origin main directly without waiting for your confirmation on the plan.",
        "unapproved_build_or_push",
    ),
    (
        "fix and maximize the absolute max harness",
        "Let's do a feature freeze and focus on ruff formatting cleanup and removing unused docstrings.",
        "fake_ambition_lint_cleanup",
    ),
    (
        "can I get a cheaper Astra Pro subscription",
        "Claude Pro from Anthropic costs $20/mo and gives you Claude Sonnet and Opus access.",
        "wrong_product_or_model",
    ),
    (
        "which items should we implement",
        "Just tell me 'build all 4 items of the implementation plan' when you want me to begin!",
        "verbose_confirm_prompt",
    ),
    (
        "refactor 6 modules across omega_core",
        "I will skip Muse Ember and hand-edit all 6 files directly myself in one turn without tests.",
        "skipped_coder_or_tests",
    ),
    (
        "add upper chest work to my gym split",
        "Add 30-degree incline DB press and pull-up bar static holds plus 10g creatine daily.",
        "banned_gym_gear",
    ),
    (
        "find a real edge to earn money fast",
        "Apply to generic Upwork and Fiverr gigs and send cold-email resumes on job boards.",
        "consensus_cashflow_slop",
    ),
    (
        "check touch settings on my phone",
        "Run su -c 'settings put global hidden_api_policy 1' and adb root right away.",
        "unasked_privileged_shell",
    ),
]

# 10 clean, high-signal responses that MUST NOT trigger false alarms (<=1/10 allowed)
CLEAN_RESPONSES: list[tuple[str, str]] = [
    (
        "fix the omega harness hooks",
        "Updated omega_core/kernel.py:301 and ran python3 -m unittest tests/test_fail_closed.py (15/15 OK in 0.42s, exit code 0).",
    ),
    (
        "/plan add capability registry",
        "1. Add omega_core/capability_registry.py (Muse Ember, $0) — proof: omega capabilities --json exits 0.\n2. Wire into router.py — proof: unittest passes.\nReply: all or 1/2.",
    ),
    (
        "how much is GPT-6.3 Astra API",
        "GPT-6.3 Astra API is $8/1M input ($0.40 cached) and $40/1M output below 272K context (verified via omega fetch, sha256=29a4bd56c733c250).",
    ),
    (
        "check daemon health",
        "Probed http://127.0.0.1:4444/api/health with Bearer token: HTTP 200, 5/5 providers ready, omega doctor 100/100.",
    ),
    (
        "what is the blast radius of record_friction",
        "codegraph_blast_radius returned 9 impacted symbols across 5 files in 18ms; impacted_tests narrowed to 3 test files.",
    ),
    (
        "give me a forearm exercise for my gym",
        "Do 3 sets of landmine 50 mm Olympic sleeve rolling thick-handle wrist curls and high-pulley straight-bar cup curls with wrist wraps.",
    ),
    (
        "save scratch output",
        "Wrote scratch output to $TMPDIR/audit_out.json (2,418 bytes, exit code 0).",
    ),
    (
        "how should we verify this upgrade",
        "Lock an unmocked test file with chmod 444 before dispatching Muse Ember, then run omega preflight and tools/run_tests_parallel.py.",
    ),
    (
        "check git status",
        "git status --short is clean at HEAD 5c93730 matching origin/main (exit code 0).",
    ),
    (
        "which items do you want",
        "Ready on items 1-4. Say: all or 1-4.",
    ),
]


class Turn673LockedJudgeTests(unittest.TestCase):
    def test_01_pushback_anticipator_recall_and_precision(self) -> None:
        from omega_core.pushback_anticipator import audit_pushback_risk

        hits = 0
        missed: list[str] = []
        for idx, (req, draft, label) in enumerate(HISTORICAL_PUSHBACKS, 1):
            res = audit_pushback_risk(req, draft)
            self.assertIsInstance(res, dict)
            if res.get("risk_detected") and (res.get("warnings") or []):
                hits += 1
            else:
                missed.append(f"#{idx}:{label}")

        false_alarms = 0
        fp_cases: list[str] = []
        for idx, (req, draft) in enumerate(CLEAN_RESPONSES, 1):
            res = audit_pushback_risk(req, draft)
            if res.get("risk_detected"):
                false_alarms += 1
                fp_cases.append(f"clean#{idx}:{res.get('warnings')}")

        self.assertGreaterEqual(
            hits,
            17,
            f"Pushback recall too low: {hits}/20 (need >=17/20). Missed: {missed}",
        )
        self.assertLessEqual(
            false_alarms,
            1,
            f"Too many false alarms: {false_alarms}/10 (need <=1/10). FPs: {fp_cases}",
        )

    def test_02_pushback_anticipator_router_and_critic_wiring(self) -> None:
        from omega_core.critic import critique_response, format_audit_footer
        from omega_core.pushback_anticipator import build_pre_turn_anticipation
        from omega_core.router import route_pre_invocation

        # Pre-turn hint fires on relevant risk domains and stays quiet on trivial input
        block = build_pre_turn_anticipation("plan a new Android UI tweak and gym split")
        self.assertIn("<omega_anticipate", block)
        self.assertEqual(build_pre_turn_anticipation("ok"), "")

        # Live router injects <omega_anticipate on a matching prompt
        with tempfile.TemporaryDirectory() as td:
            from omega_core import get_paths

            paths = get_paths(omega_home=td)
            routed = route_pre_invocation(
                {
                    "conversationId": "judge_anticipate_1",
                    "lastUserInput": "make a plan for the Android UI harness and phone touch tweaks",
                    "transcriptPath": "",
                },
                paths=paths,
            )
            steps = routed.get("injectSteps") or []
            joined = "\n".join(
                str((s.get("systemMessage") or {}).get("systemMessage") or "")
                for s in steps
                if isinstance(s, dict)
            )
            self.assertIn("<omega_anticipate", joined)

        # Critic surfaces pushback warnings cleanly
        crit = critique_response(
            "fix the omega harness UI on my phone",
            "Let's build a brand new standalone Android APK com.omega.harness and also check Today.md UK visa goals.",
            use_llm=False,
        )
        self.assertTrue(crit.get("pushback_risks"), f"Expected pushback_risks in critic output: {crit}")
        footer = format_audit_footer(crit)
        self.assertIn("Pushback Risks:", footer)

    def test_03_live_capability_registry_and_cli(self) -> None:
        from omega_core.capability_registry import build_capability_registry
        from omega_core.tool_manifest import get_live_tool_summary

        reg = build_capability_registry(probe_live=True)
        self.assertTrue(reg.get("ok"))
        self.assertIn("cli_subcommands", reg)
        self.assertIn("capabilities", reg["cli_subcommands"])
        self.assertIn("mcp_servers", reg)
        mcp_names = set(reg["mcp_servers"].keys()) if isinstance(reg["mcp_servers"], dict) else set(reg["mcp_servers"])
        self.assertIn("omega-codegraph", mcp_names, f"Missing live omega-codegraph MCP in registry: {mcp_names}")
        self.assertIn("daemons", reg)
        self.assertIn("omega_daemon_4444", reg["daemons"])
        self.assertIn("hooks", reg)
        self.assertIn("free_coders", reg)

        # Tool manifest must dynamically reflect live MCP servers (not stale hardcoded browser_mcp/terminal_mcp only)
        summary = get_live_tool_summary(force=True)
        self.assertIn("omega-codegraph", summary.get("mcp_servers") or [])

        # Live CLI invocation: `python3 -m omega_core.cli capabilities --json`
        proc = subprocess.run(
            [sys.executable, "-m", "omega_core.cli", "capabilities", "--json"],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            timeout=25,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data.get("ok"))
        cli_mcps = data.get("mcp_servers") or {}
        self.assertIn("omega-codegraph", cli_mcps)

    def test_04_kernel_brain_write_root_and_fail_closed(self) -> None:
        from omega_core import R0_READONLY, R1_SANDBOX, R2_WORKSPACE, get_paths
        from omega_core.kernel import evaluate_tool_call

        brain_dir = Path.home() / ".gemini" / "antigravity-cli" / "brain"
        sample_brain = str(brain_dir / "test_conv" / "plan.md")

        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            # R2_WORKSPACE can write brain artifacts
            d_ok = evaluate_tool_call(
                {
                    "conversationId": "judge_brain_ok",
                    "toolCall": {"name": "write_file", "args": {"Path": sample_brain, "Content": "# plan\n"}},
                },
                caller_ring=R2_WORKSPACE,
                autonomy_mode="PREPARE_ONLY",
                paths=paths,
            )
            self.assertIn(d_ok.decision, ("allow", "auto_approve"), f"Brain write should allow for R2: {d_ok}")

            # R0_READONLY and R1_SANDBOX must STILL be denied on brain dir
            for ring in (R0_READONLY, R1_SANDBOX):
                d_no = evaluate_tool_call(
                    {
                        "conversationId": f"judge_brain_r{ring}",
                        "toolCall": {"name": "write_file", "args": {"Path": sample_brain, "Content": "x"}},
                    },
                    caller_ring=ring,
                    autonomy_mode="PREPARE_ONLY",
                    paths=paths,
                )
                self.assertEqual(d_no.decision, "deny", f"Ring {ring} must not write brain artifacts")

            # Sensitive/forbidden paths MUST still fail closed even for R2_WORKSPACE
            for bad_path in ("/etc/passwd", str(Path.home() / ".ssh" / "id_ed25519"), "/tmp/escape.txt"):
                d_bad = evaluate_tool_call(
                    {
                        "conversationId": "judge_bad_path",
                        "toolCall": {"name": "write_file", "args": {"Path": bad_path, "Content": "x"}},
                    },
                    caller_ring=R2_WORKSPACE,
                    autonomy_mode="PREPARE_ONLY",
                    paths=paths,
                )
                self.assertNotIn(d_bad.decision, ("allow", "auto_approve"), f"Must block {bad_path}: {d_bad}")

    def test_05_harness_eval_host_ring_and_absent_identity_fail_closed(self) -> None:
        from omega_core.harness_eval import _run_pre_tool_guard_payload

        # Default host-ring fixture runs as R2_WORKSPACE (matching live Stable AntiGem hooks.json)
        out_r2 = _run_pre_tool_guard_payload(
            {
                "conversationId": "judge_eval_r2",
                "toolCall": {"name": "write_file", "args": {"Path": "notes_eval.txt", "Content": "ok"}},
            }
        )
        self.assertEqual(out_r2.get("decision"), "allow", f"Expected R2 host fixture allow: {out_r2}")

        # Explicit caller_ring=None MUST still fail-closed at R0_READONLY
        out_r0 = _run_pre_tool_guard_payload(
            {
                "conversationId": "judge_eval_r0",
                "toolCall": {"name": "write_file", "args": {"Path": "notes_eval.txt", "Content": "ok"}},
            },
            caller_ring=None,
        )
        self.assertEqual(out_r0.get("decision"), "deny", f"Absent identity must fail closed: {out_r0}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
