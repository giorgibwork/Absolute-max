"""Legacy episodic_bank schema migration (palantir 'no such column: domain')."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest

from omega_core import ensure_dirs, get_paths
from omega_core.episodes import _connect_episodes


class EpisodesMigrationTests(unittest.TestCase):
    def test_legacy_schema_gains_missing_columns(self) -> None:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or os.path.expanduser("~")) as td:
            paths = get_paths(td)
            ensure_dirs(paths)
            # Simulate a pre-domain database (restored backup / old install).
            con0 = sqlite3.connect(paths.evolution_db)
            con0.execute(
                "CREATE TABLE episodic_bank (ep_id TEXT PRIMARY KEY, ts INTEGER NOT NULL, goal TEXT NOT NULL)"
            )
            con0.commit()
            con0.close()

            con = _connect_episodes(paths)
            try:
                cols = {r[1] for r in con.execute("PRAGMA table_info(episodic_bank)")}
            finally:
                con.close()
            self.assertIn("domain", cols)
            self.assertIn("lesson", cols)
            self.assertIn("outcome", cols)


if __name__ == "__main__":
    unittest.main()
