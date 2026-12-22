"""Lossless raw event vault: gzip-tier compression (zstd/zlib) + SQLite WAL + FTS5.

Pure-stdlib L0/L1/L2 store. Python 3.14 uses ``compression.zstd`` when present;
Python 3.12 falls back to ``zlib``. The full payload is always stored losslessly,
while FTS indexes a head+tail preview so both ends of a huge output stay searchable.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import zlib
from typing import Any

from omega_core.errors import swallow as _omega_swallow

from . import OmegaPaths, ensure_dirs, get_paths, safe_fts_query

try:
    from compression import zstd as _zstd
except ImportError as _exc:
    _zstd = None
    _omega_swallow("raw_vault_zstd_import", _exc, hot=True)

_FORBIDDEN_SQL = (
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "REPLACE",
    "ATTACH", "DETACH", "PRAGMA", "VACUUM", "REINDEX", "ANALYZE",
    "BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT",
)
_MODULE_PATH_RE = re.compile(r"(?:omega_core|adapters/antigem|exocortex|tests)/[A-Za-z0-9_./-]+\.py")


def _compress_payload(obj: dict[str, Any]) -> tuple[bytes, str]:
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    if _zstd is not None:
        try:
            return (b"ZST1" + _zstd.compress(raw), "zstd")
        except Exception as exc:
            _omega_swallow("raw_vault_zstd_compress", exc, hot=True)
    return (b"ZLB1" + zlib.compress(raw, level=6), "zlib")


def _decompress_payload(blob: bytes) -> dict[str, Any]:
    try:
        if blob.startswith(b"ZST1") and _zstd is not None:
            raw = _zstd.decompress(blob[4:])
        elif blob.startswith((b"ZLB1", b"ZST1")):
            raw = zlib.decompress(blob[4:])
        else:
            raw = blob
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        _omega_swallow("raw_vault_decompress", exc, hot=True)
        return {}
    return parsed if isinstance(parsed, dict) else {}


def raw_vault_db_path(paths: OmegaPaths | None = None) -> str:
    return os.path.join((paths or get_paths()).omega_home, "raw_vault.db")


def _connect_raw(paths: OmegaPaths | None = None, *, read_only: bool = False) -> sqlite3.Connection:
    resolved = paths or get_paths()
    ensure_dirs(resolved)
    conn = sqlite3.connect(raw_vault_db_path(resolved), timeout=5.0)
    conn.row_factory = sqlite3.Row
    if read_only:
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS raw_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            conv_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            tool_name TEXT NOT NULL DEFAULT '',
            ok INTEGER NOT NULL DEFAULT 1,
            elapsed_ms REAL NOT NULL DEFAULT 0.0,
            cmd_text TEXT NOT NULL DEFAULT '',
            err_text TEXT NOT NULL DEFAULT '',
            output_len INTEGER NOT NULL DEFAULT 0,
            output_sha256 TEXT NOT NULL DEFAULT '',
            compression TEXT NOT NULL DEFAULT 'zstd',
            payload_blob BLOB NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_raw_conv_ts ON raw_events(conv_id, ts DESC);
        CREATE INDEX IF NOT EXISTS idx_raw_ok_ts ON raw_events(ok, ts DESC);
        CREATE INDEX IF NOT EXISTS idx_raw_tool ON raw_events(tool_name);

        CREATE VIRTUAL TABLE IF NOT EXISTS raw_events_fts USING fts5(
            conv_id, event_type, tool_name, cmd_text, output_preview, err_text
        );

        CREATE TABLE IF NOT EXISTS raw_summary_links (
            summary_key TEXT PRIMARY KEY,
            summary_text TEXT NOT NULL,
            conv_id TEXT NOT NULL DEFAULT '',
            event_ids_json TEXT NOT NULL DEFAULT '[]',
            created_ts REAL NOT NULL
        );
        """
    )
    conn.commit()
    return conn


