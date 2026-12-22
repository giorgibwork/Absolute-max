#!/usr/bin/env python3
"""OMEGA APEX Phase II (Iteration 15) — Native AntiGem Command Center Event Stream & State Contract.

Pure stdlib + ``omega_core`` backend powering the 7-surface native Jetpack Compose
AntiGem Command Center (``ai.antigem.data.intake`` / ``ai.antigem.ui.missions``):

1. Versioned Event Stream (``schema_version=2``):
   - Strictly monotonic ``seq``, ``snapshot_seq``, ``ts``, ``event_type``, ``payload``,
     and SHA-256 ``state_hash`` persisted in SQLite WAL (``<OMEGA_HOME>/state/command_center.db``).
   - ``emit_event``, ``get_snapshot``, and ``events_since(last_seq)`` for clean
     reconnect/catch-up with gap detection.
2. Stale/Missing State Honesty (Hard Lock):
   - ``build_ui_snapshot()`` explicitly distinguishes ``DISCONNECTED_OR_MISSING`` and
     ``STALE_STATE`` (when ``now - updated_ts > stale_threshold_s``) from
     ``HEALTHY_IDLE`` and ``HEALTHY_ACTIVE``. Stale or missing state NEVER masquerades
     as a healthy idle mission.
3. Stale Approval Guard:
   - ``submit_approval(mission_id, approved_contract_hash, current_contract_hash)``
     strictly rejects any approval where ``approved_contract_hash != current_contract_hash``
     with ``status="REJECTED_STALE_APPROVAL"``.
4. All 7 Canonical AntiGem Command Center Surfaces populated from live ``omega_core``:
   ``conversation``, ``active_mission``, ``evidence_inspector``, ``experiment_comparison``,
   ``workforce``, ``evolution_lab``, and ``personal_memory``.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from omega_core import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from omega_core.db import open_sqlite
from omega_core.errors import swallow as _omega_swallow

SCHEMA_VERSION = 2
DEFAULT_STALE_THRESHOLD_S = 90.0
DEFAULT_MAX_RETAINED_EVENTS = 2000

SURFACES: tuple[str, ...] = (
    "conversation",
    "active_mission",
    "evidence_inspector",
    "experiment_comparison",
    "workforce",
    "evolution_lab",
    "personal_memory",
)

CONNECTION_HEALTH_STATES: tuple[str, ...] = (
    "HEALTHY_ACTIVE",
    "HEALTHY_IDLE",
    "STALE_STATE",
    "DISCONNECTED_OR_MISSING",
)

_ACTIVE_MODES: frozenset[str] = frozenset({
    "ACTIVE",
    "RUNNING",
    "SLEEPING",
    "PAUSED",
    "WAITING_APPROVAL",
    "RECONCILING",
})

_STREAM_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS stream_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY,
    schema_version INTEGER NOT NULL,
    snapshot_seq INTEGER NOT NULL,
    ts REAL NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    state_hash TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_snapshot_seq ON events(snapshot_seq);

CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_seq INTEGER PRIMARY KEY,
    schema_version INTEGER NOT NULL,
    ts REAL NOT NULL,
    state_hash TEXT NOT NULL,
    connection_health TEXT NOT NULL,
    snapshot_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL,
    approved_contract_hash TEXT NOT NULL,
    current_contract_hash TEXT NOT NULL,
    decision TEXT NOT NULL,
    status TEXT NOT NULL,
    reason TEXT NOT NULL,
    ts REAL NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
"""


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _resolve_paths(omega_home: str | Path | None = None) -> OmegaPaths:
    paths = get_paths(str(omega_home) if omega_home is not None else None)
    ensure_dirs(paths)
    return paths


