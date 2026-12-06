"""Self-model for the model running inside OMEGA OS.

Tracks my own failure modes, error patterns, and best traces so I don't
repeat the same mistakes. Zero-token, <5ms FTS5 recall. Injected into every
substantive turn via router JIT so I see my own blind spots before I generate.

This is CODE that makes the MODEL better — not the open core, not Gemini CLI.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths, safe_fts_query
from .errors import swallow as _sw


SELF_MODEL_SCHEMA = """
CREATE TABLE IF NOT EXISTS self_model_errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    error_type TEXT NOT NULL,
    pattern TEXT NOT NULL,
    context TEXT NOT NULL DEFAULT '',
    count INTEGER NOT NULL DEFAULT 1,
    last_seen REAL NOT NULL,
    fix_applied TEXT DEFAULT '',
    verified INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS self_model_best_traces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_type TEXT NOT NULL,
    trace_hash TEXT NOT NULL UNIQUE,
    tokens_used INTEGER NOT NULL,
    thinking_ms INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS self_model_errors_fts USING fts5(error_type, pattern, context, content=self_model_errors, content_rowid=id);
CREATE TRIGGER IF NOT EXISTS self_model_errors_ai AFTER INSERT ON self_model_errors BEGIN
    INSERT INTO self_model_errors_fts(rowid, error_type, pattern, context) VALUES (new.id, new.error_type, new.pattern, new.context);
END;
CREATE TRIGGER IF NOT EXISTS self_model_errors_ad AFTER DELETE ON self_model_errors BEGIN
    INSERT INTO self_model_errors_fts(self_model_errors_fts, rowid, error_type, pattern, context) VALUES ('delete', old.id, old.error_type, old.pattern, old.context);
END;
"""


def _db_path(p: OmegaPaths) -> str:
    return os.path.join(os.path.dirname(p.vault_db), "self_model.db")


def init_self_model(p: OmegaPaths | None = None) -> None:
    pp = p or get_paths()
    ensure_dirs(pp)
    con = sqlite3.connect(_db_path(pp), timeout=10.0)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=10000")
        con.executescript(SELF_MODEL_SCHEMA)
        con.commit()
    finally:
        con.close()


def record_error(error_type: str, pattern: str, context: str = "", p: OmegaPaths | None = None) -> None:
    """Log a mistake I made so it gets injected proactively next time."""
    pp = p or get_paths()
    init_self_model(pp)
    con = sqlite3.connect(_db_path(pp), timeout=10.0)
    try:
        cur = con.execute(
            "SELECT id, count FROM self_model_errors WHERE error_type=? AND pattern=?",
            (error_type, pattern),
        )
        row = cur.fetchone()
        now = time.time()
        if row:
            con.execute(
                "UPDATE self_model_errors SET count=count+1, last_seen=? WHERE id=?",
                (now, row[0]),
            )
        else:
            con.execute(
                "INSERT INTO self_model_errors(error_type, pattern, context, count, last_seen) VALUES (?, ?, ?, 1, ?)",
                (error_type, pattern, context[:300], now),
            )
        con.commit()
    except Exception as _exc:
        _sw("self_model", _exc, hot=True)
    finally:
        con.close()


def get_top_error_patterns(limit: int = 3, p: OmegaPaths | None = None) -> list[dict[str, Any]]:
    """Return top error patterns by count for JIT injection."""
    pp = p or get_paths()
    init_self_model(pp)
    con = sqlite3.connect(_db_path(pp), timeout=10.0)
    try:
        rows = con.execute(
            "SELECT error_type, pattern, context, count FROM self_model_errors ORDER BY count DESC, last_seen DESC LIMIT ?",
            (limit,),
        ).fetchall()
    except Exception:
        rows = []
    finally:
        con.close()
    return [{"error_type": r[0], "pattern": r[1], "context": r[2], "count": r[3]} for r in rows]


def render_injection(limit: int = 3, p: OmegaPaths | None = None) -> str:
    """Render the self-model directive injected before I generate."""
    patterns = get_top_error_patterns(limit=limit, p=p)
    if not patterns:
        return ""
    lines = ["<self_model>My known failure patterns — avoid these:"]
    for ptn in patterns:
        lines.append(f"  - [{ptn['error_type']}] {ptn['pattern']} (seen {ptn['count']}x)")
    lines.append("</self_model>")
    return "\n".join(lines)


def record_best_trace(task_type: str, trace_hash: str, tokens_used: int, thinking_ms: int, outcome: str, p: OmegaPaths | None = None) -> None:
    """Record a high-scoring reasoning trace for future few-shot injection."""
    pp = p or get_paths()
    init_self_model(pp)
    con = sqlite3.connect(_db_path(pp), timeout=10.0)
    try:
        con.execute(
            "INSERT OR IGNORE INTO self_model_best_traces(task_type, trace_hash, tokens_used, thinking_ms, outcome, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (task_type, trace_hash, tokens_used, thinking_ms, outcome, time.time()),
        )
        con.commit()
    except Exception as _exc:
        _sw("self_model", _exc, hot=True)
    finally:
        con.close()


def stats(p: OmegaPaths | None = None) -> dict[str, Any]:
    pp = p or get_paths()
    init_self_model(pp)
    con = sqlite3.connect(_db_path(pp), timeout=10.0)
    try:
        total = con.execute("SELECT COUNT(*) FROM self_model_errors").fetchone()[0]
        distinct = con.execute("SELECT COUNT(DISTINCT error_type) FROM self_model_errors").fetchone()[0]
        top = con.execute("SELECT error_type, pattern, count FROM self_model_errors ORDER BY count DESC LIMIT 5").fetchall()
    except Exception:
        total, distinct, top = 0, 0, []
    finally:
        con.close()
    return {
        "ok": True,
        "total_errors_logged": total,
        "distinct_error_types": distinct,
        "top_patterns": [{"error_type": t[0], "pattern": t[1], "count": t[2]} for t in top],
        "db_path": _db_path(pp),
    }
