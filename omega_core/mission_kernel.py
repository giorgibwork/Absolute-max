#!/usr/bin/env python3
"""OMEGA APEX Phase II (Iteration 13) — Genuine Long-Running Autonomy MissionKernel.

Pure-stdlib, SQLite WAL-backed durable mission state machine and scheduler:
- Canonical state machine (DRAFT -> ACTIVE -> VERIFIED -> COMPLETED, plus
  BLOCKED, WAITING_APPROVAL, FAILED, CANCELLED, RECONCILING) with strict
  legal-transition enforcement.
- Six strictly separate status flags (never conflated): execution_finished,
  objective_satisfied, evidence_verified, candidate_improved, approval_granted,
  installation_completed.
- Immutable original_request guarded by both SQLite BEFORE UPDATE trigger and
  Python code guards.
- Revisioned contracts (contract_rev, contract_json, contract_hash) rejecting
  stale approvals tied to superseded contract hashes.
- Dependency DAG task scheduler with cycle detection.
- Durable worker claims with expiring leases, monotonic attempt_id + fencing_token,
  stale-worker rejection, atomic stage commits, cryptographic SHA-256 stage
  receipts, safe cancellation, and uncertain-effect RECONCILING recovery.
- Single-scheduler Exocortex JSON queue projection & idempotent legacy import.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

# Canonical mission states
STATE_DRAFT = "DRAFT"
STATE_ACTIVE = "ACTIVE"
STATE_BLOCKED = "BLOCKED"
STATE_WAITING_APPROVAL = "WAITING_APPROVAL"
STATE_FAILED = "FAILED"
STATE_CANCELLED = "CANCELLED"
STATE_VERIFIED = "VERIFIED"
STATE_COMPLETED = "COMPLETED"
STATE_RECONCILING = "RECONCILING"

VALID_STATES: tuple[str, ...] = (
    STATE_DRAFT,
    STATE_ACTIVE,
    STATE_BLOCKED,
    STATE_WAITING_APPROVAL,
    STATE_FAILED,
    STATE_CANCELLED,
    STATE_VERIFIED,
    STATE_COMPLETED,
    STATE_RECONCILING,
)

TERMINAL_STATES: frozenset[str] = frozenset({
    STATE_FAILED,
    STATE_CANCELLED,
    STATE_COMPLETED,
})

LEGAL_TRANSITIONS: dict[str, frozenset[str]] = {
    STATE_DRAFT: frozenset({STATE_ACTIVE, STATE_CANCELLED}),
    STATE_ACTIVE: frozenset({
        STATE_BLOCKED,
        STATE_WAITING_APPROVAL,
        STATE_FAILED,
        STATE_CANCELLED,
        STATE_VERIFIED,
        STATE_RECONCILING,
    }),
    STATE_BLOCKED: frozenset({
        STATE_ACTIVE,
        STATE_WAITING_APPROVAL,
        STATE_FAILED,
        STATE_CANCELLED,
    }),
    STATE_WAITING_APPROVAL: frozenset({
        STATE_ACTIVE,
        STATE_BLOCKED,
        STATE_FAILED,
        STATE_CANCELLED,
        STATE_RECONCILING,
    }),
    STATE_RECONCILING: frozenset({
        STATE_ACTIVE,
        STATE_BLOCKED,
        STATE_VERIFIED,
        STATE_FAILED,
        STATE_CANCELLED,
    }),
    STATE_VERIFIED: frozenset({
        STATE_COMPLETED,
        STATE_ACTIVE,
        STATE_FAILED,
        STATE_CANCELLED,
    }),
    STATE_FAILED: frozenset(),
    STATE_CANCELLED: frozenset(),
    STATE_COMPLETED: frozenset(),
}

STATUS_FLAGS: tuple[str, ...] = (
    "execution_finished",
    "objective_satisfied",
    "evidence_verified",
    "candidate_improved",
    "approval_granted",
    "installation_completed",
)

VALID_TASK_STATES: tuple[str, ...] = (
    "PENDING",
    "RUNNING",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
)

# Exocortex queue projection schema compatibility (exocortex/mission_queue.py)
EXOCORTEX_VALID_STATUS: tuple[str, ...] = (
    "queued",
    "in_progress",
    "delivered",
    "escalated",
    "rejected",
)


class IllegalTransitionError(ValueError):
    """Raised on illegal mission state machine transitions."""


class StaleFencingTokenError(ValueError):
    """Raised when a worker commits or renews with a stale fencing token."""


class StaleApprovalError(ValueError):
    """Raised when an approval references an outdated contract hash."""


class ImmutableFieldError(ValueError):
    """Raised on attempts to mutate original_request."""


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _compute_contract_hash(contract: dict[str, Any]) -> str:
    return _sha256_text(_canonical_json(contract))


def _resolve_db_path(
    db_path: str | Path | None = None,
    omega_home: str | Path | None = None,
) -> Path:
    """Resolve SQLite DB path to OMEGA_HOME/state/mission_kernel.db (never /tmp by default)."""
    if db_path is not None:
        p = Path(os.path.abspath(os.path.expanduser(str(db_path))))
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    base = omega_home or os.environ.get("OMEGA_HOME")
    root = Path(os.path.abspath(os.path.expanduser(str(base)))) if base else Path.home() / ".antigem" / "omega"
    state_dir = root / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir / "mission_kernel.db"


def _atomic_write_json(path: str | Path, payload: Any) -> None:
    target = Path(os.path.abspath(os.path.expanduser(str(path))))
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".tmp-mk-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS missions (
    mission_id TEXT PRIMARY KEY,
    legacy_id TEXT UNIQUE,
    original_request TEXT NOT NULL,
    objective TEXT NOT NULL,
    domain TEXT NOT NULL DEFAULT 'general',
    tier INTEGER NOT NULL DEFAULT 0,
    budget_minutes INTEGER NOT NULL DEFAULT 60,
    deadline TEXT,
    source TEXT NOT NULL DEFAULT 'mission_kernel',
    priority INTEGER NOT NULL DEFAULT 5,
    state TEXT NOT NULL DEFAULT 'DRAFT',
    attempt_id INTEGER NOT NULL DEFAULT 0,
    fencing_token INTEGER NOT NULL DEFAULT 0,
    lease_owner TEXT NOT NULL DEFAULT '',
    lease_expires_at REAL NOT NULL DEFAULT 0.0,
    contract_rev INTEGER NOT NULL DEFAULT 1,
    contract_json TEXT NOT NULL DEFAULT '{}',
    contract_hash TEXT NOT NULL,
    effect_initiated INTEGER NOT NULL DEFAULT 0 CHECK (effect_initiated IN (0, 1)),
    pending_effect_key TEXT NOT NULL DEFAULT '',
    pending_effect_json TEXT NOT NULL DEFAULT '{}',
    effect_initiated_at REAL NOT NULL DEFAULT 0.0,
    execution_finished INTEGER NOT NULL DEFAULT 0 CHECK (execution_finished IN (0, 1)),
    objective_satisfied INTEGER NOT NULL DEFAULT 0 CHECK (objective_satisfied IN (0, 1)),
    evidence_verified INTEGER NOT NULL DEFAULT 0 CHECK (evidence_verified IN (0, 1)),
    candidate_improved INTEGER NOT NULL DEFAULT 0 CHECK (candidate_improved IN (0, 1)),
    approval_granted INTEGER NOT NULL DEFAULT 0 CHECK (approval_granted IN (0, 1)),
    installation_completed INTEGER NOT NULL DEFAULT 0 CHECK (installation_completed IN (0, 1)),
    cancel_reason TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TRIGGER IF NOT EXISTS trg_missions_immutable_original_request
BEFORE UPDATE ON missions
FOR EACH ROW
WHEN NEW.original_request != OLD.original_request
BEGIN
    SELECT RAISE(ABORT, 'original_request is immutable');
END;

CREATE TABLE IF NOT EXISTS contract_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    contract_rev INTEGER NOT NULL,
    contract_json TEXT NOT NULL,
    contract_hash TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE(mission_id, contract_rev)
);

CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT NOT NULL,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    depends_on_json TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL DEFAULT 'PENDING',
    priority INTEGER NOT NULL DEFAULT 5,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (mission_id, task_id)
);

CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    contract_rev INTEGER NOT NULL,
    contract_hash TEXT NOT NULL,
    action_class TEXT NOT NULL DEFAULT 'EXECUTION',
    summary TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'PENDING',
    operator_note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    resolved_at REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS stage_receipts (
    receipt_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    attempt_id INTEGER NOT NULL,
    fencing_token INTEGER NOT NULL,
    worker_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    artifact_path TEXT NOT NULL DEFAULT '',
    artifact_sha256 TEXT NOT NULL,
    ts REAL NOT NULL,
    receipt_json TEXT NOT NULL,
    receipt_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mission_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    ts REAL NOT NULL,
    prev_hash TEXT NOT NULL,
    event_hash TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_missions_state_lease ON missions(state, lease_owner, lease_expires_at);
CREATE INDEX IF NOT EXISTS idx_tasks_mission_state ON tasks(mission_id, state);
CREATE INDEX IF NOT EXISTS idx_receipts_mission ON stage_receipts(mission_id, ts);
CREATE INDEX IF NOT EXISTS idx_approvals_mission ON approvals(mission_id, status);
"""


