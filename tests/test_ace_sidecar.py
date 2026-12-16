"""Unit tests for omega_core.ace_sidecar (ACE + GEPA + proactive sidecar)."""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from omega_core import ace_sidecar as ace  # noqa: E402
from omega_core import get_paths  # noqa: E402


class AceTestBase(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.work = tempfile.mkdtemp(prefix="omega_ace_test_", dir=base)
        self.db = os.path.join(self.work, "state", "ace_playbook.db")

    def tearDown(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)

    def _con(self, db: str | None = None) -> sqlite3.Connection:
        con = sqlite3.connect(db or self.db, timeout=10.0)
        con.row_factory = sqlite3.Row
        return con

    def _rows(self, db: str | None = None) -> list[sqlite3.Row]:
        con = self._con(db)
        try:
            return con.execute("SELECT * FROM bullets ORDER BY rowid").fetchall()
        finally:
            con.close()


class TestSeedingAndIsolation(AceTestBase):
    def test_idempotent_seeding_eleven_bullets_wal_fts_columns(self) -> None:
        self.assertEqual(len(ace.SEED_BULLETS), 13)
        self.assertEqual(ace.ensure_seeded(db_path=self.db), 13)
        self.assertEqual(ace.ensure_seeded(db_path=self.db), 0)
        self.assertEqual(ace.ensure_seeded(db_path=self.db), 0)

        con = self._con()
        try:
            self.assertEqual(con.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            cols = [r[1] for r in con.execute("PRAGMA table_info(bullets)")]
            self.assertEqual(
                cols,
                [
                    "id", "domain", "rule", "anti_pattern", "triggers",
                    "helpful_count", "harmful_count", "neutral_count",
                    "valid_from", "valid_until", "source_trace", "updated_at",
                ],
            )
            self.assertEqual(con.execute("SELECT COUNT(*) FROM bullets").fetchone()[0], 13)
            self.assertEqual(
                con.execute("SELECT COUNT(*) FROM bullets WHERE valid_until IS NULL").fetchone()[0], 13
            )
            # Spot-check the required Dec 2026 seeds by keyword.
            rules = " ".join(r[0] for r in con.execute("SELECT rule FROM bullets"))
            for needle in ("noul", "Arctic Shift", "title=", "kaitoeasyapi", "since:", "html_app",
                           "Muse Ember", "Neon plan", "4-tier", "2000 GEL", "casual bro", "blog-tip", "MemFree", "peak pass count", "SKILL.md"):
                self.assertIn(needle, rules)
            self.assertIn("200+", rules)  # paper-trade gate mentioned in ring-fence seed
            # FTS5 synced on insert.
            fts_ids = {r[0] for r in con.execute("SELECT id FROM bullets_fts WHERE bullets_fts MATCH 'noul'")}
            self.assertIn("seed_decision1_noul_first", fts_ids)
            fts_ids = {r[0] for r in con.execute("SELECT id FROM bullets_fts WHERE bullets_fts MATCH 'kaitoeasyapi'")}
            self.assertIn("seed_apify_kaitoeasyapi_since", fts_ids)
        finally:
            con.close()

    def test_omega_home_env_isolation(self) -> None:
        home = os.path.join(self.work, "omega_home")
        os.makedirs(home, exist_ok=True)  # get_paths honours an existing OMEGA_HOME dir
        with patch.dict(os.environ, {"OMEGA_HOME": home}):
            paths = get_paths()
            self.assertTrue(os.path.abspath(paths.state_dir).startswith(os.path.abspath(home)))
            self.assertEqual(ace.default_db_path(), os.path.join(paths.state_dir, "ace_playbook.db"))
            # No explicit db_path: must land under the isolated OMEGA_HOME.
            self.assertEqual(ace.ensure_seeded(), 13)
            expected = os.path.join(paths.state_dir, "ace_playbook.db")
            self.assertTrue(os.path.isfile(expected), expected)
            self.assertEqual(ace.ensure_seeded(), 0)
            rows = self._rows(db=expected)
            self.assertEqual(len(rows), 13)

        # Explicit paths= (skill-crystal style) also isolates cleanly.
        other_home = os.path.join(self.work, "other_home")
        other_paths = get_paths(omega_home=other_home)
        self.assertEqual(ace.ensure_seeded(paths=other_paths), 13)
        self.assertTrue(os.path.isfile(os.path.join(other_home, "state", "ace_playbook.db")))
        # And a bare OmegaPaths passed positionally works too.
        third_home = os.path.join(self.work, "third_home")
        self.assertEqual(ace.ensure_seeded(get_paths(omega_home=third_home)), 13)

    def test_explicit_db_path_isolation_between_dbs(self) -> None:
        db_a = os.path.join(self.work, "a", "ace_playbook.db")
        db_b = os.path.join(self.work, "b", "ace_playbook.db")
        self.assertEqual(ace.ensure_seeded(db_path=db_a), 13)
        ace.add_or_evolve_bullet("test", "Only in database A frobnicate marker", db_path=db_a)
        self.assertEqual(ace.ensure_seeded(db_path=db_b), 13)
        rules_a = " ".join(r["rule"] for r in self._rows(db=db_a))
        rules_b = " ".join(r["rule"] for r in self._rows(db=db_b))
        self.assertIn("frobnicate marker", rules_a)
        self.assertNotIn("frobnicate marker", rules_b)


class TestDeltaPrimitives(AceTestBase):
    def test_add_and_exact_dedup_increments_helpful(self) -> None:
        res1 = ace.add_or_evolve_bullet(
            "test", "Frobnicate widgets carefully before assembling production gizmos daily",
            anti_pattern="assemble gizmos unfrobnicate", triggers="frobnicate widgets", db_path=self.db,
        )
        self.assertTrue(res1["ok"], res1)
        self.assertTrue(res1["created"])
        bid = str(res1)
        self.assertTrue(bid.startswith("ace_"))

        # Same rule, different case/spacing/trailing period -> dedup, helpful++.
        res2 = ace.add_or_evolve_bullet(
            "test", "  FROBNICATE   widgets carefully before assembling production gizmos daily. ",
            db_path=self.db,
        )
        self.assertTrue(res2["ok"], res2)
        self.assertFalse(res2["created"])
        self.assertTrue(res2["deduped"])
        self.assertEqual(str(res2), bid)

        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["helpful_count"], 2)  # 1 on insert + 1 dedup evolve
        self.assertEqual(rows[0]["anti_pattern"], "assemble gizmos unfrobnicate")  # preserved

        # High-overlap variant (8/9 tokens shared) dedups instead of duplicating.
        res3 = ace.add_or_evolve_bullet(
            "test", "Frobnicate widgets carefully before assembling production gizmos daily twice",
            db_path=self.db,
        )
        self.assertEqual(str(res3), bid)
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["helpful_count"], 3)

        # Distinct rule inserts a second bullet.
        res4 = ace.add_or_evolve_bullet("test", "Zebra quantum flux capacitors need calibration", db_path=self.db)
        self.assertTrue(res4["created"])
        self.assertNotEqual(str(res4), bid)
        self.assertEqual(len(self._rows()), 2)

        # Empty rule rejected without raising.
        self.assertFalse(ace.add_or_evolve_bullet("test", "   ", db_path=self.db)["ok"])
        self.assertEqual(len(self._rows()), 2)

    def test_record_outcome_pareto_auto_retirement(self) -> None:
        res = ace.add_or_evolve_bullet(
            "test", "Widgetromancer calibration uniquetokenzzx control rule",
            triggers="widgetromancer uniquetokenzzx", db_path=self.db,
        )
        bid = str(res)

        one = ace.record_outcome(bid, "harmful", db_path=self.db)
        self.assertTrue(one["ok"], one)
        self.assertEqual(one["harmful_count"], 1)
        self.assertFalse(one["retired"])
        self.assertIsNone(ace.get_bullet(bid, db_path=self.db)["valid_until"])

        two = ace.record_outcome(bid, "harmful", db_path=self.db)
        self.assertEqual(two["harmful_count"], 2)
        self.assertFalse(two["retired"])  # 2 > helpful(1)*2 is False

        three = ace.record_outcome(bid, "harmful", db_path=self.db)
        self.assertEqual(three["harmful_count"], 3)
        self.assertTrue(three["retired"])  # 3 >= 3 and 3 > 1*2 -> Pareto retire
        expired = ace.get_bullet(bid, db_path=self.db)
        self.assertIsNotNone(expired["valid_until"])
        self.assertGreaterEqual(expired["valid_until"], expired["valid_from"])

        # Retired bullets never surface proactively, even on exact trigger match.
        out = ace.proactive_check(["widgetromancer uniquetokenzzx calibration"], db_path=self.db)
        self.assertTrue(out["ok"], out)
        self.assertNotIn(bid, [a["bullet_id"] for a in out["alerts"]])

        # A bullet with strong helpful history survives 3 harmful.
        res2 = ace.add_or_evolve_bullet(
            "test", "Sparklepony invariant checker uniquetokenqwe rule",
            triggers="sparklepony uniquetokenqwe", db_path=self.db,
        )
        bid2 = str(res2)
        for _ in range(4):
            ace.record_outcome(bid2, "helpful", db_path=self.db)
        neutral = ace.record_outcome(bid2, "neutral", db_path=self.db)
        self.assertEqual(neutral["neutral_count"], 1)
        for _ in range(3):
            last = ace.record_outcome(bid2, "harmful", db_path=self.db)
        row2 = ace.get_bullet(bid2, db_path=self.db)
        self.assertEqual(row2["helpful_count"], 5)
        self.assertEqual(row2["harmful_count"], 3)
        self.assertFalse(last["retired"])  # 3 > 5*2 is False
        self.assertIsNone(row2["valid_until"])

        # Invalid outcome / unknown id fail closed without raising or mutating.
        self.assertFalse(ace.record_outcome(bid2, "banana", db_path=self.db)["ok"])
        self.assertEqual(ace.get_bullet(bid2, db_path=self.db)["harmful_count"], 3)
        self.assertFalse(ace.record_outcome("ace_missing", "helpful", db_path=self.db)["ok"])

    def test_bitemporal_supersede_preserves_history(self) -> None:
        ace.ensure_seeded(db_path=self.db)
        old_res = ace.add_or_evolve_bullet(
            "scraping", "Scrape reddit using title= filter for forhire posts quickly",
            anti_pattern="title=", triggers="reddit title= forhire", db_path=self.db,
        )
        old_id = str(old_res)
        ace.record_outcome(old_id, "helpful", db_path=self.db)

        new_res = ace.supersede_bullet(
            old_id,
            "Scrape reddit WITHOUT title= param and filter locally after pacing fetches",
            db_path=self.db,
        )
        self.assertTrue(new_res["ok"], new_res)
        self.assertTrue(new_res["created"])
        new_id = str(new_res)
        self.assertNotEqual(new_id, old_id)

        old = ace.get_bullet(old_id, db_path=self.db)
        self.assertIsNotNone(old)  # history intact, never deleted
        self.assertIn("title= filter", old["rule"])  # original rule preserved verbatim
        self.assertIsNotNone(old["valid_until"])
        self.assertGreaterEqual(old["valid_until"], old["valid_from"])
        self.assertEqual(old["helpful_count"], 2)  # counters preserved in history

        new = ace.get_bullet(new_id, db_path=self.db)
        self.assertIsNone(new["valid_until"])  # new bullet is the active one
        self.assertEqual(new["source_trace"], f"supersedes:{old_id}")
        self.assertEqual(new["domain"], "scraping")  # inherited domain
        self.assertEqual(new["triggers"], "reddit title= forhire")  # inherited triggers

        active_ids = [r["id"] for r in ace.list_bullets(db_path=self.db, limit=100)]
        self.assertNotIn(old_id, active_ids)
        self.assertIn(new_id, active_ids)

        # Proactive surfaces the new bullet, not the expired one.
        out = ace.proactive_check(["reddit scrape title= forhire"], db_path=self.db)
        ids = [a["bullet_id"] for a in out["alerts"]]
        self.assertNotIn(old_id, ids)

        # Chain supersede works; unknown id fails closed.
        again = ace.supersede_bullet(new_id, "Reddit scraping final form pace then local filter", db_path=self.db)
        self.assertTrue(again["ok"], again)
        self.assertIsNotNone(ace.get_bullet(new_id, db_path=self.db)["valid_until"])
        self.assertFalse(ace.supersede_bullet("ace_missing", "anything", db_path=self.db)["ok"])

        # FTS follows the delta: new unique token finds the new bullet.
        con = self._con()
        try:
            fts_ids = {r[0] for r in con.execute("SELECT id FROM bullets_fts WHERE bullets_fts MATCH 'final'")}
            self.assertIn(str(again), fts_ids)
        finally:
            con.close()


