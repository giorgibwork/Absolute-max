"""Idempotent omega_vault.db upgrade + unified FTS5 recall (Python stdlib only).

What this module adds (all idempotent, re-runnable):

* Provenance columns on ``memories`` and ``past_fixes``:
  ``source_uri``, ``content_sha256``, ``verified_by``, ``created_at`` and
  ``source_commit`` (past_fixes only). Existing rows are backfilled from
  ``origin_uri`` / ``provenance_uri`` / ``authority`` / ``updated_at``.
* ``vault_docs`` canonical index + ``vault_fts`` (FTS5 external content) with
  sync triggers. One index covers memories, chats/handoffs, repo docs and
  verified past fixes, so recall is a single MATCH instead of five probes.
* Append-watermark sync for the virtual ``chats_fts_content`` table and for
  Markdown docs on disk (content-addressed, duplicate-sha dedupe).
* BM25 relevance + utility weighting + mild recency decay (single SQL scan).
* ``past_fixes`` seeding from real ``git log`` commits (0 LLM tokens).

Everything is guarded so a missing table, a corrupt FTS index or an exotic
query degrades to a LIKE scan instead of raising.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any

VAULT_SCHEMA_VERSION = 2
_DOC_MAX_BYTES = 200_000
_DOC_MAX_FILE_BYTES = 2_000_000
_SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".exp_home", "browser_runtime"}
_RECENCY_HALF_LIFE_S = 30 * 86400  # 30 days
_RECENCY_WEIGHT = 0.15

PROV_MEMORIES = {
    "source_uri": "TEXT NOT NULL DEFAULT ''",
    "content_sha256": "TEXT NOT NULL DEFAULT ''",
    "verified_by": "TEXT NOT NULL DEFAULT ''",
    "created_at": "INTEGER NOT NULL DEFAULT 0",
}
PROV_FIXES = {
    "source_uri": "TEXT NOT NULL DEFAULT ''",
    "content_sha256": "TEXT NOT NULL DEFAULT ''",
    "verified_by": "TEXT NOT NULL DEFAULT ''",
    "source_commit": "TEXT NOT NULL DEFAULT ''",
}

_TRIGGERS = (
    "vault_docs_ai",
    "vault_docs_ad",
    "vault_docs_au",
    "mem_vault_ai",
    "mem_vault_ad",
    "mem_vault_au",
    "pfx_vault_ai",
    "pfx_vault_ad",
    "pfx_vault_au",
    "pfx_fts_ai",
    "pfx_fts_ad",
    "pfx_fts_au",
)

_FIX_RX = re.compile(
    r"\b(fix|fixed|bug|regress|regression|hotfix|repair|harden|correct|resolve|"
    r"tamper|mismatch|fallback|gate\s+pass)\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
    )


def _table_cols(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.OperationalError:
        return set()


def _add_columns(conn: sqlite3.Connection, table: str, spec: dict[str, str]) -> list[str]:
    if not _table_exists(conn, table):
        return []
    cols = _table_cols(conn, table)
    added: list[str] = []
    for name, ddl in spec.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
            added.append(name)
    return added


def _meta_get(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    try:
        row = conn.execute("SELECT value FROM vault_meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default
    except sqlite3.OperationalError:
        return default


def _meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO vault_meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def _meta_int(conn: sqlite3.Connection, key: str) -> int:
    try:
        return int(_meta_get(conn, key, "0") or 0)
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------
def _create_meta(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS vault_meta ("
        "key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')"
    )


def _create_vault_docs(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS vault_docs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            ref_id TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            source_uri TEXT NOT NULL DEFAULT '',
            content_sha256 TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL DEFAULT 0,
            utility_score REAL NOT NULL DEFAULT 0.5,
            UNIQUE(kind, ref_id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_vault_docs_kind ON vault_docs(kind)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_vault_docs_sha ON vault_docs(content_sha256)"
    )


def _create_vault_fts(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='vault_fts'"
    ).fetchone()
    if row and "vault_docs" not in (row[0] or ""):
        # A stale/foreign vault_fts definition: it is a derived index, safe to drop.
        conn.execute("DROP TABLE vault_fts")
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS vault_fts USING fts5(
            kind, title, body, source_uri,
            content='vault_docs', content_rowid='id',
            tokenize='unicode61 remove_diacritics 2'
        )
        """
    )