class MissionKernel:
    """Durable, SQLite WAL-backed MissionKernel for OMEGA long-running autonomy."""

    def __init__(
        self,
        omega_home: str | Path | None = None,
        *,
        db_path: str | Path | None = None,
    ) -> None:
        if omega_home is not None and hasattr(omega_home, "state_dir") and db_path is None:
            state_dir = Path(str(omega_home.state_dir))
            state_dir.mkdir(parents=True, exist_ok=True)
            self.db_path = state_dir / "mission_kernel.db"
        else:
            self.db_path = _resolve_db_path(db_path=db_path, omega_home=omega_home)
        self._init_schema()

    @contextlib.contextmanager
    def _connect(self, *, immediate: bool = False):
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            conn.execute("PRAGMA foreign_keys=ON;")
            if immediate:
                conn.execute("BEGIN IMMEDIATE;")
            else:
                conn.execute("BEGIN;")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT;")
        except BaseException:
            if conn.in_transaction:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect(immediate=True) as conn:
            conn.executescript(_SCHEMA_SQL)

    def _append_event(
        self,
        conn: sqlite3.Connection,
        mission_id: str,
        event_type: str,
        payload: dict[str, Any],
        *,
        ts: float | None = None,
    ) -> int:
        row = conn.execute("SELECT event_hash FROM mission_events ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = row["event_hash"] if row else ("0" * 64)
        now = float(time.time() if ts is None else ts)
        payload_str = _canonical_json(payload)
        event_hash = _sha256_text(f"{prev_hash}|{mission_id}|{event_type}|{now:.6f}|{payload_str}")
        cur = conn.execute(
            """
            INSERT INTO mission_events (mission_id, event_type, payload_json, ts, prev_hash, event_hash)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (mission_id, event_type, payload_str, now, prev_hash, event_hash),
        )
        return int(cur.lastrowid)

    def _hydrate_mission(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        mid = row["mission_id"]
        tasks = [
            {
                "task_id": r["task_id"],
                "mission_id": r["mission_id"],
                "title": r["title"],
                "depends_on": json.loads(r["depends_on_json"]),
                "state": r["state"],
                "priority": int(r["priority"]),
                "metadata": json.loads(r["metadata_json"]),
                "result": json.loads(r["result_json"]),
                "created_at": float(r["created_at"]),
                "updated_at": float(r["updated_at"]),
            }
            for r in conn.execute(
                "SELECT * FROM tasks WHERE mission_id = ? ORDER BY priority DESC, created_at ASC, rowid ASC",
                (mid,),
            ).fetchall()
        ]
        approvals = [
            {
                "approval_id": r["approval_id"],
                "mission_id": r["mission_id"],
                "contract_rev": int(r["contract_rev"]),
                "contract_hash": r["contract_hash"],
                "action_class": r["action_class"],
                "summary": r["summary"],
                "payload": json.loads(r["payload_json"]),
                "status": r["status"],
                "operator_note": r["operator_note"],
                "created_at": float(r["created_at"]),
                "resolved_at": float(r["resolved_at"]),
            }
            for r in conn.execute(
                "SELECT * FROM approvals WHERE mission_id = ? ORDER BY created_at DESC, rowid DESC",
                (mid,),
            ).fetchall()
        ]
        receipts = [
            {
                "receipt_id": r["receipt_id"],
                "mission_id": r["mission_id"],
                "attempt_id": int(r["attempt_id"]),
                "fencing_token": int(r["fencing_token"]),
                "worker_id": r["worker_id"],
                "stage": r["stage"],
                "artifact_path": r["artifact_path"],
                "artifact_sha256": r["artifact_sha256"],
                "ts": float(r["ts"]),
                "receipt": json.loads(r["receipt_json"]),
                "receipt_hash": r["receipt_hash"],
            }
            for r in conn.execute(
                "SELECT * FROM stage_receipts WHERE mission_id = ? ORDER BY ts ASC, rowid ASC",
                (mid,),
            ).fetchall()
        ]
        flags = {flag: bool(row[flag]) for flag in STATUS_FLAGS}
        return {
            "mission_id": mid,
            "legacy_id": row["legacy_id"],
            "original_request": row["original_request"],
            "objective": row["objective"],
            "domain": row["domain"],
            "tier": int(row["tier"]),
            "budget_minutes": int(row["budget_minutes"]),
            "deadline": row["deadline"],
            "source": row["source"],
            "priority": int(row["priority"]),
            "state": row["state"],
            "attempt_id": int(row["attempt_id"]),
            "fencing_token": int(row["fencing_token"]),
            "lease_owner": row["lease_owner"],
            "lease_expires_at": float(row["lease_expires_at"]),
            "contract_rev": int(row["contract_rev"]),
            "contract": json.loads(row["contract_json"]),
            "contract_hash": row["contract_hash"],
            "effect_initiated": bool(row["effect_initiated"]),
            "pending_effect_key": row["pending_effect_key"],
            "pending_effect": json.loads(row["pending_effect_json"]),
            "effect_initiated_at": float(row["effect_initiated_at"]),
            "flags": flags,
            **flags,
            "cancel_reason": row["cancel_reason"],
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
            "tasks": tasks,
            "approvals": approvals,
            "stage_receipts": receipts,
        }

    # --- Creation & Retrieval ---

    def create_mission(
        self,
        original_request: str,
        *,
        objective: str | None = None,
        contract: dict[str, Any] | None = None,
        domain: str = "general",
        tier: int = 0,
        budget_minutes: int = 60,
        deadline: str | None = None,
        source: str = "mission_kernel",
        priority: int = 5,
        initial_state: str = STATE_DRAFT,
        mission_id: str | None = None,
        legacy_id: str | None = None,
    ) -> dict[str, Any]:
        req = str(original_request or "").strip()
        if not req:
            raise ValueError("original_request cannot be empty")
        if initial_state not in (STATE_DRAFT, STATE_ACTIVE):
            raise ValueError(f"initial_state must be DRAFT or ACTIVE, got {initial_state!r}")

        mid = mission_id or f"M-{int(time.time())}-{uuid.uuid4().hex[:8]}"
        obj = (objective or req).strip()
        contract_obj = dict(contract) if contract is not None else {
            "original_request": req,
            "objective": obj,
            "domain": domain,
            "tier": int(tier),
            "budget_minutes": int(budget_minutes),
        }
        contract_str = _canonical_json(contract_obj)
        contract_hash = _sha256_text(contract_str)
        now = float(time.time())

        with self._connect(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO missions (
                    mission_id, legacy_id, original_request, objective, domain, tier,
                    budget_minutes, deadline, source, priority, state,
                    contract_rev, contract_json, contract_hash, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                """,
                (
                    mid,
                    legacy_id,
                    req,
                    obj,
                    domain,
                    int(tier),
                    int(budget_minutes),
                    deadline,
                    source,
                    int(priority),
                    initial_state,
                    contract_str,
                    contract_hash,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO contract_revisions (mission_id, contract_rev, contract_json, contract_hash, created_at)
                VALUES (?, 1, ?, ?, ?)
                """,
                (mid, contract_str, contract_hash, now),
            )
            self._append_event(
                conn,
                mid,
                "MISSION_CREATED",
                {"state": initial_state, "contract_rev": 1, "contract_hash": contract_hash},
                ts=now,
            )
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mid,)).fetchone()
            return self._hydrate_mission(conn, row)

    def get_mission(self, mission_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not row:
                raise KeyError(f"Mission not found: {mission_id}")
            return self._hydrate_mission(conn, row)

    def list_missions(self, state: str | None = None) -> list[dict[str, Any]]:
        if state is not None and state not in VALID_STATES:
            raise ValueError(f"Invalid state: {state!r}")
        with self._connect() as conn:
            if state is not None:
                rows = conn.execute(
                    "SELECT * FROM missions WHERE state = ? ORDER BY priority DESC, created_at ASC, rowid ASC",
                    (state,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM missions ORDER BY priority DESC, created_at ASC, rowid ASC"
                ).fetchall()
            return [self._hydrate_mission(conn, r) for r in rows]

    # --- Immutable Request Guard ---

    def update_mission(self, mission_id: str, **updates: Any) -> dict[str, Any]:
        """Update permitted metadata fields; strictly forbids mutating original_request."""
        if "original_request" in updates:
            raise ImmutableFieldError("original_request is immutable and cannot be modified")
        allowed = {"objective", "domain", "tier", "budget_minutes", "deadline", "priority"}
        unknown = set(updates) - allowed
        if unknown:
            raise ValueError(f"Unsupported or protected fields for update_mission: {sorted(unknown)}")
        if not updates:
            return self.get_mission(mission_id)

        now = float(time.time())
        set_clauses = [f"{k} = ?" for k in updates] + ["updated_at = ?"]
        params = list(updates.values()) + [now, mission_id]
        with self._connect(immediate=True) as conn:
            cur = conn.execute(
                f"UPDATE missions SET {', '.join(set_clauses)} WHERE mission_id = ?",
                params,
            )
            if cur.rowcount == 0:
                raise KeyError(f"Mission not found: {mission_id}")
            self._append_event(conn, mission_id, "MISSION_UPDATED", {"fields": sorted(updates)}, ts=now)
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            return self._hydrate_mission(conn, row)

    # --- Canonical State Machine & 6 Independent Status Flags ---

    def transition_state(
        self,
        mission_id: str,
        target_state: str,
        *,
        reason: str = "",
        evidence_verified: bool | None = None,
    ) -> dict[str, Any]:
        if target_state not in VALID_STATES:
            raise IllegalTransitionError(f"Unknown mission state: {target_state!r}")
        now = float(time.time())
        with self._connect(immediate=True) as conn:
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not row:
                raise KeyError(f"Mission not found: {mission_id}")
            current = row["state"]
            if target_state not in LEGAL_TRANSITIONS.get(current, frozenset()):
                raise IllegalTransitionError(
                    f"Illegal mission transition: {current} -> {target_state}"
                )
            if target_state == STATE_VERIFIED:
                ev = bool(row["evidence_verified"]) if evidence_verified is None else bool(evidence_verified)
                if not ev:
                    raise IllegalTransitionError(
                        "Cannot transition to VERIFIED without evidence_verified=True"
                    )
            if target_state == STATE_COMPLETED and not bool(row["evidence_verified"]):
                raise IllegalTransitionError(
                    "Cannot transition to COMPLETED without evidence_verified=True"
                )

            extra_sql = ""
            params: list[Any] = [target_state, now]
            if evidence_verified is not None:
                extra_sql += ", evidence_verified = ?"
                params.append(1 if evidence_verified else 0)
            if target_state in TERMINAL_STATES:
                extra_sql += ", lease_owner = '', lease_expires_at = 0.0"
            if target_state == STATE_CANCELLED:
                extra_sql += ", cancel_reason = ?, fencing_token = fencing_token + 1"
                params.append(reason)
            params.append(mission_id)

            conn.execute(
                f"UPDATE missions SET state = ?, updated_at = ?{extra_sql} WHERE mission_id = ?",
                params,
            )
            self._append_event(
                conn,
                mission_id,
                "STATE_TRANSITION",
                {"from": current, "to": target_state, "reason": reason},
                ts=now,
            )
            updated = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            return self._hydrate_mission(conn, updated)

    def set_status_flags(self, mission_id: str, **flags: bool) -> dict[str, Any]:
        """Set one or more of the 6 strictly independent status flags without conflating them."""
        bad = set(flags) - set(STATUS_FLAGS)
        if bad:
            raise ValueError(f"Unknown status flag(s): {sorted(bad)}")
        if not flags:
            return self.get_mission(mission_id)

        now = float(time.time())
        clauses = [f"{k} = ?" for k in flags] + ["updated_at = ?"]
        vals = [1 if bool(v) else 0 for v in flags.values()] + [now, mission_id]
        with self._connect(immediate=True) as conn:
            cur = conn.execute(
                f"UPDATE missions SET {', '.join(clauses)} WHERE mission_id = ?",
                vals,
            )
            if cur.rowcount == 0:
                raise KeyError(f"Mission not found: {mission_id}")
            self._append_event(
                conn,
                mission_id,
                "STATUS_FLAGS_UPDATED",
                {k: bool(v) for k, v in flags.items()},
                ts=now,
            )
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            return self._hydrate_mission(conn, row)

    def cancel_mission(self, mission_id: str, reason: str = "cancelled") -> dict[str, Any]:
        """Safely cancel a mission and bump fencing_token so no active worker can commit."""
        return self.transition_state(mission_id, STATE_CANCELLED, reason=reason)

    # --- Revisioned Contracts & Approval Binding ---

    def revise_contract(self, mission_id: str, new_contract: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(new_contract, dict) or not new_contract:
            raise ValueError("new_contract must be a non-empty dict")
        contract_str = _canonical_json(new_contract)
        contract_hash = _sha256_text(contract_str)
        now = float(time.time())

        with self._connect(immediate=True) as conn:
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not row:
                raise KeyError(f"Mission not found: {mission_id}")
            if row["state"] in TERMINAL_STATES:
                raise IllegalTransitionError(f"Cannot revise contract in terminal state {row['state']}")
            if "original_request" in new_contract and str(new_contract["original_request"]).strip() != row["original_request"]:
                raise ImmutableFieldError("Cannot alter original_request inside contract")

            new_rev = int(row["contract_rev"]) + 1
            conn.execute(
                """
                UPDATE missions
                SET contract_rev = ?, contract_json = ?, contract_hash = ?,
                    approval_granted = 0, updated_at = ?
                WHERE mission_id = ?
                """,
                (new_rev, contract_str, contract_hash, now, mission_id),
            )
            conn.execute(
                """
                INSERT INTO contract_revisions (mission_id, contract_rev, contract_json, contract_hash, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (mission_id, new_rev, contract_str, contract_hash, now),
            )
            conn.execute(
                """
                UPDATE approvals
                SET status = 'SUPERSEDED', resolved_at = ?
                WHERE mission_id = ? AND status = 'PENDING' AND contract_hash != ?
                """,
                (now, mission_id, contract_hash),
            )
            self._append_event(
                conn,
                mission_id,
                "CONTRACT_REVISED",
                {"contract_rev": new_rev, "contract_hash": contract_hash},
                ts=now,
            )
            updated = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            return self._hydrate_mission(conn, updated)

    def request_approval(
        self,
        mission_id: str,
        *,
        action_class: str = "EXECUTION",
        summary: str = "",
        payload: dict[str, Any] | None = None,
        transition_to_waiting: bool = True,
    ) -> dict[str, Any]:
        now = float(time.time())
        aid = f"APR-{uuid.uuid4().hex[:10]}"
        with self._connect(immediate=True) as conn:
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not row:
                raise KeyError(f"Mission not found: {mission_id}")
            if row["state"] in TERMINAL_STATES:
                raise IllegalTransitionError(f"Cannot request approval in terminal state {row['state']}")

            if transition_to_waiting and row["state"] != STATE_WAITING_APPROVAL:
                if STATE_WAITING_APPROVAL not in LEGAL_TRANSITIONS.get(row["state"], frozenset()):
                    raise IllegalTransitionError(
                        f"Illegal transition {row['state']} -> {STATE_WAITING_APPROVAL}"
                    )
                conn.execute(
                    "UPDATE missions SET state = ?, approval_granted = 0, updated_at = ? WHERE mission_id = ?",
                    (STATE_WAITING_APPROVAL, now, mission_id),
                )

            conn.execute(
                """
                INSERT INTO approvals (
                    approval_id, mission_id, contract_rev, contract_hash,
                    action_class, summary, payload_json, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)
                """,
                (
                    aid,
                    mission_id,
                    int(row["contract_rev"]),
                    row["contract_hash"],
                    action_class,
                    summary,
                    _canonical_json(payload or {}),
                    now,
                ),
            )
            self._append_event(
                conn,
                mission_id,
                "APPROVAL_REQUESTED",
                {
                    "approval_id": aid,
                    "contract_rev": int(row["contract_rev"]),
                    "contract_hash": row["contract_hash"],
                    "action_class": action_class,
                },
                ts=now,
            )
            apr = conn.execute("SELECT * FROM approvals WHERE approval_id = ?", (aid,)).fetchone()
            return {
                "approval_id": apr["approval_id"],
                "mission_id": apr["mission_id"],
                "contract_rev": int(apr["contract_rev"]),
                "contract_hash": apr["contract_hash"],
                "action_class": apr["action_class"],
                "summary": apr["summary"],
                "status": apr["status"],
                "created_at": float(apr["created_at"]),
            }

    def grant_approval(
        self,
        mission_id: str,
        *,
        approval_id: str | None = None,
        contract_hash: str | None = None,
        decision: str = "APPROVED",
        note: str = "",
        resume_active: bool = True,
    ) -> dict[str, Any]:
        dec = decision.upper().strip()
        if dec not in ("APPROVED", "REJECTED"):
            raise ValueError(f"decision must be APPROVED or REJECTED, got {decision!r}")

        now = float(time.time())
        with self._connect(immediate=True) as conn:
            m_row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not m_row:
                raise KeyError(f"Mission not found: {mission_id}")
            if m_row["state"] in TERMINAL_STATES:
                raise IllegalTransitionError(f"Cannot resolve approval in terminal state {m_row['state']}")

            current_hash = m_row["contract_hash"]
            if contract_hash is not None and contract_hash != current_hash:
                raise StaleApprovalError(
                    f"Stale approval rejected: provided contract_hash={contract_hash[:12]} "
                    f"!= current contract_hash={current_hash[:12]}"
                )

            if approval_id is not None:
                a_row = conn.execute(
                    "SELECT * FROM approvals WHERE approval_id = ? AND mission_id = ?",
                    (approval_id, mission_id),
                ).fetchone()
                if not a_row:
                    raise KeyError(f"Approval not found: {approval_id}")
                if a_row["contract_hash"] != current_hash or a_row["status"] == "SUPERSEDED":
                    raise StaleApprovalError(
                        f"Stale approval {approval_id} rejected: references contract_hash="
                        f"{a_row['contract_hash'][:12]} != current {current_hash[:12]}"
                    )
                if a_row["status"] != "PENDING":
                    raise ValueError(f"Approval {approval_id} is already {a_row['status']}")
                target_aid = approval_id
            else:
                a_row = conn.execute(
                    """
                    SELECT * FROM approvals
                    WHERE mission_id = ? AND status = 'PENDING' AND contract_hash = ?
                    ORDER BY created_at DESC, rowid DESC LIMIT 1
                    """,
                    (mission_id, current_hash),
                ).fetchone()
                if not a_row:
                    raise StaleApprovalError(
                        f"No pending approval matching current contract_hash={current_hash[:12]}"
                    )
                target_aid = a_row["approval_id"]

            conn.execute(
                "UPDATE approvals SET status = ?, operator_note = ?, resolved_at = ? WHERE approval_id = ?",
                (dec, note, now, target_aid),
            )
            if dec == "APPROVED":
                new_state = STATE_ACTIVE if (resume_active and m_row["state"] == STATE_WAITING_APPROVAL) else m_row["state"]
                conn.execute(
                    "UPDATE missions SET approval_granted = 1, state = ?, updated_at = ? WHERE mission_id = ?",
                    (new_state, now, mission_id),
                )
            else:
                conn.execute(
                    "UPDATE missions SET approval_granted = 0, state = ?, updated_at = ? WHERE mission_id = ?",
                    (STATE_BLOCKED if m_row["state"] == STATE_WAITING_APPROVAL else m_row["state"], now, mission_id),
                )

            self._append_event(
                conn,
                mission_id,
                f"APPROVAL_{dec}",
                {"approval_id": target_aid, "contract_hash": current_hash, "note": note},
                ts=now,
            )
            updated = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            return self._hydrate_mission(conn, updated)

    # --- Dependency DAG Task Scheduler ---

    @staticmethod
    def _has_cycle(adj: dict[str, list[str]]) -> bool:
        # 0 = unvisited, 1 = visiting, 2 = visited
        color: dict[str, int] = {}

        def dfs(node: str) -> bool:
            state = color.get(node, 0)
            if state == 1:
                return True
            if state == 2:
                return False
            color[node] = 1
            for dep in adj.get(node, ()):
                if dfs(dep):
                    return True
            color[node] = 2
            return False

        return any(dfs(n) for n in list(adj))

    def add_task(
        self,
        mission_id: str,
        title: str,
        *,
        task_id: str | None = None,
        depends_on: list[str] | None = None,
        priority: int = 5,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        tid = task_id or f"T-{uuid.uuid4().hex[:8]}"
        deps = list(dict.fromkeys(str(d) for d in (depends_on or []) if str(d).strip()))
        if tid in deps:
            raise ValueError(f"Cycle detected in task DAG: self-dependency on {tid}")

        now = float(time.time())
        with self._connect(immediate=True) as conn:
            m_row = conn.execute("SELECT state FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not m_row:
                raise KeyError(f"Mission not found: {mission_id}")
            if m_row["state"] in TERMINAL_STATES:
                raise IllegalTransitionError(f"Cannot add task to terminal mission ({m_row['state']})")

            existing_rows = conn.execute(
                "SELECT task_id, depends_on_json FROM tasks WHERE mission_id = ?",
                (mission_id,),
            ).fetchall()
            adj: dict[str, list[str]] = {r["task_id"]: json.loads(r["depends_on_json"]) for r in existing_rows}
            if tid in adj:
                raise ValueError(f"Duplicate task_id {tid!r} in mission {mission_id}")
            adj[tid] = deps
            if self._has_cycle(adj):
                raise ValueError(f"Cycle detected in task dependency DAG when adding {tid} -> {deps}")

            conn.execute(
                """
                INSERT INTO tasks (
                    task_id, mission_id, title, depends_on_json, state, priority,
                    metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'PENDING', ?, ?, ?, ?)
                """,
                (
                    tid,
                    mission_id,
                    title.strip() or tid,
                    _canonical_json(deps),
                    int(priority),
                    _canonical_json(metadata or {}),
                    now,
                    now,
                ),
            )
            self._append_event(
                conn,
                mission_id,
                "TASK_ADDED",
                {"task_id": tid, "depends_on": deps, "priority": int(priority)},
                ts=now,
            )
            t_row = conn.execute(
                "SELECT * FROM tasks WHERE mission_id = ? AND task_id = ?",
                (mission_id, tid),
            ).fetchone()
            return {
                "task_id": t_row["task_id"],
                "mission_id": t_row["mission_id"],
                "title": t_row["title"],
                "depends_on": deps,
                "state": t_row["state"],
                "priority": int(t_row["priority"]),
            }

    def ready_tasks(self, mission_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            m_row = conn.execute("SELECT state FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not m_row:
                raise KeyError(f"Mission not found: {mission_id}")
            rows = conn.execute(
                "SELECT * FROM tasks WHERE mission_id = ? ORDER BY priority DESC, created_at ASC, rowid ASC",
                (mission_id,),
            ).fetchall()
            adj = {r["task_id"]: json.loads(r["depends_on_json"]) for r in rows}
            if self._has_cycle(adj):
                raise ValueError(f"Cycle detected in task dependency DAG for {mission_id}")

            states = {r["task_id"]: r["state"] for r in rows}
            ready: list[dict[str, Any]] = []
            for r in rows:
                if r["state"] != "PENDING":
                    continue
                deps = adj[r["task_id"]]
                if all(states.get(d) == "COMPLETED" for d in deps):
                    ready.append({
                        "task_id": r["task_id"],
                        "mission_id": r["mission_id"],
                        "title": r["title"],
                        "depends_on": deps,
                        "state": r["state"],
                        "priority": int(r["priority"]),
                        "metadata": json.loads(r["metadata_json"]),
                    })
            return ready

    def complete_task(
        self,
        mission_id: str,
        task_id: str,
        *,
        result: dict[str, Any] | None = None,
        fencing_token: int | None = None,
    ) -> dict[str, Any]:
        now = float(time.time())
        with self._connect(immediate=True) as conn:
            m_row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not m_row:
                raise KeyError(f"Mission not found: {mission_id}")
            if m_row["state"] in TERMINAL_STATES:
                raise IllegalTransitionError(f"Cannot complete task in terminal state {m_row['state']}")
            if fencing_token is not None and int(fencing_token) != int(m_row["fencing_token"]):
                raise StaleFencingTokenError(
                    f"Stale fencing_token={fencing_token} != active={m_row['fencing_token']}"
                )

            cur = conn.execute(
                "UPDATE tasks SET state = 'COMPLETED', result_json = ?, updated_at = ? WHERE mission_id = ? AND task_id = ?",
                (_canonical_json(result or {}), now, mission_id, task_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Task {task_id} not found in mission {mission_id}")
            self._append_event(conn, mission_id, "TASK_COMPLETED", {"task_id": task_id}, ts=now)
            row = conn.execute(
                "SELECT * FROM tasks WHERE mission_id = ? AND task_id = ?",
                (mission_id, task_id),
            ).fetchone()
            return {
                "task_id": row["task_id"],
                "mission_id": row["mission_id"],
                "title": row["title"],
                "depends_on": json.loads(row["depends_on_json"]),
                "state": row["state"],
                "result": json.loads(row["result_json"]),
            }

    # --- Durable Claims, Expiring Leases, Fencing Tokens & Stage Commits ---

    def claim_mission(
        self,
        mission_or_worker: str,
        worker_or_lease: str | float | None = None,
        lease_s: float = 60.0,
        *,
        mission_id: str | None = None,
        worker_id: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Atomically claim a mission with an expiring lease and monotonic attempt_id/fencing_token.

        Supports both `claim_mission(worker_id, lease_s)` and
        `claim_mission(mission_id, worker_id, lease_s)`.
        """
        if worker_id is not None and mission_id is None and worker_or_lease is None:
            # e.g., claim_mission(mid, worker_id="w1", lease_s=30)
            mission_id = mission_or_worker
        elif worker_id is None and mission_id is None:
            if isinstance(worker_or_lease, (int, float)):
                worker_id = mission_or_worker
                lease_s = float(worker_or_lease)
            elif isinstance(worker_or_lease, str):
                mission_id = mission_or_worker
                worker_id = worker_or_lease
            else:
                worker_id = mission_or_worker
        elif worker_id is None:
            worker_id = mission_or_worker if isinstance(worker_or_lease, (int, float, type(None))) else str(worker_or_lease)
            if isinstance(worker_or_lease, (int, float)):
                lease_s = float(worker_or_lease)

        worker = str(worker_id or "").strip()
        if not worker:
            raise ValueError("worker_id cannot be empty")
        lease_dur = float(lease_s)
        if lease_dur <= 0:
            raise ValueError("lease_s must be > 0")

        ts_now = float(time.time() if now is None else now)
        expires_at = ts_now + lease_dur

        with self._connect(immediate=True) as conn:
            if mission_id is not None:
                row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
                if not row:
                    raise KeyError(f"Mission not found: {mission_id}")
                if row["state"] != STATE_ACTIVE:
                    return None
                if bool(row["effect_initiated"]):
                    return None
                if row["lease_owner"] and float(row["lease_expires_at"]) > ts_now:
                    return None
                target = row
            else:
                target = conn.execute(
                    """
                    SELECT * FROM missions
                    WHERE state = 'ACTIVE'
                      AND effect_initiated = 0
                      AND (lease_owner = '' OR lease_expires_at <= ?)
                    ORDER BY priority DESC, created_at ASC, rowid ASC
                    LIMIT 1
                    """,
                    (ts_now,),
                ).fetchone()
                if not target:
                    return None

            mid = target["mission_id"]
            new_attempt = int(target["attempt_id"]) + 1
            new_token = int(target["fencing_token"]) + 1
            conn.execute(
                """
                UPDATE missions
                SET attempt_id = ?, fencing_token = ?, lease_owner = ?,
                    lease_expires_at = ?, updated_at = ?
                WHERE mission_id = ?
                """,
                (new_attempt, new_token, worker, expires_at, ts_now, mid),
            )
            self._append_event(
                conn,
                mid,
                "MISSION_CLAIMED",
                {
                    "worker_id": worker,
                    "attempt_id": new_attempt,
                    "fencing_token": new_token,
                    "lease_expires_at": expires_at,
                },
                ts=ts_now,
            )
            return {
                "mission_id": mid,
                "worker_id": worker,
                "attempt_id": new_attempt,
                "fencing_token": new_token,
                "lease_expires_at": expires_at,
                "contract_rev": int(target["contract_rev"]),
                "contract_hash": target["contract_hash"],
            }

    def renew_lease(
        self,
        mission_id: str,
        worker_id: str,
        fencing_token: int,
        lease_s: float = 60.0,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        ts_now = float(time.time() if now is None else now)
        lease_dur = float(lease_s)
        if lease_dur <= 0:
            raise ValueError("lease_s must be > 0")

        with self._connect(immediate=True) as conn:
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not row:
                raise KeyError(f"Mission not found: {mission_id}")
            if row["state"] != STATE_ACTIVE:
                raise IllegalTransitionError(f"Cannot renew lease when mission is {row['state']}")
            if row["lease_owner"] != worker_id or int(row["fencing_token"]) != int(fencing_token):
                raise StaleFencingTokenError(
                    f"Lease renewal rejected for worker={worker_id} token={fencing_token}"
                )
            if float(row["lease_expires_at"]) <= ts_now:
                raise StaleFencingTokenError("Cannot renew an already expired lease")

            new_exp = ts_now + lease_dur
            conn.execute(
                "UPDATE missions SET lease_expires_at = ?, updated_at = ? WHERE mission_id = ?",
                (new_exp, ts_now, mission_id),
            )
            self._append_event(
                conn,
                mission_id,
                "LEASE_RENEWED",
                {"worker_id": worker_id, "fencing_token": int(fencing_token), "lease_expires_at": new_exp},
                ts=ts_now,
            )
            return {
                "mission_id": mission_id,
                "worker_id": worker_id,
                "fencing_token": int(fencing_token),
                "lease_expires_at": new_exp,
            }

    def reclaim_expired_leases(self, *, now: float | None = None) -> list[dict[str, Any]]:
        """Reclaim expired worker leases; escalate uncertain effects to RECONCILING."""
        ts_now = float(time.time() if now is None else now)
        reclaimed: list[dict[str, Any]] = []
        with self._connect(immediate=True) as conn:
            rows = conn.execute(
                """
                SELECT * FROM missions
                WHERE state = 'ACTIVE' AND lease_owner != '' AND lease_expires_at <= ?
                ORDER BY created_at ASC
                """,
                (ts_now,),
            ).fetchall()
            for r in rows:
                mid = r["mission_id"]
                new_token = int(r["fencing_token"]) + 1
                if bool(r["effect_initiated"]):
                    new_state = STATE_RECONCILING
                    action = "RECONCILING"
                else:
                    new_state = STATE_ACTIVE
                    action = "RECLAIMED"
                conn.execute(
                    """
                    UPDATE missions
                    SET state = ?, lease_owner = '', lease_expires_at = 0.0,
                        fencing_token = ?, updated_at = ?
                    WHERE mission_id = ?
                    """,
                    (new_state, new_token, ts_now, mid),
                )
                self._append_event(
                    conn,
                    mid,
                    f"LEASE_{action}",
                    {
                        "previous_owner": r["lease_owner"],
                        "previous_token": int(r["fencing_token"]),
                        "new_token": new_token,
                        "new_state": new_state,
                    },
                    ts=ts_now,
                )
                reclaimed.append({
                    "mission_id": mid,
                    "action": action,
                    "state": new_state,
                    "previous_owner": r["lease_owner"],
                    "new_fencing_token": new_token,
                })
        return reclaimed

    def commit_stage(
        self,
        mission_id: str,
        fencing_token: int,
        stage: str,
        receipt_dict: dict[str, Any] | None = None,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Atomically commit a stage + cryptographic SHA-256 stage receipt.

        Rejects cancelled/terminal/reconciling missions, stale fencing tokens, and
        expired leases.
        """
        ts_now = float(time.time() if now is None else now)
        payload = dict(receipt_dict or {})
        stage_name = str(stage or "").strip()
        if not stage_name:
            raise ValueError("stage name cannot be empty")

        with self._connect(immediate=True) as conn:
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not row:
                raise KeyError(f"Mission not found: {mission_id}")
            if row["state"] == STATE_CANCELLED:
                raise IllegalTransitionError(f"Mission {mission_id} is CANCELLED; commit rejected")
            if row["state"] in (STATE_FAILED, STATE_COMPLETED, STATE_RECONCILING):
                raise IllegalTransitionError(f"Mission {mission_id} is {row['state']}; commit rejected")
            if row["state"] != STATE_ACTIVE:
                raise IllegalTransitionError(f"Mission {mission_id} is {row['state']}, must be ACTIVE to commit")
            if not row["lease_owner"]:
                raise StaleFencingTokenError(f"Mission {mission_id} has no active lease holder")
            if int(row["fencing_token"]) != int(fencing_token):
                raise StaleFencingTokenError(
                    f"Stale fencing_token={fencing_token} rejected (active={row['fencing_token']})"
                )
            if float(row["lease_expires_at"]) <= ts_now:
                raise StaleFencingTokenError(
                    f"Expired lease for fencing_token={fencing_token}; commit rejected"
                )

            worker_id = str(payload.get("worker_id") or row["lease_owner"])
            if worker_id != row["lease_owner"]:
                raise StaleFencingTokenError(
                    f"Worker mismatch: {worker_id!r} != lease_owner {row['lease_owner']!r}"
                )

            artifact_path = str(payload.get("artifact_path") or "")
            if artifact_path and os.path.isfile(artifact_path):
                artifact_sha256 = _sha256_file(artifact_path)
            else:
                artifact_material = payload.get("artifact", payload.get("content", payload))
                artifact_sha256 = _sha256_text(_canonical_json(artifact_material))

            receipt_id = f"RCP-{uuid.uuid4().hex[:12]}"
            receipt_hash = _sha256_text(
                f"{artifact_sha256}|{ts_now:.6f}|{worker_id}|{mission_id}|{stage_name}|{int(fencing_token)}"
            )
            receipt_body = {
                **payload,
                "stage": stage_name,
                "worker_id": worker_id,
                "artifact_path": artifact_path,
                "artifact_sha256": artifact_sha256,
                "ts": ts_now,
            }
            receipt_json = _canonical_json(receipt_body)

            conn.execute(
                """
                INSERT INTO stage_receipts (
                    receipt_id, mission_id, attempt_id, fencing_token, worker_id,
                    stage, artifact_path, artifact_sha256, ts, receipt_json, receipt_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    receipt_id,
                    mission_id,
                    int(row["attempt_id"]),
                    int(fencing_token),
                    worker_id,
                    stage_name,
                    artifact_path,
                    artifact_sha256,
                    ts_now,
                    receipt_json,
                    receipt_hash,
                ),
            )

            task_id = payload.get("task_id")
            if task_id:
                conn.execute(
                    "UPDATE tasks SET state = 'COMPLETED', result_json = ?, updated_at = ? WHERE mission_id = ? AND task_id = ?",
                    (receipt_json, ts_now, mission_id, str(task_id)),
                )

            mark_exec = 1 if payload.get("execution_finished") else int(row["execution_finished"])
            conn.execute(
                """
                UPDATE missions
                SET effect_initiated = 0, pending_effect_key = '', pending_effect_json = '{}',
                    effect_initiated_at = 0.0, execution_finished = ?, updated_at = ?
                WHERE mission_id = ?
                """,
                (mark_exec, ts_now, mission_id),
            )
            self._append_event(
                conn,
                mission_id,
                "STAGE_COMMITTED",
                {
                    "receipt_id": receipt_id,
                    "stage": stage_name,
                    "attempt_id": int(row["attempt_id"]),
                    "fencing_token": int(fencing_token),
                    "worker_id": worker_id,
                    "artifact_sha256": artifact_sha256,
                    "receipt_hash": receipt_hash,
                },
                ts=ts_now,
            )
            return {
                "receipt_id": receipt_id,
                "mission_id": mission_id,
                "attempt_id": int(row["attempt_id"]),
                "fencing_token": int(fencing_token),
                "worker_id": worker_id,
                "stage": stage_name,
                "artifact_path": artifact_path,
                "artifact_sha256": artifact_sha256,
                "ts": ts_now,
                "receipt_hash": receipt_hash,
            }

    def release_lease(self, mission_id: str, worker_id: str, fencing_token: int) -> dict[str, Any]:
        """Voluntarily release an active lease after clean checkpointing."""
        now = float(time.time())
        with self._connect(immediate=True) as conn:
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not row:
                raise KeyError(f"Mission not found: {mission_id}")
            if row["lease_owner"] != worker_id or int(row["fencing_token"]) != int(fencing_token):
                raise StaleFencingTokenError("Cannot release lease with non-matching worker/fencing_token")
            conn.execute(
                "UPDATE missions SET lease_owner = '', lease_expires_at = 0.0, updated_at = ? WHERE mission_id = ?",
                (now, mission_id),
            )
            self._append_event(
                conn,
                mission_id,
                "LEASE_RELEASED",
                {"worker_id": worker_id, "fencing_token": int(fencing_token)},
                ts=now,
            )
            updated = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            return self._hydrate_mission(conn, updated)

    # --- Uncertain Consequential Action Reconciliation ---

    def begin_consequential_effect(
        self,
        mission_id: str,
        fencing_token: int,
        effect_key: str,
        effect_payload: dict[str, Any] | None = None,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Write-ahead intent marker before executing an external/consequential side effect."""
        ts_now = float(time.time() if now is None else now)
        key = str(effect_key or "").strip()
        if not key:
            raise ValueError("effect_key cannot be empty")
        with self._connect(immediate=True) as conn:
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not row:
                raise KeyError(f"Mission not found: {mission_id}")
            if row["state"] != STATE_ACTIVE:
                raise IllegalTransitionError(f"Mission must be ACTIVE to initiate effect, got {row['state']}")
            if int(row["fencing_token"]) != int(fencing_token) or not row["lease_owner"]:
                raise StaleFencingTokenError(f"Stale fencing_token={fencing_token} for effect initiation")

            payload_str = _canonical_json(effect_payload or {})
            conn.execute(
                """
                UPDATE missions
                SET effect_initiated = 1, pending_effect_key = ?, pending_effect_json = ?,
                    effect_initiated_at = ?, updated_at = ?
                WHERE mission_id = ?
                """,
                (key, payload_str, ts_now, ts_now, mission_id),
            )
            self._append_event(
                conn,
                mission_id,
                "EFFECT_INITIATED",
                {"effect_key": key, "fencing_token": int(fencing_token), "worker_id": row["lease_owner"]},
                ts=ts_now,
            )
            updated = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            return self._hydrate_mission(conn, updated)

    def recover_after_crash(
        self,
        mission_id: str | None = None,
        *,
        now: float | None = None,
        force_expired: bool = False,
    ) -> list[dict[str, Any]]:
        """Recover missions after worker/process crash without blind-retrying consequential effects."""
        ts_now = float(time.time() if now is None else now)
        recovered: list[dict[str, Any]] = []
        with self._connect(immediate=True) as conn:
            if mission_id is not None:
                rows = conn.execute(
                    "SELECT * FROM missions WHERE mission_id = ? AND state = 'ACTIVE'",
                    (mission_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM missions WHERE state = 'ACTIVE' ORDER BY created_at ASC"
                ).fetchall()

            for r in rows:
                mid = r["mission_id"]
                lease_expired = bool(r["lease_owner"]) and (force_expired or float(r["lease_expires_at"]) <= ts_now)
                orphaned_effect = bool(r["effect_initiated"]) and (force_expired or not r["lease_owner"] or lease_expired)
                if not lease_expired and not orphaned_effect:
                    continue

                new_token = int(r["fencing_token"]) + 1
                if bool(r["effect_initiated"]):
                    new_state = STATE_RECONCILING
                    action = "ENTERED_RECONCILING"
                else:
                    new_state = STATE_ACTIVE
                    action = "RECLAIMED_FOR_RESUME"

                conn.execute(
                    """
                    UPDATE missions
                    SET state = ?, lease_owner = '', lease_expires_at = 0.0,
                        fencing_token = ?, updated_at = ?
                    WHERE mission_id = ?
                    """,
                    (new_state, new_token, ts_now, mid),
                )
                self._append_event(
                    conn,
                    mid,
                    "CRASH_RECOVERY",
                    {
                        "action": action,
                        "new_state": new_state,
                        "effect_initiated": bool(r["effect_initiated"]),
                        "pending_effect_key": r["pending_effect_key"],
                        "new_fencing_token": new_token,
                    },
                    ts=ts_now,
                )
                recovered.append({
                    "mission_id": mid,
                    "action": action,
                    "state": new_state,
                    "effect_initiated": bool(r["effect_initiated"]),
                    "new_fencing_token": new_token,
                })
        return recovered

    def reconcile_effect(
        self,
        mission_id: str,
        observed_outcome: str | dict[str, Any],
        *,
        evidence: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resolve a RECONCILING mission based on observed external state (never blind retry)."""
        if isinstance(observed_outcome, dict):
            outcome = str(observed_outcome.get("status") or observed_outcome.get("outcome") or "").upper().strip()
            ev_data = {**observed_outcome, **(evidence or {})}
        else:
            outcome = str(observed_outcome or "").upper().strip()
            ev_data = dict(evidence or {})

        confirmed_outcomes = {"CONFIRMED", "COMMITTED", "SUCCEEDED", "APPLIED"}
        absent_outcomes = {"NOT_APPLIED", "ABSENT", "ROLLED_BACK", "NOT_EXECUTED"}
        failed_outcomes = {"FAILED", "REJECTED", "PERMANENT_FAILURE"}
        all_valid = confirmed_outcomes | absent_outcomes | failed_outcomes
        if outcome not in all_valid:
            raise ValueError(f"Unsupported observed_outcome {outcome!r}; expected one of {sorted(all_valid)}")

        now = float(time.time())
        with self._connect(immediate=True) as conn:
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not row:
                raise KeyError(f"Mission not found: {mission_id}")
            if row["state"] != STATE_RECONCILING:
                raise IllegalTransitionError(
                    f"Mission {mission_id} is {row['state']}, expected RECONCILING"
                )

            if outcome in confirmed_outcomes:
                target_state = STATE_ACTIVE
                receipt_id = f"RCP-{uuid.uuid4().hex[:12]}"
                art_sha = _sha256_text(_canonical_json({"effect_key": row["pending_effect_key"], "outcome": outcome, "evidence": ev_data}))
                r_hash = _sha256_text(f"{art_sha}|{now:.6f}|reconciler|{mission_id}|reconciled_effect|{row['fencing_token']}")
                conn.execute(
                    """
                    INSERT INTO stage_receipts (
                        receipt_id, mission_id, attempt_id, fencing_token, worker_id,
                        stage, artifact_path, artifact_sha256, ts, receipt_json, receipt_hash
                    ) VALUES (?, ?, ?, ?, 'reconciler', ?, '', ?, ?, ?, ?)
                    """,
                    (
                        receipt_id,
                        mission_id,
                        int(row["attempt_id"]),
                        int(row["fencing_token"]),
                        f"reconciled:{row['pending_effect_key']}",
                        art_sha,
                        now,
                        _canonical_json({"outcome": outcome, "evidence": ev_data}),
                        r_hash,
                    ),
                )
            elif outcome in absent_outcomes:
                target_state = STATE_ACTIVE
            else:
                target_state = STATE_FAILED

            conn.execute(
                """
                UPDATE missions
                SET state = ?, effect_initiated = 0, pending_effect_key = '',
                    pending_effect_json = '{}', effect_initiated_at = 0.0, updated_at = ?
                WHERE mission_id = ?
                """,
                (target_state, now, mission_id),
            )
            self._append_event(
                conn,
                mission_id,
                "EFFECT_RECONCILED",
                {"observed_outcome": outcome, "target_state": target_state, "evidence": ev_data},
                ts=now,
            )
            updated = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            return self._hydrate_mission(conn, updated)

    # --- Verification & Event Chain Integrity ---

    def verify_event_chain(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM mission_events ORDER BY seq ASC").fetchall()
        prev = "0" * 64
        for r in rows:
            if r["prev_hash"] != prev:
                return {"ok": False, "broken_at_seq": int(r["seq"]), "checked": len(rows)}
            calc = _sha256_text(
                f"{r['prev_hash']}|{r['mission_id']}|{r['event_type']}|{float(r['ts']):.6f}|{r['payload_json']}"
            )
            if calc != r["event_hash"]:
                return {"ok": False, "broken_at_seq": int(r["seq"]), "checked": len(rows)}
            prev = r["event_hash"]
        return {"ok": True, "checked": len(rows), "head_hash": prev}

    # --- Exocortex Projection (Single Scheduler Rule) ---

    @staticmethod
    def _kernel_to_exocortex_status(mission: dict[str, Any]) -> str:
        st = mission["state"]
        if st in (STATE_DRAFT, STATE_ACTIVE):
            if mission["lease_owner"] and mission["lease_expires_at"] > time.time():
                return "in_progress"
            return "queued"
        if st in (STATE_WAITING_APPROVAL, STATE_BLOCKED, STATE_RECONCILING):
            return "escalated"
        if st in (STATE_VERIFIED, STATE_COMPLETED):
            return "delivered"
        if st in (STATE_FAILED, STATE_CANCELLED):
            return "rejected"
        return "escalated"

    def export_exocortex_projection(self, queue_json_path: str | Path) -> list[dict[str, Any]]:
        """Write Exocortex JSON queue strictly as a read-only projection of SQLite state."""
        missions = self.list_missions()
        projection: list[dict[str, Any]] = []
        for m in missions:
            created_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(m["created_at"]))
            evidence = [r["receipt_id"] for r in m["stage_receipts"]]
            entry = {
                "id": m["legacy_id"] or m["mission_id"],
                "mission_id": m["mission_id"],
                "goal": m["original_request"],
                "tier": int(m["tier"]),
                "domain": m["domain"],
                "budget_minutes": int(m["budget_minutes"]),
                "deadline": m["deadline"],
                "source": m["source"],
                "status": self._kernel_to_exocortex_status(m),
                "created": created_iso,
                "attempts": int(m["attempt_id"]),
                "evidence": evidence,
                # Projection metadata marking MissionKernel SQLite as sole scheduler
                "read_only_projection": True,
                "scheduler": "MissionKernel",
                "kernel_state": m["state"],
                "contract_rev": int(m["contract_rev"]),
                "contract_hash": m["contract_hash"],
                "flags": dict(m["flags"]),
            }
            projection.append(entry)

        _atomic_write_json(queue_json_path, projection)
        return projection

    def import_legacy_exocortex_queue(self, queue_json_path: str | Path) -> dict[str, Any]:
        """Idempotently migrate legacy Exocortex JSON queue entries into MissionKernel."""
        path = Path(os.path.abspath(os.path.expanduser(str(queue_json_path))))
        if not path.is_file():
            return {"imported": 0, "skipped_existing": 0, "total": 0}
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, list):
            raise ValueError(f"Expected list in Exocortex queue JSON at {path}")

        imported = 0
        skipped = 0
        now = float(time.time())
        status_map = {
            "queued": STATE_ACTIVE,
            "in_progress": STATE_ACTIVE,
            "delivered": STATE_COMPLETED,
            "escalated": STATE_BLOCKED,
            "rejected": STATE_CANCELLED,
        }

        with self._connect(immediate=True) as conn:
            for item in raw:
                if not isinstance(item, dict):
                    continue
                legacy_id = str(item.get("id") or "").strip()
                if not legacy_id:
                    continue
                existing = conn.execute(
                    "SELECT mission_id FROM missions WHERE legacy_id = ? OR mission_id = ?",
                    (legacy_id, legacy_id),
                ).fetchone()
                if existing:
                    skipped += 1
                    continue

                goal = str(item.get("goal") or "").strip() or f"Legacy mission {legacy_id}"
                tier = int(item.get("tier", 0))
                domain = str(item.get("domain") or "general")
                budget_minutes = int(item.get("budget_minutes", 60))
                deadline = item.get("deadline")
                source = str(item.get("source") or "exocortex_legacy")
                legacy_status = str(item.get("status") or "queued").lower().strip()
                state = status_map.get(legacy_status, STATE_ACTIVE)
                if legacy_status == "queued" and tier >= 1:
                    state = STATE_WAITING_APPROVAL
                attempts = int(item.get("attempts", 0))
                ev_verified = 1 if state == STATE_COMPLETED else 0
                exec_finished = 1 if state == STATE_COMPLETED else 0
                obj_satisfied = 1 if state == STATE_COMPLETED else 0
                contract_obj = {
                    "original_request": goal,
                    "objective": goal,
                    "domain": domain,
                    "tier": tier,
                    "budget_minutes": budget_minutes,
                    "legacy_id": legacy_id,
                }
                c_str = _canonical_json(contract_obj)
                c_hash = _sha256_text(c_str)
                mid = f"M-LEG-{legacy_id}"
                if conn.execute("SELECT 1 FROM missions WHERE mission_id = ?", (mid,)).fetchone():
                    mid = f"M-LEG-{legacy_id}-{uuid.uuid4().hex[:6]}"

                conn.execute(
                    """
                    INSERT INTO missions (
                        mission_id, legacy_id, original_request, objective, domain, tier,
                        budget_minutes, deadline, source, state, attempt_id, fencing_token,
                        contract_rev, contract_json, contract_hash,
                        execution_finished, objective_satisfied, evidence_verified,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        mid,
                        legacy_id,
                        goal,
                        goal,
                        domain,
                        tier,
                        budget_minutes,
                        deadline,
                        source,
                        state,
                        attempts,
                        attempts,
                        c_str,
                        c_hash,
                        exec_finished,
                        obj_satisfied,
                        ev_verified,
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO contract_revisions (mission_id, contract_rev, contract_json, contract_hash, created_at)
                    VALUES (?, 1, ?, ?, ?)
                    """,
                    (mid, c_str, c_hash, now),
                )
                self._append_event(
                    conn,
                    mid,
                    "LEGACY_QUEUE_IMPORTED",
                    {"legacy_id": legacy_id, "legacy_status": legacy_status, "state": state},
                    ts=now,
                )
                imported += 1

        return {"imported": imported, "skipped_existing": skipped, "total": len(raw)}


# --- Comprehensive 9-Interruption Verification Suite ---


def run_nine_interruption_suite(tmp_dir: str | Path) -> dict[str, Any]:
    """Run all 9 required Iteration-13 interruption and invariant proofs in tmp_dir."""
    base = Path(os.path.abspath(os.path.expanduser(str(tmp_dir))))
    base.mkdir(parents=True, exist_ok=True)
    omega_home = base / "omega_home"
    artifacts_dir = base / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    results: dict[str, Any] = {}
    kernel = MissionKernel(omega_home=omega_home)

    # Verify canonical state-machine illegal jumps and 6 strictly separate flags
    m_sm = kernel.create_mission("Test state machine invariants")
    try:
        kernel.transition_state(m_sm["mission_id"], STATE_COMPLETED)
        raise AssertionError("DRAFT -> COMPLETED should have failed")
    except ValueError:
        pass
    kernel.transition_state(m_sm["mission_id"], STATE_ACTIVE)
    try:
        kernel.transition_state(m_sm["mission_id"], STATE_COMPLETED)
        raise AssertionError("ACTIVE -> COMPLETED without VERIFIED should have failed")
    except ValueError:
        pass
    # Verify original_request immutability (Python guard + SQLite trigger)
    try:
        kernel.update_mission(m_sm["mission_id"], original_request="tampered")
        raise AssertionError("Python guard should block original_request mutation")
    except ValueError:
        pass
    with contextlib.closing(sqlite3.connect(str(kernel.db_path))) as raw_conn:
        try:
            raw_conn.execute(
                "UPDATE missions SET original_request = 'tampered_sql' WHERE mission_id = ?",
                (m_sm["mission_id"],),
            )
            raise AssertionError("SQLite trigger should block original_request mutation")
        except sqlite3.IntegrityError:
            pass
    # Verify 6 flags stay independent
    kernel.set_status_flags(m_sm["mission_id"], execution_finished=True)
    snap_flags = kernel.get_mission(m_sm["mission_id"])["flags"]
    assert snap_flags["execution_finished"] is True
    assert not any(
        snap_flags[k]
        for k in (
            "objective_satisfied",
            "evidence_verified",
            "candidate_improved",
            "approval_granted",
            "installation_completed",
        )
    )
    kernel.cancel_mission(m_sm["mission_id"], reason="cleanup_sm_probe")

    # (1) Interruption BEFORE CLAIM
    m1 = kernel.create_mission("Interruption 1: survive crash before claim", initial_state=STATE_ACTIVE)
    kernel_reboot_1 = MissionKernel(omega_home=omega_home)
    c1 = kernel_reboot_1.claim_mission(m1["mission_id"], "worker-1", lease_s=10.0)
    assert c1 is not None and c1["attempt_id"] == 1 and c1["fencing_token"] == 1
    results["1_before_claim"] = {"ok": True, "mission_id": m1["mission_id"], "attempt_id": c1["attempt_id"]}
    kernel_reboot_1.cancel_mission(m1["mission_id"], reason="suite_done")

    # (2) Interruption DURING RESEARCH (lease expires -> new worker reclaims with higher token)
    m2 = kernel.create_mission("Interruption 2: crash during research", initial_state=STATE_ACTIVE)
    t_res = kernel.add_task(m2["mission_id"], "research", task_id="research")
    t_gen = kernel.add_task(m2["mission_id"], "generation", task_id="generation", depends_on=["research"])
    t_edit = kernel.add_task(m2["mission_id"], "edit", task_id="edit", depends_on=["generation"])
    assert [t["task_id"] for t in kernel.ready_tasks(m2["mission_id"])] == ["research"]

    # Verify DAG cycle detection
    try:
        kernel.add_task(m2["mission_id"], "cycle", task_id="research_loop", depends_on=["edit"])
        # Now try a self-cycle
        kernel.add_task(m2["mission_id"], "self", task_id="self_cycle", depends_on=["self_cycle"])
        raise AssertionError("Self-cycle must be rejected")
    except ValueError:
        pass

    base_t = time.time()
    c2_old = kernel.claim_mission(m2["mission_id"], "worker-crash", lease_s=1.0, now=base_t)
    assert c2_old is not None
    # Simulated crash during research: lease expires
    reclaimed = kernel.reclaim_expired_leases(now=base_t + 2.0)
    assert any(r["mission_id"] == m2["mission_id"] and r["action"] == "RECLAIMED" for r in reclaimed)
    # Stale worker rejected
    try:
        kernel.commit_stage(m2["mission_id"], c2_old["fencing_token"], "research", {"worker_id": "worker-crash"}, now=base_t + 2.1)
        raise AssertionError("Stale worker commit after lease reclaim must fail")
    except ValueError:
        pass
    c2_new = kernel.claim_mission(m2["mission_id"], "worker-2", lease_s=30.0, now=base_t + 2.2)
    assert c2_new is not None and c2_new["attempt_id"] == 2 and c2_new["fencing_token"] > c2_old["fencing_token"]
    r_res = kernel.commit_stage(
        m2["mission_id"],
        c2_new["fencing_token"],
        "research",
        {"worker_id": "worker-2", "task_id": t_res["task_id"], "artifact": {"sources": ["primary-doc-1"]}},
        now=base_t + 2.5,
    )
    assert len(r_res["receipt_hash"]) == 64
    results["2_during_research"] = {
        "ok": True,
        "stale_token": c2_old["fencing_token"],
        "active_token": c2_new["fencing_token"],
        "receipt_id": r_res["receipt_id"],
    }

    # (3) Interruption AFTER COMMIT (committed research survives restart; generation is now ready)
    kernel_after_commit = MissionKernel(omega_home=omega_home)
    ready_after_res = [t["task_id"] for t in kernel_after_commit.ready_tasks(m2["mission_id"])]
    assert "generation" in ready_after_res and "edit" not in ready_after_res
    m2_snap = kernel_after_commit.get_mission(m2["mission_id"])
    assert len(m2_snap["stage_receipts"]) == 1
    results["3_after_commit"] = {"ok": True, "ready_tasks": ready_after_res, "receipts": len(m2_snap["stage_receipts"])}

    # (4) Interruption DURING GENERATION
    kernel_after_commit.release_lease(m2["mission_id"], "worker-2", c2_new["fencing_token"])
    c4_old = kernel_after_commit.claim_mission(m2["mission_id"], "worker-gen-crash", lease_s=1.0, now=base_t + 3.0)
    assert c4_old is not None
    kernel_after_commit.recover_after_crash(m2["mission_id"], now=base_t + 5.0)
    c4_new = kernel_after_commit.claim_mission(m2["mission_id"], "worker-gen-2", lease_s=30.0, now=base_t + 5.1)
    assert c4_new is not None and c4_new["fencing_token"] > c4_old["fencing_token"]
    r_gen = kernel_after_commit.commit_stage(
        m2["mission_id"],
        c4_new["fencing_token"],
        "generation",
        {"worker_id": "worker-gen-2", "task_id": t_gen["task_id"], "artifact": {"code": "print('ok')"}},
        now=base_t + 5.2,
    )
    results["4_during_generation"] = {"ok": True, "receipt_id": r_gen["receipt_id"]}

    # (5) Interruption AFTER EDIT (artifact SHA-256 preserved across restart)
    edit_file = artifacts_dir / "edited_output.py"
    edit_file.write_text("VALUE = 42\n", encoding="utf-8")
    expected_art_sha = _sha256_file(edit_file)
    r_edit = kernel_after_commit.commit_stage(
        m2["mission_id"],
        c4_new["fencing_token"],
        "edit",
        {"worker_id": "worker-gen-2", "task_id": t_edit["task_id"], "artifact_path": str(edit_file), "execution_finished": True},
        now=base_t + 5.3,
    )
    assert r_edit["artifact_sha256"] == expected_art_sha
    kernel_after_edit = MissionKernel(omega_home=omega_home)
    m2_edit_snap = kernel_after_edit.get_mission(m2["mission_id"])
    assert m2_edit_snap["stage_receipts"][-1]["artifact_sha256"] == expected_art_sha
    assert m2_edit_snap["flags"]["execution_finished"] is True
    assert m2_edit_snap["flags"]["evidence_verified"] is False  # strictly separate!
    kernel_after_edit.release_lease(m2["mission_id"], "worker-gen-2", c4_new["fencing_token"])
    results["5_after_edit"] = {"ok": True, "artifact_sha256": expected_art_sha}

    # (6) Interruption DURING APPROVAL (including stale approval after contract change!)
    apr_v1 = kernel_after_edit.request_approval(
        m2["mission_id"],
        action_class="DEPLOY",
        summary="Approve contract rev 1",
    )
    old_hash = apr_v1["contract_hash"]
    revised = kernel_after_edit.revise_contract(
        m2["mission_id"],
        {"original_request": m2["original_request"], "objective": "Updated scope v2", "tier": 1},
    )
    assert revised["contract_rev"] == 2 and revised["contract_hash"] != old_hash
    # Stale approval by old approval_id MUST fail
    try:
        kernel_after_edit.grant_approval(m2["mission_id"], approval_id=apr_v1["approval_id"])
        raise AssertionError("Stale approval_id after contract revision must be rejected")
    except StaleApprovalError:
        pass
    # Stale approval by old contract_hash MUST fail
    try:
        kernel_after_edit.grant_approval(m2["mission_id"], contract_hash=old_hash)
        raise AssertionError("Stale contract_hash approval must be rejected")
    except StaleApprovalError:
        pass
    # Fresh approval against rev 2 succeeds
    apr_v2 = kernel_after_edit.request_approval(m2["mission_id"], action_class="DEPLOY", summary="Approve rev 2")
    approved_m2 = kernel_after_edit.grant_approval(
        m2["mission_id"],
        approval_id=apr_v2["approval_id"],
        contract_hash=revised["contract_hash"],
    )
    assert approved_m2["state"] == STATE_ACTIVE and approved_m2["flags"]["approval_granted"] is True
    results["6_during_approval"] = {
        "ok": True,
        "stale_hash_rejected": old_hash[:12],
        "approved_hash": revised["contract_hash"][:12],
        "contract_rev": approved_m2["contract_rev"],
    }

    # (7) Interruption AFTER EFFECT / BEFORE RECEIPT -> RECONCILING (never blind retry!)
    c7 = kernel_after_edit.claim_mission(m2["mission_id"], "worker-effect", lease_s=1.0, now=base_t + 10.0)
    assert c7 is not None
    kernel_after_edit.begin_consequential_effect(
        m2["mission_id"],
        c7["fencing_token"],
        "send_prod_deploy_webhook",
        {"target": "prod"},
        now=base_t + 10.1,
    )
    # Worker crashes before commit_stage!
    rec7 = kernel_after_edit.recover_after_crash(m2["mission_id"], now=base_t + 12.0)
    assert len(rec7) == 1 and rec7[0]["state"] == STATE_RECONCILING
    # Must NOT allow blind retry claim while RECONCILING
    assert kernel_after_edit.claim_mission(m2["mission_id"], "worker-blind-retry", lease_s=10.0, now=base_t + 12.1) is None
    # Reconcile observed external outcome
    reconciled_m2 = kernel_after_edit.reconcile_effect(
        m2["mission_id"],
        "CONFIRMED",
        evidence={"webhook_status": 200, "tx_id": "tx-99"},
    )
    assert reconciled_m2["state"] == STATE_ACTIVE and reconciled_m2["effect_initiated"] is False
    results["7_after_effect_before_receipt"] = {"ok": True, "entered_reconciling": True, "resolved_state": reconciled_m2["state"]}

    # (8) Simulated REBOOT (fresh connection + expired lease reclaim + Exocortex projection + cancel safety)
    m8 = kernel_after_edit.create_mission("Interruption 8: reboot and cancel safety", initial_state=STATE_ACTIVE)
    c8 = kernel_after_edit.claim_mission(m8["mission_id"], "worker-pre-reboot", lease_s=0.5, now=base_t + 20.0)
    assert c8 is not None
    del kernel_after_edit
    kernel_rebooted = MissionKernel(omega_home=omega_home)
    reclaimed8 = kernel_rebooted.reclaim_expired_leases(now=base_t + 21.0)
    assert any(r["mission_id"] == m8["mission_id"] for r in reclaimed8)
    # Safe cancel blocks any subsequent commit
    kernel_rebooted.cancel_mission(m8["mission_id"], reason="operator_cancelled_after_reboot")
    try:
        kernel_rebooted.commit_stage(m8["mission_id"], c8["fencing_token"], "post_cancel", {"worker_id": "worker-pre-reboot"})
        raise AssertionError("Cancelled mission must reject commits")
    except ValueError:
        pass
    # Complete m2 cleanly through VERIFIED -> COMPLETED
    kernel_rebooted.set_status_flags(m2["mission_id"], evidence_verified=True, objective_satisfied=True)
    kernel_rebooted.transition_state(m2["mission_id"], STATE_VERIFIED)
    m2_done = kernel_rebooted.transition_state(m2["mission_id"], STATE_COMPLETED)
    assert m2_done["state"] == STATE_COMPLETED

    # Verify Exocortex projection & idempotent legacy import
    exo_queue_path = base / "exocortex_queue.json"
    proj = kernel_rebooted.export_exocortex_projection(exo_queue_path)
    assert len(proj) >= 3 and all(item["read_only_projection"] is True for item in proj)
    legacy_path = base / "legacy_queue.json"
    _atomic_write_json(
        legacy_path,
        [
            {
                "id": "legacy001",
                "goal": "Migrated legacy goal",
                "tier": 0,
                "domain": "ops",
                "budget_minutes": 30,
                "deadline": None,
                "source": "chat",
                "status": "queued",
                "created": "2026-12-22T00:00:00Z",
                "attempts": 1,
                "evidence": [],
            }
        ],
    )
    imp1 = kernel_rebooted.import_legacy_exocortex_queue(legacy_path)
    imp2 = kernel_rebooted.import_legacy_exocortex_queue(legacy_path)
    assert imp1["imported"] == 1 and imp2["imported"] == 0 and imp2["skipped_existing"] == 1
    results["8_simulated_reboot"] = {
        "ok": True,
        "reclaimed": len(reclaimed8),
        "m2_final_state": m2_done["state"],
        "projection_count": len(proj),
        "legacy_import_idempotent": True,
    }

    # (9) CONCURRENT RESUMES (2 workers racing -> exactly 1 wins via fencing token, stale rejected)
    m9 = kernel_rebooted.create_mission("Interruption 9: concurrent resume race", initial_state=STATE_ACTIVE)
    barrier = threading.Barrier(2)
    race_outcomes: dict[str, dict[str, Any] | None] = {}
    race_errors: list[str] = []
    race_lock = threading.Lock()

    def _racer(w_name: str) -> None:
        local_k = MissionKernel(omega_home=omega_home)
        try:
            barrier.wait(timeout=5.0)
            claimed = local_k.claim_mission(m9["mission_id"], w_name, lease_s=30.0)
            with race_lock:
                race_outcomes[w_name] = claimed
        except Exception as exc:
            with race_lock:
                race_errors.append(f"{w_name}: {exc}")

    t1 = threading.Thread(target=_racer, args=("racer-A",))
    t2 = threading.Thread(target=_racer, args=("racer-B",))
    t1.start()
    t2.start()
    t1.join(timeout=10.0)
    t2.join(timeout=10.0)
    assert not race_errors, f"Concurrent race raised errors: {race_errors}"
    winners = [v for v in race_outcomes.values() if v is not None]
    losers = [k for k, v in race_outcomes.items() if v is None]
    assert len(winners) == 1 and len(losers) == 1, f"Expected 1 winner and 1 loser, got {race_outcomes}"

    winner = winners[0]
    loser_name = losers[0]
    # Stale / losing worker attempting commit with wrong or prior fencing token MUST be rejected
    stale_token = winner["fencing_token"] - 1
    try:
        kernel_rebooted.commit_stage(
            m9["mission_id"],
            stale_token,
            "race_stage",
            {"worker_id": loser_name},
        )
        raise AssertionError("Stale racing worker must be rejected")
    except StaleFencingTokenError:
        pass
    try:
        kernel_rebooted.commit_stage(
            m9["mission_id"],
            winner["fencing_token"],
            "race_stage",
            {"worker_id": loser_name},
        )
        raise AssertionError("Wrong worker_id using winner token must be rejected")
    except StaleFencingTokenError:
        pass

    r9 = kernel_rebooted.commit_stage(
        m9["mission_id"],
        winner["fencing_token"],
        "race_stage",
        {"worker_id": winner["worker_id"], "artifact": {"winner": winner["worker_id"]}},
    )
    chain = kernel_rebooted.verify_event_chain()
    assert chain["ok"] is True

    results["9_concurrent_resumes"] = {
        "ok": True,
        "winner": winner["worker_id"],
        "loser": loser_name,
        "winning_fencing_token": winner["fencing_token"],
        "receipt_id": r9["receipt_id"],
    }

    return {
        "ok": True,
        "passed": len(results),
        "total": 9,
        "db_path": str(kernel_rebooted.db_path),
        "exocortex_projection_path": str(exo_queue_path),
        "event_chain": chain,
        "checks": results,
    }


def main() -> int:
    # Never use /tmp: prefer OMEGA_HOME/tmp, TMPDIR, or ~/.antigem/tmp
    base_tmp = (
        os.environ.get("TMPDIR")
        or (os.path.join(os.environ["OMEGA_HOME"], "tmp") if os.environ.get("OMEGA_HOME") else None)
        or os.path.join(os.path.expanduser("~"), ".antigem", "tmp")
    )
    if os.path.abspath(base_tmp).startswith("/tmp"):
        base_tmp = os.path.join(os.path.expanduser("~"), ".antigem", "tmp")
    os.makedirs(base_tmp, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mission_kernel_9suite_", dir=base_tmp) as td:
        proof = run_nine_interruption_suite(td)
    print(json.dumps(proof, indent=2, sort_keys=True))
    return 0 if proof.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
