"""Regression tests — anti-laziness & anti-slop hardening (final 3 items).

1. ``adapters/antigem/pre_tool_guard.py`` ALWAYS enforces LAZY_SEARCH_BLOCK /
   LAZY_SEARCH_SPAM, even without ``OMEGA_STRICT_COG_CAGE=1``.
2. ``omega_core/cognitive_kernel.py`` deterministically catches
   ``P1:BLOG_SLOP_GAMEPLAN`` (debunked ``dumpsys gfxinfo`` / ``MemFree`` myths and
   generic consumer blog-tip gameplans) in ``audit_draft_cognition`` /
   ``audit_stop_cognition``, while PASSING debunking or evidence-backed drafts.
3. Transcript-replay tests for ``adapters/antigem/stop_verify.py``
   (``evaluate_stop()``): VeriHarness blocks fake-path drafts, the
   ``unified_continues`` cap stops cleanly on the 3rd retry, and
   ``ace_sidecar`` reflects a stop veto without crashing.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from omega_core import ace_sidecar as ace
from omega_core import ensure_dirs, get_paths
from omega_core.cognitive_kernel import (
    audit_draft_cognition,
    audit_stop_cognition,
    check_pre_tool_cognition,
    record_post_tool_cognition,
    reset_turn_cognition,
)


def _tmp_dir() -> str:
    return os.environ.get("TMPDIR") or tempfile.gettempdir()


_OPT_REQ = "optimize my POCO F6 Pro for gaming, give me a gameplan to max out performance"


def _codes(audit: dict) -> list[tuple[str, str]]:
    return [(d.get("severity", ""), d.get("code", "")) for d in (audit.get("defects") or [])]


class _IsolatedPathsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(dir=_tmp_dir())
        self.addCleanup(self._td.cleanup)
        self.paths = get_paths(self._td.name)
        ensure_dirs(self.paths)


class TestPreToolGuardLazySearchAlwaysEnforced(_IsolatedPathsTest):
    """pre_tool_guard.py line 60: LAZY codes deny WITHOUT OMEGA_STRICT_COG_CAGE=1."""

    def _guard_env(self, td: str, strict: str | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env["OMEGA_HOME"] = td
        env["OMEGA_REPO"] = REPO_ROOT
        env.pop("OMEGA_CALLER_RING", None)
        if strict is None:
            env.pop("OMEGA_STRICT_COG_CAGE", None)
        else:
            env["OMEGA_STRICT_COG_CAGE"] = strict
        return env

    def _run_guard(self, payload: dict, td: str, strict: str | None = None) -> dict:
        r = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "adapters", "antigem", "pre_tool_guard.py")],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            env=self._guard_env(td, strict),
            timeout=30,
        )
        self.assertEqual(r.returncode, 0, msg=r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_lazy_search_block_on_english_poco_query_without_strict_cage(self) -> None:
        for strict in (None, "0"):
            with self.subTest(strict=strict):
                self.assertNotEqual(strict, "1")
                # Stateless kernel check: English POCO F6 Pro without 红米K70 is blocked.
                ok, code, _reason = check_pre_tool_cognition(
                    "default", "search_web", {"query": "POCO F6 Pro gaming tips"}, paths=self.paths
                )
                self.assertFalse(ok)
                self.assertEqual(code, "LAZY_SEARCH_BLOCK")
                # Full guard (subprocess, no OMEGA_STRICT_COG_CAGE=1) must also deny.
                out = self._run_guard(
                    {
                        "conversationId": "default",
                        "toolCall": {"name": "search_web", "args": {"query": "POCO F6 Pro gaming tips"}},
                    },
                    self._td.name,
                    strict=strict,
                )
                self.assertEqual(out["decision"], "deny", out)
                self.assertIn("LAZY_SEARCH_BLOCK", out.get("reason", ""))

    def test_lazy_search_spam_on_third_search_without_omega_research(self) -> None:
        cid = "spamconv_guard"
        reset_turn_cognition(cid, "turn_spam", paths=self.paths)
        for _ in range(2):
            record_post_tool_cognition(cid, "search_web", {"query": "earlier query"}, ok=True, paths=self.paths)
        # Kernel check (3rd raw search_web, no omega research this turn) blocks.
        ok, code, _reason = check_pre_tool_cognition(
            cid, "search_web", {"query": "best ramen near me"}, paths=self.paths
        )
        self.assertFalse(ok)
        self.assertEqual(code, "LAZY_SEARCH_SPAM")
        # Full guard without OMEGA_STRICT_COG_CAGE=1 must also deny.
        out = self._run_guard(
            {
                "conversationId": cid,
                "toolCall": {"name": "search_web", "args": {"query": "best ramen near me"}},
            },
            self._td.name,
            strict=None,
        )
        self.assertEqual(out["decision"], "deny", out)
        self.assertIn("LAZY_SEARCH_SPAM", out.get("reason", ""))


class TestBlogSlopGameplanDetection(_IsolatedPathsTest):
    def test_generic_blog_tip_list_flagged_by_draft_and_stop_audits(self) -> None:
        draft = (
            "Gameplan: don't charge while playing, remove the thick case, close background apps, "
            "clear cache, restart your phone, and turn off notifications before every session."
        )
        a = audit_draft_cognition(_OPT_REQ, draft)
        self.assertEqual(a["verdict"], "REVISE")
        self.assertIn(("P1", "BLOG_SLOP_GAMEPLAN"), _codes(a))

        v = audit_stop_cognition("blogstop1", _OPT_REQ, draft, paths=self.paths)
        self.assertTrue(v["block"], v)
        self.assertIn("P1:BLOG_SLOP_GAMEPLAN", v.get("reason", ""))

        # Two tips alone stay under the >=3 threshold (zero-FP guard).
        a2 = audit_draft_cognition(_OPT_REQ, "Try clear cache and restart your phone, that usually helps a bit.")
        self.assertNotIn("BLOG_SLOP_GAMEPLAN", [c for _s, c in _codes(a2)])

    def test_gfxinfo_and_memfree_myths_flagged(self) -> None:
        gfx = "Run dumpsys gfxinfo <pid> — the trace shows your game's GPU time is 22ms per frame, so the GPU is the bottleneck to fix first."
        a = audit_draft_cognition(_OPT_REQ, gfx)
        self.assertEqual(a["verdict"], "REVISE")
        self.assertIn(("P1", "BLOG_SLOP_GAMEPLAN"), _codes(a))
        self.assertIn("gfxinfo", a["defects"][0]["detail"].lower())

        mem = "Check /proc/meminfo: MemFree is only 180MB, so the phone is RAM-starved / low memory and you must free RAM."
        a2 = audit_draft_cognition(_OPT_REQ, mem)
        self.assertEqual(a2["verdict"], "REVISE")
        self.assertIn(("P1", "BLOG_SLOP_GAMEPLAN"), _codes(a2))
        self.assertIn("memfree", a2["defects"][0]["detail"].lower())

    def test_debunking_drafts_pass(self) -> None:
        drafts = [
            "Never cite dumpsys gfxinfo as 3D GPU time for games: it is 2D HWUI-only, so use Perfetto/SurfaceFlinger kernel traces instead.",
            "Low MemFree does not mean RAM starvation: MemAvailable is 3.1GB because unused RAM sits in page cache and is reclaimable.",
            (
                "Never cite dumpsys gfxinfo as 3D GPU time: it is 2D HWUI-only. "
                "MemFree low is not RAM starvation because MemAvailable includes page cache."
            ),
        ]
        for i, draft in enumerate(drafts):
            with self.subTest(i=i):
                a = audit_draft_cognition(_OPT_REQ, draft)
                self.assertEqual(a["verdict"], "PASS", a)
                self.assertNotIn("BLOG_SLOP_GAMEPLAN", [c for _s, c in _codes(a)])
        v = audit_stop_cognition("blogstop_debunk", _OPT_REQ, drafts[-1], paths=self.paths)
        self.assertFalse(v["block"], v)
        self.assertEqual(v["audit"]["verdict"], "PASS")

    def test_evidence_backed_drafts_pass(self) -> None:
        draft = (
            "From AOSP SurfaceFlinger in frameworks/native/services/surfaceflinger (omega_core/critic.py:10), "
            "measured frame time fell to 11.2ms at 120Hz and 41°C; close background apps was not the lever "
            "— the Touch-IC interrupt path in the 红米K70 kernel driver was, via the scheduler dequeue fix."
        )
        a = audit_draft_cognition(_OPT_REQ, draft)
        self.assertEqual(a["verdict"], "PASS", a)
        self.assertNotIn("BLOG_SLOP_GAMEPLAN", [c for _s, c in _codes(a)])

        measured = (
            "Measured on device: 9.4ms median frame time at 120Hz, 39°C after the change; also clear cache first. "
            "The mechanism is the kernel scheduler, therefore gains persist."
        )
        a2 = audit_draft_cognition(_OPT_REQ, measured)
        self.assertNotIn("BLOG_SLOP_GAMEPLAN", [c for _s, c in _codes(a2)])

    def test_no_false_positives_on_normal_chat_or_code_edits(self) -> None:
        chat = audit_draft_cognition(
            "what should I cook tonight",
            "clear cache, restart your phone and remove case are phone tips I heard — anyway, pasta tonight?",
        )
        self.assertNotIn("BLOG_SLOP_GAMEPLAN", [c for _s, c in _codes(chat)])
        self.assertEqual(chat["verdict"], "PASS")

        code = audit_draft_cognition(
            "fix the parser bug",
            "Edited omega_core/critic.py: clear cache handling, restart your phone retry path and close background apps cleanup were patched and tests pass 42/42.",
            code_edited=True,
        )
        self.assertNotIn("BLOG_SLOP_GAMEPLAN", [c for _s, c in _codes(code)])
        self.assertEqual(code["verdict"], "PASS")

    def test_ace_seed_no_blog_slop_gameplans(self) -> None:
        seed = next((s for s in ace.SEED_BULLETS if s["id"] == "seed_no_blog_slop_gameplans"), None)
        self.assertIsNotNone(seed)
        rule = seed["rule"]
        for needle in ("blog-tip", "dumpsys gfxinfo", "MemFree", "VeriHarness", "红米K70", "omega crawl"):
            self.assertIn(needle, rule)
        db = os.path.join(self._td.name, "state", "ace_playbook.db")
        inserted = ace.ensure_seeded(db_path=db)
        self.assertGreaterEqual(inserted, 1)
        self.assertEqual(ace.ensure_seeded(db_path=db), 0)
        row = ace.get_bullet("seed_no_blog_slop_gameplans", db_path=db)
        self.assertIsNotNone(row)
        self.assertIn("MemFree", row["rule"])
        out = ace.proactive_check(
            ["optimize device performance dumpsys gfxinfo memfree blog gameplan"], db_path=db
        )
        self.assertTrue(out["ok"], out)
        self.assertIn("seed_no_blog_slop_gameplans", [a["bullet_id"] for a in out["alerts"]])


def _load_stop_verify() -> object:
    stop_path = os.path.join(REPO_ROOT, "adapters", "antigem", "stop_verify.py")
    spec = importlib.util.spec_from_file_location("stop_verify_anti_slop", stop_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestStopVerifyTranscriptReplay(_IsolatedPathsTest):
    def setUp(self) -> None:
        super().setUp()
        self._saved_env = dict(os.environ)
        os.environ["OMEGA_HOME"] = self._td.name
        os.environ["OMEGA_PROSE_STOP_HOOK"] = "1"
        os.environ["OMEGA_LIVE_CRITIC"] = "off"
        self.sv = _load_stop_verify()

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._saved_env)
        super().tearDown()

    def _transcript(self, name: str, req: str, draft: str) -> str:
        tp = os.path.join(self._td.name, name)
        with open(tp, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": req}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": draft, "tool_calls": []}) + "\n")
        return tp

    def _payload(self, conv: str, tp: str, req: str) -> dict:
        return {
            "conversationId": conv,
            "fullyIdle": True,
            "terminationReason": "NO_TOOL_CALL",
            "transcriptPath": tp,
            "lastUserInput": req,
        }
    def test_veriharness_blocks_fake_path_and_ace_reflects_veto(self) -> None:
        pad = (
            "The repair was applied in the workspace and the surrounding behavior "
            "was exercised end to end during the session today carefully. "
        )
        draft = "Fixed omega_core/nonexistent_ghost_999.py:888 and verified it. " + pad * 2
        self.assertGreaterEqual(len(draft), 260)
        req = "fix the bug in the parser"
        tp = self._transcript("transcript_vh.jsonl", req, draft)

        out = self.sv.evaluate_stop(self._payload("vhconv", tp, req), paths=self.paths)
        self.assertEqual(out["decision"], "continue", out)
        self.assertIn("VeriHarness", out.get("reason", ""))
        self.assertIn("REFUTED", out.get("reason", ""))

        # (c) ace_sidecar reflects the stop veto into a durable bullet, no crash.
        bullets = ace.list_bullets(paths=self.paths, limit=50)
        reflected = [b for b in bullets if str(b.get("source_trace") or "").startswith("gepa:veriharness_refuted")]
        self.assertTrue(reflected, bullets)
        self.assertIn("never fabricate paths", reflected[0]["rule"].lower())

        res = ace.reflect_trace(
            "veriharness_refuted: cited file not found for symbol",
            outcome="failure",
            domain="behavior",
            use_llm=False,
            paths=self.paths,
        )
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["reflected"], res)
        row = ace.get_bullet(str(res), paths=self.paths)
        self.assertIsNotNone(row)
        self.assertIsNone(row["valid_until"])

    def test_unified_continues_cap_third_retry_stops_cleanly(self) -> None:
        req = "research the parser caching behavior thoroughly"
        draft = (
            "Parser caching behavior was traced through the retrieval path because stale entries were returned "
            "after invalidation, which means the cache key omitted a namespace component. The corrected lookup "
            "therefore returned the fresh entry in 12ms, and this implies invalidation now propagates before reads "
            "rather than after them. This would fail if a namespace-scoped entry survived a global clear, so the "
            "regression case covered that competing explanation directly and repeatedly during checking."
        )
        tp = self._transcript("transcript_unified.jsonl", req, draft)
        payload = self._payload("uconv", tp, req)

        decisions = [self.sv.evaluate_stop(payload, paths=self.paths)["decision"] for _ in range(4)]
        # Bounded retries: 2 unified continues, then a clean stop — zero infinite loop.
        self.assertEqual(decisions, ["continue", "continue", "stop", "stop"])

        state_path = os.path.join(self.paths.state_dir, "uconv.json")
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
        self.assertEqual(int(state.get("unified_continues") or 0), 2)


class TestStopDriveConvBinding(_IsolatedPathsTest):
    """Empty-conv goal drives (armed from a bare shell) bind to the latched
    owner chat only — babysit-free arming enforces without cross-chat bleed."""

    def setUp(self) -> None:
        super().setUp()
        self._saved_env = dict(os.environ)
        os.environ["OMEGA_HOME"] = self._td.name
        os.environ.pop("OMEGA_PROSE_STOP_HOOK", None)
        os.environ["OMEGA_LIVE_CRITIC"] = "off"
        self.sv = _load_stop_verify()
        from omega_core import extreme_mode, goal_drive

        self._extreme = extreme_mode
        self._drive = goal_drive

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._saved_env)
        super().tearDown()

    def _stop(self, conv: str) -> dict:
        payload = {
            "conversationId": conv,
            "fullyIdle": True,
            "terminationReason": "NO_TOOL_CALL",
            "transcriptPath": "",
            "lastUserInput": "make it perfect",
        }
        return self.sv.evaluate_stop(payload, paths=self.paths)

    def test_empty_conv_drive_blocks_latched_owner_only(self) -> None:
        self._extreme.latch("make it perfect", paths=self.paths, conv_id="chatA")
        self._drive.set_drive("ship it", "false", paths=self.paths, conv_id="")
        out_a = self._stop("chatA")
        self.assertEqual(out_a["decision"], "continue", out_a)
        self.assertIn("Build contract", out_a.get("reason", ""))
        out_b = self._stop("chatB")
        self.assertNotEqual(out_b.get("reason", "")[:14], "[Build contract", out_b)
        self.assertEqual(out_b["decision"], "stop", out_b)

    def test_conv_matched_drive_still_blocks_owner(self) -> None:
        self._drive.set_drive("ship it", "false", paths=self.paths, conv_id="chatA")
        out_a = self._stop("chatA")
        self.assertEqual(out_a["decision"], "continue", out_a)
        self.assertIn("Build contract", out_a.get("reason", ""))


if __name__ == "__main__":
    unittest.main()
