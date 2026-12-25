"""Intent Compiler, Mission Kernel, Pro² Problem State, Approvals, Idempotency & Checkpoints.

Implements OMEGA APEX Appendix A.1 (Mission), A.2 (Task), A.5 (Checkpoint),
Pro² Agent primary Problem State (#7), PREPARE_ONLY Approval Queue,
Operation Idempotency Ledger, and SHA-256 Hash-Chained Event Journal.
"""
from __future__ import annotations

import contextlib
import hashlib
from omega_core import fast_json
import math
import os
import sqlite3
import time
import uuid
from collections.abc import Callable
from typing import Any

from . import (
    R2_WORKSPACE,
    SCHEMA_BIT_MISSION,
    OmegaPaths,
    ensure_dirs,
    get_paths,
    mark_schema_bit,
    schema_has_bit,
    tune_sqlite,
)

VALID_MISSION_STATES = (
    "DRAFT",
    "ACTIVE",
    "BLOCKED",
    "WAITING_APPROVAL",
    "VERIFIED",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
)

VALID_TASK_STATES = (
    "PENDING",
    "RUNNING",
    "VERIFIED",
    "COMPLETED",
    "FAILED",
    "BLOCKED",
)

VALID_PROBLEM_STATES = ("OPEN", "TESTING", "RESOLVED", "WONTFIX")

VALID_EFFECT_PHASES = (
    "PREPARED",
    "EFFECT_STARTED",
    "COMMITTED",
    "PENDING_RECONCILIATION",
    "RECONCILED_APPLIED",
    "RECONCILED_NOT_APPLIED",
)


class StaleWorkerError(RuntimeError):
    """Raised when a worker attempts to commit or mutate with a stale fencing token or wrong lease owner."""


class ReconciliationRequiredError(RuntimeError):
    """Raised when a consequential effect has an uncertain prior attempt and cannot be blindly retried."""


_MIGRATED_DBS: set[tuple[str, int]] = set()


