"""Unit tests for omega_core.skill_crystal (executable procedural crystals)."""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from omega_core import R0_READONLY, R2_WORKSPACE, get_paths
from omega_core import skill_crystal as sc


class TestSkillCrystal(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.work = tempfile.mkdtemp(prefix="omega_crystal_test_", dir=base)
        self.paths = get_paths(omega_home=os.path.join(self.work, "omega_home"))

    def tearDown(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)

    def _db(self) -> sqlite3.Connection:
        con = sqlite3.connect(sc._db_path(self.paths), timeout=10.0)
        con.row_factory = sqlite3.Row
        return con

    def test_seed_idempotency_eight_crystals(self) -> None:
        self.assertEqual(len(sc.SEED_CRYSTALS), 8)
        self.assertEqual(sc.ensure_seeded(self.paths), 8)
        # Idempotent: second call inserts nothing and the count stays at 8.
        self.assertEqual(sc.ensure_seeded(self.paths), 0)
        self.assertEqual(sc.ensure_seeded(self.paths), 0)

        con = self._db()
        try:
            self.assertEqual(con.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            cols = [r[1] for r in con.execute("PRAGMA table_info(crystals)")]
            self.assertEqual(
                cols,
                ["key", "domain", "trigger_rx", "anti_pattern_rx", "rule", "evidence", "hits", "updated_at"],
            )
            keys = {r[0] for r in con.execute("SELECT key FROM crystals")}
            self.assertEqual(keys, {s["key"] for s in sc.SEED_CRYSTALS})
            self.assertEqual(con.execute("SELECT COUNT(*) FROM crystals").fetchone()[0], 8)
            # FTS5 shadow content is populated via triggers.
            fts_keys = {r[0] for r in con.execute("SELECT key FROM crystals_fts WHERE crystals_fts MATCH 'reddit'")}
            self.assertIn("arctic_shift_reddit_no_title", fts_keys)
        finally:
            con.close()

    def test_regex_trigger_matching_under_2ms(self) -> None:
        sc.ensure_seeded(self.paths)
        cases = {
            "fix decision-1 noul polarity": "decision1_noul_polarity",
            "scrape reddit arctic-shift forhire": "arctic_shift_reddit_no_title",
            "tweet search on x.com": "apify_x_fresh_since",
            "apify publish pricingInfos output_schema": "apify_publish_pricing_schema",
            "switch to gemini-3.5-flash-lite please": "gemini_35_flash_lite_no_thinking",
            "termux subprocess tmp path": "android_termux_paths",
            "codemode CODEMODE_TOOLS_SPEC stubs": "codemode_stub_budget",
            "refactor and implement the build": "muse_ember_delegation",
        }
        for text, expected_key in cases.items():
            with self.subTest(text=text):
                keys = [c["key"] for c in sc.match_crystals(text, paths=self.paths)]
                self.assertIn(expected_key, keys)

        # Warm-cache timing: regex match only, no DB open on the hot path.
        sc.match_crystals("scrape reddit arctic-shift", paths=self.paths)
        n = 100
        t0 = time.perf_counter()
        for _ in range(n):
            hits = sc.match_crystals("scrape reddit arctic-shift forhire", paths=self.paths)
        avg_ms = (time.perf_counter() - t0) * 1000.0 / n
        self.assertEqual([c["key"] for c in hits], ["arctic_shift_reddit_no_title"])
        self.assertLess(avg_ms, 2.0, f"avg match_crystals {avg_ms:.3f}ms >= 2ms")

        self.assertEqual(sc.match_crystals("", paths=self.paths), [])
        self.assertEqual(sc.match_crystals("totally unrelated prose", paths=self.paths), [])
        multi = sc.match_crystals("refactor codemode reddit", limit=2, paths=self.paths)
        self.assertEqual(len(multi), 2)
        one = sc.match_crystals("refactor codemode reddit", limit=1, paths=self.paths)
        self.assertEqual(len(one), 1)

    def test_check_antipatterns_catches_known_bugs(self) -> None:
        sc.ensure_seeded(self.paths)

        hits = sc.check_antipatterns('p = ans.get("confidence")', paths=self.paths)
        keys = [h["key"] for h in hits]
        self.assertIn("decision1_noul_polarity", keys)
        dec = hits[keys.index("decision1_noul_polarity")]
        self.assertIn("noul", dec["rule"])
        self.assertTrue(dec["match"])

        hits_sq = sc.check_antipatterns("p = ans.get('confidence')", paths=self.paths)
        self.assertIn("decision1_noul_polarity", [h["key"] for h in hits_sq])

        hits_arctic = sc.check_antipatterns(
            'url = "https://arctic-shift.photon-reddit.com/search?title=forhire"',
            paths=self.paths,
        )
        self.assertIn("arctic_shift_reddit_no_title", [h["key"] for h in hits_arctic])

        hits_gemini = sc.check_antipatterns('model = "gemini-3.1-flash-lite"', paths=self.paths)
        self.assertIn("gemini_35_flash_lite_no_thinking", [h["key"] for h in hits_gemini])
        self.assertIn(
            "gemini-3.5-flash-lite",
            hits_gemini[[h["key"] for h in hits_gemini].index("gemini_35_flash_lite_no_thinking")]["rule"],
        )

        hits_x = sc.check_antipatterns('actor = "scrapesmith~x-twitter"', paths=self.paths)
        self.assertIn("apify_x_fresh_since", [h["key"] for h in hits_x])

        self.assertEqual(sc.check_antipatterns("print('hello world')", paths=self.paths), [])
        self.assertEqual(sc.check_antipatterns("", paths=self.paths), [])

    def test_custom_crystallize(self) -> None:
        sc.ensure_seeded(self.paths)
        res = sc.crystallize(
            "frob_rule",
            "test",
            r"frobnicate",
            "Always frobnicate first.",
            anti_pattern_rx=r"frobnicate.*never",
            evidence="unit-test",
            paths=self.paths,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["key"], "frob_rule")
        self.assertEqual(res["rule"], "Always frobnicate first.")

        matched = sc.match_crystals("please frobnicate the widget", paths=self.paths)
        self.assertIn("frob_rule", [c["key"] for c in matched])

        flagged = sc.check_antipatterns("frobnicate never again", paths=self.paths)
        self.assertIn("frob_rule", [c["key"] for c in flagged])

        # Upsert same key: rule updates, no duplicate row.
        res2 = sc.crystallize(
            "frob_rule",
            "test",
            r"frobnicate",
            "Frobnicate second, verify first.",
            anti_pattern_rx=r"frobnicate.*never",
            evidence="unit-test-2",
            paths=self.paths,
        )
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["rule"], "Frobnicate second, verify first.")
        con = self._db()
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM crystals").fetchone()[0], 9)
            self.assertEqual(
                con.execute("SELECT rule FROM crystals WHERE key='frob_rule'").fetchone()[0],
                "Frobnicate second, verify first.",
            )
            fts_keys = {r[0] for r in con.execute("SELECT key FROM crystals_fts WHERE crystals_fts MATCH 'frobnicate'")}
            self.assertIn("frob_rule", fts_keys)
        finally:
            con.close()

        bad = sc.crystallize("", "test", r"x", "rule", paths=self.paths)
        self.assertFalse(bad["ok"])

    def test_render_crystal_injection(self) -> None:
        sc.ensure_seeded(self.paths)
        self.assertEqual(sc.render_crystal_injection("unrelated chatter", paths=self.paths), "")

        out = sc.render_crystal_injection("fix decision-1 noul polarity", paths=self.paths)
        self.assertTrue(out.startswith("<crystals>"))
        self.assertTrue(out.endswith("</crystals>"))
        self.assertIn("decision1_noul_polarity", out)
        self.assertIn('ans["noul"]', out)

        limited = sc.render_crystal_injection("refactor codemode reddit", limit=1, paths=self.paths)
        self.assertEqual(limited.count("\n- ["), 1)

        excluded = sc.render_crystal_injection(
            "fix decision-1 noul polarity",
            paths=self.paths,
            exclude_keys={"decision1_noul_polarity"},
        )
        self.assertEqual(excluded, "")

    def test_omni_wiring_crystal_prm_fold(self) -> None:
        from omega_core.codemode import OmegaHarness

        h = OmegaHarness(caller_ring=R2_WORKSPACE, paths=self.paths, cwd=self.work)
        res = h.omni("crystal", text="scrape reddit arctic-shift")
        self.assertTrue(res["ok"], res)
        self.assertIn("arctic_shift_reddit_no_title", [c["key"] for c in res["items"]])

        res_lint = h.omni("lint_crystals", code_or_cmd='model = "gemini-3.1-flash-lite"')
        self.assertTrue(res_lint["ok"], res_lint)
        self.assertIn("gemini_35_flash_lite_no_thinking", [c["key"] for c in res_lint["items"]])

        # Local actions must not taint the web session.
        self.assertFalse(h.tainted_web)

        calls: list = []
        fake_prm = types.ModuleType("omega_core.prm_harness")

        def _audit(diff_text=None, **kw):
            calls.append(("prm", diff_text, kw))
            return {"ok": True, "verdict": "OK", "diff_text": diff_text}

        def _best_of_n(prompt=None, verify_cmd=None, **kw):
            calls.append(("best_of_n", prompt, verify_cmd))
            return {"ok": True, "prompt": prompt}

        fake_prm.audit_diff_integrity = _audit
        fake_prm.best_of_n_patch = _best_of_n

        fake_fold = types.ModuleType("omega_core.context_fold")

        def _fold(label=None, raw_trace=None, paths=None, **kw):
            calls.append(("fold", label, raw_trace, paths))
            return {"ok": True, "fold_id": "f1", "label": label}

        def _unfold(fold_id=None, paths=None, **kw):
            calls.append(("unfold", fold_id, paths))
            return {"ok": True, "fold_id": fold_id}

        fake_fold.fold_trajectory = _fold
        fake_fold.unfold_trajectory = _unfold

        mods = {"omega_core.prm_harness": fake_prm, "omega_core.context_fold": fake_fold}
        with patch.dict(sys.modules, mods):
            self.assertTrue(h.omni("prm", diff_text="diff-body")["ok"])
            self.assertTrue(h.omni("best_of_n", prompt="fix it", verify_cmd="true")["ok"])
            fold_res = h.omni("fold", label="lbl", raw_trace="trace-body")
            self.assertTrue(fold_res["ok"], fold_res)
            self.assertTrue(h.omni("unfold", fold_id="f1")["ok"])
        self.assertEqual([c[0] for c in calls], ["prm", "best_of_n", "fold", "unfold"])
        # Harness paths injected into context_fold targets.
        self.assertIs(calls[2][3], self.paths)
        self.assertIs(calls[3][2], self.paths)

        self.assertFalse(h.omni("nope")["ok"])
        h_r0 = OmegaHarness(caller_ring=R0_READONLY, paths=self.paths, cwd=self.work)
        denied = h_r0.omni("crystal", text="reddit")
        self.assertFalse(denied["ok"])
        self.assertIn("R2", denied["error"])


if __name__ == "__main__":
    unittest.main()