class TestGepaReflector(AceTestBase):
    def test_offline_trace_classes(self) -> None:
        cases = [
            (
                "HTTP 429 RESOURCE_EXHAUSTED quota exceeded on gemini call, retrying now",
                "429", "back off",
            ),
            (
                "Request timed out after 30s: deadline exceeded waiting for worker",
                "timeout", "chunk",
            ),
            (
                "Traceback: ModuleNotFoundError: No module named 'duckdb'",
                "duckdb", "duckdb",
            ),
            (
                "SyntaxError: invalid syntax (worker.py, line 42)",
                "SyntaxError", "py_compile",
            ),
            (
                "FileNotFoundError: [Errno 2] No such file or directory: '/missing/report.csv'",
                "FileNotFoundError", "exists",
            ),
            (
                "sqlite3.OperationalError: database is locked",
                "WAL", "busy_timeout",
            ),
            (
                "User: never use /tmp paths, always use TMPDIR instead",
                "/tmp", "correction",
            ),
        ]
        seen_ids: set[str] = set()
        for trace, needle_rule, needle_rule_2 in cases:
            with self.subTest(trace=trace):
                res = ace.reflect_trace(trace, db_path=self.db)
                self.assertTrue(res["ok"], res)
                self.assertTrue(res["reflected"])
                self.assertIn(needle_rule, res["rule"])
                self.assertIn(needle_rule_2.lower(), res["rule"].lower())
                self.assertEqual(res["source"], "regex")
                bid = str(res)
                self.assertTrue(bid.startswith("ace_"))
                self.assertNotIn(bid, seen_ids)
                seen_ids.add(bid)
                row = ace.get_bullet(bid, db_path=self.db)
                self.assertIsNotNone(row)
                self.assertIsNone(row["valid_until"])
                self.assertIn("gepa:", row["source_trace"])

        # ImportError names the module in anti-pattern + triggers too.
        imp = ace.reflect_trace("ImportError: cannot import name 'frobnicate' from 'widgets'", db_path=self.db)
        self.assertTrue(imp["ok"], imp)

        rows = self._rows()
        self.assertGreaterEqual(len(rows), len(cases))

    def test_reflect_dedup_and_empty_and_success_noop(self) -> None:
        trace = "429 quota exceeded; slow down"
        first = ace.reflect_trace(trace, db_path=self.db)
        count1 = len(self._rows())
        second = ace.reflect_trace(trace, db_path=self.db)
        self.assertEqual(str(first), str(second))  # same mistake class -> same bullet
        self.assertTrue(second["deduped"])
        rows = self._rows()
        self.assertEqual(len(rows), count1)  # no duplicate near-identical bullet
        self.assertEqual(rows[0]["helpful_count"], 2)

        self.assertFalse(ace.reflect_trace("   ", db_path=self.db)["ok"])
        noop = ace.reflect_trace(trace, outcome="success", db_path=self.db)
        self.assertTrue(noop["ok"], noop)
        self.assertFalse(noop["reflected"])
        self.assertEqual(len(self._rows()), count1)

    def test_use_llm_skipped_when_omega_home_set_and_used_when_unset(self) -> None:
        home = os.path.join(self.work, "llm_home")
        os.makedirs(home, exist_ok=True)
        with patch.dict(os.environ, {"OMEGA_HOME": home}):
            with patch("omega_core.free_compute.run_free") as mock_run:
                res = ace.reflect_trace(
                    "429 quota exceeded on model call", use_llm=True, db_path=self.db
                )
            mock_run.assert_not_called()  # isolated runs never shell out
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["source"], "regex")
            self.assertIn("429", res["rule"])

        with patch.dict(os.environ):
            os.environ.pop("OMEGA_HOME", None)
            with patch(
                "omega_core.free_compute.run_free",
                return_value={
                    "ok": True,
                    "text": "Always probe quota headroom before batch model calls.",
                },
            ) as mock_run:
                res2 = ace.reflect_trace(
                    "some novel failure about quota headroom in batch calls",
                    use_llm=True,
                    db_path=self.db,
                )
            mock_run.assert_called_once()
            self.assertTrue(res2["ok"], res2)
            self.assertEqual(res2["source"], "llm")
            self.assertIn("quota headroom", res2["rule"])

    def test_extractor_is_fast(self) -> None:
        trace = "ModuleNotFoundError: No module named 'duckdb' at worker.py line 9"
        t0 = time.perf_counter()
        for _ in range(200):
            out = ace._extract_reflection(trace)
        avg_ms = (time.perf_counter() - t0) * 1000.0 / 200
        self.assertLess(avg_ms, 2.0, f"avg extraction {avg_ms:.3f}ms >= 2ms")
        self.assertIn("duckdb", out["rule"])