def record_raw_event(
    conv_id: str,
    event_type: str,
    *,
    tool_name: str = "",
    cmd: str = "",
    args: dict[str, Any] | None = None,
    output: str = "",
    err: str = "",
    ok: bool = True,
    elapsed_ms: float = 0.0,
    meta: dict[str, Any] | None = None,
    paths: OmegaPaths | None = None,
) -> int:
    payload: dict[str, Any] = {
        "conv_id": conv_id,
        "event_type": event_type,
        "tool_name": tool_name,
        "cmd": cmd,
        "args": args or {},
        "output": output,
        "err": err,
        "ok": bool(ok),
        "elapsed_ms": float(elapsed_ms),
        "meta": meta or {},
    }
    blob, compression = _compress_payload(payload)
    output_preview = output[:16384]
    if len(output) > 16384:
        output_preview = output[:16384] + "\n" + output[-4096:]
    conn = _connect_raw(paths)
    try:
        cur = conn.execute(
            """
            INSERT INTO raw_events
                (ts, conv_id, event_type, tool_name, ok, elapsed_ms, cmd_text, err_text,
                 output_len, output_sha256, compression, payload_blob)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                time.time(),
                conv_id,
                event_type,
                tool_name,
                1 if ok else 0,
                float(elapsed_ms),
                cmd,
                err,
                len(output),
                hashlib.sha256(output.encode("utf-8")).hexdigest(),
                compression,
                blob,
            ),
        )
        event_id = int(cur.lastrowid or 0)
        conn.execute(
            """
            INSERT INTO raw_events_fts (rowid, conv_id, event_type, tool_name, cmd_text, output_preview, err_text)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (event_id, conv_id, event_type, tool_name, cmd, output_preview, err),
        )
        conn.commit()
        return event_id
    finally:
        conn.close()


def raw_read_event(event_id: int, *, paths: OmegaPaths | None = None) -> dict[str, Any]:
    conn = _connect_raw(paths)
    try:
        row = conn.execute("SELECT * FROM raw_events WHERE id = ?", (int(event_id),)).fetchone()
    finally:
        conn.close()
    if row is None:
        return {"ok": False, "error": "event_not_found"}
    payload = _decompress_payload(bytes(row["payload_blob"]))
    return {
        "ok": True,
        "id": row["id"],
        "ts": row["ts"],
        "conv_id": row["conv_id"],
        "event_type": row["event_type"],
        "tool_name": row["tool_name"],
        "event_ok": bool(row["ok"]),
        "elapsed_ms": row["elapsed_ms"],
        "cmd": payload.get("cmd", row["cmd_text"]),
        "args": payload.get("args", {}),
        "output": payload.get("output", ""),
        "err": payload.get("err", row["err_text"]),
        "meta": payload.get("meta", {}),
        "output_len": row["output_len"],
        "output_sha256": row["output_sha256"],
        "compression": row["compression"],
    }