def _create_triggers(conn: sqlite3.Connection) -> None:
    # Keep vault_fts in sync with its external-content table.
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS vault_docs_ai AFTER INSERT ON vault_docs BEGIN
            INSERT INTO vault_fts(rowid, kind, title, body, source_uri)
            VALUES (new.id, new.kind, new.title, new.body, new.source_uri);
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS vault_docs_ad AFTER DELETE ON vault_docs BEGIN
            INSERT INTO vault_fts(vault_fts, rowid, kind, title, body, source_uri)
            VALUES ('delete', old.id, old.kind, old.title, old.body, old.source_uri);
        END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS vault_docs_au AFTER UPDATE ON vault_docs BEGIN
            INSERT INTO vault_fts(vault_fts, rowid, kind, title, body, source_uri)
            VALUES ('delete', old.id, old.kind, old.title, old.body, old.source_uri);
            INSERT INTO vault_fts(rowid, kind, title, body, source_uri)
            VALUES (new.id, new.kind, new.title, new.body, new.source_uri);
        END
        """
    )
    # Mirror base-table writes into vault_docs immediately (provenance is fixed
    # by the next watermark sync when a writer did not set content_sha256).
    if _table_exists(conn, "memories"):
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS mem_vault_ai AFTER INSERT ON memories BEGIN
                INSERT INTO vault_docs(kind, ref_id, title, body, source_uri,
                                       content_sha256, created_at, utility_score)
                VALUES ('memory', new.key, new.key, new.text,
                        COALESCE(NULLIF(new.source_uri,''), new.origin_uri, 'local://vault'),
                        new.content_sha256, new.created_at, new.utility_score)
                ON CONFLICT(kind, ref_id) DO UPDATE SET
                    title=excluded.title, body=excluded.body,
                    source_uri=excluded.source_uri,
                    content_sha256=excluded.content_sha256,
                    created_at=excluded.created_at,
                    utility_score=excluded.utility_score;
            END
            """
        )
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS mem_vault_ad AFTER DELETE ON memories BEGIN
                DELETE FROM vault_docs WHERE kind='memory' AND ref_id=old.key;
            END
            """
        )
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS mem_vault_au AFTER UPDATE ON memories BEGIN
                UPDATE vault_docs SET
                    title=new.key, body=new.text,
                    source_uri=COALESCE(NULLIF(new.source_uri,''), new.origin_uri, 'local://vault'),
                    content_sha256=new.content_sha256,
                    created_at=new.created_at, utility_score=new.utility_score
                WHERE kind='memory' AND ref_id=old.key;
            END
            """
        )
    if _table_exists(conn, "past_fixes"):
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS pfx_vault_ai AFTER INSERT ON past_fixes BEGIN
                INSERT INTO vault_docs(kind, ref_id, title, body, source_uri,
                                       content_sha256, created_at, utility_score)
                VALUES ('past_fix', CAST(new.id AS TEXT), new.symptom,
                        new.symptom || char(10) || new.root_cause || char(10) ||
                        new.verified_fix || char(10) || new.verification_cmd,
                        COALESCE(NULLIF(new.source_uri,''), new.provenance_uri, 'local://past_fixes'),
                        new.content_sha256, new.created_at, 0.7)
                ON CONFLICT(kind, ref_id) DO UPDATE SET
                    title=excluded.title, body=excluded.body,
                    source_uri=excluded.source_uri,
                    content_sha256=excluded.content_sha256,
                    created_at=excluded.created_at, utility_score=excluded.utility_score;
            END
            """
        )
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS pfx_vault_ad AFTER DELETE ON past_fixes BEGIN
                DELETE FROM vault_docs WHERE kind='past_fix' AND ref_id=CAST(old.id AS TEXT);
            END
            """
        )
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS pfx_vault_au AFTER UPDATE ON past_fixes BEGIN
                UPDATE vault_docs SET
                    title=new.symptom,
                    body=new.symptom || char(10) || new.root_cause || char(10) ||
                         new.verified_fix || char(10) || new.verification_cmd,
                    source_uri=COALESCE(NULLIF(new.source_uri,''), new.provenance_uri, 'local://past_fixes'),
                    content_sha256=new.content_sha256,
                    created_at=new.created_at
                WHERE kind='past_fix' AND ref_id=CAST(old.id AS TEXT);
            END
            """
        )
        # Fix the historical gap: past_fixes_fts had no sync triggers, so
        # deletes/updates drifted. add_past_fix no longer inserts manually.
        if _table_exists(conn, "past_fixes_fts"):
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS pfx_fts_ai AFTER INSERT ON past_fixes BEGIN
                    INSERT INTO past_fixes_fts(rowid, symptom, root_cause, verified_fix, provenance_uri)
                    VALUES (new.id, new.symptom, new.root_cause, new.verified_fix, new.provenance_uri);
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS pfx_fts_ad AFTER DELETE ON past_fixes BEGIN
                    INSERT INTO past_fixes_fts(past_fixes_fts, rowid, symptom, root_cause, verified_fix, provenance_uri)
                    VALUES ('delete', old.id, old.symptom, old.root_cause, old.verified_fix, old.provenance_uri);
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS pfx_fts_au AFTER UPDATE ON past_fixes BEGIN
                    INSERT INTO past_fixes_fts(past_fixes_fts, rowid, symptom, root_cause, verified_fix, provenance_uri)
                    VALUES ('delete', old.id, old.symptom, old.root_cause, old.verified_fix, old.provenance_uri);
                    INSERT INTO past_fixes_fts(rowid, symptom, root_cause, verified_fix, provenance_uri)
                    VALUES (new.id, new.symptom, new.root_cause, new.verified_fix, new.provenance_uri);
                END
                """
            )


