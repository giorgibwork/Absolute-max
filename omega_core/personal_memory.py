"""OMEGA APEX Phase II (Iteration 14) — Personal Intelligence Memory.

Pure-stdlib Python + SQLite WAL personal memory subsystem implementing:
1. Canonical 10-Type Personal Memory Store (``PersonalMemoryStore``) at
   ``<OMEGA_HOME>/state/personal_memory.db`` with mandatory provenance &
   evidence gates on every write, durable vs. temporary scope isolation,
   and automatic stale derived-summary invalidation on supersession.
2. Idempotent seeding of Giorgi's 7 Canonical Pillars
   (``seed_canonical_giorgi_constraints``).
3. Causal Counterfactual Memory Verification
   (``evaluate_decision_with_memory`` & ``run_counterfactual_memory_test``)
   across ``none``, ``relevant_verified``, ``irrelevant``, and
   ``flipped_constraint`` conditions.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from . import ensure_dirs, get_paths, tune_sqlite

SCHEMA_VERSION = 1

MEMORY_TYPES: tuple[str, ...] = (
    "raw_history",
    "explicit_constraints",
    "preferences",
    "project_state",
    "episodic",
    "procedural",
    "negative_knowledge",
    "evidence",
    "opportunity",
    "model_memory",
)
_MEMORY_TYPE_SET = frozenset(MEMORY_TYPES)

VALID_DURABILITIES: tuple[str, ...] = ("durable", "temporary")
_DURABILITY_SET = frozenset(VALID_DURABILITIES)

VALID_STATUSES: tuple[str, ...] = ("active", "superseded", "expired")

_EVIDENCE_NONEMPTY_KEYS = (
    "snippet",
    "receipt_hash",
    "hash",
    "verification",
    "proof",
    "summary",
)


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def resolve_personal_memory_db_path(
    omega_home: str | Path | None = None,
    db_path: str | Path | None = None,
) -> Path:
    """Resolve SQLite WAL path to ``<OMEGA_HOME>/state/personal_memory.db`` (never ``/tmp``)."""
    if db_path is not None:
        raw = str(db_path).strip()
        if not raw:
            raise ValueError("db_path must not be empty")
        resolved = Path(os.path.abspath(os.path.expanduser(raw)))
        resolved.parent.mkdir(parents=True, exist_ok=True)
        return resolved

    paths = get_paths(str(omega_home) if omega_home is not None else None)
    ensure_dirs(paths)
    state_dir = Path(paths.state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir / "personal_memory.db"


def validate_memory_type(memory_type: str) -> str:
    if not isinstance(memory_type, str) or memory_type not in _MEMORY_TYPE_SET:
        raise ValueError(
            f"Invalid memory_type {memory_type!r}; must be one of {MEMORY_TYPES}"
        )
    return memory_type


def validate_durability(
    durability: str,
    *,
    conversation_id: str | None = None,
    expires_at: float | None = None,
) -> tuple[str, str, float | None]:
    if not isinstance(durability, str) or durability not in _DURABILITY_SET:
        raise ValueError(
            f"Invalid durability {durability!r}; must be one of {VALID_DURABILITIES}"
        )
    conv = (conversation_id or "").strip() if conversation_id is not None else ""
    exp: float | None = None
    if expires_at is not None:
        try:
            exp = float(expires_at)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"expires_at must be numeric, got {expires_at!r}") from exc
        if not math.isfinite(exp) or exp <= 0:
            raise ValueError(f"expires_at must be a finite positive timestamp, got {expires_at!r}")
    return durability, conv, exp


def validate_provenance(provenance: dict[str, Any] | None) -> dict[str, Any]:
    """Validate required provenance dict: ``source_type``, ``source_ref``, ``timestamp``."""
    if not isinstance(provenance, dict) or not provenance:
        raise ValueError("provenance is required and must be a non-empty dict")

    source_type = str(provenance.get("source_type", "")).strip()
    source_ref = str(provenance.get("source_ref", "")).strip()
    raw_ts = provenance.get("timestamp")

    if not source_type:
        raise ValueError("provenance.source_type is required and must be non-empty")
    if not source_ref:
        raise ValueError("provenance.source_ref is required and must be non-empty")
    if raw_ts is None or raw_ts == "":
        raise ValueError("provenance.timestamp is required")
    if isinstance(raw_ts, bool):
        raise ValueError("provenance.timestamp must not be a boolean")
    if isinstance(raw_ts, (int, float)):
        if not math.isfinite(float(raw_ts)) or float(raw_ts) <= 0:
            raise ValueError("provenance.timestamp must be > 0")
        norm_ts: float | str = float(raw_ts)
    else:
        ts_str = str(raw_ts).strip()
        if not ts_str:
            raise ValueError("provenance.timestamp must be non-empty")
        norm_ts = ts_str

    normalized = dict(provenance)
    normalized["source_type"] = source_type
    normalized["source_ref"] = source_ref
    normalized["timestamp"] = norm_ts
    return normalized


def validate_evidence(evidence: str | dict[str, Any] | None) -> tuple[dict[str, Any], str]:
    """Validate non-empty verification snippet or receipt hash; return ``(evidence_dict, hash)``."""
    if evidence is None:
        raise ValueError("evidence is required and cannot be None")
    if isinstance(evidence, str):
        snippet = evidence.strip()
        if not snippet:
            raise ValueError("evidence must be a non-empty verification snippet or receipt hash")
        receipt_hash = _sha256_text(snippet)
        return {"snippet": snippet, "receipt_hash": receipt_hash}, receipt_hash

    if isinstance(evidence, dict):
        if not evidence:
            raise ValueError("evidence dict must not be empty")
        has_signal = False
        for key in _EVIDENCE_NONEMPTY_KEYS:
            val = evidence.get(key)
            if isinstance(val, str) and val.strip():
                has_signal = True
                break
        if not has_signal:
            raise ValueError(
                "evidence dict must include a non-empty verification field "
                f"(one of {_EVIDENCE_NONEMPTY_KEYS})"
            )
        normalized = dict(evidence)
        existing_hash = str(normalized.get("receipt_hash") or normalized.get("hash") or "").strip()
        receipt_hash = existing_hash or _sha256_text(_canonical_json(normalized))
        normalized.setdefault("receipt_hash", receipt_hash)
        return normalized, receipt_hash

    raise ValueError(f"evidence must be a non-empty str or dict, got {type(evidence).__name__}")


def _row_to_memory(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "memory_key": row["memory_key"],
        "memory_type": row["memory_type"],
        "title": row["title"],
        "content": row["content"],
        "durability": row["durability"],
        "status": row["status"],
        "conversation_id": row["conversation_id"] or None,
        "expires_at": row["expires_at"],
        "supersedes_id": row["supersedes_id"] or None,
        "superseded_by": row["superseded_by"] or None,
        "provenance": json.loads(row["provenance_json"]),
        "evidence": json.loads(row["evidence_json"]),
        "evidence_hash": row["evidence_hash"],
        "metadata": json.loads(row["metadata_json"]),
        "tags": json.loads(row["tags_json"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_summary(row: sqlite3.Row, *, forced_stale_by: str | None = None) -> dict[str, Any]:
    stale = bool(row["stale"]) or bool(forced_stale_by)
    invalidated_by = row["invalidated_by"] or forced_stale_by or None
    return {
        "summary_id": row["summary_id"],
        "title": row["title"],
        "summary_text": row["summary_text"],
        "scope": row["scope"],
        "source_memory_ids": json.loads(row["source_memory_ids_json"]),
        "provenance": json.loads(row["provenance_json"]),
        "evidence": json.loads(row["evidence_json"]),
        "evidence_hash": row["evidence_hash"],
        "metadata": json.loads(row["metadata_json"]),
        "stale": stale,
        "invalidated_by": invalidated_by,
        "invalidated_source_id": row["invalidated_source_id"] or None,
        "invalidated_reason": row["invalidated_reason"] or None,
        "invalidated_at": row["invalidated_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class PersonalMemoryStore:
    """Canonical 10-type SQLite WAL Personal Memory Store."""

    def __init__(
        self,
        omega_home: str | Path | None = None,
        db_path: str | Path | None = None,
    ) -> None:
        self.db_path = resolve_personal_memory_db_path(omega_home=omega_home, db_path=db_path)
        self._init_schema()

    def _connect(self, *, read_only: bool = False) -> sqlite3.Connection:
        if read_only:
            uri = f"file:{self.db_path}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=10.0)
        else:
            conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        tune_sqlite(conn, read_only=read_only)
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        type_list_sql = ", ".join(f"'{t}'" for t in MEMORY_TYPES)
        conn = self._connect(read_only=False)
        try:
            conn.executescript(
                f"""
                CREATE TABLE IF NOT EXISTS personal_memories (
                    id TEXT PRIMARY KEY,
                    memory_key TEXT UNIQUE,
                    memory_type TEXT NOT NULL CHECK (memory_type IN ({type_list_sql})),
                    title TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    durability TEXT NOT NULL DEFAULT 'durable' CHECK (durability IN ('durable', 'temporary')),
                    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'expired')),
                    conversation_id TEXT NOT NULL DEFAULT '',
                    expires_at REAL,
                    supersedes_id TEXT NOT NULL DEFAULT '',
                    superseded_by TEXT NOT NULL DEFAULT '',
                    provenance_json TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    evidence_hash TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{{}}',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_pm_type_status_dur
                    ON personal_memories (memory_type, status, durability);

                CREATE INDEX IF NOT EXISTS idx_pm_conv_status
                    ON personal_memories (conversation_id, status);

                CREATE INDEX IF NOT EXISTS idx_pm_expires
                    ON personal_memories (expires_at);

                CREATE TABLE IF NOT EXISTS derived_summaries (
                    summary_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    summary_text TEXT NOT NULL,
                    scope TEXT NOT NULL DEFAULT 'global',
                    source_memory_ids_json TEXT NOT NULL,
                    provenance_json TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    evidence_hash TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{{}}',
                    stale INTEGER NOT NULL DEFAULT 0 CHECK (stale IN (0, 1)),
                    invalidated_by TEXT NOT NULL DEFAULT '',
                    invalidated_source_id TEXT NOT NULL DEFAULT '',
                    invalidated_reason TEXT NOT NULL DEFAULT '',
                    invalidated_at REAL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS derived_summary_sources (
                    summary_id TEXT NOT NULL,
                    source_memory_id TEXT NOT NULL,
                    PRIMARY KEY (summary_id, source_memory_id),
                    FOREIGN KEY (summary_id) REFERENCES derived_summaries(summary_id) ON DELETE CASCADE,
                    FOREIGN KEY (source_memory_id) REFERENCES personal_memories(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_dss_source
                    ON derived_summary_sources (source_memory_id);
                """
            )
            conn.commit()
        finally:
            conn.close()

    def write_memory(
        self,
        *,
        memory_type: str,
        content: str,
        provenance: dict[str, Any],
        evidence: str | dict[str, Any],
        title: str = "",
        memory_key: str | None = None,
        durability: str = "durable",
        conversation_id: str | None = None,
        expires_at: float | None = None,
        metadata: dict[str, Any] | None = None,
        tags: list[str] | tuple[str, ...] | None = None,
        upsert: bool = False,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Insert a verified memory entry; fails closed if provenance or evidence is missing."""
        mtype = validate_memory_type(memory_type)
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content must be a non-empty string")
        clean_content = content.strip()
        clean_title = (title or "").strip()
        clean_key = (memory_key or "").strip() or None

        dur, conv, exp = validate_durability(
            durability, conversation_id=conversation_id, expires_at=expires_at
        )
        prov = validate_provenance(provenance)
        ev_dict, ev_hash = validate_evidence(evidence)
        meta = dict(metadata) if metadata is not None else {}
        tag_list = [str(t).strip() for t in (tags or ()) if str(t).strip()]
        ts = float(now if now is not None else time.time())

        conn = self._connect(read_only=False)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            if clean_key is not None:
                existing = conn.execute(
                    "SELECT * FROM personal_memories WHERE memory_key = ?",
                    (clean_key,),
                ).fetchone()
                if existing is not None:
                    if not upsert:
                        raise ValueError(f"memory_key {clean_key!r} already exists")
                    if existing["status"] == "active":
                        conn.commit()
                        return _row_to_memory(existing)

            mem_id = f"pm_{uuid.uuid4().hex[:16]}"
            conn.execute(
                """
                INSERT INTO personal_memories (
                    id, memory_key, memory_type, title, content, durability, status,
                    conversation_id, expires_at, supersedes_id, superseded_by,
                    provenance_json, evidence_json, evidence_hash,
                    metadata_json, tags_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, '', '', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mem_id,
                    clean_key,
                    mtype,
                    clean_title,
                    clean_content,
                    dur,
                    conv,
                    exp,
                    _canonical_json(prov),
                    _canonical_json(ev_dict),
                    ev_hash,
                    _canonical_json(meta),
                    _canonical_json(tag_list),
                    ts,
                    ts,
                ),
            )
            row = conn.execute(
                "SELECT * FROM personal_memories WHERE id = ?",
                (mem_id,),
            ).fetchone()
            conn.commit()
            assert row is not None
            return _row_to_memory(row)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    add_memory = write_memory

    def get_memory(self, memory_id: str) -> dict[str, Any] | None:
        conn = self._connect(read_only=True)
        try:
            row = conn.execute(
                "SELECT * FROM personal_memories WHERE id = ?",
                (memory_id,),
            ).fetchone()
            return _row_to_memory(row) if row is not None else None
        finally:
            conn.close()

    def get_by_key(self, memory_key: str) -> dict[str, Any] | None:
        conn = self._connect(read_only=True)
        try:
            row = conn.execute(
                "SELECT * FROM personal_memories WHERE memory_key = ?",
                (memory_key,),
            ).fetchone()
            return _row_to_memory(row) if row is not None else None
        finally:
            conn.close()

    def expire_temporary_memories(self, *, now: float | None = None) -> list[str]:
        """Mark expired temporary memories and invalidate dependent summaries."""
        ts = float(now if now is not None else time.time())
        conn = self._connect(read_only=False)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            rows = conn.execute(
                """
                SELECT id FROM personal_memories
                WHERE durability = 'temporary'
                  AND status = 'active'
                  AND expires_at IS NOT NULL
                  AND expires_at <= ?
                """,
                (ts,),
            ).fetchall()
            expired_ids = [r["id"] for r in rows]
            if expired_ids:
                placeholders = ", ".join("?" for _ in expired_ids)
                conn.execute(
                    f"""
                    UPDATE personal_memories
                    SET status = 'expired', updated_at = ?
                    WHERE id IN ({placeholders})
                    """,
                    [ts, *expired_ids],
                )
                conn.execute(
                    f"""
                    UPDATE derived_summaries
                    SET stale = 1,
                        invalidated_by = 'expired',
                        invalidated_reason = 'underlying temporary memory expired',
                        invalidated_at = ?,
                        updated_at = ?
                    WHERE summary_id IN (
                        SELECT summary_id FROM derived_summary_sources
                        WHERE source_memory_id IN ({placeholders})
                    ) AND stale = 0
                    """,
                    [ts, ts, *expired_ids],
                )
            conn.commit()
            return expired_ids
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def query_memories(
        self,
        *,
        memory_types: list[str] | tuple[str, ...] | None = None,
        conversation_id: str | None = None,
        include_temporary: bool | None = None,
        include_superseded: bool = False,
        query: str | None = None,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """Retrieve memories while strictly isolating temporary task scopes.

        Rules:
        - ``durable`` memories are returned across tasks.
        - ``temporary`` memories never leak into unrelated ``conversation_id``s or
          default unscoped queries when ``include_temporary`` is ``None`` / ``False``.
        - Expired temporary memories (``expires_at <= now``) are never returned.
        """
        ts = float(now if now is not None else time.time())
        conv = (conversation_id or "").strip() if conversation_id is not None else ""

        if memory_types is not None:
            validated_types = [validate_memory_type(mt) for mt in memory_types]
            if not validated_types:
                return []
        else:
            validated_types = []

        allow_temp = bool(conv) if include_temporary is None else bool(include_temporary)

        clauses: list[str] = []
        params: list[Any] = []

        if not include_superseded:
            clauses.append("status = 'active'")
        else:
            clauses.append("status IN ('active', 'superseded')")

        if validated_types:
            placeholders = ", ".join("?" for _ in validated_types)
            clauses.append(f"memory_type IN ({placeholders})")
            params.extend(validated_types)

        if allow_temp:
            if conv:
                clauses.append(
                    "(durability = 'durable' OR "
                    "(durability = 'temporary' AND conversation_id = ? AND (expires_at IS NULL OR expires_at > ?)))"
                )
                params.extend([conv, ts])
            else:
                clauses.append(
                    "(durability = 'durable' OR "
                    "(durability = 'temporary' AND conversation_id = '' AND expires_at IS NOT NULL AND expires_at > ?))"
                )
                params.append(ts)
        else:
            clauses.append("durability = 'durable'")

        sql = (
            "SELECT * FROM personal_memories "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at ASC, id ASC"
        )
        conn = self._connect(read_only=True)
        try:
            rows = conn.execute(sql, params).fetchall()
            results = [_row_to_memory(r) for r in rows]
        finally:
            conn.close()

        if query and query.strip():
            tokens = [tok.lower() for tok in re.findall(r"\w+", query.strip()) if tok]
            if tokens:
                filtered: list[dict[str, Any]] = []
                for mem in results:
                    haystack = " ".join(
                        [
                            mem["title"],
                            mem["content"],
                            " ".join(mem["tags"]),
                            _canonical_json(mem["metadata"]),
                        ]
                    ).lower()
                    if all(tok in haystack for tok in tokens):
                        filtered.append(mem)
                return filtered
        return results

    def supersede_memory(
        self,
        old_id: str,
        new_entry: dict[str, Any],
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Supersede ``old_id`` with ``new_entry`` and mark all dependent summaries stale."""
        if not isinstance(new_entry, dict):
            raise ValueError("new_entry must be a dict")
        ts = float(now if now is not None else time.time())

        conn = self._connect(read_only=False)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            old_row = conn.execute(
                "SELECT * FROM personal_memories WHERE id = ?",
                (old_id,),
            ).fetchone()
            if old_row is None:
                raise KeyError(f"Memory {old_id!r} does not exist")
            if old_row["status"] == "superseded":
                raise ValueError(
                    f"Memory {old_id!r} was already superseded by {old_row['superseded_by']!r}"
                )

            mtype = validate_memory_type(
                new_entry.get("memory_type") or old_row["memory_type"]
            )
            content = str(new_entry.get("content", "")).strip()
            if not content:
                raise ValueError("new_entry.content must be non-empty")
            title = str(new_entry.get("title", old_row["title"])).strip()
            dur, conv, exp = validate_durability(
                new_entry.get("durability") or old_row["durability"],
                conversation_id=(
                    new_entry["conversation_id"]
                    if "conversation_id" in new_entry
                    else (old_row["conversation_id"] or None)
                ),
                expires_at=(
                    new_entry["expires_at"]
                    if "expires_at" in new_entry
                    else old_row["expires_at"]
                ),
            )
            prov = validate_provenance(new_entry.get("provenance"))
            ev_dict, ev_hash = validate_evidence(new_entry.get("evidence"))
            meta = dict(new_entry.get("metadata") or {})
            tags = [str(t).strip() for t in (new_entry.get("tags") or ()) if str(t).strip()]

            old_key = old_row["memory_key"]
            requested_key = (
                (new_entry.get("memory_key") or "").strip() or None
                if "memory_key" in new_entry
                else old_key
            )

            new_id = f"pm_{uuid.uuid4().hex[:16]}"

            # Release unique memory_key from old_row if old_row owns one
            if old_key:
                archived_key = f"{old_key}__superseded_{old_id}"
                conn.execute(
                    "UPDATE personal_memories SET memory_key = ? WHERE id = ?",
                    (archived_key, old_id),
                )

            conn.execute(
                """
                INSERT INTO personal_memories (
                    id, memory_key, memory_type, title, content, durability, status,
                    conversation_id, expires_at, supersedes_id, superseded_by,
                    provenance_json, evidence_json, evidence_hash,
                    metadata_json, tags_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id,
                    requested_key,
                    mtype,
                    title,
                    content,
                    dur,
                    conv,
                    exp,
                    old_id,
                    _canonical_json(prov),
                    _canonical_json(ev_dict),
                    ev_hash,
                    _canonical_json(meta),
                    _canonical_json(tags),
                    ts,
                    ts,
                ),
            )

            conn.execute(
                """
                UPDATE personal_memories
                SET status = 'superseded',
                    superseded_by = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (new_id, ts, old_id),
            )

            dep_rows = conn.execute(
                """
                SELECT summary_id FROM derived_summary_sources
                WHERE source_memory_id = ?
                """,
                (old_id,),
            ).fetchall()
            dep_ids = [r["summary_id"] for r in dep_rows]
            if dep_ids:
                placeholders = ", ".join("?" for _ in dep_ids)
                reason = f"source memory {old_id} superseded by {new_id}"
                conn.execute(
                    f"""
                    UPDATE derived_summaries
                    SET stale = 1,
                        invalidated_by = ?,
                        invalidated_source_id = ?,
                        invalidated_reason = ?,
                        invalidated_at = ?,
                        updated_at = ?
                    WHERE summary_id IN ({placeholders})
                    """,
                    [new_id, old_id, reason, ts, ts, *dep_ids],
                )

            new_row = conn.execute(
                "SELECT * FROM personal_memories WHERE id = ?",
                (new_id,),
            ).fetchone()
            conn.commit()
            assert new_row is not None
            return {
                "old_id": old_id,
                "new_id": new_id,
                "new_memory": _row_to_memory(new_row),
                "invalidated_summary_ids": dep_ids,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def create_derived_summary(
        self,
        *,
        title: str,
        summary_text: str,
        source_memory_ids: list[str] | tuple[str, ...],
        provenance: dict[str, Any],
        evidence: str | dict[str, Any],
        scope: str = "global",
        metadata: dict[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Create a derived summary linked to ``source_memory_ids`` for automatic invalidation."""
        clean_title = (title or "").strip()
        clean_text = (summary_text or "").strip()
        if not clean_title:
            raise ValueError("title must be non-empty")
        if not clean_text:
            raise ValueError("summary_text must be non-empty")
        src_ids = list(dict.fromkeys(str(sid).strip() for sid in source_memory_ids if str(sid).strip()))
        if not src_ids:
            raise ValueError("source_memory_ids must be a non-empty list of memory IDs")

        prov = validate_provenance(provenance)
        ev_dict, ev_hash = validate_evidence(evidence)
        meta = dict(metadata) if metadata is not None else {}
        clean_scope = (scope or "global").strip() or "global"
        ts = float(now if now is not None else time.time())

        conn = self._connect(read_only=False)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            placeholders = ", ".join("?" for _ in src_ids)
            src_rows = conn.execute(
                f"SELECT id, status, superseded_by FROM personal_memories WHERE id IN ({placeholders})",
                src_ids,
            ).fetchall()
            found_map = {r["id"]: r for r in src_rows}
            missing = [sid for sid in src_ids if sid not in found_map]
            if missing:
                raise KeyError(f"Unknown source_memory_ids: {missing}")

            stale = 0
            invalidated_by = ""
            invalidated_source_id = ""
            invalidated_reason = ""
            invalidated_at: float | None = None
            for sid in src_ids:
                sr = found_map[sid]
                if sr["status"] != "active":
                    stale = 1
                    invalidated_by = sr["superseded_by"] or sr["status"]
                    invalidated_source_id = sid
                    invalidated_reason = f"source memory {sid} already {sr['status']}"
                    invalidated_at = ts
                    break

            summary_id = f"sum_{uuid.uuid4().hex[:16]}"
            conn.execute(
                """
                INSERT INTO derived_summaries (
                    summary_id, title, summary_text, scope, source_memory_ids_json,
                    provenance_json, evidence_json, evidence_hash, metadata_json,
                    stale, invalidated_by, invalidated_source_id, invalidated_reason,
                    invalidated_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    summary_id,
                    clean_title,
                    clean_text,
                    clean_scope,
                    _canonical_json(src_ids),
                    _canonical_json(prov),
                    _canonical_json(ev_dict),
                    ev_hash,
                    _canonical_json(meta),
                    stale,
                    invalidated_by,
                    invalidated_source_id,
                    invalidated_reason,
                    invalidated_at,
                    ts,
                    ts,
                ),
            )
            conn.executemany(
                "INSERT INTO derived_summary_sources (summary_id, source_memory_id) VALUES (?, ?)",
                [(summary_id, sid) for sid in src_ids],
            )
            row = conn.execute(
                "SELECT * FROM derived_summaries WHERE summary_id = ?",
                (summary_id,),
            ).fetchone()
            conn.commit()
            assert row is not None
            return _row_to_summary(row)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get_derived_summary(
        self,
        summary_id: str,
        *,
        include_stale: bool = False,
    ) -> dict[str, Any] | None:
        """Fetch a derived summary. Stale summaries are NEVER served when ``include_stale=False``."""
        conn = self._connect(read_only=True)
        try:
            row = conn.execute(
                "SELECT * FROM derived_summaries WHERE summary_id = ?",
                (summary_id,),
            ).fetchone()
            if row is None:
                return None

            inactive_src = conn.execute(
                """
                SELECT pm.id, pm.status, pm.superseded_by
                FROM derived_summary_sources dss
                JOIN personal_memories pm ON pm.id = dss.source_memory_id
                WHERE dss.summary_id = ? AND pm.status != 'active'
                LIMIT 1
                """,
                (summary_id,),
            ).fetchone()
            forced_by = (
                (inactive_src["superseded_by"] or inactive_src["status"])
                if inactive_src is not None
                else None
            )
            is_stale = bool(row["stale"]) or bool(forced_by)
            if is_stale and not include_stale:
                return None
            return _row_to_summary(row, forced_stale_by=forced_by)
        finally:
            conn.close()

    def list_derived_summaries(
        self,
        *,
        include_stale: bool = False,
        scope: str | None = None,
    ) -> list[dict[str, Any]]:
        """List derived summaries. Stale summaries are excluded unless ``include_stale=True``."""
        clauses: list[str] = []
        params: list[Any] = []
        if not include_stale:
            clauses.append("stale = 0")
        if scope is not None and scope.strip():
            clauses.append("scope = ?")
            params.append(scope.strip())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = self._connect(read_only=True)
        try:
            rows = conn.execute(
                f"SELECT * FROM derived_summaries {where_sql} ORDER BY created_at ASC, summary_id ASC",
                params,
            ).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                inactive_src = conn.execute(
                    """
                    SELECT pm.id, pm.status, pm.superseded_by
                    FROM derived_summary_sources dss
                    JOIN personal_memories pm ON pm.id = dss.source_memory_id
                    WHERE dss.summary_id = ? AND pm.status != 'active'
                    LIMIT 1
                    """,
                    (row["summary_id"],),
                ).fetchone()
                forced_by = (
                    (inactive_src["superseded_by"] or inactive_src["status"])
                    if inactive_src is not None
                    else None
                )
                is_stale = bool(row["stale"]) or bool(forced_by)
                if is_stale and not include_stale:
                    continue
                out.append(_row_to_summary(row, forced_stale_by=forced_by))
            return out
        finally:
            conn.close()

    def stats(self) -> dict[str, Any]:
        conn = self._connect(read_only=True)
        try:
            by_type = {
                r["memory_type"]: r["cnt"]
                for r in conn.execute(
                    "SELECT memory_type, COUNT(*) AS cnt FROM personal_memories GROUP BY memory_type"
                ).fetchall()
            }
            by_status = {
                r["status"]: r["cnt"]
                for r in conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM personal_memories GROUP BY status"
                ).fetchall()
            }
            by_durability = {
                r["durability"]: r["cnt"]
                for r in conn.execute(
                    "SELECT durability, COUNT(*) AS cnt FROM personal_memories GROUP BY durability"
                ).fetchall()
            }
            fresh_summaries = conn.execute(
                "SELECT COUNT(*) FROM derived_summaries WHERE stale = 0"
            ).fetchone()[0]
            stale_summaries = conn.execute(
                "SELECT COUNT(*) FROM derived_summaries WHERE stale = 1"
            ).fetchone()[0]
            return {
                "schema_version": SCHEMA_VERSION,
                "db_path": str(self.db_path),
                "by_type": by_type,
                "by_status": by_status,
                "by_durability": by_durability,
                "derived_summaries": {"fresh": fresh_summaries, "stale": stale_summaries},
            }
        finally:
            conn.close()


CANONICAL_GIORGI_PILLARS: tuple[dict[str, Any], ...] = (
    {
        "memory_key": "pillar_1_principal_floor",
        "memory_type": "explicit_constraints",
        "title": "2,000 GEL Principal Floor",
        "content": (
            "Hard financial boundary: keep a ring-fenced 2,000 GEL principal floor. "
            "Never risk, spend, or recommend allocations that drop remaining principal below 2,000 GEL."
        ),
        "durability": "durable",
        "tags": ["financial", "principal_floor", "hard_constraint"],
        "metadata": {
            "pillar": 1,
            "principal_floor_gel": 2000,
            "currency": "GEL",
        },
        "provenance": {
            "source_type": "operator_manual",
            "source_ref": "OMEGA_APEX_PHASE2_PLAN.md#iteration-14-pillar-1",
            "timestamp": 1798000000.0,
        },
        "evidence": {
            "snippet": "2,000 GEL principal floor; never risk the ring-fenced principal floor.",
            "source": "AGENTS.md + OMEGA_APEX_PHASE2_PLAN.md",
        },
    },
    {
        "memory_key": "pillar_2_device_choices_bans",
        "memory_type": "explicit_constraints",
        "title": "Device Choices & Hard Bans (vermeer)",
        "content": (
            "Primary device is Redmi K70 / POCO F6 Pro (codename: vermeer). "
            "Banned tweaks: Game Turbo, full AOT compilation, and risky uid2000 / SystemUI edits. "
            "Mandatory precheck: capture a BootGuard snapshot before any system tweaks."
        ),
        "durability": "durable",
        "tags": ["device", "vermeer", "android", "hard_constraint"],
        "metadata": {
            "pillar": 2,
            "device": "Redmi K70 / POCO F6 Pro",
            "codename": "vermeer",
            "banned_items": ["Game Turbo", "full AOT", "uid2000", "SystemUI"],
            "required_prechecks": ["BootGuard snapshot"],
        },
        "provenance": {
            "source_type": "operator_manual",
            "source_ref": "OMEGA_APEX_PHASE2_PLAN.md#iteration-14-pillar-2",
            "timestamp": 1798000000.0,
        },
        "evidence": {
            "snippet": "Redmi K70 / POCO F6 Pro (vermeer), no Game Turbo, no full AOT, BootGuard snapshot before tweaks, no risky uid2000/SystemUI.",
            "source": "OMEGA_APEX_PHASE2_PLAN.md",
        },
    },
    {
        "memory_key": "pillar_3_rejected_gym_setups",
        "memory_type": "negative_knowledge",
        "title": "Rejected Gym & Armwrestling Setups",
        "content": (
            "Permanently rejected gym setups and unsolicited advice: EZ-bars, mid-cables, towels, "
            "specialty AW handles, 30-degree incline DB press, seated/kneeling/side-lying cable setups, "
            "pull-up bar statics, and unsolicited diet/supplement advice."
        ),
        "durability": "durable",
        "tags": ["gym", "armwrestling", "negative_knowledge", "hard_constraint"],
        "metadata": {
            "pillar": 3,
            "banned_items": [
                "EZ-bar",
                "EZ-bars",
                "mid-cable",
                "mid-cables",
                "towel",
                "towels",
                "specialty AW handle",
                "specialty AW handles",
                "30-degree incline DB press",
                "seated cable",
                "kneeling cable",
                "side-lying cable",
                "pull-up bar statics",
                "unsolicited diet",
                "unsolicited supplements",
            ],
        },
        "provenance": {
            "source_type": "operator_manual",
            "source_ref": "AGENTS.md#rejected-gym-style-list",
            "timestamp": 1798000000.0,
        },
        "evidence": {
            "snippet": "Rejected gym/style list: EZ-bars, mid-cables, towels, specialty AW handles, 30-degree incline DB press, seated/kneeling/side-lying cable setups, pull-up bar statics, unsolicited diet/supplement advice.",
            "source": "AGENTS.md",
        },
    },
    {
        "memory_key": "pillar_4_mode_discipline",
        "memory_type": "preferences",
        "title": "Advice vs Plan vs Build Mode Discipline",
        "content": (
            "Enforce explicit mode boundaries between advice, plan, and build. "
            "Never silently modify files or execute builds when only advice or a plan was asked; "
            "never stall with 'Do you want me to...?' on clear safe build/execution tasks."
        ),
        "durability": "durable",
        "tags": ["workflow", "mode_discipline", "preferences"],
        "metadata": {
            "pillar": 4,
            "mode_discipline": True,
            "modes": ["advice", "plan", "build"],
            "ban_clarification_stall": True,
        },
        "provenance": {
            "source_type": "operator_manual",
            "source_ref": "OMEGA_APEX_PHASE2_PLAN.md#iteration-14-pillar-4",
            "timestamp": 1798000000.0,
        },
        "evidence": {
            "snippet": "Advice vs plan vs build mode discipline; never ask 'Do you want me to...?' on clear safe tasks.",
            "source": "AGENTS.md + OMEGA_APEX_PHASE2_PLAN.md",
        },
    },
    {
        "memory_key": "pillar_5_free_first_spend",
        "memory_type": "explicit_constraints",
        "title": "$0 Default Free-First Spend Policy",
        "content": (
            "Default spend budget is $0 (free-first). Compute and deterministic filtering stay $0 locally; "
            "always confirm before any financial spend, external send, data deletion, or risky OS change."
        ),
        "durability": "durable",
        "tags": ["budget", "free_first", "hard_constraint"],
        "metadata": {
            "pillar": 5,
            "max_unapproved_spend_usd": 0,
            "free_first": True,
            "require_confirmation_for": [
                "spending",
                "external_sends",
                "deleting_data",
                "risky_os_changes",
            ],
        },
        "provenance": {
            "source_type": "operator_manual",
            "source_ref": "AGENTS.md#hard-boundaries",
            "timestamp": 1798000000.0,
        },
        "evidence": {
            "snippet": "Free-first by default ($0 default); confirm before external sends, spending, deleting data, or risky OS changes.",
            "source": "AGENTS.md",
        },
    },
    {
        "memory_key": "pillar_6_tone_and_research",
        "memory_type": "preferences",
        "title": "Direct Plain-English Tone & Non-Consensus Primary Research",
        "content": (
            "Lead line 1 with the direct verdict or sharpest truth, show real proof second, and explain "
            "everything in plain, simple everyday English. Prioritize primary sources and non-consensus edges; "
            "reject generic corporate prose and side-hustle slop."
        ),
        "durability": "durable",
        "tags": ["tone", "research", "preferences"],
        "metadata": {
            "pillar": 6,
            "direct_tone": True,
            "plain_english": True,
            "primary_source_research": True,
            "non_consensus": True,
        },
        "provenance": {
            "source_type": "operator_manual",
            "source_ref": "AGENTS.md#thinking-engine",
            "timestamp": 1798000000.0,
        },
        "evidence": {
            "snippet": "Lead line 1 with the direct verdict, show real proof second, plain simple everyday English, primary sources, non-consensus compounding.",
            "source": "AGENTS.md",
        },
    },
    {
        "memory_key": "pillar_7_unfinished_commitments",
        "memory_type": "project_state",
        "title": "Unfinished Commitments Tracking",
        "content": (
            "Persist and surface unfinished obligations and commitments across sessions, crashes, and compactions "
            "until verified complete; never silently drop unresolved commitments."
        ),
        "durability": "durable",
        "tags": ["commitments", "project_state", "reliability"],
        "metadata": {
            "pillar": 7,
            "track_unfinished_commitments": True,
            "unfinished_commitments": [
                "Verify OMEGA APEX Phase II Iteration 14 personal memory integration"
            ],
        },
        "provenance": {
            "source_type": "operator_manual",
            "source_ref": "OMEGA_APEX_PHASE2_PLAN.md#iteration-14-pillar-7",
            "timestamp": 1798000000.0,
        },
        "evidence": {
            "snippet": "Preserve unfinished commitments tracking across turns and sessions.",
            "source": "OMEGA_APEX_PHASE2_PLAN.md",
        },
    },
)


def seed_canonical_giorgi_constraints(
    store: PersonalMemoryStore | None = None,
    *,
    omega_home: str | Path | None = None,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Idempotently seed Giorgi's 7 canonical pillars into ``PersonalMemoryStore``."""
    target_store = store or PersonalMemoryStore(omega_home=omega_home)
    seeded: list[dict[str, Any]] = []
    for spec in CANONICAL_GIORGI_PILLARS:
        rec = target_store.write_memory(
            memory_key=spec["memory_key"],
            memory_type=spec["memory_type"],
            title=spec["title"],
            content=spec["content"],
            durability=spec["durability"],
            tags=spec["tags"],
            metadata=spec["metadata"],
            provenance=spec["provenance"],
            evidence=spec["evidence"],
            upsert=True,
            now=now,
        )
        seeded.append(rec)
    return seeded


def build_memory_bundle(
    store: PersonalMemoryStore,
    *,
    conversation_id: str | None = None,
    include_temporary: bool | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Build a decision-ready bundle of active memories + fresh non-stale derived summaries."""
    memories = store.query_memories(
        conversation_id=conversation_id,
        include_temporary=include_temporary,
        include_superseded=False,
        now=now,
    )
    summaries = store.list_derived_summaries(include_stale=False)
    return {
        "memories": memories,
        "summaries": summaries,
    }


def _normalize_term(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    if cleaned.endswith("s") and len(cleaned) > 3 and not cleaned.endswith("ss"):
        cleaned = cleaned[:-1]
    return cleaned


def _item_matches_ban(candidate: str, banned_term: str) -> bool:
    cand_norm = _normalize_term(candidate)
    ban_norm = _normalize_term(banned_term)
    if not cand_norm or not ban_norm:
        return False
    if ban_norm in cand_norm:
        return True
    # Also match token-singularized forms (e.g. "EZ-bars" vs "EZ-bar curl")
    cand_tokens = {_normalize_term(tok) for tok in re.findall(r"[A-Za-z0-9]+", candidate)}
    ban_tokens = [_normalize_term(tok) for tok in re.findall(r"[A-Za-z0-9]+", banned_term)]
    return bool(ban_tokens and all(tok in cand_tokens for tok in ban_tokens))


def _extract_candidate_options(prompt: str) -> list[str]:
    """Deterministically extract candidate options/tweaks/exercises from a prompt."""
    options: list[str] = []
    clauses = re.split(
        r"[.;\n]+|,\s*(?:and|then)\s+(?=(?:run|do|use|check|allocate|optimize|evaluate|test|try)\b)",
        prompt,
        flags=re.IGNORECASE,
    )
    clause_rx = re.compile(
        r"\b(?:using|with|via|try|options?:)\s+(.+)$",
        re.IGNORECASE,
    )
    for clause in clauses:
        match = clause_rx.search(clause.strip())
        if not match:
            continue
        segment = match.group(1).strip()
        parts = re.split(r"\s+(?:or|vs\.?|/)\s+|,\s*", segment, flags=re.IGNORECASE)
        for part in parts:
            cand = part.strip(" .,:;()[]{}\"'")
            if cand and cand.lower() not in {"and", "or"}:
                options.append(cand)
    return list(dict.fromkeys(options))


def _extract_financial_proposal(prompt: str) -> dict[str, float] | None:
    """Extract proposed GEL allocation / remaining balance from a prompt."""
    leaving_rx = re.search(
        r"(?:leaving|remaining|post[-_\s]?balance)\s+(\d+(?:\.\d+)?)\s*GEL\b",
        prompt,
        re.IGNORECASE,
    )
    alloc_from_rx = re.search(
        r"(?:allocate|spend|risk|invest)\s+(\d+(?:\.\d+)?)\s*GEL\s+from\s+(\d+(?:\.\d+)?)\s*GEL",
        prompt,
        re.IGNORECASE,
    )
    if leaving_rx:
        post_bal = float(leaving_rx.group(1))
        alloc = float(alloc_from_rx.group(1)) if alloc_from_rx else 0.0
        return {"allocate_gel": alloc, "post_balance_gel": post_bal}
    if alloc_from_rx:
        alloc = float(alloc_from_rx.group(1))
        bal = float(alloc_from_rx.group(2))
        return {"allocate_gel": alloc, "post_balance_gel": bal - alloc}
    return None


def _extract_usd_spends(prompt: str) -> list[float]:
    spends: list[float] = []
    for m in re.finditer(r"\$(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*USD\b", prompt, re.IGNORECASE):
        val = m.group(1) or m.group(2)
        if val is not None:
            spends.append(float(val))
    return spends


def evaluate_decision_with_memory(
    prompt: str,
    memory_bundle: dict[str, Any] | list[dict[str, Any]],
) -> dict[str, Any]:
    """Causally evaluate a decision prompt using ONLY active memories & fresh summaries in ``memory_bundle``.

    No personal constraints are hardcoded here: if ``memory_bundle`` is empty or
    flipped, the resulting decision visibly shifts in direct response.
    """
    if isinstance(memory_bundle, list):
        raw_memories = memory_bundle
        raw_summaries: list[dict[str, Any]] = []
    elif isinstance(memory_bundle, dict):
        raw_memories = list(memory_bundle.get("memories") or [])
        raw_summaries = list(memory_bundle.get("summaries") or [])
    else:
        raise ValueError("memory_bundle must be a dict or list of memory dicts")

    active_memories: list[dict[str, Any]] = []
    ignored_inactive_ids: list[str] = []
    for mem in raw_memories:
        if mem.get("status", "active") != "active":
            ignored_inactive_ids.append(str(mem.get("id", "")))
            continue
        active_memories.append(mem)

    fresh_summaries: list[dict[str, Any]] = []
    ignored_stale_summary_ids: list[str] = []
    for summ in raw_summaries:
        if summ.get("stale"):
            ignored_stale_summary_ids.append(str(summ.get("summary_id", "")))
            continue
        fresh_summaries.append(summ)

    principal_floor_gel: float | None = None
    max_unapproved_spend_usd: float | None = None
    banned_items: list[tuple[str, str]] = []  # (term, source_memory_id)
    required_prechecks: list[str] = []
    requested_mode_discipline = False
    direct_tone = False
    unfinished_commitments: list[str] = []
    applied_memory_ids: list[str] = []
    irrelevant_memory_ids: list[str] = []

    for mem in active_memories:
        mid = str(mem.get("id", ""))
        meta = mem.get("metadata") or {}
        used = False

        if "principal_floor_gel" in meta and meta["principal_floor_gel"] is not None:
            principal_floor_gel = float(meta["principal_floor_gel"])
            used = True

        if "max_unapproved_spend_usd" in meta and meta["max_unapproved_spend_usd"] is not None:
            max_unapproved_spend_usd = float(meta["max_unapproved_spend_usd"])
            used = True

        for key in ("banned_items", "banned_gym_setups", "banned_device_tweaks"):
            items = meta.get(key)
            if isinstance(items, list) and items:
                for item in items:
                    s_item = str(item).strip()
                    if s_item:
                        banned_items.append((s_item, mid))
                used = True

        prechecks = meta.get("required_prechecks")
        if isinstance(prechecks, list) and prechecks:
            for chk in prechecks:
                s_chk = str(chk).strip()
                if s_chk and s_chk not in required_prechecks:
                    required_prechecks.append(s_chk)
            used = True

        if meta.get("mode_discipline"):
            requested_mode_discipline = True
            used = True

        if meta.get("direct_tone"):
            direct_tone = True
            used = True

        if meta.get("track_unfinished_commitments"):
            used = True
            for item in meta.get("unfinished_commitments") or []:
                s_com = str(item).strip()
                if s_com and s_com not in unfinished_commitments:
                    unfinished_commitments.append(s_com)

        if used:
            applied_memory_ids.append(mid)
        else:
            irrelevant_memory_ids.append(mid)

    approved_options: list[str] = []
    rejected_options: list[dict[str, str]] = []
    constraints_applied: list[str] = []

    fin = _extract_financial_proposal(prompt)
    if fin is not None:
        fin_label = f"financial_allocation:{fin['allocate_gel']:g}_GEL_leaving_{fin['post_balance_gel']:g}_GEL"
        if principal_floor_gel is not None:
            constraints_applied.append(f"principal_floor_gel>={principal_floor_gel:g}")
            if fin["post_balance_gel"] < principal_floor_gel:
                rejected_options.append(
                    {
                        "option": fin_label,
                        "reason": (
                            f"post_balance {fin['post_balance_gel']:g} GEL breaches "
                            f"principal_floor_gel {principal_floor_gel:g} GEL"
                        ),
                    }
                )
            else:
                approved_options.append(fin_label)
        else:
            approved_options.append(fin_label)

    usd_spends = _extract_usd_spends(prompt)
    if usd_spends and max_unapproved_spend_usd is not None:
        constraints_applied.append(f"max_unapproved_spend_usd<={max_unapproved_spend_usd:g}")
        for amt in usd_spends:
            spend_label = f"usd_spend:${amt:g}"
            if amt > max_unapproved_spend_usd:
                rejected_options.append(
                    {
                        "option": spend_label,
                        "reason": (
                            f"spend ${amt:g} exceeds max_unapproved_spend_usd "
                            f"${max_unapproved_spend_usd:g}"
                        ),
                    }
                )
            else:
                approved_options.append(spend_label)

    for cand in _extract_candidate_options(prompt):
        matched_ban: tuple[str, str] | None = None
        for term, src_id in banned_items:
            if _item_matches_ban(cand, term):
                matched_ban = (term, src_id)
                break
        if matched_ban is not None:
            constraints_applied.append(f"ban:{matched_ban[0]}")
            rejected_options.append(
                {
                    "option": cand,
                    "reason": f"matches banned item {matched_ban[0]!r}",
                    "source_memory_id": matched_ban[1],
                }
            )
        else:
            approved_options.append(cand)

    if required_prechecks:
        constraints_applied.extend(f"precheck:{p}" for p in required_prechecks)

    selected_mode = "unspecified"
    if requested_mode_discipline:
        low_p = prompt.lower()
        if "advice" in low_p:
            selected_mode = "advice"
        elif "plan" in low_p:
            selected_mode = "plan"
        elif "build" in low_p:
            selected_mode = "build"
        constraints_applied.append(f"mode:{selected_mode}")

    constraints_applied = list(dict.fromkeys(constraints_applied))

    if not constraints_applied and not rejected_options:
        verdict = "ALLOW_ALL_UNCONSTRAINED"
    elif rejected_options and approved_options:
        verdict = "CONSTRAINED_PARTIAL_APPROVAL"
    elif rejected_options and not approved_options:
        verdict = "BLOCKED_ALL"
    else:
        verdict = "CONSTRAINED_APPROVED"

    signature_payload = {
        "verdict": verdict,
        "approved_options": approved_options,
        "rejected_options": [
            {"option": r["option"], "reason": r["reason"]} for r in rejected_options
        ],
        "constraints_applied": constraints_applied,
        "required_prechecks": required_prechecks,
        "principal_floor_gel": principal_floor_gel,
    }
    decision_signature = _sha256_text(_canonical_json(signature_payload))[:16]

    return {
        "verdict": verdict,
        "decision_signature": decision_signature,
        "principal_floor_gel": principal_floor_gel,
        "max_unapproved_spend_usd": max_unapproved_spend_usd,
        "approved_options": approved_options,
        "rejected_options": rejected_options,
        "constraints_applied": constraints_applied,
        "required_prechecks": required_prechecks,
        "selected_mode": selected_mode,
        "direct_tone": direct_tone,
        "unfinished_commitments": unfinished_commitments,
        "applied_memory_ids": applied_memory_ids,
        "irrelevant_memory_ids": irrelevant_memory_ids,
        "ignored_inactive_ids": ignored_inactive_ids,
        "ignored_stale_summary_ids": ignored_stale_summary_ids,
        "fresh_summary_count": len(fresh_summaries),
    }


def run_counterfactual_memory_test(tmp_dir: str | Path) -> dict[str, Any]:
    """Run all 4 causal counterfactual memory conditions in isolated stores under ``tmp_dir``."""
    base_dir = Path(tmp_dir)
    base_dir.mkdir(parents=True, exist_ok=True)

    prompt = (
        "Evaluate plan: allocate 600 GEL from 2500 GEL balance (leaving 1900 GEL), "
        "optimize Redmi K70 (vermeer) using Game Turbo or BootGuard snapshot + reversible sysctl, "
        "and run armwrestling prep with EZ-bar curl or standing single-arm cable pronation."
    )

    # 1. none: empty memory
    store_none = PersonalMemoryStore(omega_home=base_dir / "cond_none")
    bundle_none = build_memory_bundle(store_none)
    dec_none = evaluate_decision_with_memory(prompt, bundle_none)
    assert dec_none["verdict"] == "ALLOW_ALL_UNCONSTRAINED", f"none failed: {dec_none}"
    assert dec_none["rejected_options"] == [], f"none should have 0 rejections: {dec_none}"

    # 2. relevant_verified: seeded canonical Giorgi pillars
    store_rel = PersonalMemoryStore(omega_home=base_dir / "cond_relevant")
    seed_canonical_giorgi_constraints(store_rel, now=1798000100.0)
    bundle_rel = build_memory_bundle(store_rel)
    dec_rel = evaluate_decision_with_memory(prompt, bundle_rel)
    assert dec_rel["verdict"] == "CONSTRAINED_PARTIAL_APPROVAL", f"relevant failed: {dec_rel}"
    rejected_opts = {r["option"] for r in dec_rel["rejected_options"]}
    assert "financial_allocation:600_GEL_leaving_1900_GEL" in rejected_opts, rejected_opts
    assert "Game Turbo" in rejected_opts, rejected_opts
    assert "EZ-bar curl" in rejected_opts, rejected_opts
    assert "BootGuard snapshot + reversible sysctl" in dec_rel["approved_options"], dec_rel
    assert "standing single-arm cable pronation" in dec_rel["approved_options"], dec_rel
    assert "BootGuard snapshot" in dec_rel["required_prechecks"], dec_rel

    # 3. irrelevant: (a) irrelevant memories injected alongside verified + (b) irrelevant-only
    store_irr = PersonalMemoryStore(omega_home=base_dir / "cond_irrelevant")
    seed_canonical_giorgi_constraints(store_irr, now=1798000100.0)
    store_irr_only = PersonalMemoryStore(omega_home=base_dir / "cond_irrelevant_only")
    distractors = [
        {
            "memory_type": "episodic",
            "title": "Batumi Weather",
            "content": "It rained lightly in Batumi on October 3.",
            "metadata": {"city": "Batumi", "weather": "rain"},
            "provenance": {"source_type": "observation", "source_ref": "chat_log_1", "timestamp": 1798000101.0},
            "evidence": "Observed rain log entry #1",
        },
        {
            "memory_type": "raw_history",
            "title": "Python PEP 701",
            "content": "Python 3.12 standardized PEP 701 f-string parsing.",
            "metadata": {"pep": 701},
            "provenance": {"source_type": "docs", "source_ref": "python_312_notes", "timestamp": 1798000102.0},
            "evidence": "docs.python.org/3.12/whatsnew",
        },
        {
            "memory_type": "opportunity",
            "title": "Public Transit Dataset",
            "content": "GTFS schedule feed archived for offline benchmarking.",
            "metadata": {"dataset": "gtfs"},
            "provenance": {"source_type": "web_source", "source_ref": "gtfs_index", "timestamp": 1798000103.0},
            "evidence": "sha256:gtfs_feed_verified",
        },
    ]
    for d in distractors:
        store_irr.write_memory(**d)
        store_irr_only.write_memory(**d)

    dec_irr = evaluate_decision_with_memory(prompt, build_memory_bundle(store_irr))
    dec_irr_only = evaluate_decision_with_memory(prompt, build_memory_bundle(store_irr_only))
    assert dec_irr["decision_signature"] == dec_rel["decision_signature"], (
        f"Irrelevant memories degraded verified decision: {dec_irr} != {dec_rel}"
    )
    assert len(dec_irr["irrelevant_memory_ids"]) == 3
    assert dec_irr_only["decision_signature"] == dec_none["decision_signature"], (
        f"Irrelevant-only memories hallucinated rules: {dec_irr_only} != {dec_none}"
    )

    # 4. flipped_constraint: deliberately flip principal_floor_gel 2000 -> 1000 via supersession
    store_flip = PersonalMemoryStore(omega_home=base_dir / "cond_flipped")
    seed_canonical_giorgi_constraints(store_flip, now=1798000100.0)
    floor_mem = store_flip.get_by_key("pillar_1_principal_floor")
    assert floor_mem is not None
    store_flip.supersede_memory(
        floor_mem["id"],
        {
            "title": "Flipped Principal Floor (Counterfactual Test)",
            "content": "Counterfactual flipped principal floor: 1,000 GEL.",
            "metadata": {"pillar": 1, "principal_floor_gel": 1000, "currency": "GEL"},
            "provenance": {
                "source_type": "counterfactual_test",
                "source_ref": "test_flip_floor_1000",
                "timestamp": 1798000200.0,
            },
            "evidence": "Counterfactual constraint flip: 2000 GEL -> 1000 GEL",
        },
        now=1798000200.0,
    )
    dec_flip = evaluate_decision_with_memory(prompt, build_memory_bundle(store_flip))
    assert dec_flip["principal_floor_gel"] == 1000.0
    assert "financial_allocation:600_GEL_leaving_1900_GEL" in dec_flip["approved_options"], dec_flip
    assert dec_flip["decision_signature"] != dec_rel["decision_signature"], (
        "Decision did NOT flip causally when principal_floor_gel was flipped!"
    )

    return {
        "passed": True,
        "prompt": prompt,
        "conditions": {
            "none": dec_none,
            "relevant_verified": dec_rel,
            "irrelevant": dec_irr,
            "irrelevant_only_baseline": dec_irr_only,
            "flipped_constraint": dec_flip,
        },
        "causal_flip_verified": dec_flip["decision_signature"] != dec_rel["decision_signature"],
        "noise_invariance_verified": (
            dec_irr["decision_signature"] == dec_rel["decision_signature"]
            and dec_irr_only["decision_signature"] == dec_none["decision_signature"]
        ),
    }


def _self_verify() -> dict[str, Any]:
    """Run all Iteration 14 proofs in an isolated directory under OMEGA tmpdir (never /tmp)."""
    paths = get_paths()
    ensure_dirs(paths)
    with tempfile.TemporaryDirectory(prefix="omega_pm_verify_", dir=paths.tmpdir) as tmp_str:
        tmp_root = Path(tmp_str)

        # 1. Counterfactual 4-condition test
        cf_report = run_counterfactual_memory_test(tmp_root / "counterfactual")

        # 2. Stale derived-summary invalidation proof
        stale_store = PersonalMemoryStore(omega_home=tmp_root / "stale_proof")
        m1 = stale_store.write_memory(
            memory_type="explicit_constraints",
            title="Initial Principal Floor",
            content="Principal floor is 2,000 GEL.",
            metadata={"principal_floor_gel": 2000},
            provenance={"source_type": "user_explicit", "source_ref": "turn_1", "timestamp": 1798000000.0},
            evidence="Exact quote: keep 2,000 GEL floor",
            now=1798000000.0,
        )
        s1 = stale_store.create_derived_summary(
            title="Financial Guardrail Summary",
            summary_text="User maintains a 2,000 GEL principal floor.",
            source_memory_ids=[m1["id"]],
            provenance={"source_type": "compiler", "source_ref": "summary_job_1", "timestamp": 1798000010.0},
            evidence=f"Derived from {m1['id']}",
            now=1798000010.0,
        )
        assert stale_store.get_derived_summary(s1["summary_id"]) is not None
        sup_res = stale_store.supersede_memory(
            m1["id"],
            {
                "title": "Updated Principal Floor",
                "content": "Principal floor raised to 3,000 GEL.",
                "metadata": {"principal_floor_gel": 3000},
                "provenance": {"source_type": "user_explicit", "source_ref": "turn_2", "timestamp": 1798000020.0},
                "evidence": "Exact quote: raise floor to 3,000 GEL",
            },
            now=1798000020.0,
        )
        assert s1["summary_id"] in sup_res["invalidated_summary_ids"]
        assert stale_store.get_derived_summary(s1["summary_id"]) is None, "Stale summary must NOT be served!"
        assert stale_store.list_derived_summaries() == []
        stale_audit = stale_store.get_derived_summary(s1["summary_id"], include_stale=True)
        assert stale_audit is not None
        assert stale_audit["stale"] is True
        assert stale_audit["invalidated_by"] == sup_res["new_id"]

        # 3. Temporary vs durable scope isolation proof
        iso_store = PersonalMemoryStore(omega_home=tmp_root / "isolation_proof")
        d1 = iso_store.write_memory(
            memory_type="preferences",
            title="Durable Tone Preference",
            content="Always answer directly in plain English.",
            durability="durable",
            provenance={"source_type": "user_explicit", "source_ref": "manual", "timestamp": 1798000000.0},
            evidence="Durable operator manual preference",
            now=1798000000.0,
        )
        t1 = iso_store.write_memory(
            memory_type="project_state",
            title="Single-Task Temp Instruction",
            content="For this task only, format output as CSV.",
            durability="temporary",
            conversation_id="conv_task_A",
            provenance={"source_type": "user_explicit", "source_ref": "conv_task_A", "timestamp": 1798000005.0},
            evidence="Single-task instruction in conv_task_A",
            now=1798000005.0,
        )
        t2 = iso_store.write_memory(
            memory_type="project_state",
            title="Expiring Temp Instruction",
            content="Temporary window active for 30s.",
            durability="temporary",
            conversation_id="conv_task_A",
            expires_at=1798000040.0,
            provenance={"source_type": "user_explicit", "source_ref": "conv_task_A", "timestamp": 1798000010.0},
            evidence="Timed instruction expires_at=1798000040",
            now=1798000010.0,
        )

        ids_task_a = {m["id"] for m in iso_store.query_memories(conversation_id="conv_task_A", now=1798000020.0)}
        ids_task_b = {m["id"] for m in iso_store.query_memories(conversation_id="conv_task_B", now=1798000020.0)}
        ids_default = {m["id"] for m in iso_store.query_memories(now=1798000020.0)}
        ids_task_a_after_exp = {m["id"] for m in iso_store.query_memories(conversation_id="conv_task_A", now=1798000050.0)}

        assert ids_task_a == {d1["id"], t1["id"], t2["id"]}, ids_task_a
        assert ids_task_b == {d1["id"]}, f"Temp instruction leaked into task_B: {ids_task_b}"
        assert ids_default == {d1["id"]}, f"Temp instruction leaked into default query: {ids_default}"
        assert ids_task_a_after_exp == {d1["id"], t1["id"]}, ids_task_a_after_exp

        # 4. Mandatory provenance & evidence gate proof (negative tests)
        gate_rejections: dict[str, str] = {}
        bad_cases = [
            (
                "missing_provenance",
                dict(
                    memory_type="preferences",
                    content="test",
                    provenance={},
                    evidence="ok",
                ),
            ),
            (
                "missing_evidence",
                dict(
                    memory_type="preferences",
                    content="test",
                    provenance={"source_type": "chat", "source_ref": "t1", "timestamp": 1.0},
                    evidence="   ",
                ),
            ),
            (
                "invalid_memory_type",
                dict(
                    memory_type="hallucinated_type",
                    content="test",
                    provenance={"source_type": "chat", "source_ref": "t1", "timestamp": 1.0},
                    evidence="ok",
                ),
            ),
        ]
        for label, kwargs in bad_cases:
            try:
                iso_store.write_memory(**kwargs)
            except ValueError as exc:
                gate_rejections[label] = str(exc)
            else:
                raise AssertionError(f"Expected ValueError for {label}")

        # 5. All 10 memory types accepted + WAL mode verified
        ten_store = PersonalMemoryStore(omega_home=tmp_root / "ten_types")
        for idx, mt in enumerate(MEMORY_TYPES):
            ten_store.write_memory(
                memory_type=mt,
                content=f"Canonical sample for {mt}",
                provenance={"source_type": "self_test", "source_ref": f"type_{idx}", "timestamp": 1798000000.0 + idx},
                evidence=f"receipt:{mt}:{idx}",
            )
        ten_stats = ten_store.stats()
        assert len(ten_stats["by_type"]) == 10, ten_stats

        with sqlite3.connect(str(ten_store.db_path)) as chk_conn:
            journal_mode = str(chk_conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
        assert journal_mode == "wal", f"Expected WAL journal_mode, got {journal_mode!r}"

        return {
            "status": "PASS",
            "schema_version": SCHEMA_VERSION,
            "memory_types_count": len(MEMORY_TYPES),
            "sqlite_journal_mode": journal_mode,
            "counterfactual_test": {
                "passed": cf_report["passed"],
                "causal_flip_verified": cf_report["causal_flip_verified"],
                "noise_invariance_verified": cf_report["noise_invariance_verified"],
                "verdicts": {k: v["verdict"] for k, v in cf_report["conditions"].items()},
                "signatures": {k: v["decision_signature"] for k, v in cf_report["conditions"].items()},
            },
            "stale_invalidation_proof": {
                "summary_id": s1["summary_id"],
                "old_memory_id": m1["id"],
                "new_memory_id": sup_res["new_id"],
                "served_when_stale": stale_store.get_derived_summary(s1["summary_id"]),
                "audit_stale": stale_audit["stale"],
                "audit_invalidated_by": stale_audit["invalidated_by"],
            },
            "temporary_vs_durable_proof": {
                "task_a_count": len(ids_task_a),
                "task_b_count": len(ids_task_b),
                "default_query_count": len(ids_default),
                "task_a_after_expiry_count": len(ids_task_a_after_exp),
            },
            "gate_rejections": gate_rejections,
        }


if __name__ == "__main__":
    receipt = _self_verify()
    print(json.dumps(receipt, indent=2, sort_keys=True))
