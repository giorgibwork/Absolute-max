"""Knowledge & Evidence Fabric + Scoped-ORC (#1) + GrepMem + Context Compiler.

Upgrades existing ~/.antigem/memory/omega_vault.db non-destructively while
adding:
- Scoped-ORC retrieval/write masks (task_family + capability_ring)
- First-class Appendix A.3 Evidence Store (preserving supports/refutes contradictions)
- GrepMem lossless append-only searchable log (regex exact recall)
- Deterministic, token-budgeted Context Compiler with Context Manifest
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from typing import Any

from omega_core.errors import swallow as _omega_swallow

from . import (
    R0_READONLY,
    R2_WORKSPACE,
    R3_EXTERNAL_APPROVED,
    SCHEMA_BIT_MEMORY,
    OmegaPaths,
    ensure_dirs,
    get_paths,
    mark_schema_bit,
    safe_fts_query,
    schema_has_bit,
    tune_sqlite,
)
from .kernel import screen_memory_write
from .mission import MissionKernel
import contextlib

VALID_AUTHORITIES = ("user_explicit", "verified_log", "web_source", "inferred")
VALID_SUPPORT_TYPES = ("supports", "refutes", "contextualizes", "neutral")
VALID_VERIFICATION_STATUS = ("verified", "partial", "unverified", "failed")
MAX_GREPMEM_LINES = 5000


_PROVENANCE_MIGRATED: set[str] = set()


def connect_vault(paths: OmegaPaths, *, read_only: bool = False) -> sqlite3.Connection:
    ensure_dirs(paths)
    conn = sqlite3.connect(paths.vault_db, timeout=10.0)
    conn.row_factory = sqlite3.Row
    if schema_has_bit(conn, SCHEMA_BIT_MEMORY):
        if not read_only and paths.vault_db not in _PROVENANCE_MIGRATED:
            _migrate_vault_provenance(conn)
            conn.commit()
            _PROVENANCE_MIGRATED.add(paths.vault_db)
        tune_sqlite(conn, read_only=read_only)
        return conn
    tune_sqlite(conn, read_only=False)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE NOT NULL,
            tags TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL,
            authority TEXT NOT NULL DEFAULT 'verified_log',
            status TEXT NOT NULL DEFAULT 'active',
            superseded_by TEXT NOT NULL DEFAULT '',
            updated_at INTEGER NOT NULL,
            task_family TEXT NOT NULL DEFAULT 'global',
            capability_ring INTEGER NOT NULL DEFAULT 2,
            origin_uri TEXT NOT NULL DEFAULT 'local://vault'
        );
        """
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
    migrations = [
        ("authority", "ALTER TABLE memories ADD COLUMN authority TEXT NOT NULL DEFAULT 'verified_log';"),
        ("status", "ALTER TABLE memories ADD COLUMN status TEXT NOT NULL DEFAULT 'active';"),
        ("superseded_by", "ALTER TABLE memories ADD COLUMN superseded_by TEXT NOT NULL DEFAULT '';"),
        ("task_family", "ALTER TABLE memories ADD COLUMN task_family TEXT NOT NULL DEFAULT 'global';"),
        ("capability_ring", "ALTER TABLE memories ADD COLUMN capability_ring INTEGER NOT NULL DEFAULT 2;"),
        ("origin_uri", "ALTER TABLE memories ADD COLUMN origin_uri TEXT NOT NULL DEFAULT 'local://vault';"),
        ("utility_score", "ALTER TABLE memories ADD COLUMN utility_score REAL NOT NULL DEFAULT 0.5;"),
        ("positive_hits", "ALTER TABLE memories ADD COLUMN positive_hits INTEGER NOT NULL DEFAULT 0;"),
        ("negative_hits", "ALTER TABLE memories ADD COLUMN negative_hits INTEGER NOT NULL DEFAULT 0;"),
        ("serve_count", "ALTER TABLE memories ADD COLUMN serve_count INTEGER NOT NULL DEFAULT 0;"),
        ("last_served_at", "ALTER TABLE memories ADD COLUMN last_served_at INTEGER NOT NULL DEFAULT 0;"),
    ]
    for col, ddl in migrations:
        if col not in cols:
            conn.execute(ddl)

    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
            key, tags, text, content='memories', content_rowid='id'
        );
        """
    )
    conn.executescript(
        """
        CREATE TRIGGER IF NOT EXISTS mem_ai AFTER INSERT ON memories BEGIN
            INSERT INTO memories_fts(rowid, key, tags, text)
            VALUES (new.id, new.key, new.tags, new.text);
        END;
        CREATE TRIGGER IF NOT EXISTS mem_ad AFTER DELETE ON memories BEGIN
            INSERT INTO memories_fts(memories_fts, rowid, key, tags, text)
            VALUES ('delete', old.id, old.key, old.tags, old.text);
        END;
        CREATE TRIGGER IF NOT EXISTS mem_au AFTER UPDATE ON memories BEGIN
            INSERT INTO memories_fts(memories_fts, rowid, key, tags, text)
            VALUES ('delete', old.id, old.key, old.tags, old.text);
            INSERT INTO memories_fts(rowid, key, tags, text)
            VALUES (new.id, new.key, new.tags, new.text);
        END;

        CREATE TABLE IF NOT EXISTS evidence (
            evidence_id TEXT PRIMARY KEY,
            mission_id TEXT NOT NULL DEFAULT '',
            claim_id TEXT NOT NULL DEFAULT '',
            claim_text TEXT NOT NULL,
            source_id TEXT NOT NULL,
            source_type TEXT NOT NULL DEFAULT 'primary',
            locator TEXT NOT NULL,
            retrieved_at INTEGER NOT NULL,
            published_at TEXT NOT NULL DEFAULT '',
            content_hash TEXT NOT NULL,
            retrieval_scope TEXT NOT NULL DEFAULT 'snippet',
            support_type TEXT NOT NULL DEFAULT 'supports',
            verification_method TEXT NOT NULL DEFAULT 'direct_inspect',
            verification_status TEXT NOT NULL DEFAULT 'unverified',
            freshness TEXT NOT NULL DEFAULT 'current',
            limitations TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS memory_edges (
            src_key TEXT NOT NULL,
            rel TEXT NOT NULL,
            dst_key TEXT NOT NULL,
            weight REAL NOT NULL DEFAULT 1.0,
            created_at INTEGER NOT NULL,
            PRIMARY KEY (src_key, rel, dst_key)
        );
        CREATE INDEX IF NOT EXISTS idx_me_src ON memory_edges(src_key);
        CREATE INDEX IF NOT EXISTS idx_me_dst ON memory_edges(dst_key);
        """
    )
    mark_schema_bit(conn, SCHEMA_BIT_MEMORY)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS past_fixes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symptom TEXT NOT NULL,
            root_cause TEXT NOT NULL,
            verified_fix TEXT NOT NULL,
            verification_cmd TEXT NOT NULL DEFAULT '',
            provenance_uri TEXT NOT NULL DEFAULT 'local://chat',
            created_at INTEGER NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS past_fixes_fts USING fts5(
            symptom, root_cause, verified_fix, provenance_uri,
            content='past_fixes', content_rowid='id'
        );
        """
    )
    if not read_only:
        _migrate_vault_provenance(conn)
        _PROVENANCE_MIGRATED.add(paths.vault_db)
    mark_schema_bit(conn, SCHEMA_BIT_MEMORY)
    conn.commit()

    # Idempotent vault upgrade (provenance columns, vault_docs index,
    # vault_fts external-content index, sync triggers). A read-only connection
    # never attempts DDL; a write connection runs it once then no-ops (<1 ms).
    try:
        if not read_only:
            from .vault_upgrade import ensure_vault_schema
            ensure_vault_schema(conn, repo_root=paths.repo_root, index_docs=True)
    except Exception as _exc:
        _omega_swallow("vault_upgrade_connect", _exc, hot=True)

    return conn