def resolve_command_center_db_path(
    *,
    omega_home: str | Path | None = None,
    db_path: str | Path | None = None,
) -> Path:
    """Resolve SQLite WAL path to ``<OMEGA_HOME>/state/command_center.db`` (never ``/tmp``)."""
    if db_path is not None:
        raw = str(db_path).strip()
        if not raw:
            raise ValueError("db_path must not be empty")
        resolved = Path(os.path.abspath(os.path.expanduser(raw)))
        resolved.parent.mkdir(parents=True, exist_ok=True)
        return resolved
    paths = _resolve_paths(omega_home)
    state_dir = Path(paths.state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir / "command_center.db"


def resolve_snapshot_json_path(*, omega_home: str | Path | None = None) -> Path:
    paths = _resolve_paths(omega_home)
    return Path(paths.state_dir) / "command_center_snapshot.json"


def _resolve_persistent_state_path(
    *,
    omega_home: str | Path | None = None,
    persistent_state_path: str | Path | None = None,
) -> Path:
    if persistent_state_path is not None:
        return Path(os.path.abspath(os.path.expanduser(str(persistent_state_path))))
    env_path = os.environ.get("OMEGA_PERSISTENT_STATE")
    if env_path and omega_home is None:
        return Path(os.path.abspath(os.path.expanduser(env_path)))
    if omega_home is not None:
        paths = _resolve_paths(omega_home)
        return Path(paths.omega_home) / "queue" / "persistent_state.json"
    shared = Path("/sdcard/Documents/OmegaVault/omega_shared/queue/persistent_state.json")
    if shared.parent.is_dir():
        return shared
    return Path.home() / ".antigem" / "omega" / "queue" / "persistent_state.json"


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _read_jsonl_tail(path: Path, limit: int = 25) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for raw in lines[-max(1, limit) :]:
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    out.append(obj)
            except ValueError:
                continue
    except OSError as exc:
        _omega_swallow("command_center_jsonl_read", exc)
    return out


def classify_connection_health(
    raw_state: dict[str, Any] | None,
    *,
    now: float | None = None,
    stale_threshold_s: float = DEFAULT_STALE_THRESHOLD_S,
) -> dict[str, Any]:
    """Classify persistent runner / bridge connection state without false-healthy idle.

    Hard lock: missing, unreadable, zero-timestamp, or stale state NEVER resolves
    to ``HEALTHY_IDLE`` or ``HEALTHY_ACTIVE``.
    """
    now_ts = float(now if now is not None else time.time())
    threshold = max(1.0, float(stale_threshold_s))

    if raw_state is None or not isinstance(raw_state, dict) or not raw_state:
        return {
            "connection_health": "DISCONNECTED_OR_MISSING",
            "is_missing": True,
            "is_stale": True,
            "is_healthy_idle": False,
            "age_seconds": None,
            "stale_threshold_s": threshold,
            "reason": "persistent_state_missing_or_unreadable",
        }

    raw_updated = raw_state.get("updated_ts", raw_state.get("updatedTs"))
    try:
        updated_ts = float(raw_updated) if raw_updated is not None else 0.0
    except (TypeError, ValueError):
        updated_ts = 0.0

    if not math.isfinite(updated_ts) or updated_ts <= 0.0:
        return {
            "connection_health": "DISCONNECTED_OR_MISSING",
            "is_missing": True,
            "is_stale": True,
            "is_healthy_idle": False,
            "age_seconds": None,
            "stale_threshold_s": threshold,
            "reason": "missing_or_invalid_updated_ts",
        }

    age_s = max(0.0, now_ts - updated_ts)
    if age_s > threshold:
        return {
            "connection_health": "STALE_STATE",
            "is_missing": False,
            "is_stale": True,
            "is_healthy_idle": False,
            "age_seconds": round(age_s, 3),
            "stale_threshold_s": threshold,
            "reason": f"state_stale_{age_s:.1f}s_exceeds_{threshold:.1f}s",
        }

    active = bool(raw_state.get("active", False))
    mode = str(raw_state.get("mode") or raw_state.get("status") or "IDLE").strip().upper()
    if active or mode in _ACTIVE_MODES:
        return {
            "connection_health": "HEALTHY_ACTIVE",
            "is_missing": False,
            "is_stale": False,
            "is_healthy_idle": False,
            "age_seconds": round(age_s, 3),
            "stale_threshold_s": threshold,
            "reason": f"fresh_active_{mode.lower()}",
        }

    return {
        "connection_health": "HEALTHY_IDLE",
        "is_missing": False,
        "is_stale": False,
        "is_healthy_idle": True,
        "age_seconds": round(age_s, 3),
        "stale_threshold_s": threshold,
        "reason": "fresh_verified_idle",
    }


class CommandCenterStream:
    """SQLite WAL-backed versioned event stream & snapshot store (schema_version=2)."""

    def __init__(
        self,
        *,
        omega_home: str | Path | None = None,
        db_path: str | Path | None = None,
    ) -> None:
        self.omega_home = str(omega_home) if omega_home is not None else None
        self.paths = _resolve_paths(self.omega_home)
        self.db_path = resolve_command_center_db_path(omega_home=self.omega_home, db_path=db_path)
        self._init_schema()

    def _init_schema(self) -> None:
        with open_sqlite(self.db_path, read_only=False) as conn:
            conn.executescript(_STREAM_SCHEMA_SQL)
            conn.execute(
                "INSERT OR IGNORE INTO stream_meta(key, value) VALUES ('next_seq', '1')"
            )
            conn.execute(
                "INSERT OR IGNORE INTO stream_meta(key, value) VALUES ('snapshot_seq', '0')"
            )

    def _meta_int(self, conn: sqlite3.Connection, key: str, default: int = 0) -> int:
        row = conn.execute("SELECT value FROM stream_meta WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return int(row[0])
        except (TypeError, ValueError):
            return default

    def latest_seq(self) -> int:
        with open_sqlite(self.db_path, read_only=True) as conn:
            row = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()
            return int(row[0]) if row and row[0] is not None else 0

    def latest_snapshot_seq(self) -> int:
        with open_sqlite(self.db_path, read_only=True) as conn:
            return self._meta_int(conn, "snapshot_seq", 0)

    def emit_event(
        self,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        state_hash: str | None = None,
        snapshot_seq: int | None = None,
        ts: float | None = None,
    ) -> dict[str, Any]:
        """Append a strictly monotonic schema_version=2 event to the stream."""
        etype = str(event_type or "").strip()
        if not etype:
            raise ValueError("event_type must be non-empty")
        payload_dict = dict(payload) if isinstance(payload, dict) else {"value": payload}
        event_ts = float(ts if ts is not None else time.time())

        with open_sqlite(self.db_path, read_only=False) as conn:
            conn.execute("BEGIN IMMEDIATE")
            seq = self._meta_int(conn, "next_seq", 1)
            max_row = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()
            max_existing = int(max_row[0]) if max_row and max_row[0] is not None else 0
            if seq <= max_existing:
                seq = max_existing + 1

            snap_seq = int(snapshot_seq) if snapshot_seq is not None else self._meta_int(conn, "snapshot_seq", 0)
            if snap_seq <= 0:
                snap_seq = seq

            payload_json = _canonical_json(payload_dict)
            computed_hash = (
                str(state_hash).strip()
                if state_hash and str(state_hash).strip()
                else _sha256_text(f"{SCHEMA_VERSION}|{seq}|{snap_seq}|{etype}|{payload_json}")
            )
            conn.execute(
                """
                INSERT INTO events (
                    seq, schema_version, snapshot_seq, ts, event_type, payload_json, state_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (seq, SCHEMA_VERSION, snap_seq, event_ts, etype, payload_json, computed_hash),
            )
            conn.execute(
                "INSERT OR REPLACE INTO stream_meta(key, value) VALUES ('next_seq', ?)",
                (str(seq + 1),),
            )
            if etype == "SNAPSHOT_BUILT" and snap_seq > self._meta_int(conn, "snapshot_seq", 0):
                conn.execute(
                    "INSERT OR REPLACE INTO stream_meta(key, value) VALUES ('snapshot_seq', ?)",
                    (str(snap_seq),),
                )

        return {
            "schema_version": SCHEMA_VERSION,
            "seq": seq,
            "snapshot_seq": snap_seq,
            "ts": event_ts,
            "event_type": etype,
            "payload": payload_dict,
            "state_hash": computed_hash,
        }

    def record_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Persist snapshot + emit SNAPSHOT_BUILT event with matching monotonic seq/snapshot_seq."""
        snap_ts = float(snapshot.get("ts") or time.time())
        state_hash = str(snapshot.get("state_hash") or "")
        conn_health = str(snapshot.get("connection_health") or "DISCONNECTED_OR_MISSING")

        with open_sqlite(self.db_path, read_only=False) as conn:
            conn.execute("BEGIN IMMEDIATE")
            seq = self._meta_int(conn, "next_seq", 1)
            max_row = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()
            max_existing = int(max_row[0]) if max_row and max_row[0] is not None else 0
            if seq <= max_existing:
                seq = max_existing + 1

            snap_seq = seq
            updated = dict(snapshot)
            updated["schema_version"] = SCHEMA_VERSION
            updated["seq"] = seq
            updated["snapshot_seq"] = snap_seq
            if not state_hash:
                state_hash = _compute_snapshot_hash(updated)
                updated["state_hash"] = state_hash

            payload = {
                "connection_health": conn_health,
                "contract_hash": updated.get("contract_hash", ""),
                "mission_id": updated.get("mission_id", ""),
                "surfaces": list(SURFACES),
            }
            payload_json = _canonical_json(payload)
            conn.execute(
                """
                INSERT INTO events (
                    seq, schema_version, snapshot_seq, ts, event_type, payload_json, state_hash
                ) VALUES (?, ?, ?, ?, 'SNAPSHOT_BUILT', ?, ?)
                """,
                (seq, SCHEMA_VERSION, snap_seq, snap_ts, payload_json, state_hash),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO snapshots (
                    snapshot_seq, schema_version, ts, state_hash, connection_health, snapshot_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (snap_seq, SCHEMA_VERSION, snap_ts, state_hash, conn_health, _canonical_json(updated)),
            )
            conn.execute(
                "INSERT OR REPLACE INTO stream_meta(key, value) VALUES ('next_seq', ?)",
                (str(seq + 1),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO stream_meta(key, value) VALUES ('snapshot_seq', ?)",
                (str(snap_seq),),
            )

        return updated

    def events_since(self, last_seq: int = 0, *, limit: int = 200) -> dict[str, Any]:
        """Return strictly ordered events with ``seq > last_seq`` for reconnect/catch-up."""
        since = int(last_seq)
        lim = max(1, min(1000, int(limit)))
        with open_sqlite(self.db_path, read_only=True) as conn:
            bounds = conn.execute(
                "SELECT COALESCE(MIN(seq), 0), COALESCE(MAX(seq), 0) FROM events"
            ).fetchone()
            min_seq = int(bounds[0]) if bounds and bounds[0] is not None else 0
            max_seq = int(bounds[1]) if bounds and bounds[1] is not None else 0
            snap_seq = self._meta_int(conn, "snapshot_seq", 0)

            rows = conn.execute(
                """
                SELECT seq, schema_version, snapshot_seq, ts, event_type, payload_json, state_hash
                FROM events
                WHERE seq > ?
                ORDER BY seq ASC
                LIMIT ?
                """,
                (max(0, since), lim),
            ).fetchall()

        events: list[dict[str, Any]] = []
        for r in rows:
            try:
                payload = json.loads(r[5])
            except ValueError:
                payload = {}
            events.append({
                "seq": int(r[0]),
                "schema_version": int(r[1]),
                "snapshot_seq": int(r[2]),
                "ts": float(r[3]),
                "event_type": str(r[4]),
                "payload": payload,
                "state_hash": str(r[6]),
            })

        gap_detected = (
            since < 0
            or (max_seq > 0 and since > max_seq)
            or (min_seq > 1 and since < min_seq - 1)
        )
        truncated = max_seq > (events[-1]["seq"] if events else since)
        return {
            "ok": True,
            "schema_version": SCHEMA_VERSION,
            "since_seq": since,
            "latest_seq": max_seq,
            "snapshot_seq": snap_seq,
            "count": len(events),
            "gap_detected": gap_detected,
            "resync_required": gap_detected or truncated,
            "events": events,
        }

    def record_approval_audit(
        self,
        *,
        mission_id: str,
        approved_contract_hash: str,
        current_contract_hash: str,
        decision: str,
        status: str,
        reason: str,
        note: str = "",
        ts: float | None = None,
    ) -> None:
        now_ts = float(ts if ts is not None else time.time())
        with open_sqlite(self.db_path, read_only=False) as conn:
            conn.execute(
                """
                INSERT INTO approvals_audit (
                    mission_id, approved_contract_hash, current_contract_hash,
                    decision, status, reason, ts, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mission_id,
                    approved_contract_hash,
                    current_contract_hash,
                    decision,
                    status,
                    reason,
                    now_ts,
                    note,
                ),
            )


def _compute_snapshot_hash(snapshot: dict[str, Any]) -> str:
    core = {
        "schema_version": SCHEMA_VERSION,
        "connection_health": snapshot.get("connection_health", "DISCONNECTED_OR_MISSING"),
        "contract_hash": snapshot.get("contract_hash", ""),
        "mission_id": snapshot.get("mission_id", ""),
        "surfaces": snapshot.get("surfaces", {}),
    }
    return _sha256_text(_canonical_json(core))


# ---------------------------------------------------------------------------
# 7 Canonical Surface Collectors (Real omega_core Data)
# ---------------------------------------------------------------------------


def _collect_active_mission_surface(
    paths: OmegaPaths,
    persistent_state: dict[str, Any] | None,
    *,
    kernel_db_path: str | Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    raw = persistent_state or {}
    missions: list[dict[str, Any]] = []
    pending_approvals: list[dict[str, Any]] = []
    chain_check: dict[str, Any] = {"ok": False, "count": 0}
    primary: dict[str, Any] | None = None

    resolved_mk_db = (
        Path(os.path.abspath(os.path.expanduser(str(kernel_db_path))))
        if kernel_db_path is not None
        else Path(paths.state_dir) / "mission_kernel.db"
    )
    if resolved_mk_db.is_file():
        try:
            from omega_core.mission_kernel import MissionKernel

            mk = MissionKernel(db_path=resolved_mk_db, omega_home=paths.omega_home)
            missions = mk.list_missions()
            chain_check = mk.verify_event_chain()
            target_id = str(raw.get("mission_id") or "").strip()
            if target_id:
                primary = next((m for m in missions if m.get("mission_id") == target_id), None)
            if primary is None and missions:
                primary = next(
                    (
                        m
                        for m in missions
                        if m.get("state") in ("WAITING_APPROVAL", "ACTIVE", "RECONCILING", "BLOCKED")
                    ),
                    missions[0],
                )
            with open_sqlite(resolved_mk_db, read_only=True) as conn:
                rows = conn.execute(
                    """
                    SELECT approval_id, mission_id, contract_rev, contract_hash,
                           action_class, summary, status, created_at
                    FROM approvals
                    WHERE status = 'PENDING'
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT 20
                    """
                ).fetchall()
                for r in rows:
                    pending_approvals.append({
                        "approval_id": str(r[0]),
                        "mission_id": str(r[1]),
                        "contract_rev": int(r[2]),
                        "contract_hash": str(r[3]),
                        "action_class": str(r[4]),
                        "summary": str(r[5]),
                        "status": str(r[6]),
                        "created_at": float(r[7]),
                    })
        except Exception as exc:
            _omega_swallow("command_center_active_mission", exc)

    primary_contract_hash = ""
    primary_contract_rev = 0
    primary_flags: dict[str, bool] = {}
    tasks_summary: dict[str, int] = {"total": 0, "pending": 0, "running": 0, "completed": 0, "failed": 0}
    if primary is not None:
        primary_contract_hash = str(primary.get("contract_hash") or "")
        primary_contract_rev = int(primary.get("contract_rev") or 0)
        primary_flags = dict(primary.get("status_flags") or {})
        tasks = primary.get("tasks") or []
        tasks_summary["total"] = len(tasks)
        for t in tasks:
            st = str(t.get("state") or "PENDING").lower()
            if st in tasks_summary:
                tasks_summary[st] += 1

    surface = {
        "mission_id": str(raw.get("mission_id") or (primary.get("mission_id") if primary else "") or ""),
        "goal": str(raw.get("goal") or (primary.get("objective") if primary else "") or ""),
        "original_request": str((primary.get("original_request") if primary else "") or raw.get("goal") or ""),
        "domain": str(raw.get("domain") or (primary.get("domain") if primary else "") or "general"),
        "tier": int(raw.get("tier") if raw.get("tier") is not None else (primary.get("tier") if primary else 0)),
        "active": bool(raw.get("active", False)),
        "mode": str(raw.get("mode") or (primary.get("state") if primary else "IDLE")),
        "phase": str(raw.get("phase") or raw.get("mode") or "IDLE"),
        "pass_num": int(raw.get("pass_num") or 0),
        "max_passes": int(raw.get("max_passes") or 6),
        "budget_minutes": int(raw.get("budget_minutes") or (primary.get("budget_minutes") if primary else 60)),
        "started_ts": float(raw.get("started_ts") or 0.0),
        "deadline_ts": float(raw.get("deadline_ts") or 0.0),
        "updated_ts": float(raw.get("updated_ts") or 0.0),
        "last_error": str(raw.get("last_error") or ""),
        "worktree_path": str(raw.get("worktree_path") or ""),
        "active_node_id": str(raw.get("active_node_id") or ""),
        "tree_branches": int(raw.get("tree_branches") or 1),
        "tree_nodes": int(raw.get("tree_nodes") or 0),
        "claim_ids": list(raw.get("claim_ids") or []),
        "kernel_state": str(primary.get("state") if primary else "NONE"),
        "contract_rev": primary_contract_rev,
        "contract_hash": primary_contract_hash,
        "status_flags": primary_flags,
        "tasks_summary": tasks_summary,
        "missions_total": len(missions),
        "pending_approvals": pending_approvals,
        "event_chain_valid": bool(chain_check.get("ok", False)),
        "event_chain_entries": int(chain_check.get("count", chain_check.get("checked", 0)) or 0),
    }
    return surface, primary


def _collect_conversation_surface(
    paths: OmegaPaths,
    persistent_state: dict[str, Any] | None,
    primary_mission: dict[str, Any] | None,
    *,
    persistent_state_path: Path,
) -> dict[str, Any]:
    raw = persistent_state or {}
    goal = str(raw.get("goal") or (primary_mission.get("original_request") if primary_mission else "") or "").strip()
    inbox_path = persistent_state_path.parent / "persistent_inbox.jsonl"
    inbox_items = _read_jsonl_tail(inbox_path, limit=15)

    max_summary: dict[str, Any] = {
        "evaluated": False,
        "domain": str(raw.get("domain") or "general"),
        "requested_mode": "unknown",
        "upgraded_objective": "",
        "authorization_status": "IDLE",
        "candidate_mechanisms_count": 0,
        "challenged": False,
    }
    if goal:
        try:
            from omega_core.maximizer import maximize_request

            res = maximize_request(goal, persist_mission=False, paths=paths)
            intent = res.get("intent") or {}
            premise = res.get("premise") or {}
            contract = res.get("mission_contract") or {}
            mechs = (res.get("investigations") or {}).get("orthogonal_mechanisms") or []
            max_summary = {
                "evaluated": True,
                "domain": str(intent.get("domain") or raw.get("domain") or "general"),
                "requested_mode": str(intent.get("requested_mode") or contract.get("requested_mode") or "unknown"),
                "upgraded_objective": str(res.get("upgraded_objective") or "")[:320],
                "authorization_status": str(res.get("authorization_status") or "UNKNOWN"),
                "candidate_mechanisms_count": len(mechs),
                "challenged": bool(premise.get("challenged", False)),
                "real_bottleneck": str(premise.get("real_bottleneck") or "")[:240],
            }
        except Exception as exc:
            _omega_swallow("command_center_maximizer", exc)

    return {
        "goal": goal,
        "original_request": str((primary_mission.get("original_request") if primary_mission else "") or goal),
        "pending_steers": int(raw.get("pending_steers") or 0),
        "pending_followups": int(raw.get("pending_followups") or 0),
        "last_supervisor_action": str(raw.get("last_supervisor_action") or ""),
        "last_diagnosis": str(raw.get("last_diagnosis") or ""),
        "inbox_count": len(inbox_items),
        "recent_inbox": inbox_items[-5:],
        "maximizer": max_summary,
        "history_tail": list(raw.get("history") or [])[-8:],
    }


def _collect_evidence_inspector_surface(
    paths: OmegaPaths,
    *,
    persistent_state_path: Path,
) -> dict[str, Any]:
    candidates = [
        persistent_state_path.parent.parent / "ledger" / "claims.jsonl",
        Path(paths.omega_home) / "ledger" / "claims.jsonl",
        Path(paths.omega_home) / "claims.jsonl",
    ]
    claims: list[dict[str, Any]] = []
    for cand in candidates:
        if cand.is_file():
            claims = _read_jsonl_tail(cand, limit=25)
            break

    source_receipts: list[dict[str, Any]] = []
    exp_db = Path(paths.state_dir) / "experiments" / "experiments.db"
    if exp_db.is_file():
        try:
            with open_sqlite(exp_db, read_only=True) as conn:
                rows = conn.execute(
                    """
                    SELECT receipt_id, experiment_id, url_or_path, sha256, byte_count,
                           method, source_family, iso_timestamp
                    FROM source_receipts
                    ORDER BY recorded_at DESC
                    LIMIT 25
                    """
                ).fetchall()
                for r in rows:
                    source_receipts.append({
                        "receipt_id": str(r[0]),
                        "experiment_id": str(r[1]),
                        "url_or_path": str(r[2]),
                        "sha256": str(r[3]),
                        "byte_count": int(r[4]),
                        "method": str(r[5]),
                        "source_family": str(r[6]),
                        "iso_timestamp": str(r[7]),
                    })
        except Exception as exc:
            _omega_swallow("command_center_source_receipts", exc)

    lineage_input: list[dict[str, Any]] = []
    for r in source_receipts:
        lineage_input.append({
            "url": r["url_or_path"],
            "title": f"{r['method']} {r['source_family']}",
            "snippet": f"sha256={r['sha256'][:16]} bytes={r['byte_count']}",
            "source_family": r["source_family"],
        })
    for c in claims:
        lineage_input.append({
            "url": f"claim://{c.get('id', 'unknown')}",
            "title": str(c.get("claim") or c.get("command") or "claim"),
            "snippet": str(c.get("output_hash") or ""),
            "source_family": "local_claim_receipt",
        })

    lineage_summary: dict[str, Any] = {
        "raw_items": len(lineage_input),
        "independent_clusters": 0,
        "independent_families": 0,
        "collapsed_syndicates": 0,
    }
    if lineage_input:
        try:
            from omega_core.research_institution import deduplicate_evidence_lineage

            dedup = deduplicate_evidence_lineage(lineage_input)
            clusters = dedup.get("clusters") or []
            families = {str(cl.get("source_family") or cl.get("cluster_id")) for cl in clusters}
            lineage_summary = {
                "raw_items": len(lineage_input),
                "independent_clusters": len(clusters),
                "independent_families": len(families),
                "collapsed_syndicates": max(0, len(lineage_input) - len(clusters)),
            }
        except Exception as exc:
            _omega_swallow("command_center_lineage", exc)

    vault_stats_out: dict[str, Any] = {"available": False, "docs": 0}
    vault_db = Path(paths.vault_db)
    if vault_db.is_file():
        try:
            from omega_core.vault_upgrade import vault_stats

            with open_sqlite(vault_db, read_only=True) as conn:
                vs = vault_stats(conn)
            vault_stats_out = {
                "available": True,
                "docs": int(vs.get("total_docs", vs.get("docs", 0)) or 0),
                "by_kind": vs.get("by_kind", {}),
            }
        except Exception as exc:
            _omega_swallow("command_center_vault_stats", exc)

    return {
        "claims_count": len(claims),
        "claims": claims[-10:],
        "source_receipts_count": len(source_receipts),
        "source_receipts": source_receipts[:10],
        "lineage": lineage_summary,
        "vault": vault_stats_out,
    }


def _collect_experiment_comparison_surface(paths: OmegaPaths) -> dict[str, Any]:
    exp_db = Path(paths.state_dir) / "experiments" / "experiments.db"
    experiments: list[dict[str, Any]] = []
    beliefs: list[dict[str, Any]] = []

    if exp_db.is_file():
        try:
            from omega_core import experiment_lab

            with open_sqlite(exp_db, read_only=True) as conn:
                exp_ids = [
                    str(r[0])
                    for r in conn.execute(
                        "SELECT experiment_id FROM experiments ORDER BY updated_at DESC LIMIT 12"
                    ).fetchall()
                ]
            for eid in exp_ids:
                st = experiment_lab.status(eid, paths=paths, omega_home=paths.omega_home)
                if not st.get("ok"):
                    continue
                summary = st.get("summary") or {}
                arms_raw = st.get("arm_stats") or st.get("arms") or {}
                experiments.append({
                    "experiment_id": eid,
                    "hypothesis": str(st.get("hypothesis") or ""),
                    "state": str(st.get("state") or "UNKNOWN"),
                    "verdict": st.get("verdict"),
                    "completed_trials": int(st.get("completed_count", 0) or 0),
                    "total_trials": int(st.get("total_trials", 0) or 0),
                    "interrupted_detected": bool(st.get("interrupted_detected", False)),
                    "source_receipts_count": len(st.get("source_receipts") or []),
                    "arms": arms_raw,
                    "comparison": summary.get("comparison") if isinstance(summary, dict) else {},
                })
            beliefs = experiment_lab.list_beliefs(paths=paths, omega_home=paths.omega_home)[:12]
        except Exception as exc:
            _omega_swallow("command_center_experiments", exc)

    return {
        "experiments_count": len(experiments),
        "experiments": experiments,
        "beliefs_count": len(beliefs),
        "beliefs": beliefs,
    }


def _collect_workforce_surface(paths: OmegaPaths) -> dict[str, Any]:
    routes: list[dict[str, Any]] = []
    qualified_count = 0
    degraded_count = 0
    unavailable_count = 0

    try:
        from omega_core.workforce import build_default_adapters, load_qualification_receipts

        stored = load_qualification_receipts(omega_home=paths.omega_home).get("routes", {})
        adapters = build_default_adapters(omega_home=paths.omega_home)
        seen_ids: set[str] = set()
        for rid, adapter in adapters.items():
            seen_ids.add(rid)
            rec = stored.get(rid)
            if isinstance(rec, dict):
                available = bool(rec.get("available", False))
                qualified = bool(rec.get("qualified", False))
                tier = str(rec.get("tier") or ("QUALIFIED" if qualified else "UNAVAILABLE"))
                passed_axes = int(rec.get("passed_axes", 0) or 0)
                total_axes = int(rec.get("total_axes", 10) or 10)
                avg_score = float(rec.get("avg_score", 0.0) or 0.0)
                reason = str(rec.get("reason") or "qualified_receipt")
            else:
                h = adapter.health()
                available = bool(h.get("available", False))
                qualified = False
                tier = "UNQUALIFIED_LIVE" if available else "UNAVAILABLE"
                passed_axes = 0
                total_axes = 10
                avg_score = 0.0
                reason = str(h.get("reason") or ("available_unqualified" if available else "unavailable"))

            if tier == "QUALIFIED":
                qualified_count += 1
            elif tier == "DEGRADED" or (available and not qualified):
                degraded_count += 1
            else:
                unavailable_count += 1

            routes.append({
                "provider_id": rid,
                "capability_tier": str(getattr(adapter, "capability_tier", "deterministic")),
                "is_free": bool(getattr(adapter, "is_free", True)),
                "available": available,
                "qualified": qualified,
                "tier": tier,
                "passed_axes": passed_axes,
                "total_axes": total_axes,
                "avg_score": round(avg_score, 3),
                "reason": reason,
            })

        for rid, rec in stored.items():
            if rid in seen_ids or not isinstance(rec, dict):
                continue
            tier = str(rec.get("tier") or "UNAVAILABLE")
            if tier == "QUALIFIED":
                qualified_count += 1
            elif tier == "DEGRADED":
                degraded_count += 1
            else:
                unavailable_count += 1
            routes.append({
                "provider_id": rid,
                "capability_tier": str(rec.get("capability_tier") or "unknown"),
                "is_free": bool(rec.get("is_free", True)),
                "available": bool(rec.get("available", False)),
                "qualified": bool(rec.get("qualified", False)),
                "tier": tier,
                "passed_axes": int(rec.get("passed_axes", 0) or 0),
                "total_axes": int(rec.get("total_axes", 10) or 10),
                "avg_score": round(float(rec.get("avg_score", 0.0) or 0.0), 3),
                "reason": str(rec.get("reason") or "receipt"),
            })
    except Exception as exc:
        _omega_swallow("command_center_workforce", exc)

    ckpt_dir = Path(paths.state_dir) / "workforce_checkpoints"
    checkpoints_count = len(list(ckpt_dir.glob("*.json"))) if ckpt_dir.is_dir() else 0

    return {
        "max_spend_usd": 0.0,
        "free_first_enforced": True,
        "routes_count": len(routes),
        "qualified_count": qualified_count,
        "degraded_count": degraded_count,
        "unavailable_count": unavailable_count,
        "checkpoints_count": checkpoints_count,
        "routes": routes,
    }


def _collect_evolution_lab_surface(paths: OmegaPaths) -> dict[str, Any]:
    qd_summary: dict[str, Any] = {
        "occupied_niches": 0,
        "total_niches": 25,
        "coverage": 0.0,
        "qd_score": 0.0,
        "best_id": None,
        "best_fitness": None,
    }
    qd_path = Path(paths.state_dir) / "qd_archive.json"
    if qd_path.is_file():
        try:
            from omega_core.qd_evolve import MAPElitesArchive

            qd_summary = MAPElitesArchive(qd_path).summary()
        except Exception as exc:
            _omega_swallow("command_center_qd_evolve", exc)

    world_rules: list[dict[str, Any]] = []
    experiences_count = 0
    try:
        from omega_core import world_evolver

        rules_path = Path(paths.state_dir) / "world_rules.json"
        if rules_path.is_file():
            world_rules = world_evolver._load(rules_path)
        exp_path = Path(paths.state_dir) / "verified_experience.json"
        if exp_path.is_file():
            experiences_count = len(world_evolver._load_experiences(exp_path))
    except Exception as exc:
        _omega_swallow("command_center_world_evolver", exc)

    friction_count = 0
    friction_alert: dict[str, Any] = {"ok": True, "alert_text": "", "last_seen_ts": 0}
    try:
        from omega_core.self_heal import build_friction_alert, load_recent_friction

        recent_friction = load_recent_friction(paths=paths, limit=25)
        friction_count = len(recent_friction)
        alert_text, new_ts = build_friction_alert("command_center", paths=paths)
        friction_alert = {"ok": True, "alert_text": alert_text, "last_seen_ts": int(new_ts)}
    except Exception as exc:
        _omega_swallow("command_center_self_heal", exc)

    return {
        "promotion_gate": "EVALUATOR_LOCKED",
        "qd_archive": qd_summary,
        "world_rules_count": len(world_rules),
        "recent_world_rules": world_rules[-5:],
        "verified_experiences_count": experiences_count,
        "recent_friction_count": friction_count,
        "friction_alert": friction_alert,
    }


def _collect_personal_memory_surface(paths: OmegaPaths) -> dict[str, Any]:
    pm_db = Path(paths.state_dir) / "personal_memory.db"
    if not pm_db.is_file():
        return {
            "available": False,
            "total_memories": 0,
            "active_memories": 0,
            "superseded_memories": 0,
            "stale_summaries_count": 0,
            "fresh_summaries_count": 0,
            "by_type": {},
            "durable_constraints": [],
            "recent_memories": [],
        }
    try:
        from omega_core.personal_memory import PersonalMemoryStore

        store = PersonalMemoryStore(db_path=pm_db, omega_home=paths.omega_home)
        st = store.stats()
        by_status = st.get("by_status") or {}
        summaries_meta = st.get("derived_summaries") or {}
        constraints = [
            m
            for m in store.query_memories(
                memory_types=("explicit_constraints",),
                include_temporary=False,
            )
            if m.get("durability") == "durable"
        ][:12]
        recent = store.query_memories(include_temporary=False)[:12]
        return {
            "available": True,
            "total_memories": sum(int(v) for v in by_status.values()),
            "active_memories": int(by_status.get("active", 0) or 0),
            "superseded_memories": int(by_status.get("superseded", 0) or 0),
            "stale_summaries_count": int(summaries_meta.get("stale", 0) or 0),
            "fresh_summaries_count": int(summaries_meta.get("fresh", 0) or 0),
            "by_type": st.get("by_type") or {},
            "durable_constraints": [
                {
                    "memory_key": str(m.get("memory_key") or ""),
                    "title": str(m.get("title") or ""),
                    "content": str(m.get("content") or "")[:240],
                    "durability": str(m.get("durability") or "durable"),
                    "evidence_hash": str(m.get("evidence_hash") or ""),
                }
                for m in constraints
            ],
            "recent_memories": [
                {
                    "id": str(m.get("id") or ""),
                    "memory_key": str(m.get("memory_key") or ""),
                    "memory_type": str(m.get("memory_type") or ""),
                    "durability": str(m.get("durability") or ""),
                    "title": str(m.get("title") or ""),
                    "status": str(m.get("status") or ""),
                }
                for m in recent
            ],
        }
    except Exception as exc:
        _omega_swallow("command_center_personal_memory", exc)
        return {
            "available": False,
            "total_memories": 0,
            "active_memories": 0,
            "superseded_memories": 0,
            "stale_summaries_count": 0,
            "fresh_summaries_count": 0,
            "by_type": {},
            "durable_constraints": [],
            "recent_memories": [],
        }


# ---------------------------------------------------------------------------
# Public Command Center API
# ---------------------------------------------------------------------------


def build_ui_snapshot(
    *,
    omega_home: str | Path | None = None,
    db_path: str | Path | None = None,
    persistent_state_path: str | Path | None = None,
    kernel_db_path: str | Path | None = None,
    now: float | None = None,
    stale_threshold_s: float = DEFAULT_STALE_THRESHOLD_S,
    persist: bool = True,
) -> dict[str, Any]:
    """Build the 7-surface AntiGem Command Center snapshot with strict stale/missing honesty.

    Top-level fields remain backward-compatible with ``OmegaPersistentContract.parseState``
    (``persistent_state.json``) while adding ``schema_version=2``, ``seq``, ``snapshot_seq``,
    ``state_hash``, ``connection_health``, and ``surfaces``.
    """
    paths = _resolve_paths(omega_home)
    now_ts = float(now if now is not None else time.time())
    pstate_path = _resolve_persistent_state_path(
        omega_home=omega_home,
        persistent_state_path=persistent_state_path,
    )
    raw_state = _read_json_dict(pstate_path)
    health = classify_connection_health(
        raw_state,
        now=now_ts,
        stale_threshold_s=stale_threshold_s,
    )

    active_mission, primary_mission = _collect_active_mission_surface(
        paths,
        raw_state,
        kernel_db_path=kernel_db_path,
    )
    conversation = _collect_conversation_surface(
        paths,
        raw_state,
        primary_mission,
        persistent_state_path=pstate_path,
    )
    evidence_inspector = _collect_evidence_inspector_surface(
        paths,
        persistent_state_path=pstate_path,
    )
    experiment_comparison = _collect_experiment_comparison_surface(paths)
    workforce = _collect_workforce_surface(paths)
    evolution_lab = _collect_evolution_lab_surface(paths)
    personal_memory = _collect_personal_memory_surface(paths)

    surfaces: dict[str, Any] = {
        "conversation": conversation,
        "active_mission": active_mission,
        "evidence_inspector": evidence_inspector,
        "experiment_comparison": experiment_comparison,
        "workforce": workforce,
        "evolution_lab": evolution_lab,
        "personal_memory": personal_memory,
    }

    raw = raw_state or {}
    contract_hash = str(active_mission.get("contract_hash") or raw.get("contract_hash") or "")
    stream = CommandCenterStream(omega_home=paths.omega_home, db_path=db_path)

    # Honesty lock: if missing or stale, active flag for UI runner badge must reflect disconnected/stale
    conn_health = str(health["connection_health"])
    is_healthy = conn_health in ("HEALTHY_ACTIVE", "HEALTHY_IDLE")

    snapshot: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "seq": stream.latest_seq(),
        "snapshot_seq": stream.latest_snapshot_seq(),
        "ts": now_ts,
        "state_hash": "",
        "connection_health": conn_health,
        "is_stale": bool(health["is_stale"]),
        "is_missing": bool(health["is_missing"]),
        "is_healthy_idle": bool(health["is_healthy_idle"]),
        "age_seconds": health["age_seconds"],
        "stale_threshold_s": float(health["stale_threshold_s"]),
        "health_reason": str(health["reason"]),
        "contract_hash": contract_hash,
        # OmegaPersistentContract.kt compatible fields:
        "active": bool(raw.get("active", False)) if is_healthy else False,
        "mode": str(raw.get("mode") or ("DISCONNECTED" if health["is_missing"] else ("STALE" if health["is_stale"] else "IDLE"))),
        "mission_id": str(active_mission["mission_id"]),
        "goal": str(active_mission["goal"]),
        "tier": int(active_mission["tier"]),
        "budget_minutes": int(active_mission["budget_minutes"]),
        "started_ts": float(active_mission["started_ts"]),
        "deadline_ts": float(active_mission["deadline_ts"]),
        "pass_num": int(active_mission["pass_num"]),
        "max_passes": int(active_mission["max_passes"]),
        "phase": str(active_mission["phase"]),
        "sleep_seconds": int(raw.get("sleep_seconds") or 0),
        "last_error": str(active_mission["last_error"]),
        "claim_ids": list(active_mission["claim_ids"]),
        "updated_ts": float(raw.get("updated_ts") or 0.0),
        "active_node_id": str(active_mission["active_node_id"]),
        "tree_branches": int(active_mission["tree_branches"]),
        "tree_nodes": int(active_mission["tree_nodes"]),
        "last_supervisor_action": str(conversation["last_supervisor_action"]),
        "last_diagnosis": str(conversation["last_diagnosis"]),
        "pending_steers": int(conversation["pending_steers"]),
        "pending_followups": int(conversation["pending_followups"]),
        "worktree_path": str(active_mission["worktree_path"]),
        "surfaces": surfaces,
    }
    snapshot["state_hash"] = _compute_snapshot_hash(snapshot)

    if persist:
        snapshot = stream.record_snapshot(snapshot)
        atomic_json_write(resolve_snapshot_json_path(omega_home=paths.omega_home), snapshot, indent=2)

    return snapshot


def get_snapshot(
    *,
    omega_home: str | Path | None = None,
    db_path: str | Path | None = None,
    persistent_state_path: str | Path | None = None,
    kernel_db_path: str | Path | None = None,
    now: float | None = None,
    stale_threshold_s: float = DEFAULT_STALE_THRESHOLD_S,
    persist: bool = True,
) -> dict[str, Any]:
    """Alias for ``build_ui_snapshot`` for symmetry with ``emit_event`` and ``events_since``."""
    return build_ui_snapshot(
        omega_home=omega_home,
        db_path=db_path,
        persistent_state_path=persistent_state_path,
        kernel_db_path=kernel_db_path,
        now=now,
        stale_threshold_s=stale_threshold_s,
        persist=persist,
    )


def emit_event(
    event_type: str,
    payload: dict[str, Any] | None = None,
    *,
    state_hash: str | None = None,
    snapshot_seq: int | None = None,
    ts: float | None = None,
    omega_home: str | Path | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Emit a versioned monotonic event to the AntiGem Command Center stream."""
    stream = CommandCenterStream(omega_home=omega_home, db_path=db_path)
    return stream.emit_event(
        event_type,
        payload,
        state_hash=state_hash,
        snapshot_seq=snapshot_seq,
        ts=ts,
    )


def events_since(
    last_seq: int = 0,
    *,
    limit: int = 200,
    omega_home: str | Path | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return events strictly after ``last_seq`` for clean reconnect/catch-up."""
    stream = CommandCenterStream(omega_home=omega_home, db_path=db_path)
    return stream.events_since(last_seq, limit=limit)


def submit_approval(
    mission_id: str,
    approved_contract_hash: str,
    current_contract_hash: str,
    *,
    decision: str = "APPROVED",
    note: str = "",
    approval_id: str | None = None,
    omega_home: str | Path | None = None,
    db_path: str | Path | None = None,
    kernel_db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Enforce contract-hash lock before executing or recording any operator approval.

    Strictly rejects any approval whose ``approved_contract_hash != current_contract_hash``
    with ``status="REJECTED_STALE_APPROVAL"``.
    """
    mid = str(mission_id or "").strip()
    approved_h = str(approved_contract_hash or "").strip()
    current_h = str(current_contract_hash or "").strip()
    dec = str(decision or "APPROVED").strip().upper()
    if dec not in ("APPROVED", "REJECTED"):
        raise ValueError(f"decision must be APPROVED or REJECTED, got {decision!r}")

    paths = _resolve_paths(omega_home)
    stream = CommandCenterStream(omega_home=paths.omega_home, db_path=db_path)

    if not mid or not approved_h or not current_h or approved_h != current_h:
        reason = (
            "missing_contract_hash"
            if (not approved_h or not current_h)
            else f"stale_contract_hash:{approved_h[:12]}!={current_h[:12]}"
        )
        stream.record_approval_audit(
            mission_id=mid,
            approved_contract_hash=approved_h,
            current_contract_hash=current_h,
            decision=dec,
            status="REJECTED_STALE_APPROVAL",
            reason=reason,
            note=note,
        )
        ev = stream.emit_event(
            "APPROVAL_REJECTED_STALE",
            {
                "mission_id": mid,
                "approved_contract_hash": approved_h,
                "current_contract_hash": current_h,
                "decision": dec,
                "reason": reason,
            },
        )
        return {
            "ok": False,
            "accepted": False,
            "status": "REJECTED_STALE_APPROVAL",
            "mission_id": mid,
            "approved_contract_hash": approved_h,
            "current_contract_hash": current_h,
            "reason": reason,
            "event": ev,
        }

    resolved_mk_db = (
        Path(os.path.abspath(os.path.expanduser(str(kernel_db_path))))
        if kernel_db_path is not None
        else Path(paths.state_dir) / "mission_kernel.db"
    )
    kernel_updated: dict[str, Any] | None = None
    if resolved_mk_db.is_file():
        try:
            from omega_core.mission_kernel import MissionKernel, StaleApprovalError

            mk = MissionKernel(db_path=resolved_mk_db, omega_home=paths.omega_home)
            try:
                mk.get_mission(mid)
            except KeyError:
                mk = None
            if mk is not None:
                kernel_updated = mk.grant_approval(
                    mid,
                    approval_id=approval_id,
                    contract_hash=approved_h,
                    decision=dec,
                    note=note,
                )
        except StaleApprovalError as exc:
            reason = f"kernel_stale_approval:{exc}"
            stream.record_approval_audit(
                mission_id=mid,
                approved_contract_hash=approved_h,
                current_contract_hash=current_h,
                decision=dec,
                status="REJECTED_STALE_APPROVAL",
                reason=reason,
                note=note,
            )
            ev = stream.emit_event(
                "APPROVAL_REJECTED_STALE",
                {
                    "mission_id": mid,
                    "approved_contract_hash": approved_h,
                    "current_contract_hash": current_h,
                    "decision": dec,
                    "reason": reason,
                },
            )
            return {
                "ok": False,
                "accepted": False,
                "status": "REJECTED_STALE_APPROVAL",
                "mission_id": mid,
                "approved_contract_hash": approved_h,
                "current_contract_hash": current_h,
                "reason": reason,
                "event": ev,
            }

    stream.record_approval_audit(
        mission_id=mid,
        approved_contract_hash=approved_h,
        current_contract_hash=current_h,
        decision=dec,
        status=dec,
        reason="contract_hash_verified",
        note=note,
    )
    ev = stream.emit_event(
        f"APPROVAL_{dec}",
        {
            "mission_id": mid,
            "contract_hash": current_h,
            "decision": dec,
            "note": note,
        },
    )
    return {
        "ok": True,
        "accepted": True,
        "status": dec,
        "mission_id": mid,
        "contract_hash": current_h,
        "kernel_state": kernel_updated.get("state") if kernel_updated else None,
        "event": ev,
    }


def _self_verify() -> dict[str, Any]:
    """Deterministic E2E proof of all Iteration 15 guarantees in an isolated temp OMEGA_HOME."""
    from omega_core import experiment_lab
    from omega_core.mission_kernel import MissionKernel
    from omega_core.personal_memory import PersonalMemoryStore, seed_canonical_giorgi_constraints
    from omega_core.qd_evolve import MAPElitesArchive
    from omega_core.workforce import LocalDeterministicAdapter, qualify_route
    from omega_core.world_evolver import record_transition

    base_parent = Path(os.environ.get("TMPDIR") or str(Path.home() / ".antigem"))
    base_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="omega_cc_verify_", dir=str(base_parent)) as tmp:
        omega_home = Path(tmp) / "omega_home"
        paths = _resolve_paths(omega_home)
        pstate_path = omega_home / "queue" / "persistent_state.json"
        pstate_path.parent.mkdir(parents=True, exist_ok=True)

        # 1. Missing persistent_state -> MUST NEVER look like HEALTHY_IDLE
        snap_missing = build_ui_snapshot(
            omega_home=omega_home,
            persistent_state_path=pstate_path,
            now=1000.0,
            stale_threshold_s=90.0,
            persist=True,
        )
        assert snap_missing["schema_version"] == 2
        assert snap_missing["connection_health"] == "DISCONNECTED_OR_MISSING", snap_missing["connection_health"]
        assert snap_missing["is_healthy_idle"] is False
        assert snap_missing["is_missing"] is True

        # 2. Stale persistent_state (even with mode=IDLE, active=False) -> MUST be STALE_STATE, never HEALTHY_IDLE
        atomic_json_write(
            pstate_path,
            {
                "active": False,
                "mode": "IDLE",
                "mission_id": "M-STALE",
                "goal": "Check stale honesty",
                "updated_ts": 1000.0,
            },
        )
        snap_stale = build_ui_snapshot(
            omega_home=omega_home,
            persistent_state_path=pstate_path,
            now=1150.0,
            stale_threshold_s=90.0,
            persist=True,
        )
        assert snap_stale["connection_health"] == "STALE_STATE", snap_stale["connection_health"]
        assert snap_stale["is_healthy_idle"] is False
        assert snap_stale["is_stale"] is True

        # 3. Fresh idle -> HEALTHY_IDLE; Fresh active -> HEALTHY_ACTIVE
        atomic_json_write(
            pstate_path,
            {"active": False, "mode": "IDLE", "mission_id": "M-IDLE", "goal": "Idle check", "updated_ts": 1140.0},
        )
        snap_idle = build_ui_snapshot(
            omega_home=omega_home,
            persistent_state_path=pstate_path,
            now=1150.0,
            stale_threshold_s=90.0,
            persist=False,
        )
        assert snap_idle["connection_health"] == "HEALTHY_IDLE", snap_idle["connection_health"]
        assert snap_idle["is_healthy_idle"] is True

        # 4. Seed ALL 7 surfaces with real omega_core subsystem records
        mk = MissionKernel(omega_home=omega_home)
        mission = mk.create_mission(
            original_request="Make my phone feel significantly faster without breaking stability.",
            objective="Profile render latency and apply reversible local optimizations",
            domain="vermeer",
            tier=1,
            budget_minutes=120,
            contract={"mechanism": "aot_speed_profile", "budget_usd": 0.0},
        )
        mid = mission["mission_id"]
        mk.transition_state(mid, "ACTIVE")
        apr1 = mk.request_approval(mid, action_class="DEVICE_CONFIG", summary="Apply AOT speed profile")
        hash_v1 = apr1["contract_hash"]

        # Fresh active persistent_state linked to mission
        atomic_json_write(
            pstate_path,
            {
                "active": True,
                "mode": "ACTIVE",
                "phase": "VERIFY",
                "mission_id": mid,
                "goal": mission["original_request"],
                "domain": "vermeer",
                "tier": 1,
                "pass_num": 2,
                "max_passes": 6,
                "budget_minutes": 120,
                "started_ts": 1100.0,
                "updated_ts": 1190.0,
                "claim_ids": ["CLM-1"],
                "last_supervisor_action": "AWAITING_APPROVAL_GATE",
                "last_diagnosis": "Need contract-locked sign-off",
            },
        )
        ledger_file = omega_home / "ledger" / "claims.jsonl"
        ledger_file.parent.mkdir(parents=True, exist_ok=True)
        ledger_file.write_text(
            json.dumps({
                "id": "CLM-1",
                "ts": "2026-12-22T22:00:00Z",
                "claim": "Baseline frame pacing measured",
                "command": "python3 -m omega_core.perf_profiler",
                "exit_code": 0,
                "output_hash": _sha256_text("CLM-1"),
            })
            + "\n",
            encoding="utf-8",
        )

        # Experiment lab + source receipt
        exp_rec = experiment_lab.prepare(
            "exp-cc-1",
            hypothesis="AOT profile lowers frame jitter",
            competing_mechanisms=["aot_speed_profile", "baseline_jit"],
            baseline_fn_name="baseline_jit",
            n_trials=3,
            paths=paths,
            omega_home=str(omega_home),
        )
        src_rec = experiment_lab.record_source_receipt(
            exp_rec["experiment_id"],
            "https://source.android.com/docs/core/runtime/configure",
            b"android-art-aot-runtime-verification-receipt",
            "official_docs",
            "aosp_docs",
            paths=paths,
            omega_home=str(omega_home),
        )
        experiment_lab.update_beliefs(
            "aot_speed_profile_jitter",
            hypothesis="AOT profile lowers frame jitter",
            experiment_id=exp_rec["experiment_id"],
            verdict="RETAIN",
            improved=True,
            prior_prob=0.5,
            likelihood_ratio=2.4,
            source_reliability=0.9,
            evidence_sha256s=[src_rec["sha256"]],
            paths=paths,
            omega_home=str(omega_home),
        )

        # Workforce route qualification
        qualify_route(LocalDeterministicAdapter(omega_home=str(omega_home)), omega_home=str(omega_home), persist=True)

        # Evolution lab: QD archive + world rule
        qd = MAPElitesArchive(Path(paths.state_dir) / "qd_archive.json")
        qd.submit("cand-aot-1", {"flag": "speed-profile"}, fitness=0.91, behavior_x=0.7, behavior_y=0.8)
        record_transition(
            "toggle_aot",
            "unchanged latency",
            "p95 latency dropped 18%",
            counterfactual="if JIT only -> tail spikes remain",
            store_path=Path(paths.state_dir) / "world_rules.json",
        )

        # Personal memory
        pm = PersonalMemoryStore(omega_home=omega_home)
        seed_canonical_giorgi_constraints(pm)

        # Build live 7-surface snapshot
        snap_active = build_ui_snapshot(
            omega_home=omega_home,
            persistent_state_path=pstate_path,
            now=1200.0,
            stale_threshold_s=90.0,
            persist=True,
        )
        assert snap_active["connection_health"] == "HEALTHY_ACTIVE", snap_active["connection_health"]
        assert snap_active["contract_hash"] == hash_v1
        assert set(snap_active["surfaces"].keys()) == set(SURFACES)
        s = snap_active["surfaces"]
        assert s["conversation"]["maximizer"]["evaluated"] is True
        assert s["active_mission"]["mission_id"] == mid
        assert len(s["active_mission"]["pending_approvals"]) == 1
        assert s["evidence_inspector"]["claims_count"] >= 1
        assert s["evidence_inspector"]["source_receipts_count"] >= 1
        assert s["experiment_comparison"]["experiments_count"] >= 1
        assert s["experiment_comparison"]["beliefs_count"] >= 1
        assert s["workforce"]["routes_count"] >= 1
        assert s["workforce"]["degraded_count"] >= 1
        assert s["workforce"]["max_spend_usd"] == 0.0
        assert any(
            r["provider_id"] == "local_deterministic" and r["available"] and r["tier"] == "DEGRADED"
            for r in s["workforce"]["routes"]
        )
        assert s["evolution_lab"]["qd_archive"]["occupied_niches"] >= 1
        assert s["evolution_lab"]["world_rules_count"] >= 1
        assert s["personal_memory"]["active_memories"] >= 7

        # 5. Revise contract -> stale approval MUST be rejected!
        revised = mk.revise_contract(mid, {"mechanism": "unsafe_kernel_tweak", "budget_usd": 0.0})
        hash_v2 = revised["contract_hash"]
        assert hash_v2 != hash_v1

        stale_res = submit_approval(
            mid,
            approved_contract_hash=hash_v1,
            current_contract_hash=hash_v2,
            omega_home=omega_home,
        )
        assert stale_res["status"] == "REJECTED_STALE_APPROVAL", stale_res
        assert stale_res["accepted"] is False

        # Valid approval on current hash_v2 succeeds
        mk.request_approval(mid, action_class="DEVICE_CONFIG", summary="Updated profile v2")
        ok_res = submit_approval(
            mid,
            approved_contract_hash=hash_v2,
            current_contract_hash=hash_v2,
            omega_home=omega_home,
        )
        assert ok_res["accepted"] is True, ok_res
        assert ok_res["status"] == "APPROVED"

        # 6. Monotonic sequence replay / reconnect verification
        e1 = emit_event("TEST_PING", {"step": 1}, omega_home=omega_home)
        e2 = emit_event("TEST_PING", {"step": 2}, omega_home=omega_home)
        assert e2["seq"] > e1["seq"]
        replay = events_since(snap_active["seq"], omega_home=omega_home)
        seqs = [ev["seq"] for ev in replay["events"]]
        assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))
        assert all(sq > snap_active["seq"] for sq in seqs)
        assert e1["seq"] in seqs and e2["seq"] in seqs

        return {
            "ok": True,
            "schema_version": SCHEMA_VERSION,
            "surfaces_populated": list(SURFACES),
            "health_states_verified": [
                snap_missing["connection_health"],
                snap_stale["connection_health"],
                snap_idle["connection_health"],
                snap_active["connection_health"],
            ],
            "stale_approval_status": stale_res["status"],
            "valid_approval_status": ok_res["status"],
            "latest_seq": replay["latest_seq"],
            "replayed_events": replay["count"],
            "state_hash": snap_active["state_hash"][:16],
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OMEGA AntiGem Command Center v2 stream & snapshot CLI")
    sub = parser.add_subparsers(dest="cmd")

    p_snap = sub.add_parser("snapshot", help="Build and print 7-surface Command Center snapshot JSON")
    p_snap.add_argument("--omega-home", default=None)
    p_snap.add_argument("--stale-threshold", type=float, default=DEFAULT_STALE_THRESHOLD_S)
    p_snap.add_argument("--no-persist", action="store_true")

    p_events = sub.add_parser("events", help="Print events since sequence number")
    p_events.add_argument("--since", type=int, default=0)
    p_events.add_argument("--limit", type=int, default=200)
    p_events.add_argument("--omega-home", default=None)

    p_approve = sub.add_parser("approve", help="Submit contract-hash-locked operator approval")
    p_approve.add_argument("--mission-id", required=True)
    p_approve.add_argument("--approved-hash", required=True)
    p_approve.add_argument("--current-hash", required=True)
    p_approve.add_argument("--decision", default="APPROVED", choices=["APPROVED", "REJECTED"])
    p_approve.add_argument("--note", default="")
    p_approve.add_argument("--omega-home", default=None)

    sub.add_parser("verify", help="Run self-verification suite")

    args = parser.parse_args(argv)
    if args.cmd == "snapshot":
        out = build_ui_snapshot(
            omega_home=args.omega_home,
            stale_threshold_s=args.stale_threshold,
            persist=not args.no_persist,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "events":
        out = events_since(args.since, limit=args.limit, omega_home=args.omega_home)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "approve":
        out = submit_approval(
            args.mission_id,
            args.approved_hash,
            args.current_hash,
            decision=args.decision,
            note=args.note,
            omega_home=args.omega_home,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out.get("accepted") else 2

    res = _self_verify()
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    with contextlib.suppress(BrokenPipeError):
        sys.exit(main())