# ---------------------------------------------------------------------------
# doc discovery + sync
# ---------------------------------------------------------------------------
def _doc_files(repo_root: str | Path) -> list[Path]:
    root = Path(repo_root)
    files: list[Path] = []
    try:
        files.extend(root.glob("*.md"))
        docs = root / "docs"
        if docs.is_dir():
            for p in docs.rglob("*.md"):
                if not any(part in _SKIP_DIRS for part in p.parts):
                    files.append(p)
    except OSError:
        pass
    seen: set[str] = set()
    uniq: list[Path] = []
    for p in files:
        try:
            key = str(p.resolve())
            if key in seen or not p.is_file():
                continue
            seen.add(key)
            uniq.append(p)
        except OSError:
            continue
    return uniq


def docs_signature(repo_root: str | Path) -> str:
    parts: list[str] = []
    root = Path(repo_root)
    for p in _doc_files(repo_root):
        try:
            st = p.stat()
            parts.append(f"{p.relative_to(root).as_posix()}:{st.st_size}:{st.st_mtime_ns}")
        except (OSError, ValueError):
            continue
    return sha256_text("\n".join(sorted(parts)))


def sync_docs(conn: sqlite3.Connection, repo_root: str | Path) -> int:
    root = Path(repo_root)
    seen: set[str] = set()
    n = 0
    for p in _doc_files(repo_root):
        try:
            st = p.stat()
            if st.st_size > _DOC_MAX_FILE_BYTES:
                continue
            rel = p.relative_to(root).as_posix()
            text = p.read_text(encoding="utf-8", errors="replace")[:_DOC_MAX_BYTES]
        except (OSError, ValueError):
            continue
        _upsert_doc(
            conn, "doc", rel, rel, text, f"file://{rel}", int(st.st_mtime), 0.6
        )
        seen.add(rel)
        n += 1
    try:
        existing = {
            r[0] for r in conn.execute("SELECT ref_id FROM vault_docs WHERE kind='doc'")
        }
        for stale in existing - seen:
            conn.execute("DELETE FROM vault_docs WHERE kind='doc' AND ref_id=?", (stale,))
    except sqlite3.OperationalError:
        pass
    _dedupe_docs(conn)
    return n


def _dedupe_docs(conn: sqlite3.Connection) -> int:
    """Content-address dedupe: one doc row per distinct body, newest mtime wins."""
    removed = 0
    try:
        shas = [
            r[0]
            for r in conn.execute(
                "SELECT content_sha256 FROM vault_docs WHERE kind='doc' "
                "AND content_sha256<>'' GROUP BY content_sha256 HAVING COUNT(*)>1"
            ).fetchall()
        ]
        for sha in shas:
            ids = [
                r[0]
                for r in conn.execute(
                    "SELECT id FROM vault_docs WHERE kind='doc' AND content_sha256=? "
                    "ORDER BY created_at DESC, id ASC",
                    (sha,),
                ).fetchall()
            ]
            for row_id in ids[1:]:
                conn.execute("DELETE FROM vault_docs WHERE id=?", (row_id,))
                removed += 1
    except sqlite3.OperationalError:
        pass
    return removed


