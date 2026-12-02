"""Tests for omega_core.power_tools.quant_sql — DuckDB/sqlite3 analytics.

Regression coverage for three real defects fixed 2026-12-01:
  1. The `meme` DB path pointed at omega-cloud-bots/meme_paper.db while the real
     file is omega-cloud-bots/data/meme_paper.db.
  2. A missing DB path made DuckDB silently CREATE a new empty database file
     (a silent DB failure — now fails closed with `database_not_found`).
  3. Termux's DuckDB build ships without the sqlite_scanner extension, so it
     cannot read SQLite at all — the command dead-ended on any real query.
     Now falls back to the stdlib sqlite3 engine with an identical JSON shape.
"""
import os
import sqlite3
import tempfile
import unittest

from omega_core.power_tools import quant_sql

_HOME = os.path.expanduser("~")


class TestQuantSqlFailClosed(unittest.TestCase):
    """A missing/empty database must never silently succeed."""

    def test_missing_db_fails_closed(self):
        r = quant_sql("SELECT 1", db="/nonexistent/path/definitely-not-here.db")
        self.assertFalse(r["ok"])
        self.assertIn("database_not_found", r["error"])
        self.assertIn("definitely-not-here.db", r["error"])

    def test_missing_db_does_not_create_file(self):
        """DuckDB used to CREATE a new DB when handed a missing path."""
        tmp = os.path.join(tempfile.mkdtemp(), "should-not-exist.db")
        r = quant_sql("SELECT 1", db=tmp)
        self.assertFalse(r["ok"])
        self.assertFalse(os.path.exists(tmp), "quant_sql created a stray database file")

    def test_empty_db_fails_closed(self):
        tmpdir = tempfile.mkdtemp()
        empty = os.path.join(tmpdir, "empty.db")
        open(empty, "wb").close()  # 0 bytes
        r = quant_sql("SELECT 1", db=empty)
        self.assertFalse(r["ok"])
        self.assertIn("database_empty", r["error"])

    def test_named_polymarket_missing_fails_closed(self):
        """The mapped polymarket DB is legitimately absent until a scan runs."""
        if any(os.path.isfile(os.path.join(_HOME, *rel)) for rel in ((".polymarket_scout", "scout.sqlite3"), ("projects", "polymarket-scout", "scout.sqlite3"))):
            self.skipTest("polymarket DB now exists locally")
        r = quant_sql("SELECT 1", db="polymarket")
        self.assertFalse(r["ok"])
        self.assertIn("database_not_found", r["error"])
        self.assertIn("scout.sqlite3", r["target"])


class TestQuantSqlSqliteFallback(unittest.TestCase):
    """Real queries must return real rows even without DuckDB's sqlite_scanner."""

    def _mkdb(self, tables_sql: list[str], rows_sql: list[str]) -> str:
        path = os.path.join(tempfile.mkdtemp(), "test.db")
        conn = sqlite3.connect(path)
        for s in tables_sql + rows_sql:
            conn.execute(s)
        conn.commit()
        conn.close()
        return path

    def test_count_query(self):
        db = self._mkdb(
            ["CREATE TABLE positions (id INTEGER PRIMARY KEY, status TEXT)"],
            ["INSERT INTO positions (status) VALUES ('CLOSED')",
             "INSERT INTO positions (status) VALUES ('CLOSED')",
             "INSERT INTO positions (status) VALUES ('OPEN')"],
        )
        r = quant_sql("SELECT COUNT(*) AS n FROM positions", db=db)
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["rows"][0]["n"], 3)

    def test_group_by_query(self):
        db = self._mkdb(
            ["CREATE TABLE t (id INTEGER PRIMARY KEY, k TEXT)"],
            ["INSERT INTO t (k) VALUES ('a')", "INSERT INTO t (k) VALUES ('a')",
             "INSERT INTO t (k) VALUES ('b')"],
        )
        r = quant_sql("SELECT k, COUNT(*) AS n FROM t GROUP BY k ORDER BY k", db=db)
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["rows"], [{"k": "a", "n": 2}, {"k": "b", "n": 1}])

    def test_fallback_records_engine(self):
        db = self._mkdb(["CREATE TABLE x (v INTEGER)"], ["INSERT INTO x VALUES (1)"])
        r = quant_sql("SELECT v FROM x", db=db)
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["rows"][0]["v"], 1)
        # If DuckDB's sqlite path worked, engine is implicit; otherwise the
        # fallback must honestly name itself rather than pretending.
        if r.get("engine") == "stdlib_sqlite3":
            self.assertIn("sqlite_scanner", r["duckdb_note"])

    def test_bad_sql_reports_error(self):
        db = self._mkdb(["CREATE TABLE x (v INTEGER)"], [])
        r = quant_sql("SELECT nope FROM x", db=db)
        self.assertFalse(r["ok"])
        self.assertTrue(r.get("error"))

    def test_rows_are_dicts(self):
        db = self._mkdb(["CREATE TABLE t (a TEXT, b INTEGER)"], ["INSERT INTO t VALUES ('x', 7)"])
        r = quant_sql("SELECT a, b FROM t", db=db)
        self.assertTrue(r["ok"], r.get("error"))
        self.assertIsInstance(r["rows"][0], dict)
        self.assertEqual(r["rows"][0]["a"], "x")
        self.assertEqual(r["rows"][0]["b"], 7)


class TestQuantSqlRealMemeLedger(unittest.TestCase):
    """The real omega-cloud-bots ledger must be readable at its real path."""

    MEME = os.path.join(_HOME, "projects", "omega-cloud-bots", "data", "meme_paper.db")

    def test_real_meme_db_is_readable(self):
        if not os.path.isfile(self.MEME):
            self.skipTest("omega-cloud-bots data/meme_paper.db not present")
        r = quant_sql("SELECT COUNT(*) AS n FROM positions", db="meme")
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["engine"], "stdlib_sqlite3")
        self.assertGreaterEqual(r["rows"][0]["n"], 0)

    def test_meme_path_points_at_data_subdir(self):
        """Regression: the map must use data/meme_paper.db, not the bare path."""
        r = quant_sql("SELECT 1", db="meme")
        if r["ok"]:
            self.assertIn(os.path.join("omega-cloud-bots", "data"), r["target"])
        else:
            self.assertIn(os.path.join("omega-cloud-bots", "data"), r["target"])


if __name__ == "__main__":
    unittest.main()