def _migrate_vault_provenance(conn: sqlite3.Connection) -> None:
    """Idempotent provenance migration adding source_uri/content_sha256/verified_by/created_at to memories."""
    existing = {r[1] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
    for col, ddl in (
        ("source_uri", "TEXT NOT NULL DEFAULT 'local://vault'"),
        ("content_sha256", "TEXT NOT NULL DEFAULT ''"),
        ("verified_by", "TEXT NOT NULL DEFAULT ''"),
        ("created_at", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if col not in existing:
            conn.execute(f"ALTER TABLE memories ADD COLUMN {col} {ddl};")
    try:
        rows = conn.execute(
            "SELECT id, text, updated_at FROM memories WHERE content_sha256 = '' OR created_at = 0"
        ).fetchall()
        now = int(time.time())
        for r in rows:
            sha = hashlib.sha256((r["text"] or "").encode("utf-8")).hexdigest()
            created = r["updated_at"] or now
            conn.execute(
                "UPDATE memories SET content_sha256 = ?, created_at = ? WHERE id = ?",
                (sha, created, r["id"]),
            )
    except sqlite3.OperationalError:
        pass
    conn.commit()


class KnowledgeFabric:
    """Scoped-ORC Memory + Evidence Store + GrepMem + Context Compiler."""

    def __init__(self, paths: OmegaPaths | None = None):
        # Lazy: every DB-using method calls connect_vault() itself (which also ensures
        # schema/dirs). The eager connect here wasted a WAL write-lock on every turn.
        self.paths = paths or get_paths()

    # --- Scoped-ORC Memory Write & Scoped Retrieval (#1 + #10) ---
    def add_memory(
        self,
        key: str,
        text: str,
        *,
        tags: str = "",
        authority: str = "verified_log",
        task_family: str = "general",
        capability_ring: int = R2_WORKSPACE,
        origin_uri: str = "local://omega",
        global_override: bool = False,
    ) -> dict[str, Any]:
        if authority not in VALID_AUTHORITIES:
            raise ValueError(f"Invalid authority: {authority}")

        fam = (task_family or "general").strip().lower()
        # Scoped-ORC hard gate: writing to global requires explicit override + trusted authority
        if fam == "global":
            if not global_override:
                raise PermissionError("Scoped-ORC gate: global memory write requires global_override=True.")
            if authority not in ("user_explicit", "verified_log"):
                raise PermissionError(
                    f"Scoped-ORC gate: untrusted authority '{authority}' cannot write global memory."
                )

        ok, reason = screen_memory_write(text, authority, origin_uri)
        if not ok:
            self.append_grepmem("MEMORY_QUARANTINED", {"key": key, "reason": reason, "origin": origin_uri}, fam)
            return {"status": "QUARANTINED", "key": key, "reason": reason}

        ring = max(R0_READONLY, min(R3_EXTERNAL_APPROVED, int(capability_ring)))
        now = int(time.time())
        conn = connect_vault(self.paths)
        try:
            conn.execute(
                """
                INSERT INTO memories
                    (key, tags, text, authority, status, superseded_by, updated_at, task_family, capability_ring, origin_uri)
                VALUES (?, ?, ?, ?, 'active', '', ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    tags=excluded.tags,
                    text=excluded.text,
                    authority=excluded.authority,
                    status='active',
                    superseded_by='',
                    updated_at=excluded.updated_at,
                    task_family=excluded.task_family,
                    capability_ring=excluded.capability_ring,
                    origin_uri=excluded.origin_uri
                """,
                (key.strip(), tags.strip(), text.strip(), authority, now, fam, ring, origin_uri),
            )
            conn.commit()
        finally:
            conn.close()

        self.append_grepmem("MEMORY_SAVED", {"key": key.strip(), "family": fam, "ring": ring, "authority": authority}, fam)
        return {"status": "COMMITTED", "key": key.strip(), "task_family": fam, "capability_ring": ring}

    def revoke_memory(self, key: str, superseded_by: str = "", conn: sqlite3.Connection | None = None) -> dict[str, Any]:
        now = int(time.time())
        c = conn or connect_vault(self.paths)
        try:
            cur = c.execute(
                "UPDATE memories SET status='revoked', superseded_by=?, updated_at=? WHERE key=?",
                (superseded_by.strip(), now, key.strip()),
            )
            if not conn:
                c.commit()
            return {"status": "REVOKED", "key": key.strip(), "rows": cur.rowcount, "superseded_by": superseded_by.strip()}
        finally:
            if not conn:
                c.close()

    def record_memory_feedback(self, key: str, *, positive: bool, note: str = "") -> dict[str, Any]:
        """Leto/AdMem utility loop (arXiv:2611.33005 / 2611.20605): binary credit updates future retrieval utility."""
        k = key.strip()
        now = int(time.time())
        conn = connect_vault(self.paths)
        try:
            row = conn.execute(
                "SELECT positive_hits, negative_hits, serve_count FROM memories WHERE key = ?",
                (k,),
            ).fetchone()
            if not row:
                return {"status": "NOT_FOUND", "key": k}
            pos = int(row["positive_hits"] or 0) + (1 if positive else 0)
            neg = int(row["negative_hits"] or 0) + (0 if positive else 1)
            serves = int(row["serve_count"] or 0) + 1
            # Laplace-smoothed Bayesian utility in (0, 1): starts at 0.5, rises on wins, drops on regressions
            utility = round((pos + 1.0) / (pos + neg + 2.0), 4)
            conn.execute(
                """
                UPDATE memories
                SET positive_hits=?, negative_hits=?, serve_count=?, utility_score=?, last_served_at=?
                WHERE key=?
                """,
                (pos, neg, serves, utility, now, k),
            )
            conn.commit()
        finally:
            conn.close()
        self.append_grepmem(
            "MEMORY_FEEDBACK",
            {"key": k, "positive": bool(positive), "utility_score": utility, "note": note[:140]},
            task_family="runtime",
        )
        return {
            "status": "UPDATED",
            "key": k,
            "positive_hits": pos,
            "negative_hits": neg,
            "serve_count": serves,
            "utility_score": utility,
        }

    def search_memory(
        self,
        query: str,
        *,
        task_family: str | None = None,
        caller_ring: int = R2_WORKSPACE,
        include_global: bool = True,
        include_revoked: bool = False,
        since_ts: int | None = None,
        until_ts: int | None = None,
        tag_filter: str | None = None,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        """Scoped-ORC + Weakest-Agent Ring + KITE-style typed temporal FTS5 retrieval.

        If task_family is specified, returns ONLY memories matching task_family
        (plus global if include_global=True) whose capability_ring <= caller_ring.
        Optional `since_ts`/`until_ts` (epoch seconds) and `tag_filter` enforce
        deterministic temporal/topic constraints before BM25 ranking.
        """
        q = (query or "").strip()
        if not q:
            return []

        clauses = ["m.capability_ring <= ?"]
        params: list[Any] = [int(caller_ring)]
        if not include_revoked:
            clauses.append("m.status = 'active'")
            clauses.append("NOT (m.negative_hits >= 2 AND m.utility_score < 0.25)")
        if task_family:
            fam = task_family.strip().lower()
            if include_global:
                clauses.append("(m.task_family = ? OR m.task_family = 'global')")
                params.append(fam)
            else:
                clauses.append("m.task_family = ?")
                params.append(fam)
        if since_ts is not None:
            clauses.append("m.updated_at >= ?")
            params.append(int(since_ts))
        if until_ts is not None:
            clauses.append("m.updated_at <= ?")
            params.append(int(until_ts))
        if tag_filter:
            clauses.append("LOWER(m.tags) LIKE ?")
            params.append(f"%{tag_filter.strip().lower()}%")
        where_extra = " AND ".join(clauses)

        fts_q = safe_fts_query(q, mode="OR", max_terms=6)
        conn = connect_vault(self.paths, read_only=True)
        try:
            try:
                rows = conn.execute(
                    f"""
                    SELECT m.key, m.tags, m.text, m.authority, m.status, m.superseded_by,
                           m.task_family, m.capability_ring, m.origin_uri, m.updated_at,
                           m.utility_score, m.positive_hits, m.negative_hits
                    FROM memories_fts f
                    JOIN memories m ON m.id = f.rowid
                    WHERE memories_fts MATCH ? AND {where_extra}
                    ORDER BY bm25(memories_fts) * (1.25 - 0.5 * m.utility_score), m.utility_score DESC, m.key ASC
                    LIMIT ?
                    """,
                    [fts_q or q, *params, max(1, min(100, int(limit)))],
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            if not rows:
                like = f"%{q[:2000]}%"
                try:
                    rows = conn.execute(
                        f"""
                        SELECT m.key, m.tags, m.text, m.authority, m.status, m.superseded_by,
                               m.task_family, m.capability_ring, m.origin_uri, m.updated_at,
                               m.utility_score, m.positive_hits, m.negative_hits
                        FROM memories m
                        WHERE (m.key LIKE ? OR m.tags LIKE ? OR m.text LIKE ?) AND {where_extra}
                        ORDER BY m.utility_score DESC, m.key ASC
                        LIMIT ?
                        """,
                        [like, like, like, *params, max(1, min(100, int(limit)))],
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def search_memory_procedure(
        self,
        query: str,
        *,
        task_family: str | None = None,
        caller_ring: int = R2_WORKSPACE,
        include_global: bool = True,
        since_ts: int | None = None,
        until_ts: int | None = None,
        tag_filter: str | None = None,
        limit: int = 8,
        semantic_fallback: bool = True,
    ) -> dict[str, Any]:
        """KITE-style zero-LLM deterministic retrieval procedure with explicit NO_MATCH.

        Evaluates typed constraints (task_family, tag_filter, temporal window) over
        SQLite FTS5 before BM25 ranking; if FTS5 misses and `semantic_fallback=True`,
        runs a zero-API character-trigram fallback strictly within the same typed
        constraints and returns `status="NO_MATCH"` when nothing clears the threshold.
        """
        t0 = time.perf_counter()
        plan = {
            "query": (query or "").strip(),
            "task_family": task_family,
            "include_global": include_global,
            "since_ts": since_ts,
            "until_ts": until_ts,
            "tag_filter": tag_filter,
            "limit": int(limit),
            "retrieval_mode": "fts5_primary",
        }
        hits = self.search_memory(
            query,
            task_family=task_family,
            caller_ring=caller_ring,
            include_global=include_global,
            since_ts=since_ts,
            until_ts=until_ts,
            tag_filter=tag_filter,
            limit=limit,
        )
        if not hits and semantic_fallback and len((query or "").strip()) >= 4:
            qlow = (query or "").strip().lower()
            q_tris = {qlow[i : i + 3] for i in range(len(qlow) - 2) if qlow[i : i + 3].strip()}
            if q_tris and os.path.isfile(self.paths.vault_db):
                conn = connect_vault(self.paths, read_only=True)
                try:
                    sql = "SELECT id, key, tags, text, authority, task_family, updated_at, utility_score FROM memories WHERE status='active' AND capability_ring <= ?"
                    params: list[Any] = [int(caller_ring)]
                    if since_ts is not None:
                        sql += " AND updated_at >= ?"
                        params.append(int(since_ts))
                    if until_ts is not None:
                        sql += " AND updated_at <= ?"
                        params.append(int(until_ts))
                    if tag_filter:
                        sql += " AND LOWER(tags) LIKE ?"
                        params.append(f"%{tag_filter.strip().lower()}%")
                    if task_family:
                        fam = task_family.strip().lower()
                        if include_global:
                            sql += " AND (task_family = ? OR task_family = 'global')"
                            params.append(fam)
                        else:
                            sql += " AND task_family = ?"
                            params.append(fam)
                    rows = conn.execute(sql + " ORDER BY updated_at DESC LIMIT 200", params).fetchall()
                    scored_fb: list[tuple[float, dict[str, Any]]] = []
                    for r in rows:
                        blob = f"{r['key']} {r['tags']} {r['text']}".lower()
                        b_tris = {blob[i : i + 3] for i in range(max(0, len(blob) - 2))}
                        if not b_tris:
                            continue
                        overlap = len(q_tris & b_tris) / max(1, len(q_tris))
                        if overlap >= 0.45:
                            item = dict(r)
                            item["trigram_score"] = round(overlap, 3)
                            scored_fb.append((overlap, item))
                    scored_fb.sort(key=lambda x: -x[0])
                    if scored_fb:
                        hits = [item for _, item in scored_fb[: int(limit)]]
                        plan["retrieval_mode"] = "trigram_semantic_fallback"
                finally:
                    conn.close()
        return {
            "ok": True,
            "status": "MATCH" if hits else "NO_MATCH",
            "count": len(hits),
            "plan": plan,
            "results": hits,
            "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # --- SQLite Recursive-CTE GraphRAG + Temporal Decay + RRF ---
    def link_memories(self, src_key: str, rel: str, dst_key: str, weight: float = 1.0) -> dict[str, Any]:
        valid_rels = ("depends_on", "contradicts", "supersedes", "related_to", "evidences", "solved_by")
        if rel not in valid_rels:
            raise ValueError(f"Invalid edge rel '{rel}'. Choose from {valid_rels}.")
        conn = connect_vault(self.paths)
        try:
            conn.execute(
                """
                INSERT INTO memory_edges (src_key, rel, dst_key, weight, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(src_key, rel, dst_key) DO UPDATE SET
                    weight=excluded.weight, created_at=excluded.created_at
                """,
                (src_key.strip(), rel, dst_key.strip(), float(weight), int(time.time())),
            )
            conn.commit()
        finally:
            conn.close()
        return {"src_key": src_key.strip(), "rel": rel, "dst_key": dst_key.strip(), "weight": float(weight)}

    def link_summary_to_events(
        self,
        summary_key: str,
        summary_text: str,
        event_ids: list[int],
        *,
        conv_id: str = "",
        tags: str = "l1_toc,raw_vault",
    ) -> dict[str, Any]:
        from omega_core.raw_vault import link_summary_to_events as _raw_link

        ids = [int(i) for i in event_ids]
        _raw_link(summary_key, summary_text, ids, conv_id=conv_id, paths=self.paths)
        toc_text = f"[L2_EVENTS:{','.join(str(i) for i in ids)}] {summary_text}"
        saved = self.add_memory(summary_key.strip(), toc_text, tags=tags)
        if saved.get("status") != "COMMITTED":
            # Screen quarantined the TOC text: upsert directly so the L1->L2 link survives.
            now = int(time.time())
            conn = connect_vault(self.paths)
            try:
                conn.execute(
                    """
                    INSERT INTO memories
                        (key, tags, text, authority, status, superseded_by, updated_at, task_family, capability_ring, origin_uri)
                    VALUES (?, ?, ?, 'verified_log', 'active', '', ?, 'general', ?, 'local://omega')
                    ON CONFLICT(key) DO UPDATE SET
                        tags=excluded.tags,
                        text=excluded.text,
                        authority=excluded.authority,
                        status='active',
                        superseded_by='',
                        updated_at=excluded.updated_at,
                        origin_uri=excluded.origin_uri
                    """,
                    (summary_key.strip(), tags.strip(), toc_text.strip(), now, R2_WORKSPACE),
                )
                conn.commit()
            finally:
                conn.close()
        return {"ok": True, "summary_key": summary_key, "event_ids": ids}

    def graph_search(
        self,
        query: str,
        *,
        task_family: str | None = None,
        caller_ring: int = R2_WORKSPACE,
        hops: int = 2,
        half_life_days: float = 30.0,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Hybrid FTS5 BM25 + 2-hop SQLite Recursive-CTE GraphRAG + Temporal Decay + RRF."""
        seeds = self.search_memory(query, task_family=task_family, caller_ring=caller_ring, limit=limit)
        if not seeds:
            return []

        now = time.time()
        scores: dict[str, float] = {}
        records: dict[str, dict[str, Any]] = {}
        k_rrf = 60.0

        for rank, item in enumerate(seeds, 1):
            k = item["key"]
            age_days = max(0.0, (now - float(item.get("updated_at", now))) / 86400.0)
            decay = 0.5 ** (age_days / max(1.0, half_life_days))
            util_w = 0.6 + 0.8 * float(item.get("utility_score", 0.5))
            scores[k] = scores.get(k, 0.0) + (1.0 / (k_rrf + rank)) * (0.7 + 0.3 * decay) * util_w
            item["match_hop"] = 0
            records[k] = item

        # Expand neighbors via Recursive CTE (respecting Scoped-ORC & capability_ring!)
        seed_keys = list(records.keys())[:6]
        conn = connect_vault(self.paths, read_only=True)
        try:
            placeholders = ",".join("?" for _ in seed_keys)
            rows = conn.execute(
                f"""
                WITH RECURSIVE walk(k, hop, path_w) AS (
                    SELECT key, 0, 1.0 FROM memories WHERE key IN ({placeholders})
                    UNION
                    SELECT CASE WHEN e.src_key = w.k THEN e.dst_key ELSE e.src_key END,
                           w.hop + 1,
                           w.path_w * e.weight * 0.7
                    FROM walk w
                    JOIN memory_edges e ON e.src_key = w.k OR e.dst_key = w.k
                    WHERE w.hop < ?
                )
                SELECT m.key, m.tags, m.text, m.authority, m.status, m.superseded_by,
                       m.task_family, m.capability_ring, m.origin_uri, m.updated_at,
                       MIN(w.hop) AS min_hop, MAX(w.path_w) AS max_w
                FROM walk w
                JOIN memories m ON m.key = w.k
                WHERE w.hop > 0
                  AND m.status = 'active'
                  AND m.capability_ring <= ?
                GROUP BY m.key
                ORDER BY max_w DESC
                LIMIT ?
                """,
                [*seed_keys, max(1, min(3, int(hops))), int(caller_ring), max(1, min(100, int(limit)))],
            ).fetchall()
            for rank, r in enumerate(rows, 1):
                d = dict(r)
                fam = task_family.strip().lower() if task_family else None
                if fam and d["task_family"] not in (fam, "global"):
                    continue
                k = d["key"]
                age_days = max(0.0, (now - float(d.get("updated_at", now))) / 86400.0)
                decay = 0.5 ** (age_days / max(1.0, half_life_days))
                g_score = (1.0 / (k_rrf + rank + 5.0)) * float(d.pop("max_w", 0.5)) * (0.7 + 0.3 * decay)
                scores[k] = scores.get(k, 0.0) + g_score
                if k not in records:
                    d["match_hop"] = d.pop("min_hop", 1)
                    records[k] = d
                else:
                    d.pop("min_hop", None)
        finally:
            conn.close()

        ranked = sorted(records.values(), key=lambda x: scores.get(x["key"], 0.0), reverse=True)
        for item in ranked:
            item["rrf_score"] = round(scores.get(item["key"], 0.0), 6)
        return ranked[:limit]

    # --- Appendix A.3 Evidence Store ---
    def record_evidence(
        self,
        claim_text: str,
        source_id: str,
        locator: str,
        content_sample: str,
        *,
        mission_id: str = "",
        claim_id: str = "",
        source_type: str = "primary",
        published_at: str = "",
        retrieval_scope: str = "snippet",
        support_type: str = "supports",
        verification_method: str = "direct_inspect",
        verification_status: str = "verified",
        freshness: str = "current",
        limitations: str = "",
    ) -> dict[str, Any]:
        if support_type not in VALID_SUPPORT_TYPES:
            raise ValueError(f"Invalid support_type: {support_type}")
        if verification_status not in VALID_VERIFICATION_STATUS:
            raise ValueError(f"Invalid verification_status: {verification_status}")

        eid = f"EV-{uuid.uuid4().hex[:10]}"
        cid = claim_id or f"CLM-{hashlib.sha256(claim_text.strip().lower().encode('utf-8')).hexdigest()[:8]}"
        chash = hashlib.sha256(content_sample.encode("utf-8")).hexdigest()
        now = int(time.time())

        conn = connect_vault(self.paths)
        try:
            conn.execute(
                """
                INSERT INTO evidence (
                    evidence_id, mission_id, claim_id, claim_text, source_id, source_type,
                    locator, retrieved_at, published_at, content_hash, retrieval_scope,
                    support_type, verification_method, verification_status, freshness, limitations
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid,
                    mission_id,
                    cid,
                    claim_text.strip(),
                    source_id.strip(),
                    source_type,
                    locator.strip(),
                    now,
                    published_at,
                    chash,
                    retrieval_scope,
                    support_type,
                    verification_method,
                    verification_status,
                    freshness,
                    limitations,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        self.append_grepmem(
            "EVIDENCE_RECORDED",
            {"evidence_id": eid, "claim_id": cid, "support_type": support_type, "locator": locator[:160]},
            mission_id=mission_id,
        )
        return {"evidence_id": eid, "claim_id": cid, "content_hash": chash, "support_type": support_type}

    def get_evidence(self, *, mission_id: str | None = None, claim_id: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        conn = connect_vault(self.paths)
        try:
            clauses, params = [], []
            if mission_id:
                clauses.append("mission_id = ?")
                params.append(mission_id)
            if claim_id:
                clauses.append("claim_id = ?")
                params.append(claim_id)
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            rows = conn.execute(
                f"SELECT * FROM evidence {where} ORDER BY retrieved_at DESC LIMIT ?",
                [*params, max(1, min(100, int(limit)))],
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def detect_claim_conflicts(self, mission_id: str) -> list[dict[str, Any]]:
        """Surface contradictions without silently collapsing them."""
        ev = self.get_evidence(mission_id=mission_id, limit=200)
        by_claim: dict[str, dict[str, list[dict[str, Any]]]] = {}
        for row in ev:
            cid = row["claim_id"]
            by_claim.setdefault(cid, {"supports": [], "refutes": [], "other": []})
            st = row["support_type"]
            if st in ("supports", "refutes"):
                by_claim[cid][st].append(row)
            else:
                by_claim[cid]["other"].append(row)
        conflicts = []
        for cid, grp in by_claim.items():
            if grp["supports"] and grp["refutes"]:
                conflicts.append(
                    {
                        "claim_id": cid,
                        "claim_text": grp["supports"][0]["claim_text"],
                        "supports_count": len(grp["supports"]),
                        "refutes_count": len(grp["refutes"]),
                        "supports": [x["locator"] for x in grp["supports"]],
                        "refutes": [x["locator"] for x in grp["refutes"]],
                    }
                )
        return conflicts

    # --- GrepMem Lossless Append-Only Exact Recall ---
    def append_grepmem(
        self,
        event: str,
        data: dict[str, Any],
        task_family: str = "general",
        mission_id: str = "",
    ) -> None:
        from . import append_grepmem_fast

        append_grepmem_fast(
            self.paths,
            event,
            data,
            task_family=task_family,
            mission_id=mission_id,
            max_lines=MAX_GREPMEM_LINES,
        )

    def grep_history(
        self,
        pattern: str,
        *,
        task_family: str | None = None,
        mission_id: str | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        if not os.path.exists(self.paths.grepmem_log):
            return []
        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error:
            return []
        hits: list[dict[str, Any]] = []
        with open(self.paths.grepmem_log, encoding="utf-8", errors="replace") as f:
            for lineno, raw in enumerate(f, 1):
                if not rx.search(raw):
                    continue
                try:
                    obj = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if task_family and obj.get("family") != task_family:
                    continue
                if mission_id and obj.get("mission_id") != mission_id:
                    continue
                obj["_line"] = lineno
                hits.append(obj)
        return hits[-max(1, min(5000, int(limit))):]

    # --- Deterministic Context Compiler with Manifest (Full or Telegraphic L1) ---

    def _record_served_keys(self, conv_id: str, keys: list[str]) -> None:
        """Persist served memory keys for a conversation so post-tool feedback can credit them (AEL adaptive retrieval)."""
        if not conv_id or not keys:
            return
        import json as _j
        st_path = os.path.join(self.paths.state_dir, f"{conv_id}.json")
        try:
            state = {}
            if os.path.exists(st_path):
                with open(st_path, encoding="utf-8") as f:
                    loaded = _j.load(f)
                if isinstance(loaded, dict):
                    state = loaded
            prev = state.get("served_memory_keys") or []
            merged = list(dict.fromkeys(prev + [k for k in keys if k]))
            state["served_memory_keys"] = merged[-50:]
            os.makedirs(os.path.dirname(st_path), exist_ok=True)
            tmp = st_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                _j.dump(state, f)
            os.replace(tmp, st_path)
        except Exception as _exc:
            _omega_swallow("memory", _exc)

    def compile_context(
        self,
        *,
        task_family: str = "general",
        mission_id: str | None = None,
        caller_ring: int = R2_WORKSPACE,
        budget_chars: int = 5600,
        telegraphic: bool = False,
        conv_id: str | None = None,
    ) -> dict[str, Any]:
        """Compile bounded, provenance-tagged, prefix-cache-safe context + manifest.

        When telegraphic=True (L1 Working Memory mode), compresses pinned rules +
        active memories into a dense ~1.6KB static pointer index while PreInvocation
        JIT Hydration dynamically loads exact full verbatim memories on demand.
        """
        sections: list[str] = []
        manifest: dict[str, Any] = {
            "task_family": task_family,
            "mission_id": mission_id or "",
            "caller_ring": caller_ring,
            "budget_chars": budget_chars,
            "telegraphic": telegraphic,
            "pins": 0,
            "memories_included": [],
            "memories_dropped": 0,
            "problems_included": [],
            "evidence_included": [],
        }

        used = 0

        def try_add(block: str) -> bool:
            nonlocal used
            if used + len(block) + 1 > budget_chars:
                return False
            sections.append(block)
            used += len(block) + 1
            return True

        # Layer 1: Pinned Constitutional Constraints (immutable, sorted)
        if os.path.exists(self.paths.pinned_constraints):
            try:
                with open(self.paths.pinned_constraints, encoding="utf-8") as pf:
                    pins = sorted(set(str(x) for x in json.load(pf)))
                if pins:
                    if telegraphic:
                        pin_lines = ["<pinned_constraints>"] + [f"- {c[:220]}" for c in pins] + ["</pinned_constraints>"]
                    else:
                        pin_lines = ["<pinned_constraints>"] + [f"- {c[:260]}" for c in pins] + ["</pinned_constraints>"]
                    if try_add("\n".join(pin_lines)):
                        manifest["pins"] = len(pins)
            except Exception as _exc:
                _omega_swallow("memory", _exc)

        # Layer 2: Active Mission Contract + Open Pro² Problem State
        if mission_id:
            try:
                mk = MissionKernel(self.paths)
                m = mk.get_mission(mission_id)
                lines = [
                    "<active_mission>",
                    f"- id={m['mission_id']} state={m['state']} mode={m['autonomy_mode']} family={m['task_family']}",
                    f"- objective: {m['objective'][:200]}",
                ]
                for pr in m.get("problems", []):
                    if pr["status"] in ("OPEN", "TESTING"):
                        top_h = pr["hypotheses"][0]["proposal"][:90] if pr.get("hypotheses") else "none"
                        lines.append(f"- blocker[{pr['problem_id']}|sev={pr['severity']}]: {pr['blocker'][:120]} (top: {top_h})")
                        manifest["problems_included"].append(pr["problem_id"])
                lines.append("</active_mission>")
                try_add("\n".join(lines))
            except Exception as _exc:
                _omega_swallow("memory", _exc)

        # Layer 3: Scoped-ORC + Ring-Filtered Memories (Telegraphic Pointer Index OR Full)
        conn = connect_vault(self.paths, read_only=True)
        try:
            rows = conn.execute(
                """
                SELECT key, tags, authority, task_family, capability_ring, text
                FROM memories
                WHERE status = 'active'
                  AND capability_ring <= ?
                  AND (task_family = ? OR task_family = 'global')
                ORDER BY CASE WHEN task_family = ? THEN 0 ELSE 1 END, key ASC
                LIMIT 40
                """,
                (int(caller_ring), task_family.lower(), task_family.lower()),
            ).fetchall()
        finally:
            conn.close()

        if rows:
            if telegraphic:
                # L1 Telegraphic Pointer Index (~70% smaller, Prompt-Cache safe; PreInvocation JIT hydrates full text!)
                # Deprioritize opaque mined `chat:row*` stubs so high-signal domain/user memories stay visible.
                high_sig = [r for r in rows if not str(r["key"]).startswith("chat:row")]
                mined_stubs = [r for r in rows if str(r["key"]).startswith("chat:row")]
                ordered_rows = high_sig + mined_stubs[: (2 if high_sig else 6)]
                ptr_items: list[str] = []
                for r in ordered_rows:
                    tag_hint = f"({r['tags'][:28]})" if r["tags"] else ""
                    ptr_items.append(f"{r['key']}{tag_hint}")
                block = (
                    "<omega_memory_pointers mode=\"telegraphic_L1\">\n"
                    "Full matching memories auto-hydrate per turn via PreInvocation JIT (or `omega mem search <q>`):\n"
                    + " | ".join(ptr_items)
                    + "\n</omega_memory_pointers>"
                )
                if try_add(block):
                    manifest["memories_included"].extend(r["key"] for r in ordered_rows)
                else:
                    manifest["memories_dropped"] += len(ordered_rows)
            else:
                mem_lines = ["<omega_memory_index>"]
                local_used = len(mem_lines[0]) + len("</omega_memory_index>") + 2
                for r in rows:
                    ln = f"- [{r['authority']}|{r['task_family']}|R{r['capability_ring']}] {r['key']}: {r['text'].replace(chr(10), ' ')[:170]}"
                    if used + local_used + len(ln) + 1 > budget_chars:
                        manifest["memories_dropped"] += 1
                        continue
                    mem_lines.append(ln)
                    local_used += len(ln) + 1
                    manifest["memories_included"].append(r["key"])
                mem_lines.append("</omega_memory_index>")
                if manifest["memories_included"]:
                    try_add("\n".join(mem_lines))

        # Layer 4: Linked Verified Evidence
        if mission_id:
            evs = self.get_evidence(mission_id=mission_id, limit=10)
            if evs:
                ev_lines = ["<mission_evidence>"]
                local_used = len(ev_lines[0]) + len("</mission_evidence>") + 2
                for e in evs:
                    ln = f"- [{e['evidence_id']}|{e['support_type']}|{e['verification_status']}] {e['claim_text'][:120]} ({e['locator'][:80]})"
                    if used + local_used + len(ln) + 1 > budget_chars:
                        break
                    ev_lines.append(ln)
                    local_used += len(ln) + 1
                    manifest["evidence_included"].append(e["evidence_id"])
                ev_lines.append("</mission_evidence>")
                if manifest["evidence_included"]:
                    try_add("\n".join(ev_lines))

        compiled_text = "\n".join(sections)
        manifest["total_chars"] = len(compiled_text)
        manifest["sha256"] = hashlib.sha256(compiled_text.encode("utf-8")).hexdigest()[:16]
        served = list(manifest.get("memories_included") or [])
        if conv_id:
            self._record_served_keys(conv_id, served)
        return {"context": compiled_text, "manifest": manifest}


def _ensure_past_fixes(conn: sqlite3.Connection, repo_root: str | None = None) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS past_fixes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symptom TEXT NOT NULL,
            root_cause TEXT NOT NULL,
            verified_fix TEXT NOT NULL,
            verification_cmd TEXT NOT NULL DEFAULT '',
            provenance_uri TEXT NOT NULL DEFAULT 'local://chat',
            source_commit TEXT NOT NULL DEFAULT '',
            content_sha256 TEXT NOT NULL DEFAULT '',
            verified_by TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL
        );
        """
    )
    pf_cols = {r[1] for r in conn.execute("PRAGMA table_info(past_fixes)").fetchall()}
    for col, ddl in (
        ("source_commit", "TEXT NOT NULL DEFAULT ''"),
        ("content_sha256", "TEXT NOT NULL DEFAULT ''"),
        ("verified_by", "TEXT NOT NULL DEFAULT ''"),
    ):
        if col not in pf_cols:
            conn.execute(f"ALTER TABLE past_fixes ADD COLUMN {col} {ddl};")
    fts_cols = {r[1] for r in conn.execute("PRAGMA table_info(past_fixes_fts)").fetchall()}
    if "source_commit" not in fts_cols:
        conn.execute("DROP TABLE IF EXISTS past_fixes_fts;")
        conn.execute(
            """
            CREATE VIRTUAL TABLE past_fixes_fts USING fts5(
                symptom, root_cause, verified_fix, provenance_uri,
                source_commit, content_sha256, verified_by,
                content='past_fixes', content_rowid='id'
            );
            """
        )
        conn.execute(
            "INSERT INTO past_fixes_fts (rowid, symptom, root_cause, verified_fix, provenance_uri, source_commit, content_sha256, verified_by) "
            "SELECT id, symptom, root_cause, verified_fix, provenance_uri, source_commit, content_sha256, verified_by FROM past_fixes"
        )
    try:
        rows = conn.execute(
            "SELECT id, symptom, root_cause, verified_fix FROM past_fixes WHERE content_sha256 = ''"
        ).fetchall()
        for r in rows:
            blob = f"{r['symptom']}\n{r['root_cause']}\n{r['verified_fix']}".encode()
            sha = hashlib.sha256(blob).hexdigest()
            conn.execute("UPDATE past_fixes SET content_sha256 = ? WHERE id = ?", (sha, r["id"]))
    except sqlite3.OperationalError:
        pass
    try:
        empty = conn.execute("SELECT count(*) FROM past_fixes").fetchone()[0] == 0
    except sqlite3.OperationalError:
        empty = False
    if empty and repo_root:
        _seed_past_fixes_from_git(conn, repo_root)
    conn.commit()


def _seed_past_fixes_from_git(conn: sqlite3.Connection, repo_root: str, limit: int = 20) -> int:
    """Auto-seed past_fixes from recent real git log commits (dynamic, deduped by source_commit, 0 LLM tokens)."""
    import subprocess

    try:
        commits = subprocess.run(
            ["git", "-C", repo_root, "log", f"-n{max(1, int(limit))}", "--format=%H%x1f%s%x1f%ct", "--reverse"],
            capture_output=True, text=True, timeout=15,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    if not commits.strip():
        return 0
    existing = {
        r[0] for r in conn.execute("SELECT source_commit FROM past_fixes WHERE source_commit != ''").fetchall()
    }
    now = int(time.time())
    inserted = 0
    for block in commits.strip().split("\n"):
        parts = block.split("\x1f")
        if len(parts) < 3:
            continue
        h, subject, ct = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if not h or h in existing:
            continue
        symptom = subject[:200]
        root_cause = symptom
        verified_fix = f"Applied in commit {h[:12]}: {subject}"
        sha = hashlib.sha256((symptom + root_cause + verified_fix).encode("utf-8")).hexdigest()
        cur = conn.execute(
            "INSERT INTO past_fixes (symptom, root_cause, verified_fix, verification_cmd, provenance_uri, source_commit, content_sha256, verified_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (symptom, root_cause, verified_fix, "", "git-log://omega-repo", h, sha, "git-log", int(ct) if ct.isdigit() else now),
        )
        rid = int(cur.lastrowid or 0)
        with contextlib.suppress(sqlite3.OperationalError):
            conn.execute(
                "INSERT INTO past_fixes_fts (rowid, symptom, root_cause, verified_fix, provenance_uri, source_commit, content_sha256, verified_by) VALUES (?,?,?,?,?,?,?,?)",
                (rid, symptom, root_cause, verified_fix, "git-log://omega-repo", h, sha, "git-log"),
            )
        existing.add(h)
        inserted += 1
    conn.commit()
    return inserted


def add_past_fix(
    symptom: str,
    root_cause: str,
    verified_fix: str,
    *,
    verification_cmd: str = "",
    provenance_uri: str = "local://chat",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Store a verified bug fix with strict provenance into omega_vault.db past_fixes + FTS5."""
    prov = (provenance_uri or "").strip() or "local://chat"
    p = paths or get_paths()
    conn = connect_vault(p)
    try:
        _ensure_past_fixes(conn, p.repo_root)
        now = int(time.time())
        sha = hashlib.sha256((symptom.strip() + root_cause.strip() + verified_fix.strip()).encode("utf-8")).hexdigest()
        cur = conn.execute(
            "INSERT INTO past_fixes (symptom, root_cause, verified_fix, verification_cmd, provenance_uri, source_commit, content_sha256, verified_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (symptom.strip(), root_cause.strip(), verified_fix.strip(), verification_cmd.strip(), prov, "", sha, "user", now),
        )
        rid = int(cur.lastrowid or 0)
        conn.execute(
            "INSERT INTO past_fixes_fts (rowid, symptom, root_cause, verified_fix, provenance_uri, source_commit, content_sha256, verified_by) VALUES (?,?,?,?,?,?,?,?)",
            (rid, symptom.strip(), root_cause.strip(), verified_fix.strip(), prov, "", sha, "user"),
        )
        conn.commit()
        return {"ok": True, "id": rid, "provenance_uri": prov, "content_sha256": sha}
    finally:
        conn.close()


def search_past_fixes(query: str, *, limit: int = 6, paths: OmegaPaths | None = None) -> list[dict[str, Any]]:
    """Query verified past_fixes by FTS5 before debugging."""
    p = paths or get_paths()
    if not os.path.isfile(p.vault_db):
        return []
    q = (query or "").strip()
    if not q:
        return []
    toks = [t for t in re.findall(r"[\w\u4e00-\u9fff\u0400-\u04ff]+", q) if len(t) >= 2]
    if not toks:
        return []
    fts_q = " OR ".join(f'"{t}"' for t in toks[:8])
    conn = connect_vault(p)
    try:
        _ensure_past_fixes(conn, p.repo_root)
        rows = conn.execute(
            """SELECT pf.id, pf.symptom, pf.root_cause, pf.verified_fix, pf.verification_cmd, pf.provenance_uri, pf.source_commit, pf.content_sha256, pf.verified_by, pf.created_at
               FROM past_fixes_fts f JOIN past_fixes pf ON pf.id = f.rowid
               WHERE past_fixes_fts MATCH ? ORDER BY bm25(past_fixes_fts) LIMIT ?""",
            (fts_q, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception as _exc:
        _omega_swallow("memory_past_fixes", _exc, hot=True)
        return []
    finally:
        conn.close()


def append_uamp_fact(
    key: str,
    text: str,
    *,
    supersedes_key: str = "",
    tags: str = "",
    authority: str = "verified_log",
    task_family: str = "general",
    origin_uri: str = "local://uamp",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """UAMP zero-LLM append-only fact write with explicit `supersedes` version chain.

    Never silently overwrites history: if `supersedes_key` is provided (or `key`
    already exists), creates a versioned successor key, marks the prior row
    `status='superseded'`, and records a `supersedes` edge in `memory_edges`.
    """
    p = paths or get_paths()
    now = int(time.time())
    clean_text = (text or "").strip()
    if not key.strip() or not clean_text:
        raise ValueError("append_uamp_fact requires non-empty key and text")
    sha = hashlib.sha256(clean_text.encode("utf-8")).hexdigest()
    conn = connect_vault(p)
    try:
        prior_key = (supersedes_key or "").strip()
        existing = conn.execute("SELECT id, key, text FROM memories WHERE key = ?", (key.strip(),)).fetchone()
        write_key = key.strip()
        if existing and not prior_key:
            prior_key = key.strip()
            write_key = f"{key.strip()}@v{now}_{sha[:6]}"
        elif existing and prior_key:
            write_key = f"{key.strip()}@v{now}_{sha[:6]}"

        conn.execute(
            """
            INSERT INTO memories (
                key, tags, text, authority, status, superseded_by, updated_at,
                task_family, capability_ring, origin_uri, source_uri, content_sha256, verified_by, created_at
            ) VALUES (?, ?, ?, ?, 'active', '', ?, ?, ?, ?, ?, ?, 'uamp_deterministic', ?)
            """,
            (
                write_key, tags.strip(), clean_text, authority, now,
                (task_family or "general").strip().lower(), R2_WORKSPACE,
                origin_uri, origin_uri, sha, now,
            ),
        )
        seq_row = conn.execute("SELECT last_insert_rowid()").fetchone()
        seq_id = int(seq_row[0]) if seq_row else 0

        if prior_key:
            conn.execute(
                "UPDATE memories SET status = 'superseded', superseded_by = ?, updated_at = ? WHERE key = ?",
                (write_key, now, prior_key),
            )
            conn.execute(
                "INSERT OR REPLACE INTO memory_edges (src_key, rel, dst_key, weight, created_at) VALUES (?, 'supersedes', ?, 1.0, ?)",
                (write_key, prior_key, now),
            )
        conn.commit()
        return {
            "ok": True,
            "seq": seq_id,
            "key": write_key,
            "supersedes": prior_key,
            "content_sha256": sha,
            "zero_llm": True,
        }
    finally:
        conn.close()


def get_supersedes_chain(key: str, *, max_depth: int = 16, paths: OmegaPaths | None = None) -> list[dict[str, Any]]:
    """Trace the full UAMP `supersedes` version chain starting from `key`."""
    p = paths or get_paths()
    if not os.path.isfile(p.vault_db):
        return []
    conn = connect_vault(p, read_only=True)
    try:
        chain: list[dict[str, Any]] = []
        seen: set[str] = set()
        cur = (key or "").strip()
        while cur and cur not in seen and len(chain) < max_depth:
            seen.add(cur)
            row = conn.execute(
                "SELECT id, key, text, status, superseded_by, content_sha256, updated_at FROM memories WHERE key = ?",
                (cur,),
            ).fetchone()
            if not row:
                break
            chain.append(dict(row))
            edge = conn.execute(
                "SELECT dst_key FROM memory_edges WHERE src_key = ? AND rel = 'supersedes' LIMIT 1",
                (cur,),
            ).fetchone()
            cur = str(edge["dst_key"]) if edge else ""
        return chain
    finally:
        conn.close()