def _upsert_doc(
    conn: sqlite3.Connection,
    kind: str,
    ref_id: str,
    title: str,
    body: str,
    source_uri: str,
    created_at: int,
    utility_score: float,
) -> str:
    sha = sha256_text(body)
    conn.execute(
        """
        INSERT INTO vault_docs(kind, ref_id, title, body, source_uri,
                               content_sha256, created_at, utility_score)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(kind, ref_id) DO UPDATE SET
            title=excluded.title,
            body=excluded.body,
            source_uri=excluded.source_uri,
            content_sha256=excluded.content_sha256,
            created_at=excluded.created_at,
            utility_score=excluded.utility_score
        WHERE vault_docs.content_sha256<>excluded.content_sha256
           OR vault_docs.title<>excluded.title
           OR vault_docs.source_uri<>excluded.source_uri
           OR vault_docs.utility_score<>excluded.utility_score
        """,
        (
            kind,
            ref_id,
            (title or "")[:500],
            body or "",
            (source_uri or "")[:1000],
            sha,
            int(created_at or 0),
            float(utility_score if utility_score is not None else 0.5),
        ),
    )
    return sha


# ---------------------------------------------------------------------------
# base-table sync
# ---------------------------------------------------------------------------
def sync_memories(conn: sqlite3.Connection) -> int:
    if not _table_exists(conn, "memories"):
        return 0
    rows = conn.execute(
        "SELECT id, key, tags, text, authority, origin_uri, updated_at, utility_score, "
        "content_sha256, source_uri, verified_by, created_at FROM memories"
    ).fetchall()
    for r in rows:
        body = (r[3] or "") + (("\n" + r[2]) if r[2] else "")
        sha = sha256_text(body)
        if (r[8] or "") != sha:
            conn.execute("UPDATE memories SET content_sha256=? WHERE id=?", (sha, r[0]))
        if not r[9]:
            conn.execute(
                "UPDATE memories SET source_uri=? WHERE id=? AND (source_uri='' OR source_uri IS NULL)",
                (r[5] or "local://vault", r[0]),
            )
        if not r[10]:
            conn.execute(
                "UPDATE memories SET verified_by=? WHERE id=? AND (verified_by='' OR verified_by IS NULL)",
                (r[4] or "", r[0]),
            )
        if not r[11]:
            conn.execute(
                "UPDATE memories SET created_at=? WHERE id=? AND created_at=0",
                (r[6] or 0, r[0]),
            )
        _upsert_doc(
            conn,
            "memory",
            r[1],
            r[1],
            body,
            r[9] or r[5] or "local://vault",
            r[11] or r[6],
            r[7] if r[7] is not None else 0.5,
        )
    return len(rows)


def sync_fixes(conn: sqlite3.Connection) -> int:
    if not _table_exists(conn, "past_fixes"):
        return 0
    rows = conn.execute(
        "SELECT id, symptom, root_cause, verified_fix, verification_cmd, "
        "provenance_uri, created_at, source_uri, content_sha256, verified_by, "
        "source_commit FROM past_fixes"
    ).fetchall()
    for r in rows:
        body = "\n".join(
            x for x in (r[1], r[2], r[3], r[4]) if x
        )
        sha = sha256_text(body)
        if (r[8] or "") != sha:
            conn.execute("UPDATE past_fixes SET content_sha256=? WHERE id=?", (sha, r[0]))
        if not r[7]:
            conn.execute(
                "UPDATE past_fixes SET source_uri=? WHERE id=? AND (source_uri='' OR source_uri IS NULL)",
                (r[5] or "local://past_fixes", r[0]),
            )
        if not r[9]:
            conn.execute(
                "UPDATE past_fixes SET verified_by=? WHERE id=? AND (verified_by='' OR verified_by IS NULL)",
                ("git-log" if r[10] else "manual", r[0]),
            )
        _upsert_doc(
            conn,
            "past_fix",
            str(r[0]),
            r[1],
            body,
            r[7] or r[5] or "local://past_fixes",
            r[6],
            0.7,
        )
    return len(rows)