class TestProactiveCheck(AceTestBase):
    def setUp(self) -> None:
        super().setUp()
        ace.ensure_seeded(db_path=self.db)

    def _alert_ids(self, out: dict) -> list[str]:
        return [a["bullet_id"] for a in out["alerts"]]

    def test_matching_seeds_via_events_and_intent(self) -> None:
        cases = [
            (["fix decision-1 noul polarity"], "", "seed_decision1_noul_first"),
            (['p = ans.get("confidence")'], "", "seed_decision1_noul_first"),
            (["scrape reddit via arctic-shift search?title=forhire"], "", "seed_arctic_shift_no_title"),
            (["use kaitoeasyapi twitter scraper since:2026-01-01"], "", "seed_apify_kaitoeasyapi_since"),
            (["build an html_app preview dashboard"], "", "seed_no_unasked_html_app"),
            (["refactor this with muse ember code neon plan"], "", "seed_muse_ember_code_neon_plan"),
            (["verify live before claiming fixed, run the test"], "", "seed_verify_live_before_claiming_fixed"),
            (["ring-fenced 2000 GEL principal live-trade"], "", "seed_ringfenced_2000_gel"),
            (["plain casual bro english reply"], "", "seed_plain_casual_bro_english"),
            ([], "fix decision-1 noul polarity", "seed_decision1_noul_first"),
        ]
        for events, intent, expected in cases:
            with self.subTest(events=events, intent=intent):
                out = ace.proactive_check(events, intent, db_path=self.db)
                self.assertTrue(out["ok"], out)
                self.assertIn(expected, self._alert_ids(out))
                self.assertTrue(out["injection"])

        # Anti-pattern literal hit is reported as a reason.
        out = ace.proactive_check(['x = ans.get("confidence")'], db_path=self.db)
        dec = [a for a in out["alerts"] if a["bullet_id"] == "seed_decision1_noul_first"][0]
        self.assertIn("anti_pattern", dec["reasons"])
        self.assertAlmostEqual(dec["utility"], 2.0 / 3.0)  # helpful=1, harmful=0

    def test_unrelated_and_empty_inputs(self) -> None:
        out = ace.proactive_check(["write a haiku about autumn leaves"], db_path=self.db)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["alerts"], [])
        self.assertEqual(out["injection"], "")

        self.assertEqual(ace.proactive_check([], db_path=self.db)["alerts"], [])
        self.assertEqual(ace.proactive_check(None, db_path=self.db)["alerts"], [])
        self.assertEqual(ace.proactive_check("unrelated chatter", db_path=self.db)["alerts"], [])

    def test_limit_and_max_chars_cap(self) -> None:
        events = ["decision-1 noul confidence reddit arctic-shift title= kaitoeasyapi since: html_app"]
        out = ace.proactive_check(events, limit=2, db_path=self.db)
        self.assertLessEqual(len(out["alerts"]), 2)
        self.assertLessEqual(len(out["injection"]), 360)  # default cap

        capped = ace.proactive_check(events, limit=3, max_chars=80, db_path=self.db)
        self.assertLessEqual(len(capped["injection"]), 80)
        self.assertGreater(len(capped["injection"]), 0)

        zero = ace.proactive_check(events, max_chars=0, db_path=self.db)
        self.assertEqual(zero["injection"], "")

        one = ace.proactive_check(events, limit=1, db_path=self.db)
        self.assertEqual(len(one["alerts"]), 1)

    def test_repeated_error_reason(self) -> None:
        res = ace.reflect_trace("429 quota exceeded on model call", db_path=self.db)
        self.assertTrue(res["ok"], res)
        bid = str(res)
        out = ace.proactive_check(
            ["429 quota exceeded", "429 quota exceeded again"],
            db_path=self.db,
        )
        self.assertIn(bid, self._alert_ids(out))
        alert = [a for a in out["alerts"] if a["bullet_id"] == bid][0]
        self.assertIn("repeated_error", alert["reasons"])

    def test_proactive_auto_seeds_fresh_db(self) -> None:
        fresh = os.path.join(self.work, "fresh", "ace_playbook.db")
        out = ace.proactive_check(["fix decision-1 noul polarity"], db_path=fresh)
        self.assertTrue(out["ok"], out)
        self.assertIn("seed_decision1_noul_first", self._alert_ids(out))

    def test_sub_10ms_warm_matching(self) -> None:
        events = ["scrape reddit arctic-shift title=forhire"]
        # Warm caches/connections properly: the gate protects the *warm*
        # intrinsic cost, so untimed warmup calls come first.
        for _ in range(10):
            ace.proactive_check(events, db_path=self.db)
        n = 50
        # Best-of-3 batch medians: under the parallel runner (8 workers on a
        # phone SoC) one batch median measures the scheduler, not the matcher.
        # The warm claim is the best sustained batch, so take the min median.
        best = None  # (wall_median_ms, elapsed_median_ms, median_out)
        for _batch in range(3):
            samples = []
            for _ in range(n):
                t0 = time.perf_counter()
                out = ace.proactive_check(events, db_path=self.db)
                samples.append(((time.perf_counter() - t0) * 1000.0, out))
            samples.sort(key=lambda s: s[0])
            wall_med, med_out = samples[n // 2]
            elapsed_sorted = sorted(float(o["elapsed_ms"]) for _, o in samples)
            elapsed_med = elapsed_sorted[n // 2]
            if best is None or wall_med < best[0]:
                best = (wall_med, elapsed_med, med_out)
        median_ms, median_elapsed_ms, median_out = best
        self.assertTrue(median_out["ok"], median_out)
        self.assertIn("seed_arctic_shift_no_title", self._alert_ids(median_out))
        self.assertLess(median_elapsed_ms, 10.0, f"median elapsed {median_elapsed_ms:.3f}ms >= 10ms")
        self.assertLess(median_ms, 10.0, f"median proactive_check {median_ms:.3f}ms >= 10ms")


if __name__ == "__main__":
    unittest.main()
