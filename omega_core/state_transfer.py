"""State-Transfer Auditing (arXiv:2611.23346).

Hash-chained audit records at state-transfer boundaries:
- context ↔ session history
- session ↔ persistent memory
- memory ↔ external tools / environment
- workspace rollback ↔ inference-server KV / cache state

Each record: transfer-id, from, to, content_hash, deterministic_ok, timestamp, prev_hash.
Chain is tamper-evident — any modification breaks hash verification.
$0.00, pure stdlib, deterministic.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class TransferRecord:
    transfer_id: str
    from_store: str
    to_store: str
    content_hash: str
    content_summary: str
    deterministic_ok: bool
    timestamp: int
    prev_hash: str
    semantic_ok: bool | None = None
    semantic_reason: str = ""
    capability_token_valid: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_line(self) -> str:
        return json.dumps(self.to_dict(), separators=(",", ":"), ensure_ascii=False)


class StateTransferAudit:
    """Hash-chained audit log for state-transfer boundaries.

    Stores records in a SQLite table with a hash chain for tamper evidence.
    Each record's hash includes the previous record's hash, so modifying
    any historical record breaks the chain.
    """

    def __init__(self, paths):
        from . import ensure_dirs
        self.paths = paths
        ensure_dirs(paths)
        self._init_table()
        self._chain_head = self._load_chain_head()

    def _connect(self):
        conn = sqlite3.connect(self.paths.missions_db, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_table(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS state_transfer_audit (
                    transfer_id TEXT PRIMARY KEY,
                    from_store TEXT NOT NULL,
                    to_store TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    content_summary TEXT NOT NULL,
                    deterministic_ok INTEGER NOT NULL,
                    timestamp INTEGER NOT NULL,
                    prev_hash TEXT NOT NULL,
                    semantic_ok INTEGER,
                    semantic_reason TEXT DEFAULT '',
                    capability_token_valid INTEGER DEFAULT 1,
                    record_hash TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_timestamp "
                "ON state_transfer_audit(timestamp);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_from_to "
                "ON state_transfer_audit(from_store, to_store);"
            )
            conn.commit()
        finally:
            conn.close()

    def _load_chain_head(self) -> str:
        """Load the hash of the most recent record, or genesis hash if empty."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT record_hash FROM state_transfer_audit ORDER BY timestamp DESC LIMIT 1"
            ).fetchone()
            if row:
                return row["record_hash"]
            # Genesis hash
            return hashlib.sha256(b"OMEGA_STATE_TRANSFER_GENESIS").hexdigest()
        finally:
            conn.close()

    def _compute_record_hash(self, prev_hash: str, record: TransferRecord) -> str:
        """Compute the hash of a record including the previous hash (chain link)."""
        payload = {
            "transfer_id": record.transfer_id,
            "from_store": record.from_store,
            "to_store": record.to_store,
            "content_hash": record.content_hash,
            "content_summary": record.content_summary,
            "deterministic_ok": record.deterministic_ok,
            "timestamp": record.timestamp,
            "prev_hash": prev_hash,
        }
        if record.semantic_ok is not None:
            payload["semantic_ok"] = record.semantic_ok
            payload["semantic_reason"] = record.semantic_reason
        payload["capability_token_valid"] = record.capability_token_valid
        blob = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def record_transfer(
        self,
        *,
        from_store: str,
        to_store: str,
        content: str | bytes | None,
        deterministic_ok: bool = True,
        semantic_ok: bool | None = None,
        semantic_reason: str = "",
        capability_token_valid: bool = True,
        content_summary: str | None = None,
    ) -> TransferRecord:
        """Emit a hash-chained audit record for a state transfer.

        Args:
            from_store: Source store name (e.g., "context", "session", "memory")
            to_store: Destination store name (e.g., "vault", "kv_cache", "filesystem")
            content: The content being transferred (hashed for integrity)
            deterministic_ok: Whether deterministic checks passed
            semantic_ok: Optional model-based semantic check result
            semantic_reason: Reason for semantic check result
            capability_token_valid: Whether capability token was valid
            content_summary: Human-readable summary (defaults to first 200 chars of content)

        Returns:
            The created TransferRecord
        """
        if content is None:
            content_hash = hashlib.sha256(b"").hexdigest()
            summary = content_summary or "(empty)"
        elif isinstance(content, bytes):
            content_hash = hashlib.sha256(content).hexdigest()
            summary = content_summary or content[:200].decode("utf-8", errors="replace")
        else:
            content_bytes = content.encode("utf-8")
            content_hash = hashlib.sha256(content_bytes).hexdigest()
            summary = content_summary or content[:200]

        transfer_id = f"XFER-{int(time.time() * 1000)}-{hashlib.sha256(content_hash.encode()).hexdigest()[:8]}"
        timestamp = int(time.time())
        prev_hash = self._chain_head

        record = TransferRecord(
            transfer_id=transfer_id,
            from_store=from_store,
            to_store=to_store,
            content_hash=content_hash,
            content_summary=summary,
            deterministic_ok=deterministic_ok,
            timestamp=timestamp,
            prev_hash=prev_hash,
            semantic_ok=semantic_ok,
            semantic_reason=semantic_reason,
            capability_token_valid=capability_token_valid,
        )
        record_hash = self._compute_record_hash(prev_hash, record)

        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO state_transfer_audit
                (transfer_id, from_store, to_store, content_hash, content_summary,
                 deterministic_ok, timestamp, prev_hash, semantic_ok, semantic_reason,
                 capability_token_valid, record_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.transfer_id,
                    record.from_store,
                    record.to_store,
                    record.content_hash,
                    record.content_summary,
                    int(record.deterministic_ok),
                    record.timestamp,
                    record.prev_hash,
                    int(record.semantic_ok) if record.semantic_ok is not None else None,
                    record.semantic_reason,
                    int(record.capability_token_valid),
                    record_hash,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        self._chain_head = record_hash
        return record

    def verify_chain(self) -> dict[str, Any]:
        """Verify the integrity of the entire hash chain.

        Returns:
            dict with ok (bool), checked (count), head_hash, broken_at (if any)
        """
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM state_transfer_audit ORDER BY timestamp ASC, rowid ASC"
            ).fetchall()
        finally:
            conn.close()

        if not rows:
            return {"ok": True, "checked": 0, "head_hash": self._chain_head, "broken_at": None}

        expected_prev = hashlib.sha256(b"OMEGA_STATE_TRANSFER_GENESIS").hexdigest()
        checked = 0

        for row in rows:
            # Reconstruct record
            record = TransferRecord(
                transfer_id=row["transfer_id"],
                from_store=row["from_store"],
                to_store=row["to_store"],
                content_hash=row["content_hash"],
                content_summary=row["content_summary"],
                deterministic_ok=bool(row["deterministic_ok"]),
                timestamp=row["timestamp"],
                prev_hash=row["prev_hash"],
                semantic_ok=bool(row["semantic_ok"]) if row["semantic_ok"] is not None else None,
                semantic_reason=row["semantic_reason"] or "",
                capability_token_valid=bool(row["capability_token_valid"]),
            )
            # Verify chain link
            if record.prev_hash != expected_prev:
                return {
                    "ok": False,
                    "checked": checked,
                    "head_hash": row["record_hash"],
                    "broken_at": record.transfer_id,
                    "reason": f"Chain broken at {record.transfer_id}: "
                    f"expected prev_hash {expected_prev[:16]}... got {record.prev_hash[:16]}...",
                }
            # Verify record hash
            computed = self._compute_record_hash(record.prev_hash, record)
            if computed != row["record_hash"]:
                return {
                    "ok": False,
                    "checked": checked,
                    "head_hash": row["record_hash"],
                    "broken_at": record.transfer_id,
                    "reason": f"Record hash mismatch at {record.transfer_id}",
                }
            expected_prev = row["record_hash"]
            checked += 1

        return {
            "ok": True,
            "checked": checked,
            "head_hash": expected_prev,
            "broken_at": None,
        }

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        """List the most recent audit records."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM state_transfer_audit ORDER BY timestamp DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_stats(self) -> dict[str, Any]:
        """Get audit statistics."""
        conn = self._connect()
        try:
            total = conn.execute("SELECT COUNT(*) AS c FROM state_transfer_audit").fetchone()["c"]
            failed_det = conn.execute(
                "SELECT COUNT(*) AS c FROM state_transfer_audit WHERE deterministic_ok = 0"
            ).fetchone()["c"]
            invalid_token = conn.execute(
                "SELECT COUNT(*) AS c FROM state_transfer_audit WHERE capability_token_valid = 0"
            ).fetchone()["c"]
            chain = self.verify_chain()
            return {
                "total_records": total,
                "deterministic_failures": failed_det,
                "invalid_capability_tokens": invalid_token,
                "chain_ok": chain["ok"],
                "chain_checked": chain["checked"],
                "head_hash": chain["head_hash"],
            }
        finally:
            conn.close()


# Convenience: default audit instance for the current paths
_default_audit: StateTransferAudit | None = None


def get_default_audit(paths=None) -> StateTransferAudit:
    """Get or create the default state-transfer audit instance."""
    global _default_audit
    if _default_audit is None or (paths is not None and _default_audit.paths is not paths):
        from . import get_paths
        p = paths or get_paths()
        _default_audit = StateTransferAudit(p)
    return _default_audit