def raw_describe_sessions(
    *, limit: int = 20, conv_id: str = "", paths: OmegaPaths | None = None
) -> list[dict[str, Any]]:
    cap = max(1, min(100, int(limit)))
    conn = _connect_raw(paths)
    try:
        if conv_id:
            rows = conn.execute(
                """
                SELECT conv_id,
                       COUNT(*) AS event_count,
                       SUM(CASE WHEN ok = 0 THEN 1 ELSE 0 END) AS error_count,
                       MIN(ts) AS first_ts,
                       MAX(ts) AS last_ts,
                       SUM(output_len) AS total_output_bytes
                FROM raw_events WHERE conv_id = ?
                GROUP BY conv_id ORDER BY last_ts DESC LIMIT ?
                """,
                (conv_id, cap),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT conv_id,
                       COUNT(*) AS event_count,
                       SUM(CASE WHEN ok = 0 THEN 1 ELSE 0 END) AS error_count,
                       MIN(ts) AS first_ts,
                       MAX(ts) AS last_ts,
                       SUM(output_len) AS total_output_bytes
                FROM raw_events
                GROUP BY conv_id ORDER BY last_ts DESC LIMIT ?
                """,
                (cap,),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _fts_rows(
    conn: sqlite3.Connection,
    fts_q: str,
    cap: int,
    conv_id: str,
    tool_name: str,
) -> list[dict[str, Any]]:
    clauses = ["raw_events_fts MATCH ?"]
    params: list[Any] = [fts_q]
    if conv_id:
        clauses.append("e.conv_id = ?")
        params.append(conv_id)
    if tool_name:
        clauses.append("e.tool_name = ?")
        params.append(tool_name)
    params.append(cap)
    rows = conn.execute(
        f"""
        SELECT e.id, e.ts, e.conv_id, e.event_type, e.tool_name, e.ok, e.elapsed_ms,
               e.cmd_text, e.err_text, e.output_len
        FROM raw_events_fts f
        JOIN raw_events e ON e.id = f.rowid
        WHERE {' AND '.join(clauses)}
        ORDER BY e.ts DESC
        LIMIT ?
        """,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def _like_rows(
    conn: sqlite3.Connection,
    query: str,
    cap: int,
    conv_id: str,
    tool_name: str,
) -> list[dict[str, Any]]:
    esc = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like = f"%{esc}%"
    clauses = ["(e.cmd_text LIKE ? ESCAPE '\\' OR e.err_text LIKE ? ESCAPE '\\' OR e.tool_name LIKE ? ESCAPE '\\')"]
    params: list[Any] = [like, like, like]
    if conv_id:
        clauses.append("e.conv_id = ?")
        params.append(conv_id)
    if tool_name:
        clauses.append("e.tool_name = ?")
        params.append(tool_name)
    params.append(cap)
    rows = conn.execute(
        f"""
        SELECT e.id, e.ts, e.conv_id, e.event_type, e.tool_name, e.ok, e.elapsed_ms,
               e.cmd_text, e.err_text, e.output_len
        FROM raw_events e
        WHERE {' AND '.join(clauses)}
        ORDER BY e.ts DESC
        LIMIT ?
        """,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def raw_fts_search(
    query: str,
    *,
    limit: int = 15,
    conv_id: str = "",
    tool_name: str = "",
    paths: OmegaPaths | None = None,
) -> list[dict[str, Any]]:
    cap = max(1, min(100, int(limit)))
    conn = _connect_raw(paths)
    try:
        for mode in ("AND", "OR"):
            fts_q = safe_fts_query(query, mode=mode)
            if not fts_q:
                continue
            try:
                rows = _fts_rows(conn, fts_q, cap, conv_id, tool_name)
            except sqlite3.Error as exc:
                _omega_swallow("raw_vault_fts", exc, hot=True)
                rows = []
            if rows:
                return rows
        try:
            return _like_rows(conn, query, cap, conv_id, tool_name)
        except sqlite3.Error as exc:
            _omega_swallow("raw_vault_like", exc, hot=True)
            return []
    finally:
        conn.close()


_RO_ALLOWED_ACTIONS = frozenset(
    a
    for a in (
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION,
        getattr(sqlite3, "SQLITE_RECURSIVE", -1),
    )
    if a >= 0
)


def _ro_authorizer(action: int, _p1: str | None, _p2: str | None, _db: str | None, _trig: str | None) -> int:
    if action in _RO_ALLOWED_ACTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _strip_sql_comments(sql: str) -> str:
    without_block = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", " ", without_block)


def raw_sql_query(
    sql: str,
    *,
    params: list[Any] | None = None,
    max_rows: int = 100,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    try:
        _connect_raw(paths).close()
    except Exception as exc:
        _omega_swallow("raw_vault_ensure_db", exc, hot=True)
        return {"ok": False, "error": f"SQL_ERROR: {exc}"}
    cleaned = _strip_sql_comments(sql or "").strip()
    if not cleaned:
        return {"ok": False, "error": "READ_ONLY_VIOLATION: empty SQL"}
    body = cleaned[:-1].strip() if cleaned.endswith(";") else cleaned
    if ";" in body:
        return {"ok": False, "error": "READ_ONLY_VIOLATION: multiple statements not allowed"}
    if not body:
        return {"ok": False, "error": "READ_ONLY_VIOLATION: empty SQL"}
    first = re.match(r"([A-Za-z]+)", body)
    if first is None or first.group(1).upper() not in ("SELECT", "WITH"):
        return {"ok": False, "error": "READ_ONLY_VIOLATION: only SELECT/WITH queries allowed"}
    forbidden = re.search(
        r"\b(" + "|".join(_FORBIDDEN_SQL) + r")\b",
        body,
        flags=re.IGNORECASE,
    )
    if forbidden is not None:
        return {"ok": False, "error": "READ_ONLY_VIOLATION: only SELECT/WITH queries allowed"}
    cap = max(1, min(1000, int(max_rows)))
    db_path = raw_vault_db_path(paths)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.set_authorizer(_ro_authorizer)
        cur = conn.execute(body, list(params or []))
        rows = [dict(r) for r in cur.fetchmany(cap)]
        return {"ok": True, "rows": rows, "count": len(rows)}
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"SQL_ERROR: {exc}"}
    finally:
        conn.close()


def link_summary_to_events(
    summary_key: str,
    summary_text: str,
    event_ids: list[int],
    *,
    conv_id: str = "",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    ids = [int(i) for i in event_ids]
    conn = _connect_raw(paths)
    try:
        conn.execute(
            """
            INSERT INTO raw_summary_links (summary_key, summary_text, conv_id, event_ids_json, created_ts)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(summary_key) DO UPDATE SET
                summary_text = excluded.summary_text,
                conv_id = excluded.conv_id,
                event_ids_json = excluded.event_ids_json,
                created_ts = excluded.created_ts
            """,
            (summary_key, summary_text, conv_id, json.dumps(ids), time.time()),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "summary_key": summary_key, "event_ids": ids}


def resolve_summary_events(summary_key: str, *, paths: OmegaPaths | None = None) -> dict[str, Any]:
    conn = _connect_raw(paths)
    try:
        row = conn.execute(
            "SELECT summary_key, summary_text, conv_id, event_ids_json FROM raw_summary_links WHERE summary_key = ?",
            (summary_key,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return {"ok": False, "error": "summary_not_found"}
    try:
        parsed = json.loads(row["event_ids_json"] or "[]")
        ids = [int(i) for i in parsed] if isinstance(parsed, list) else []
    except (ValueError, TypeError) as exc:
        _omega_swallow("raw_vault_resolve_ids", exc, hot=True)
        ids = []
    events = [raw_read_event(eid, paths=paths) for eid in ids]
    return {
        "ok": True,
        "summary_key": row["summary_key"],
        "summary_text": row["summary_text"],
        "conv_id": row["conv_id"],
        "event_ids": ids,
        "events": events,
    }


def dojo_weakness_report(
    *, days: int = 7, limit: int = 10, paths: OmegaPaths | None = None
) -> list[dict[str, Any]]:
    cap = max(1, min(1000, int(limit)))
    cutoff = time.time() - max(0, int(days)) * 86400
    conn = _connect_raw(paths)
    try:
        rows = conn.execute(
            """
            SELECT e.cmd_text, e.err_text, e.ok, e.elapsed_ms, f.output_preview
            FROM raw_events e
            LEFT JOIN raw_events_fts f ON f.rowid = e.id
            WHERE e.ts >= ? AND (e.ok = 0 OR e.elapsed_ms >= 500.0)
            ORDER BY e.ts DESC
            """,
            (cutoff,),
        ).fetchall()
    finally:
        conn.close()
    stats: dict[str, dict[str, Any]] = {}
    for row in rows:
        texts = [row["cmd_text"] or "", row["err_text"] or "", row["output_preview"] or ""]
        targets: set[str] = set()
        for text in texts:
            targets.update(_MODULE_PATH_RE.findall(text))
        is_failure = int(row["ok"]) == 0
        is_slow = float(row["elapsed_ms"]) >= 500.0
        sample = (row["err_text"] or "").strip()
        for target in sorted(targets):
            entry = stats.setdefault(
                target,
                {"target": target, "failures": 0, "slow_calls": 0, "weakness_score": 0.0, "sample_error": ""},
            )
            if is_failure:
                entry["failures"] += 1
            if is_slow:
                entry["slow_calls"] += 1
            if not entry["sample_error"] and sample:
                entry["sample_error"] = sample
    # Score after counting: failures weigh 3x, slow calls 1x.
    ranked = list(stats.values())
    for entry in ranked:
        entry["weakness_score"] = float(entry["failures"]) * 3.0 + float(entry["slow_calls"]) * 1.0
    ranked.sort(key=lambda s: (-float(s["weakness_score"]), -int(s["failures"]), str(s["target"])))
    return ranked[:cap]
