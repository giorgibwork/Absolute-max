"""Shared SQLite connection manager with WAL, busy_timeout, and guaranteed deterministic close."""
from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any


@contextlib.contextmanager
def open_sqlite(
    db_path: str | Path,
    *,
    read_only: bool = False,
    timeout: float = 10.0,
    wal: bool = True,
    row_factory: Any = None,
) -> Iterator[sqlite3.Connection]:
    """Open a SQLite database with guaranteed deterministic close via contextlib.closing().

    - Applies PRAGMA busy_timeout to prevent transient 'database is locked' failures.
    - Enables WAL + synchronous=NORMAL on writable connections unless wal=False.
    - Guarantees conn.close() on both normal exit and exception (zero ResourceWarning leaks).
    """
    p_str = str(db_path)
    if read_only:
        uri_str = p_str if p_str.startswith("file:") else f"file:{p_str}?mode=ro"
        raw_conn = sqlite3.connect(uri_str, uri=True, timeout=timeout)
    else:
        raw_conn = sqlite3.connect(p_str, timeout=timeout)

    with contextlib.closing(raw_conn) as conn:
        if row_factory is not None:
            conn.row_factory = row_factory
        busy_ms = max(1000, int(timeout * 1000))
        try:
            conn.execute(f"PRAGMA busy_timeout={busy_ms}")
            if not read_only and wal:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA mmap_size=67108864")
            conn.execute("PRAGMA cache_size=-16000")
        except sqlite3.OperationalError:
            # Read-only filesystem or URI mode may reject WAL pragma; busy_timeout is best-effort.
            pass
        try:
            yield conn
            if not read_only:
                conn.commit()
        except BaseException:
            if not read_only:
                with contextlib.suppress(Exception):
                    conn.rollback()
            raise