def sync_chats(conn: sqlite3.Connection) -> int:
    if not _table_exists(conn, "chats_fts_content"):
        return 0
    try:
        n_src = int(conn.execute("SELECT COUNT(*) FROM chats_fts_content").fetchone()[0])
        n_idx = int(
            conn.execute("SELECT COUNT(*) FROM vault_docs WHERE kind='chat'").fetchone()[0]
        )
        last = _meta_int(conn, "chats_rowid")
        full = n_src != n_idx or n_src < last
        if full:
            conn.execute("DELETE FROM vault_docs WHERE kind='chat'")
            rows = conn.execute(
                "SELECT rowid, c0, c1, c2, c3 FROM chats_fts_content ORDER BY rowid"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT rowid, c0, c1, c2, c3 FROM chats_fts_content "
                "WHERE rowid>? ORDER BY rowid",
                (last,),
            ).fetchall()
    except sqlite3.OperationalError:
        return 0
    if not rows:
        return 0
    for rowid, c0, c1, c2, c3 in rows:
        title = (c1 or c2 or "chat")[:200]
        body = "\n".join(x for x in (c2, c3) if x)
        _upsert_doc(
            conn,
            "chat",
            str(rowid),
            title,
            body,
            f"local://vault/chats/{c0 or ''}",
            0,
            0.5,
        )
        last = int(rowid)
    _meta_set(conn, "chats_rowid", str(last))
    return len(rows)


# ---------------------------------------------------------------------------
# freshness fast-path
# ---------------------------------------------------------------------------
def _is_current(
    conn: sqlite3.Connection, repo_root: str | Path, index_docs: bool
) -> bool:
    if _meta_get(conn, "version") != str(VAULT_SCHEMA_VERSION):
        return False
    if not _table_exists(conn, "vault_docs") or not _table_exists(conn, "vault_fts"):
        return False
    for tr in _TRIGGERS:
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=?", (tr,)
        ).fetchone():
            return False
    for table, spec in (("memories", PROV_MEMORIES), ("past_fixes", PROV_FIXES)):
        if _table_exists(conn, table) and not set(spec).issubset(_table_cols(conn, table)):
            return False
    try:
        if _table_exists(conn, "memories"):
            if int(
                conn.execute("SELECT COALESCE(MAX(id),0) FROM memories").fetchone()[0]
            ) > _meta_int(conn, "memories_max_id"):
                return False
        if _table_exists(conn, "past_fixes"):
            if int(
                conn.execute("SELECT COALESCE(MAX(id),0) FROM past_fixes").fetchone()[0]
            ) > _meta_int(conn, "fixes_max_id"):
                return False
        if _table_exists(conn, "chats_fts_content"):
            n_src = int(
                conn.execute("SELECT COUNT(*) FROM chats_fts_content").fetchone()[0]
            )
            n_idx = int(
                conn.execute(
                    "SELECT COUNT(*) FROM vault_docs WHERE kind='chat'"
                ).fetchone()[0]
            )
            if n_src != n_idx:
                return False
    except sqlite3.OperationalError:
        return False
    if index_docs and _meta_get(conn, "docs_sig", "") != docs_signature(repo_root):
        return False
    return True