def _ensure_recovery_schema(conn: sqlite3.Connection, db_path: str) -> None:
    """Idempotently migrate existing missions.db files to include lease/fencing/reconciliation schema."""
    try:
        key = (os.path.abspath(db_path), os.stat(db_path).st_ino)
    except OSError:
        key = (os.path.abspath(db_path), 0)
    if key in _MIGRATED_DBS:
        return

    mission_cols = {r[1] for r in conn.execute("PRAGMA table_info(missions)").fetchall()}
    for col, ddl in (
        ("lease_owner", "TEXT NOT NULL DEFAULT ''"),
        ("lease_expires_at", "REAL NOT NULL DEFAULT 0.0"),
        ("fencing_token", "INTEGER NOT NULL DEFAULT 0"),
        ("attempt_id", "TEXT NOT NULL DEFAULT ''"),
        ("reconcile_status", "TEXT NOT NULL DEFAULT ''"),
        ("queue_meta_json", "TEXT NOT NULL DEFAULT '{}'"),
    ):
        if col not in mission_cols:
            conn.execute(f"ALTER TABLE missions ADD COLUMN {col} {ddl}")

    ledger_cols = {r[1] for r in conn.execute("PRAGMA table_info(operation_ledger)").fetchall()}
    for col, ddl in (
        ("fencing_token", "INTEGER NOT NULL DEFAULT 0"),
        ("attempt_id", "TEXT NOT NULL DEFAULT ''"),
        ("phase", "TEXT NOT NULL DEFAULT 'COMMITTED'"),
        ("reconcile_note", "TEXT NOT NULL DEFAULT ''"),
        ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if col not in ledger_cols:
            conn.execute(f"ALTER TABLE operation_ledger ADD COLUMN {col} {ddl}")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS effect_receipts (
            receipt_id TEXT PRIMARY KEY,
            idempotency_key TEXT NOT NULL UNIQUE,
            mission_id TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            attempt_id TEXT NOT NULL DEFAULT '',
            fencing_token INTEGER NOT NULL DEFAULT 0,
            effect_ref TEXT NOT NULL DEFAULT '',
            receipt_hash TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            reconcile_note TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS mission_stage_commits (
            commit_id TEXT PRIMARY KEY,
            mission_id TEXT NOT NULL,
            stage TEXT NOT NULL,
            idempotency_key TEXT NOT NULL UNIQUE,
            attempt_id TEXT NOT NULL DEFAULT '',
            fencing_token INTEGER NOT NULL DEFAULT 0,
            payload_hash TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        """
    )
    conn.commit()
    with contextlib.suppress(OSError):
        key = (os.path.abspath(db_path), os.stat(db_path).st_ino)
    _MIGRATED_DBS.add(key)


def _begin_immediate(conn: sqlite3.Connection, *, retries: int = 8, base_sleep_s: float = 0.02) -> None:
    """Acquire SQLite write lock up-front with bounded backoff for multi-process races."""
    for i in range(retries):
        try:
            conn.execute("BEGIN IMMEDIATE")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                raise
            if i == retries - 1:
                raise
            time.sleep(base_sleep_s * (i + 1))


def _connect(paths: OmegaPaths, *, read_only: bool = False) -> sqlite3.Connection:
    ensure_dirs(paths)
    conn = sqlite3.connect(paths.missions_db, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    if schema_has_bit(conn, SCHEMA_BIT_MISSION):
        tune_sqlite(conn, read_only=read_only)
        conn.execute("PRAGMA busy_timeout=10000;")
        if not read_only:
            conn.execute("PRAGMA synchronous=FULL;")
            _ensure_recovery_schema(conn, paths.missions_db)
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn
    tune_sqlite(conn, read_only=False)
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.execute("PRAGMA synchronous=FULL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS missions (
            mission_id TEXT PRIMARY KEY,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            original_request TEXT NOT NULL,
            objective TEXT NOT NULL,
            scope_json TEXT NOT NULL DEFAULT '[]',
            exclusions_json TEXT NOT NULL DEFAULT '[]',
            constraints_json TEXT NOT NULL DEFAULT '[]',
            autonomy_mode TEXT NOT NULL DEFAULT 'PREPARE_ONLY',
            risk_class TEXT NOT NULL DEFAULT 'LOW',
            deliverables_json TEXT NOT NULL DEFAULT '[]',
            acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
            unknowns_json TEXT NOT NULL DEFAULT '[]',
            priority INTEGER NOT NULL DEFAULT 5,
            state TEXT NOT NULL DEFAULT 'ACTIVE',
            revision INTEGER NOT NULL DEFAULT 1,
            task_family TEXT NOT NULL DEFAULT 'general',
            capability_ring INTEGER NOT NULL DEFAULT 2,
            resource_budget_json TEXT NOT NULL DEFAULT '{}',
            checkpoint_head TEXT NOT NULL DEFAULT '',
            completion_record_json TEXT NOT NULL DEFAULT '{}',
            lease_owner TEXT NOT NULL DEFAULT '',
            lease_expires_at REAL NOT NULL DEFAULT 0.0,
            fencing_token INTEGER NOT NULL DEFAULT 0,
            attempt_id TEXT NOT NULL DEFAULT '',
            reconcile_status TEXT NOT NULL DEFAULT '',
            queue_meta_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS tasks (
            task_id TEXT PRIMARY KEY,
            mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
            problem_id TEXT NOT NULL DEFAULT '',
            objective TEXT NOT NULL,
            owner TEXT NOT NULL DEFAULT 'worker',
            dependencies_json TEXT NOT NULL DEFAULT '[]',
            acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
            capability_ring INTEGER NOT NULL DEFAULT 2,
            retry_max INTEGER NOT NULL DEFAULT 2,
            retry_count INTEGER NOT NULL DEFAULT 0,
            idempotency_key TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT 'PENDING',
            result_json TEXT NOT NULL DEFAULT '{}',
            failure_record_json TEXT NOT NULL DEFAULT '{}',
            updated_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS problem_state (
            problem_id TEXT PRIMARY KEY,
            mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
            blocker TEXT NOT NULL,
            severity INTEGER NOT NULL DEFAULT 5,
            status TEXT NOT NULL DEFAULT 'OPEN',
            hypotheses_json TEXT NOT NULL DEFAULT '[]',
            evidence_refs_json TEXT NOT NULL DEFAULT '[]',
            updated_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS approvals (
            approval_id TEXT PRIMARY KEY,
            mission_id TEXT NOT NULL DEFAULT '',
            action_class TEXT NOT NULL,
            action_hash TEXT NOT NULL,
            summary TEXT NOT NULL,
            command_or_payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING',
            created_at INTEGER NOT NULL,
            resolved_at INTEGER NOT NULL DEFAULT 0,
            operator_note TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS operation_ledger (
            idempotency_key TEXT PRIMARY KEY,
            mission_id TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            op_name TEXT NOT NULL,
            status TEXT NOT NULL,
            result_hash TEXT NOT NULL,
            result_json TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL,
            fencing_token INTEGER NOT NULL DEFAULT 0,
            attempt_id TEXT NOT NULL DEFAULT '',
            phase TEXT NOT NULL DEFAULT 'COMMITTED',
            reconcile_note TEXT NOT NULL DEFAULT '',
            updated_at INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS mission_events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            mission_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            ts INTEGER NOT NULL,
            prev_hash TEXT NOT NULL,
            event_hash TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS checkpoints (
            checkpoint_id TEXT PRIMARY KEY,
            mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
            revision INTEGER NOT NULL,
            parent_checkpoint TEXT NOT NULL DEFAULT '',
            event_sequence INTEGER NOT NULL,
            state_snapshot_json TEXT NOT NULL,
            artifact_hashes_json TEXT NOT NULL DEFAULT '{}',
            integrity_hash TEXT NOT NULL,
            restore_status TEXT NOT NULL DEFAULT 'NOT_TESTED',
            created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS effect_receipts (
            receipt_id TEXT PRIMARY KEY,
            idempotency_key TEXT NOT NULL UNIQUE,
            mission_id TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            attempt_id TEXT NOT NULL DEFAULT '',
            fencing_token INTEGER NOT NULL DEFAULT 0,
            effect_ref TEXT NOT NULL DEFAULT '',
            receipt_hash TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            reconcile_note TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS mission_stage_commits (
            commit_id TEXT PRIMARY KEY,
            mission_id TEXT NOT NULL,
            stage TEXT NOT NULL,
            idempotency_key TEXT NOT NULL UNIQUE,
            attempt_id TEXT NOT NULL DEFAULT '',
            fencing_token INTEGER NOT NULL DEFAULT 0,
            payload_hash TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        """
    )
    _ensure_recovery_schema(conn, paths.missions_db)
    mark_schema_bit(conn, SCHEMA_BIT_MISSION)
    conn.commit()
    return conn


def _append_event(conn: sqlite3.Connection, mission_id: str, event_type: str, payload: dict[str, Any]) -> int:
    row = conn.execute("SELECT event_hash FROM mission_events ORDER BY seq DESC LIMIT 1").fetchone()
    prev_hash = row["event_hash"] if row else ("0" * 64)
    ts = int(time.time())
    payload_str = fast_json.dumps(payload, sort_keys=True, ensure_ascii=False)
    digest_input = f"{prev_hash}|{mission_id}|{event_type}|{ts}|{payload_str}"
    event_hash = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()
    cur = conn.execute(
        """
        INSERT INTO mission_events (mission_id, event_type, payload_json, ts, prev_hash, event_hash)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (mission_id, event_type, payload_str, ts, prev_hash, event_hash),
    )
    return int(cur.lastrowid)


def _file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_float(v: object, default: float = 0.5) -> float:
    """Tolerant float coercion: junk/non-finite -> default."""
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return f if math.isfinite(f) else default


class MissionKernel:
    """Authoritative persistent mission & problem-state engine."""

    def __init__(self, paths: OmegaPaths | None = None):
        self.paths = paths or get_paths()
        conn = _connect(self.paths)
        conn.close()

    def compile_intent(
        self,
        original_request: str,
        *,
        objective: str | None = None,
        task_family: str = "general",
        scope: list[str] | None = None,
        exclusions: list[str] | None = None,
        constraints: list[str] | None = None,
        deliverables: list[str] | None = None,
        acceptance_criteria: list[str] | None = None,
        unknowns: list[str] | None = None,
        risk_class: str = "LOW",
        autonomy_mode: str = "PREPARE_ONLY",
        capability_ring: int = R2_WORKSPACE,
        priority: int = 5,
        resource_budget: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Intent Compiler: convert raw operator request into a Mission Contract."""
        req = original_request.strip()
        if not req:
            raise ValueError("Cannot compile empty request into a mission.")

        mission_id = f"M-{int(time.time())}-{uuid.uuid4().hex[:6]}"
        now = int(time.time())
        obj = (objective or req).strip()
        inferred_unknowns = list(unknowns or [])
        if not acceptance_criteria:
            inferred_unknowns.append("Acceptance criteria not explicitly specified by operator.")
        if not scope:
            inferred_unknowns.append("Exact file/domain scope left general; confirm before broad edits.")

        default_constraints = ["cost_floor=$0.00", f"autonomy_mode={autonomy_mode}"]
        merged_constraints = sorted(set(default_constraints + list(constraints or [])))

        conn = _connect(self.paths)
        try:
            _begin_immediate(conn)
            try:
                conn.execute(
                    """
                INSERT INTO missions (
                    mission_id, created_at, updated_at, original_request, objective,
                    scope_json, exclusions_json, constraints_json, autonomy_mode, risk_class,
                    deliverables_json, acceptance_criteria_json, unknowns_json, priority,
                    state, revision, task_family, capability_ring, resource_budget_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', 1, ?, ?, ?)
                """,
                (
                    mission_id,
                    now,
                    now,
                    req,
                    obj,
                    fast_json.dumps(scope or []),
                    fast_json.dumps(exclusions or []),
                    fast_json.dumps(merged_constraints),
                    autonomy_mode,
                    risk_class,
                    fast_json.dumps(deliverables or []),
                    fast_json.dumps(acceptance_criteria or []),
                    fast_json.dumps(inferred_unknowns),
                    int(priority),
                    task_family.strip() or "general",
                    int(capability_ring),
                    fast_json.dumps(resource_budget or {"max_cost_usd": 0.0, "max_retries": 2}),
                ),
            )
                _append_event(
                    conn,
                    mission_id,
                    "MISSION_CREATED",
                    {"objective": obj, "task_family": task_family, "autonomy_mode": autonomy_mode},
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

        return self.get_mission(mission_id)

    def get_mission(self, mission_id: str) -> dict[str, Any]:
        conn = _connect(self.paths)
        try:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if not row:
                raise KeyError(f"Mission not found: {mission_id}")
            tasks = [dict(r) for r in conn.execute("SELECT * FROM tasks WHERE mission_id = ? ORDER BY rowid ASC", (mission_id,)).fetchall()]
            problems = [dict(r) for r in conn.execute("SELECT * FROM problem_state WHERE mission_id = ? ORDER BY severity DESC, rowid ASC", (mission_id,)).fetchall()]
            approvals = [dict(r) for r in conn.execute("SELECT * FROM approvals WHERE mission_id = ? ORDER BY created_at DESC", (mission_id,)).fetchall()]
        finally:
            conn.close()

        m = dict(row)
        for k in (
            "scope_json",
            "exclusions_json",
            "constraints_json",
            "deliverables_json",
            "acceptance_criteria_json",
            "unknowns_json",
            "resource_budget_json",
            "completion_record_json",
            "queue_meta_json",
        ):
            if k in m:
                m[k.replace("_json", "")] = fast_json.loads(m.pop(k))
        for t in tasks:
            t["dependencies"] = fast_json.loads(t.pop("dependencies_json"))
            t["acceptance_criteria"] = fast_json.loads(t.pop("acceptance_criteria_json"))
            t["result"] = fast_json.loads(t.pop("result_json"))
            t["failure_record"] = fast_json.loads(t.pop("failure_record_json"))
        for pr in problems:
            pr["hypotheses"] = fast_json.loads(pr.pop("hypotheses_json"))
            pr["evidence_refs"] = fast_json.loads(pr.pop("evidence_refs_json"))
        m["tasks"] = tasks
        m["problems"] = problems
        m["approvals"] = approvals
        return m

    def list_missions(self, state: str | None = None, limit: int = 20, offset: int = 0) -> list[dict[str, Any]]:
        limit = max(0, min(100, int(limit)))
        offset = max(0, int(offset))
        conn = _connect(self.paths)
        try:
            if state:
                rows = conn.execute(
                    "SELECT mission_id, objective, task_family, state, revision, priority, updated_at FROM missions WHERE state = ? ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                    (state, limit, offset),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT mission_id, objective, task_family, state, revision, priority, updated_at FROM missions ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def update_mission_state(
        self,
        mission_id: str,
        new_state: str,
        completion_record: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if new_state not in VALID_MISSION_STATES:
            raise ValueError(f"Invalid mission state: {new_state}")
        if new_state == "COMPLETED" and not completion_record:
            raise ValueError("Evidence before assertion: COMPLETED state requires a completion_record.")

        now = int(time.time())
        conn = _connect(self.paths)
        try:
            cur = conn.execute(
                """
                UPDATE missions
                SET state = ?, revision = revision + 1, updated_at = ?,
                    completion_record_json = CASE WHEN ? != '' THEN ? ELSE completion_record_json END
                WHERE mission_id = ?
                """,
                (
                    new_state,
                    now,
                    fast_json.dumps(completion_record) if completion_record else "",
                    fast_json.dumps(completion_record or {}),
                    mission_id,
                ),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Mission not found: {mission_id}")
            _append_event(conn, mission_id, "MISSION_STATE", {"state": new_state})
            conn.commit()
        finally:
            conn.close()
        return self.get_mission(mission_id)

    # --- Pro² Agent Problem State (#7) ---
    def add_problem(
        self,
        mission_id: str,
        blocker: str,
        *,
        severity: int = 7,
        hypotheses: list[dict[str, Any]] | None = None,
        evidence_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        pid = f"P-{uuid.uuid4().hex[:8]}"
        now = int(time.time())
        hyps = []
        for idx, h in enumerate(hypotheses or [], 1):
            hyps.append(
                {
                    "id": h.get("id") or f"H{idx}",
                    "proposal": h.get("proposal", ""),
                    "expected_benefit": _safe_float(h.get("expected_benefit"), 0.5),
                    "status": h.get("status", "CANDIDATE"),
                    "test_result": h.get("test_result", ""),
                }
            )
        hyps.sort(key=lambda x: x["expected_benefit"], reverse=True)

        conn = _connect(self.paths)
        try:
            conn.execute(
                """
                INSERT INTO problem_state
                    (problem_id, mission_id, blocker, severity, status, hypotheses_json, evidence_refs_json, updated_at)
                VALUES (?, ?, ?, ?, 'OPEN', ?, ?, ?)
                """,
                (
                    pid,
                    mission_id,
                    blocker.strip(),
                    max(1, min(10, int(severity))),
                    fast_json.dumps(hyps, ensure_ascii=False),
                    fast_json.dumps(evidence_refs or []),
                    now,
                ),
            )
            _append_event(conn, mission_id, "PROBLEM_ADDED", {"problem_id": pid, "blocker": blocker[:160]})
            conn.commit()
        finally:
            conn.close()
        return {"problem_id": pid, "mission_id": mission_id, "blocker": blocker, "severity": max(1, min(10, int(severity))), "hypotheses": hyps}

    def update_problem(
        self,
        problem_id: str,
        *,
        status: str | None = None,
        hypothesis_id: str | None = None,
        hypothesis_status: str | None = None,
        test_result: str | None = None,
        new_benefit: float | None = None,
        evidence_ref: str | None = None,
    ) -> dict[str, Any]:
        if status and status not in VALID_PROBLEM_STATES:
            raise ValueError(f"Invalid problem status: {status}")
        now = int(time.time())
        conn = _connect(self.paths)
        try:
            row = conn.execute("SELECT * FROM problem_state WHERE problem_id = ?", (problem_id,)).fetchone()
            if not row:
                raise KeyError(f"Problem not found: {problem_id}")
            hyps = fast_json.loads(row["hypotheses_json"])
            refs = fast_json.loads(row["evidence_refs_json"])
            if hypothesis_id:
                for h in hyps:
                    if h["id"] == hypothesis_id:
                        if hypothesis_status:
                            h["status"] = hypothesis_status
                        if test_result is not None:
                            h["test_result"] = test_result
                        if new_benefit is not None:
                            h["expected_benefit"] = float(new_benefit)
                hyps.sort(key=lambda x: x.get("expected_benefit", 0.0), reverse=True)
            if evidence_ref and evidence_ref not in refs:
                refs.append(evidence_ref)
            new_status = status or row["status"]
            conn.execute(
                """
                UPDATE problem_state
                SET status = ?, hypotheses_json = ?, evidence_refs_json = ?, updated_at = ?
                WHERE problem_id = ?
                """,
                (new_status, fast_json.dumps(hyps, ensure_ascii=False), fast_json.dumps(refs), now, problem_id),
            )
            _append_event(
                conn,
                row["mission_id"],
                "PROBLEM_UPDATED",
                {"problem_id": problem_id, "status": new_status, "hypothesis_id": hypothesis_id},
            )
            conn.commit()
            return {
                "problem_id": problem_id,
                "mission_id": row["mission_id"],
                "status": new_status,
                "hypotheses": hyps,
                "evidence_refs": refs,
            }
        finally:
            conn.close()

    # --- Task Graph & Idempotency ---
    def add_task(
        self,
        mission_id: str,
        objective: str,
        *,
        owner: str = "worker",
        problem_id: str = "",
        dependencies: list[str] | None = None,
        acceptance_criteria: list[str] | None = None,
        capability_ring: int = R2_WORKSPACE,
        retry_max: int = 2,
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        tid = f"T-{uuid.uuid4().hex[:8]}"
        now = int(time.time())
        conn = _connect(self.paths)
        try:
            conn.execute(
                """
                INSERT INTO tasks (
                    task_id, mission_id, problem_id, objective, owner, dependencies_json,
                    acceptance_criteria_json, capability_ring, retry_max, idempotency_key,
                    state, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)
                """,
                (
                    tid,
                    mission_id,
                    problem_id,
                    objective.strip(),
                    owner,
                    fast_json.dumps(dependencies or []),
                    fast_json.dumps(acceptance_criteria or []),
                    int(capability_ring),
                    max(0, int(retry_max)),
                    idempotency_key or f"{mission_id}:{tid}",
                    now,
                ),
            )
            _append_event(conn, mission_id, "TASK_ADDED", {"task_id": tid, "problem_id": problem_id, "objective": objective[:160]})
            conn.commit()
        finally:
            conn.close()
        return {"task_id": tid, "mission_id": mission_id, "problem_id": problem_id, "state": "PENDING"}

    def _verify_fencing_locked(
        self,
        conn: sqlite3.Connection,
        mission_id: str,
        *,
        worker_id: str = "",
        fencing_token: int | None = None,
        now_ts: float | None = None,
    ) -> sqlite3.Row:
        row = conn.execute(
            "SELECT mission_id, state, lease_owner, lease_expires_at, fencing_token, attempt_id, revision, reconcile_status FROM missions WHERE mission_id = ?",
            (mission_id,),
        ).fetchone()
        if not row:
            raise KeyError(f"Mission not found: {mission_id}")
        now = float(time.time() if now_ts is None else now_ts)
        if fencing_token is not None:
            current_tok = int(row["fencing_token"] or 0)
            if int(fencing_token) != current_tok:
                _append_event(
                    conn,
                    mission_id,
                    "STALE_WORKER_REJECTED",
                    {"worker_id": worker_id, "presented_token": int(fencing_token), "current_token": current_tok},
                )
                conn.execute("COMMIT")
                raise StaleWorkerError(
                    f"Stale fencing token for {mission_id}: presented={fencing_token} current={current_tok}"
                )
            if worker_id and row["lease_owner"] and row["lease_owner"] != worker_id:
                _append_event(
                    conn,
                    mission_id,
                    "STALE_WORKER_REJECTED",
                    {"worker_id": worker_id, "lease_owner": row["lease_owner"], "token": current_tok},
                )
                conn.execute("COMMIT")
                raise StaleWorkerError(
                    f"Lease owner mismatch for {mission_id}: presented={worker_id} owner={row['lease_owner']}"
                )
            exp = float(row["lease_expires_at"] or 0.0)
            if exp > 0.0 and exp < now:
                _append_event(
                    conn,
                    mission_id,
                    "STALE_WORKER_REJECTED",
                    {"worker_id": worker_id, "reason": "lease_expired", "token": current_tok},
                )
                conn.execute("COMMIT")
                raise StaleWorkerError(f"Lease expired for {mission_id}: expired_at={exp} now={now}")
        return row

    def claim_mission(
        self,
        mission_id: str,
        worker_id: str,
        *,
        lease_ttl_s: float = 30.0,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Atomically claim a mission lease with a monotonic fencing token and unique attempt_id."""
        if not worker_id or not str(worker_id).strip():
            raise ValueError("worker_id must be non-empty")
        now = float(time.time() if now_ts is None else now_ts)
        ttl = max(0.05, float(lease_ttl_s))
        attempt_id = f"ATT-{uuid.uuid4().hex[:12]}"
        conn = _connect(self.paths)
        try:
            _begin_immediate(conn)
            try:
                row = conn.execute(
                    "SELECT mission_id, state, lease_owner, lease_expires_at, fencing_token, attempt_id, reconcile_status FROM missions WHERE mission_id = ?",
                    (mission_id,),
                ).fetchone()
                if not row:
                    conn.execute("ROLLBACK")
                    raise KeyError(f"Mission not found: {mission_id}")
                if row["state"] in ("COMPLETED", "CANCELLED"):
                    conn.execute("ROLLBACK")
                    return {"claimed": False, "reason": f"terminal_state:{row['state']}", "mission_id": mission_id}
                cur_owner = str(row["lease_owner"] or "")
                cur_exp = float(row["lease_expires_at"] or 0.0)
                if cur_owner and cur_exp > now:
                    conn.execute("ROLLBACK")
                    return {
                        "claimed": False,
                        "reason": "lease_held",
                        "mission_id": mission_id,
                        "lease_owner": cur_owner,
                        "lease_expires_at": cur_exp,
                        "fencing_token": int(row["fencing_token"] or 0),
                    }
                new_tok = int(row["fencing_token"] or 0) + 1
                new_exp = now + ttl
                reclaimed = bool(cur_owner)
                conn.execute(
                    """
                    UPDATE missions
                    SET lease_owner = ?, lease_expires_at = ?, fencing_token = ?,
                        attempt_id = ?, updated_at = ?
                    WHERE mission_id = ?
                    """,
                    (worker_id, new_exp, new_tok, attempt_id, int(now), mission_id),
                )
                _append_event(
                    conn,
                    mission_id,
                    "LEASE_RECLAIMED" if reclaimed else "LEASE_CLAIMED",
                    {
                        "worker_id": worker_id,
                        "attempt_id": attempt_id,
                        "fencing_token": new_tok,
                        "lease_expires_at": new_exp,
                        "prev_owner": cur_owner,
                    },
                )
                conn.execute("COMMIT")
                return {
                    "claimed": True,
                    "reclaimed": reclaimed,
                    "mission_id": mission_id,
                    "worker_id": worker_id,
                    "attempt_id": attempt_id,
                    "fencing_token": new_tok,
                    "lease_expires_at": new_exp,
                    "reconcile_status": str(row["reconcile_status"] or ""),
                }
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def heartbeat_lease(
        self,
        mission_id: str,
        worker_id: str,
        fencing_token: int,
        *,
        lease_ttl_s: float = 30.0,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Extend an active lease only if worker_id and fencing_token still match."""
        now = float(time.time() if now_ts is None else now_ts)
        new_exp = now + max(0.05, float(lease_ttl_s))
        conn = _connect(self.paths)
        try:
            _begin_immediate(conn)
            try:
                self._verify_fencing_locked(conn, mission_id, worker_id=worker_id, fencing_token=fencing_token, now_ts=now)
                conn.execute(
                    "UPDATE missions SET lease_expires_at = ?, updated_at = ? WHERE mission_id = ? AND fencing_token = ?",
                    (new_exp, int(now), mission_id, int(fencing_token)),
                )
                conn.execute("COMMIT")
                return {"ok": True, "mission_id": mission_id, "fencing_token": int(fencing_token), "lease_expires_at": new_exp}
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def release_lease(self, mission_id: str, worker_id: str, fencing_token: int) -> bool:
        """Release a mission lease only if held by the matching worker and fencing token."""
        conn = _connect(self.paths)
        try:
            _begin_immediate(conn)
            try:
                cur = conn.execute(
                    """
                    UPDATE missions
                    SET lease_owner = '', lease_expires_at = 0.0, updated_at = ?
                    WHERE mission_id = ? AND lease_owner = ? AND fencing_token = ?
                    """,
                    (int(time.time()), mission_id, worker_id, int(fencing_token)),
                )
                if cur.rowcount == 1:
                    _append_event(conn, mission_id, "LEASE_RELEASED", {"worker_id": worker_id, "fencing_token": int(fencing_token)})
                conn.execute("COMMIT")
                return cur.rowcount == 1
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def commit_stage(
        self,
        mission_id: str,
        stage: str,
        idempotency_key: str,
        payload: dict[str, Any],
        *,
        worker_id: str = "",
        fencing_token: int | None = None,
        attempt_id: str = "",
    ) -> dict[str, Any]:
        """Atomically commit a mission stage result guarded by idempotency_key and fencing token."""
        payload_str = fast_json.dumps(payload, sort_keys=True, ensure_ascii=False)
        phash = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()[:16]
        now = float(time.time())
        cid = f"STG-{uuid.uuid4().hex[:10]}"
        conn = _connect(self.paths)
        try:
            _begin_immediate(conn)
            try:
                existing = conn.execute(
                    "SELECT commit_id, stage, payload_hash, payload_json, fencing_token, attempt_id FROM mission_stage_commits WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing:
                    conn.execute("COMMIT")
                    return {
                        "replayed": True,
                        "committed": False,
                        "commit_id": existing["commit_id"],
                        "mission_id": mission_id,
                        "stage": existing["stage"],
                        "payload_hash": existing["payload_hash"],
                        "payload": fast_json.loads(existing["payload_json"]),
                        "fencing_token": int(existing["fencing_token"] or 0),
                    }
                mrow = self._verify_fencing_locked(conn, mission_id, worker_id=worker_id, fencing_token=fencing_token, now_ts=now)
                eff_tok = int(mrow["fencing_token"] if fencing_token is None else fencing_token)
                eff_att = attempt_id or str(mrow["attempt_id"] or "")
                conn.execute(
                    """
                    INSERT INTO mission_stage_commits
                        (commit_id, mission_id, stage, idempotency_key, attempt_id, fencing_token, payload_hash, payload_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (cid, mission_id, stage, idempotency_key, eff_att, eff_tok, phash, payload_str, now),
                )
                conn.execute(
                    "UPDATE missions SET revision = revision + 1, updated_at = ? WHERE mission_id = ?",
                    (int(now), mission_id),
                )
                _append_event(
                    conn,
                    mission_id,
                    "STAGE_COMMITTED",
                    {"commit_id": cid, "stage": stage, "idempotency_key": idempotency_key, "payload_hash": phash, "fencing_token": eff_tok},
                )
                conn.execute("COMMIT")
                return {
                    "replayed": False,
                    "committed": True,
                    "commit_id": cid,
                    "mission_id": mission_id,
                    "stage": stage,
                    "payload_hash": phash,
                    "payload": payload,
                    "fencing_token": eff_tok,
                    "attempt_id": eff_att,
                }
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def list_stage_commits(self, mission_id: str) -> list[dict[str, Any]]:
        conn = _connect(self.paths, read_only=True)
        try:
            rows = conn.execute(
                "SELECT commit_id, mission_id, stage, idempotency_key, attempt_id, fencing_token, payload_hash, payload_json, created_at FROM mission_stage_commits WHERE mission_id = ? ORDER BY created_at ASC, rowid ASC",
                (mission_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["payload"] = fast_json.loads(d.pop("payload_json"))
                out.append(d)
            return out
        finally:
            conn.close()

    def begin_consequential_effect(
        self,
        mission_id: str,
        idempotency_key: str,
        op_name: str,
        *,
        task_id: str = "",
        worker_id: str = "",
        fencing_token: int | None = None,
        attempt_id: str = "",
        effect_ref: str = "",
    ) -> dict[str, Any]:
        """Write-ahead intent before an external/consequential side effect. Never blind-retries uncertain effects."""
        now = float(time.time())
        rid = f"RCP-{uuid.uuid4().hex[:10]}"
        conn = _connect(self.paths)
        try:
            _begin_immediate(conn)
            try:
                existing = conn.execute(
                    "SELECT status, phase, result_hash, result_json, attempt_id, fencing_token FROM operation_ledger WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing:
                    st = str(existing["status"] or "")
                    ph = str(existing["phase"] or "")
                    if st == "COMMITTED" or ph == "RECONCILED_APPLIED":
                        conn.execute("COMMIT")
                        return {
                            "execute": False,
                            "replayed": True,
                            "requires_reconciliation": False,
                            "status": st,
                            "phase": ph,
                            "idempotency_key": idempotency_key,
                            "result": fast_json.loads(existing["result_json"]),
                            "result_hash": existing["result_hash"],
                        }
                    if ph in ("EFFECT_STARTED", "PENDING_RECONCILIATION") or st in ("EFFECT_STARTED", "PENDING_RECONCILIATION"):
                        conn.execute("COMMIT")
                        return {
                            "execute": False,
                            "replayed": False,
                            "requires_reconciliation": True,
                            "status": st,
                            "phase": "PENDING_RECONCILIATION",
                            "idempotency_key": idempotency_key,
                            "prior_attempt_id": str(existing["attempt_id"] or ""),
                        }
                mrow = self._verify_fencing_locked(conn, mission_id, worker_id=worker_id, fencing_token=fencing_token, now_ts=now)
                eff_tok = int(mrow["fencing_token"] if fencing_token is None else fencing_token)
                eff_att = attempt_id or str(mrow["attempt_id"] or f"ATT-{uuid.uuid4().hex[:8]}")
                conn.execute(
                    """
                    INSERT OR REPLACE INTO operation_ledger
                        (idempotency_key, mission_id, task_id, op_name, status, result_hash, result_json, created_at, fencing_token, attempt_id, phase, reconcile_note, updated_at)
                    VALUES (?, ?, ?, ?, 'EFFECT_STARTED', '', '{}', ?, ?, ?, 'EFFECT_STARTED', '', ?)
                    """,
                    (idempotency_key, mission_id, task_id, op_name, int(now), eff_tok, eff_att, int(now)),
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO effect_receipts
                        (receipt_id, idempotency_key, mission_id, task_id, attempt_id, fencing_token, effect_ref, receipt_hash, status, reconcile_note, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, '', 'PENDING_RECONCILIATION', '', ?, ?)
                    """,
                    (rid, idempotency_key, mission_id, task_id, eff_att, eff_tok, effect_ref, now, now),
                )
                conn.execute(
                    "UPDATE missions SET reconcile_status = 'PENDING_RECONCILIATION', updated_at = ? WHERE mission_id = ?",
                    (int(now), mission_id),
                )
                _append_event(
                    conn,
                    mission_id,
                    "EFFECT_STARTED",
                    {"idempotency_key": idempotency_key, "op_name": op_name, "attempt_id": eff_att, "fencing_token": eff_tok, "effect_ref": effect_ref},
                )
                conn.execute("COMMIT")
                return {
                    "execute": True,
                    "replayed": False,
                    "requires_reconciliation": False,
                    "status": "EFFECT_STARTED",
                    "phase": "EFFECT_STARTED",
                    "idempotency_key": idempotency_key,
                    "attempt_id": eff_att,
                    "fencing_token": eff_tok,
                    "receipt_id": rid,
                }
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def record_effect_receipt(
        self,
        mission_id: str,
        idempotency_key: str,
        result: dict[str, Any],
        *,
        task_id: str = "",
        worker_id: str = "",
        fencing_token: int | None = None,
        attempt_id: str = "",
        effect_ref: str = "",
    ) -> dict[str, Any]:
        """Atomically persist receipt for a completed consequential effect."""
        result_str = fast_json.dumps(result, sort_keys=True, ensure_ascii=False)
        rhash = hashlib.sha256(result_str.encode("utf-8")).hexdigest()[:16]
        now = float(time.time())
        conn = _connect(self.paths)
        try:
            _begin_immediate(conn)
            try:
                existing = conn.execute(
                    "SELECT status, result_hash, result_json FROM operation_ledger WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing and existing["status"] == "COMMITTED":
                    conn.execute("COMMIT")
                    return {
                        "replayed": True,
                        "committed": False,
                        "idempotency_key": idempotency_key,
                        "result_hash": existing["result_hash"],
                        "result": fast_json.loads(existing["result_json"]),
                    }
                mrow = self._verify_fencing_locked(conn, mission_id, worker_id=worker_id, fencing_token=fencing_token, now_ts=now)
                eff_tok = int(mrow["fencing_token"] if fencing_token is None else fencing_token)
                eff_att = attempt_id or str(mrow["attempt_id"] or "")
                conn.execute(
                    """
                    UPDATE operation_ledger
                    SET status = 'COMMITTED', phase = 'COMMITTED', result_hash = ?, result_json = ?,
                        fencing_token = ?, attempt_id = ?, updated_at = ?
                    WHERE idempotency_key = ?
                    """,
                    (rhash, result_str, eff_tok, eff_att, int(now), idempotency_key),
                )
                rc_cur = conn.execute(
                    """
                    UPDATE effect_receipts
                    SET status = 'APPLIED', receipt_hash = ?, effect_ref = CASE WHEN ? != '' THEN ? ELSE effect_ref END,
                        updated_at = ?
                    WHERE idempotency_key = ?
                    """,
                    (rhash, effect_ref, effect_ref, now, idempotency_key),
                )
                if rc_cur.rowcount == 0:
                    conn.execute(
                        """
                        INSERT INTO effect_receipts
                            (receipt_id, idempotency_key, mission_id, task_id, attempt_id, fencing_token, effect_ref, receipt_hash, status, reconcile_note, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'APPLIED', '', ?, ?)
                        """,
                        (f"RCP-{uuid.uuid4().hex[:10]}", idempotency_key, mission_id, task_id, eff_att, eff_tok, effect_ref, rhash, now, now),
                    )
                if task_id:
                    conn.execute(
                        "UPDATE tasks SET state = 'COMPLETED', result_json = ?, updated_at = ? WHERE task_id = ?",
                        (result_str, int(now), task_id),
                    )
                rem = conn.execute(
                    "SELECT COUNT(*) FROM operation_ledger WHERE mission_id = ? AND phase IN ('EFFECT_STARTED', 'PENDING_RECONCILIATION')",
                    (mission_id,),
                ).fetchone()[0]
                if int(rem) == 0:
                    conn.execute("UPDATE missions SET reconcile_status = '', updated_at = ? WHERE mission_id = ?", (int(now), mission_id))
                _append_event(
                    conn,
                    mission_id,
                    "EFFECT_RECEIPT_COMMITTED",
                    {"idempotency_key": idempotency_key, "result_hash": rhash, "fencing_token": eff_tok, "effect_ref": effect_ref},
                )
                conn.execute("COMMIT")
                return {
                    "replayed": False,
                    "committed": True,
                    "idempotency_key": idempotency_key,
                    "result_hash": rhash,
                    "result": result,
                    "fencing_token": eff_tok,
                }
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def reconcile_effect(
        self,
        mission_id: str,
        idempotency_key: str,
        *,
        observed_applied: bool,
        result: dict[str, Any] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Resolve an uncertain effect after inspecting the real target boundary (never blind guess)."""
        now = float(time.time())
        new_status = "COMMITTED" if observed_applied else "RECONCILED_NOT_APPLIED"
        new_phase = "RECONCILED_APPLIED" if observed_applied else "RECONCILED_NOT_APPLIED"
        rc_status = "RECONCILED_APPLIED" if observed_applied else "RECONCILED_NOT_APPLIED"
        res_payload = result if result is not None else {"reconciled": True, "observed_applied": observed_applied, "note": note}
        result_str = fast_json.dumps(res_payload, sort_keys=True, ensure_ascii=False)
        rhash = hashlib.sha256(result_str.encode("utf-8")).hexdigest()[:16]
        conn = _connect(self.paths)
        try:
            _begin_immediate(conn)
            try:
                cur = conn.execute(
                    """
                    UPDATE operation_ledger
                    SET status = ?, phase = ?, result_hash = ?, result_json = ?, reconcile_note = ?, updated_at = ?
                    WHERE idempotency_key = ? AND mission_id = ?
                    """,
                    (new_status, new_phase, rhash, result_str, note[:240], int(now), idempotency_key, mission_id),
                )
                if cur.rowcount == 0:
                    conn.execute("ROLLBACK")
                    raise KeyError(f"Operation not found for reconciliation: {idempotency_key}")
                conn.execute(
                    "UPDATE effect_receipts SET status = ?, receipt_hash = ?, reconcile_note = ?, updated_at = ? WHERE idempotency_key = ?",
                    (rc_status, rhash, note[:240], now, idempotency_key),
                )
                rem = conn.execute(
                    "SELECT COUNT(*) FROM operation_ledger WHERE mission_id = ? AND phase IN ('EFFECT_STARTED', 'PENDING_RECONCILIATION')",
                    (mission_id,),
                ).fetchone()[0]
                if int(rem) == 0:
                    conn.execute(
                        "UPDATE missions SET reconcile_status = ?, updated_at = ? WHERE mission_id = ?",
                        (rc_status, int(now), mission_id),
                    )
                _append_event(
                    conn,
                    mission_id,
                    "EFFECT_RECONCILED",
                    {"idempotency_key": idempotency_key, "observed_applied": observed_applied, "note": note[:160]},
                )
                conn.execute("COMMIT")
                return {
                    "ok": True,
                    "mission_id": mission_id,
                    "idempotency_key": idempotency_key,
                    "status": new_status,
                    "phase": new_phase,
                    "observed_applied": observed_applied,
                    "result_hash": rhash,
                }
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def list_uncertain_effects(self, mission_id: str | None = None) -> list[dict[str, Any]]:
        conn = _connect(self.paths, read_only=True)
        try:
            if mission_id:
                rows = conn.execute(
                    "SELECT idempotency_key, mission_id, task_id, op_name, status, phase, attempt_id, fencing_token, updated_at FROM operation_ledger WHERE mission_id = ? AND phase IN ('EFFECT_STARTED', 'PENDING_RECONCILIATION') ORDER BY created_at ASC",
                    (mission_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT idempotency_key, mission_id, task_id, op_name, status, phase, attempt_id, fencing_token, updated_at FROM operation_ledger WHERE phase IN ('EFFECT_STARTED', 'PENDING_RECONCILIATION') ORDER BY created_at ASC"
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def recover_expired_leases(self, *, now_ts: float | None = None) -> dict[str, Any]:
        """Scan after crash/reboot: mark expired leases reclaimable and flag uncertain effects for reconciliation."""
        now = float(time.time() if now_ts is None else now_ts)
        conn = _connect(self.paths)
        try:
            _begin_immediate(conn)
            try:
                expired = conn.execute(
                    "SELECT mission_id, lease_owner, fencing_token, attempt_id FROM missions WHERE lease_owner != '' AND lease_expires_at <= ?",
                    (now,),
                ).fetchall()
                expired_ids = [r["mission_id"] for r in expired]
                for r in expired:
                    _append_event(
                        conn,
                        r["mission_id"],
                        "LEASE_EXPIRED_RECOVERED",
                        {"prev_owner": r["lease_owner"], "fencing_token": int(r["fencing_token"] or 0), "attempt_id": r["attempt_id"]},
                    )
                uncertain = conn.execute(
                    "SELECT idempotency_key, mission_id, op_name, attempt_id FROM operation_ledger WHERE phase = 'EFFECT_STARTED'"
                ).fetchall()
                for u in uncertain:
                    conn.execute(
                        "UPDATE operation_ledger SET phase = 'PENDING_RECONCILIATION', status = 'PENDING_RECONCILIATION', updated_at = ? WHERE idempotency_key = ?",
                        (int(now), u["idempotency_key"]),
                    )
                    conn.execute(
                        "UPDATE effect_receipts SET status = 'PENDING_RECONCILIATION', updated_at = ? WHERE idempotency_key = ?",
                        (now, u["idempotency_key"]),
                    )
                    conn.execute(
                        "UPDATE missions SET reconcile_status = 'PENDING_RECONCILIATION', updated_at = ? WHERE mission_id = ?",
                        (int(now), u["mission_id"]),
                    )
                conn.execute("COMMIT")
                return {
                    "expired_missions": expired_ids,
                    "pending_reconciliation": [dict(u) for u in uncertain],
                }
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def execute_idempotent(
        self,
        mission_id: str,
        task_id: str,
        idempotency_key: str,
        op_name: str,
        fn: Callable[[], dict[str, Any]],
        *,
        worker_id: str = "",
        fencing_token: int | None = None,
        attempt_id: str = "",
    ) -> dict[str, Any]:
        """Run a side-effecting operation at most once per idempotency_key (fenced & reconciliation-safe)."""
        pre = self.begin_consequential_effect(
            mission_id,
            idempotency_key,
            op_name,
            task_id=task_id,
            worker_id=worker_id,
            fencing_token=fencing_token,
            attempt_id=attempt_id,
        )
        if pre.get("replayed"):
            return {
                "replayed": True,
                "executed": False,
                "idempotency_key": idempotency_key,
                "result": pre["result"],
                "result_hash": pre["result_hash"],
            }
        if pre.get("requires_reconciliation"):
            return {
                "replayed": False,
                "executed": False,
                "requires_reconciliation": True,
                "idempotency_key": idempotency_key,
                "status": "PENDING_RECONCILIATION",
                "prior_attempt_id": pre.get("prior_attempt_id", ""),
            }

        result = fn()
        rec = self.record_effect_receipt(
            mission_id,
            idempotency_key,
            result,
            task_id=task_id,
            worker_id=worker_id,
            fencing_token=fencing_token,
            attempt_id=attempt_id or str(pre.get("attempt_id") or ""),
        )
        return {
            "replayed": bool(rec.get("replayed")),
            "executed": not bool(rec.get("replayed")),
            "idempotency_key": idempotency_key,
            "result": rec["result"],
            "result_hash": rec["result_hash"],
        }

    # --- Canonical queue projection helpers (for exocortex/mission_queue.py) ---
    def list_queue_items(self) -> list[dict[str, Any]]:
        conn = _connect(self.paths, read_only=True)
        try:
            rows = conn.execute(
                "SELECT mission_id, objective, queue_meta_json, lease_owner, lease_expires_at, fencing_token, attempt_id, reconcile_status FROM missions WHERE queue_meta_json != '{}' ORDER BY created_at ASC, rowid ASC"
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                meta = fast_json.loads(r["queue_meta_json"])
                if isinstance(meta, dict) and meta.get("id"):
                    meta.setdefault("goal", r["objective"])
                    meta["fencing_token"] = int(r["fencing_token"] or 0)
                    meta["lease_owner"] = str(r["lease_owner"] or "")
                    meta["lease_expires_at"] = float(r["lease_expires_at"] or 0.0)
                    if r["reconcile_status"]:
                        meta["reconcile_status"] = str(r["reconcile_status"])
                    out.append(meta)
            return out
        finally:
            conn.close()

    def upsert_queue_item(self, item: dict[str, Any]) -> dict[str, Any]:
        mid = str(item["id"])
        goal = str(item.get("goal") or mid).strip() or mid
        status = str(item.get("status") or "queued")
        state_map = {
            "queued": "ACTIVE",
            "in_progress": "ACTIVE",
            "delivered": "VERIFIED",
            "escalated": "WAITING_APPROVAL",
            "rejected": "CANCELLED",
        }
        mstate = state_map.get(status, "ACTIVE")
        now = int(time.time())
        meta_json = fast_json.dumps(item, ensure_ascii=False, sort_keys=True)
        conn = _connect(self.paths)
        try:
            _begin_immediate(conn)
            try:
                cur = conn.execute(
                    """
                    UPDATE missions
                    SET objective = ?, state = ?, revision = revision + 1, updated_at = ?, queue_meta_json = ?
                    WHERE mission_id = ?
                    """,
                    (goal, mstate, now, meta_json, mid),
                )
                if cur.rowcount == 0:
                    conn.execute(
                        """
                        INSERT INTO missions (
                            mission_id, created_at, updated_at, original_request, objective,
                            state, revision, task_family, capability_ring, priority, queue_meta_json
                        ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                        """,
                        (
                            mid,
                            now,
                            now,
                            goal,
                            goal,
                            mstate,
                            str(item.get("domain") or "general"),
                            R2_WORKSPACE,
                            5,
                            meta_json,
                        ),
                    )
                    _append_event(conn, mid, "QUEUE_ITEM_CREATED", {"status": status, "tier": int(item.get("tier", 0))})
                else:
                    _append_event(conn, mid, "QUEUE_ITEM_UPDATED", {"status": status, "tier": int(item.get("tier", 0))})
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        return item

    # --- PREPARE_ONLY Approval Queue ---
    def request_approval(
        self,
        action_class: str,
        summary: str,
        command_or_payload: str,
        mission_id: str = "",
    ) -> dict[str, Any]:
        aid = f"APR-{uuid.uuid4().hex[:8]}"
        ahash = hashlib.sha256(command_or_payload.encode("utf-8")).hexdigest()[:16]
        now = int(time.time())
        conn = _connect(self.paths)
        try:
            conn.execute(
                """
                INSERT INTO approvals
                    (approval_id, mission_id, action_class, action_hash, summary, command_or_payload, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?)
                """,
                (aid, mission_id, action_class, ahash, summary[:240], command_or_payload, now),
            )
            if mission_id:
                _append_event(conn, mission_id, "APPROVAL_REQUESTED", {"approval_id": aid, "action_class": action_class})
            conn.commit()
        finally:
            conn.close()
        return {"approval_id": aid, "status": "PENDING", "action_class": action_class, "action_hash": ahash}

    def resolve_approval(self, approval_id: str, decision: str, note: str = "") -> dict[str, Any]:
        dec = decision.upper().strip()
        if dec not in ("APPROVED", "REJECTED"):
            raise ValueError("Approval decision must be APPROVED or REJECTED.")
        now = int(time.time())
        conn = _connect(self.paths)
        try:
            cur = conn.execute(
                "UPDATE approvals SET status = ?, resolved_at = ?, operator_note = ? WHERE approval_id = ?",
                (dec, now, note[:240], approval_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Approval ticket not found: {approval_id}")
            row = conn.execute("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
            if row["mission_id"]:
                _append_event(conn, row["mission_id"], f"APPROVAL_{dec}", {"approval_id": approval_id})
            conn.commit()
            return dict(row)
        finally:
            conn.close()

    def list_approvals(self, status: str | None = "PENDING") -> list[dict[str, Any]]:
        conn = _connect(self.paths)
        try:
            if status:
                rows = conn.execute(
                    "SELECT * FROM approvals WHERE status = ? ORDER BY created_at DESC", (status,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM approvals ORDER BY created_at DESC LIMIT 30").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # --- Cryptographic Crash-Safe Checkpoints (Appendix A.5) ---
    def create_checkpoint(self, mission_id: str, artifact_paths: list[str] | None = None) -> dict[str, Any]:
        mission = self.get_mission(mission_id)
        cid = f"CKP-{int(time.time())}-{uuid.uuid4().hex[:6]}"
        now = int(time.time())

        artifact_hashes: dict[str, str] = {}
        for ap in artifact_paths or []:
            fp = os.path.abspath(os.path.expanduser(ap))
            if os.path.isfile(fp):
                artifact_hashes[fp] = _file_sha256(fp)

        conn = _connect(self.paths)
        try:
            ev_row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS s FROM mission_events WHERE mission_id = ?", (mission_id,)
            ).fetchone()
            ev_seq = int(ev_row["s"])
            parent = mission.get("checkpoint_head", "")
            snapshot_str = fast_json.dumps(mission, sort_keys=True, ensure_ascii=False)
            art_str = fast_json.dumps(artifact_hashes, sort_keys=True, ensure_ascii=False)
            integrity_hash = hashlib.sha256(
                f"{cid}|{mission_id}|{mission['revision']}|{ev_seq}|{snapshot_str}|{art_str}".encode()
            ).hexdigest()

            conn.execute(
                """
                INSERT INTO checkpoints (
                    checkpoint_id, mission_id, revision, parent_checkpoint, event_sequence,
                    state_snapshot_json, artifact_hashes_json, integrity_hash, restore_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'NOT_TESTED', ?)
                """,
                (cid, mission_id, mission["revision"], parent, ev_seq, snapshot_str, art_str, integrity_hash, now),
            )
            conn.execute(
                "UPDATE missions SET checkpoint_head = ?, updated_at = ? WHERE mission_id = ?",
                (cid, now, mission_id),
            )
            _append_event(conn, mission_id, "CHECKPOINT_CREATED", {"checkpoint_id": cid, "integrity_hash": integrity_hash[:16]})
            conn.commit()
        finally:
            conn.close()

        return {
            "checkpoint_id": cid,
            "mission_id": mission_id,
            "revision": mission["revision"],
            "event_sequence": ev_seq,
            "integrity_hash": integrity_hash,
            "artifact_hashes": artifact_hashes,
        }

    def restore_checkpoint(self, checkpoint_id: str) -> dict[str, Any]:
        """Verify cryptographic integrity (fail-closed) and restore mission + tasks + problems."""
        conn = _connect(self.paths)
        try:
            row = conn.execute("SELECT * FROM checkpoints WHERE checkpoint_id = ?", (checkpoint_id,)).fetchone()
            if not row:
                raise KeyError(f"Checkpoint not found: {checkpoint_id}")

            expected = hashlib.sha256(
                f"{row['checkpoint_id']}|{row['mission_id']}|{row['revision']}|{row['event_sequence']}|{row['state_snapshot_json']}|{row['artifact_hashes_json']}".encode()
            ).hexdigest()
            if expected != row["integrity_hash"]:
                conn.execute("UPDATE checkpoints SET restore_status = 'REJECTED' WHERE checkpoint_id = ?", (checkpoint_id,))
                conn.commit()
                raise ValueError(f"Checkpoint integrity verification FAILED (tampered/corrupt): {checkpoint_id}")

            snap = fast_json.loads(row["state_snapshot_json"])
            now = int(time.time())
            mid = row["mission_id"]

            conn.execute(
                """
                UPDATE missions
                SET objective = ?, scope_json = ?, exclusions_json = ?, constraints_json = ?,
                    deliverables_json = ?, acceptance_criteria_json = ?, unknowns_json = ?,
                    state = ?, revision = ?, checkpoint_head = ?, updated_at = ?
                WHERE mission_id = ?
                """,
                (
                    snap["objective"],
                    fast_json.dumps(snap.get("scope", [])),
                    fast_json.dumps(snap.get("exclusions", [])),
                    fast_json.dumps(snap.get("constraints", [])),
                    fast_json.dumps(snap.get("deliverables", [])),
                    fast_json.dumps(snap.get("acceptance_criteria", [])),
                    fast_json.dumps(snap.get("unknowns", [])),
                    snap["state"],
                    int(snap["revision"]),
                    checkpoint_id,
                    now,
                    mid,
                ),
            )
            # Restore task & problem states cleanly
            conn.execute("DELETE FROM tasks WHERE mission_id = ?", (mid,))
            for t in snap.get("tasks", []):
                conn.execute(
                    """
                    INSERT INTO tasks (
                        task_id, mission_id, problem_id, objective, owner, dependencies_json,
                        acceptance_criteria_json, capability_ring, retry_max, retry_count,
                        idempotency_key, state, result_json, failure_record_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        t["task_id"],
                        mid,
                        t.get("problem_id", ""),
                        t["objective"],
                        t.get("owner", "worker"),
                        fast_json.dumps(t.get("dependencies", [])),
                        fast_json.dumps(t.get("acceptance_criteria", [])),
                        int(t.get("capability_ring", R2_WORKSPACE)),
                        int(t.get("retry_max", 2)),
                        int(t.get("retry_count", 0)),
                        t.get("idempotency_key", ""),
                        t["state"],
                        fast_json.dumps(t.get("result", {})),
                        fast_json.dumps(t.get("failure_record", {})),
                        int(t.get("updated_at", now)),
                    ),
                )
            conn.execute("DELETE FROM problem_state WHERE mission_id = ?", (mid,))
            for pr in snap.get("problems", []):
                conn.execute(
                    """
                    INSERT INTO problem_state
                        (problem_id, mission_id, blocker, severity, status, hypotheses_json, evidence_refs_json, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pr["problem_id"],
                        mid,
                        pr["blocker"],
                        int(pr.get("severity", 5)),
                        pr.get("status", "OPEN"),
                        fast_json.dumps(pr.get("hypotheses", []), ensure_ascii=False),
                        fast_json.dumps(pr.get("evidence_refs", [])),
                        int(pr.get("updated_at", now)),
                    ),
                )
            conn.execute("UPDATE checkpoints SET restore_status = 'VERIFIED' WHERE checkpoint_id = ?", (checkpoint_id,))
            _append_event(conn, mid, "CHECKPOINT_RESTORED", {"checkpoint_id": checkpoint_id, "revision": snap["revision"]})
            conn.commit()
        finally:
            conn.close()

        return {"status": "VERIFIED", "checkpoint_id": checkpoint_id, "mission_id": mid, "revision": snap["revision"]}

    def verify_event_chain(self) -> dict[str, Any]:
        """Verify cryptographic hash chain across all mission events."""
        conn = _connect(self.paths)
        try:
            rows = conn.execute("SELECT * FROM mission_events ORDER BY seq ASC").fetchall()
        finally:
            conn.close()
        prev = "0" * 64
        for r in rows:
            if r["prev_hash"] != prev:
                return {"ok": False, "broken_at_seq": r["seq"], "checked": len(rows)}
            calc = hashlib.sha256(
                f"{r['prev_hash']}|{r['mission_id']}|{r['event_type']}|{r['ts']}|{r['payload_json']}".encode()
            ).hexdigest()
            if calc != r["event_hash"]:
                return {"ok": False, "broken_at_seq": r["seq"], "checked": len(rows)}
            prev = r["event_hash"]
        return {"ok": True, "checked": len(rows), "head_hash": prev[:16]}