# ---------------------------------------------------------------------------
# public migration entry point
# ---------------------------------------------------------------------------
def ensure_vault_schema(
    conn: sqlite3.Connection,
    *,
    repo_root: str | Path | None = None,
    index_docs: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Run the idempotent upgrade. Safe to call on every connection open."""
    t0 = time.perf_counter()
    root = str(repo_root or os.environ.get("OMEGA_REPO_ROOT") or os.getcwd())
    _create_meta(conn)
    if not force and _is_current(conn, root, index_docs):
        return {
            "ok": True,
            "noop": True,
            "version": VAULT_SCHEMA_VERSION,
            "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    added = {
        "memories": _add_columns(conn, "memories", PROV_MEMORIES),
        "past_fixes": _add_columns(conn, "past_fixes", PROV_FIXES),
    }
    _create_vault_docs(conn)
    _create_vault_fts(conn)
    _create_triggers(conn)

    # One-time repair of the legacy past_fixes_fts index (external content).
    if _meta_get(conn, "fts_rebuilt") != "1" or force:
        try:
            conn.execute("INSERT INTO past_fixes_fts(past_fixes_fts) VALUES('rebuild')")
        except sqlite3.OperationalError:
            pass
        _meta_set(conn, "fts_rebuilt", "1")

    if force:
        _meta_set(conn, "chats_rowid", "0")

    n_mem = sync_memories(conn)
    n_fix = sync_fixes(conn)
    n_chat = sync_chats(conn)
    n_doc = sync_docs(conn, root) if index_docs else 0

    if _table_exists(conn, "memories"):
        _meta_set(
            conn,
            "memories_max_id",
            str(conn.execute("SELECT COALESCE(MAX(id),0) FROM memories").fetchone()[0]),
        )
    if _table_exists(conn, "past_fixes"):
        _meta_set(
            conn,
            "fixes_max_id",
            str(conn.execute("SELECT COALESCE(MAX(id),0) FROM past_fixes").fetchone()[0]),
        )
    _meta_set(conn, "docs_sig", docs_signature(root) if index_docs else "")
    _meta_set(conn, "version", str(VAULT_SCHEMA_VERSION))
    conn.commit()

    return {
        "ok": True,
        "noop": False,
        "version": VAULT_SCHEMA_VERSION,
        "added_columns": added,
        "synced": {
            "memories": n_mem,
            "past_fixes": n_fix,
            "chats": n_chat,
            "docs": n_doc,
        },
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


# ---------------------------------------------------------------------------
# recall
# ---------------------------------------------------------------------------
def fts_query(query: str, max_terms: int = 10) -> str | None:
    toks = [t for t in re.findall(r"[\w]+", query or "", flags=re.UNICODE) if len(t) >= 2]
    if not toks:
        return None
    # Phrase-prefix terms: "timeout"* matches timeout/timeouts/timeouterror.
    return " OR ".join(f'"{t}"*' for t in toks[:max_terms])


def vault_recall(
    conn: sqlite3.Connection | str | Path,
    query: str,
    *,
    limit: int = 5,
    kind: str | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    """Single-index recall: BM25 relevance * utility boost + mild recency decay."""
    t0 = time.perf_counter()
    if isinstance(conn, (str, Path)):
        c = sqlite3.connect(str(conn), timeout=5.0)
        own = True
    else:
        c = conn
        own = False
    try:
        q = (query or "").strip()
        if not q:
            return {"ok": False, "error": "empty_query", "hits": [], "ms": 0.0}
        fq = fts_query(q)
        if not fq:
            return {"ok": False, "error": "no_tokens", "hits": [], "ms": 0.0}
        ts = int(now if now is not None else time.time())
        lim = max(1, min(50, int(limit)))
        kind_sql = " AND d.kind = ?" if kind else ""
        sql = (
            "SELECT d.kind, d.ref_id, d.title, substr(d.body,1,240) AS snippet, "
            "d.source_uri, d.created_at, d.utility_score, -bm25(vault_fts) AS rel "
            "FROM vault_fts JOIN vault_docs d ON d.id = vault_fts.rowid "
            f"WHERE vault_fts MATCH ?{kind_sql} "
            "ORDER BY (-bm25(vault_fts)) * (0.75 + 0.5 * d.utility_score) "
            "+ ? * (1.0 / (1.0 + max(0, ? - d.created_at) / 2592000.0)) DESC "
            "LIMIT ?"
        )
        params: list[Any] = [fq]
        if kind:
            params.append(kind)
        params.extend([_RECENCY_WEIGHT, ts, lim])
        try:
            rows = c.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            like = f"%{q}%"
            lsql = (
                "SELECT kind, ref_id, title, substr(body,1,240), source_uri, "
                "created_at, utility_score, 0.0 FROM vault_docs "
                "WHERE (title LIKE ? OR body LIKE ?)"
            )
            lp: list[Any] = [like, like]
            if kind:
                lsql += " AND kind = ?"
                lp.append(kind)
            lsql += " ORDER BY utility_score DESC, created_at DESC LIMIT ?"
            lp.append(lim)
            rows = c.execute(lsql, lp).fetchall()
        hits = [
            {
                "kind": r[0],
                "ref_id": r[1],
                "title": r[2],
                "snippet": (r[3] or "").replace("\n", " ")[:240],
                "source_uri": r[4],
                "created_at": r[5],
                "utility_score": round(float(r[6] or 0.0), 4),
                "score": round(float(r[7] or 0.0), 6),
            }
            for r in rows
        ]
        return {
            "ok": True,
            "query": q,
            "kind": kind or "all",
            "n": len(hits),
            "ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "hits": hits,
        }
    finally:
        if own:
            c.close()


# ---------------------------------------------------------------------------
# stats + git seeding
# ---------------------------------------------------------------------------
def vault_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    out: dict[str, Any] = {"schema_version": _meta_get(conn, "version")}
    try:
        out["kinds"] = {
            r[0]: int(r[1])
            for r in conn.execute(
                "SELECT kind, COUNT(*) FROM vault_docs GROUP BY kind ORDER BY kind"
            ).fetchall()
        }
        out["total_docs"] = int(
            conn.execute("SELECT COUNT(*) FROM vault_docs").fetchone()[0]
        )
        out["with_sha"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM vault_docs WHERE content_sha256<>''"
            ).fetchone()[0]
        )
        out["fts_rows"] = int(
            conn.execute("SELECT COUNT(*) FROM vault_fts").fetchone()[0]
        )
        out["duplicate_refs"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM (SELECT kind, ref_id FROM vault_docs "
                "GROUP BY kind, ref_id HAVING COUNT(*)>1)"
            ).fetchone()[0]
        )
        out["integrity"] = conn.execute("PRAGMA integrity_check").fetchone()[0]
    except sqlite3.OperationalError as exc:
        out["error"] = str(exc)
    return out


def _git_log(repo_root: str | Path, rev_range: str) -> list[tuple[str, str, str, int]]:
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(repo_root),
                "log",
                "--format=%H%x1f%s%x1f%b%x1f%ct%x1e",
                "--reverse",
                rev_range,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    out: list[tuple[str, str, str, int]] = []
    for rec in proc.stdout.split("\x1e"):
        rec = rec.strip("\n")
        if not rec:
            continue
        parts = rec.split("\x1f", 3)
        if len(parts) != 4:
            continue
        sha, subj, body, ct = parts
        try:
            ts = int(ct.strip() or 0)
        except ValueError:
            ts = 0
        out.append((sha.strip(), subj.strip(), body.strip(), ts))
    return out


def seed_past_fixes_from_git(
    conn: sqlite3.Connection,
    repo_root: str | Path,
    rev_range: str = "e0b938d..HEAD",
) -> dict[str, Any]:
    """Seed verified past_fixes from real git commits. Deterministic, 0 LLM tokens."""
    if not _table_exists(conn, "past_fixes"):
        return {"ok": False, "error": "past_fixes_missing"}
    commits = _git_log(repo_root, rev_range)
    seeded: list[str] = []
    skipped: list[str] = []
    for sha, subj, body, ct in commits:
        if not _FIX_RX.search(f"{subj}\n{body}"):
            continue
        if conn.execute(
            "SELECT 1 FROM past_fixes WHERE source_commit=?", (sha,)
        ).fetchone():
            skipped.append(sha[:12])
            continue
        symptom = (subj or "git change")[:500]
        root_cause = (body or subj or "")[:2000]
        verified_fix = f"See commit {sha[:12]}: {subj}"[:2000]
        verification_cmd = "omega preflight"
        provenance = f"git://{sha}"
        content = "\n".join((symptom, root_cause, verified_fix, verification_cmd))
        cur = conn.execute(
            "INSERT INTO past_fixes(symptom, root_cause, verified_fix, "
            "verification_cmd, provenance_uri, created_at, source_uri, "
            "content_sha256, verified_by, source_commit) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                symptom,
                root_cause,
                verified_fix,
                verification_cmd,
                provenance,
                ct or int(time.time()),
                provenance,
                sha256_text(content),
                "git-log",
                sha,
            ),
        )
        row_id = int(cur.lastrowid or 0)
        _upsert_doc(
            conn,
            "past_fix",
            str(row_id),
            symptom,
            content,
            provenance,
            ct or int(time.time()),
            0.7,
        )
        seeded.append(sha[:12])
    conn.commit()
    if seeded:
        ensure_vault_schema(conn, repo_root=repo_root, force=False)
    return {
        "ok": True,
        "rev_range": rev_range,
        "scanned": len(commits),
        "seeded": seeded,
        "skipped_existing": skipped,
    }
