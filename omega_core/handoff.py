"""Structured Phase Handoff & Mid-Task Pivot Engine (Gemini 4 Neon Principle #5 & #8).

Replaces lossy mid-task text compaction with deterministic, hash-verified JSON
phase handoffs that survive fresh subprocesses and protect completed work from
being clobbered during mid-task requirement pivots.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time
from typing import Any

REQUIRED_FIELDS: tuple[str, ...] = (
    "schema_version",
    "goal",
    "phase",
    "owned_files",
    "completed",
    "pending",
    "constraints_digest",
    "next_check",
    "receipts",
    "updated_at",
)


def _canonical_hash(payload: dict[str, Any]) -> str:
    body = {k: payload[k] for k in REQUIRED_FIELDS if k in payload}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _task_hash(item: dict[str, Any]) -> str:
    raw = json.dumps(item, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def write_phase_handoff(
    path: str | Path,
    *,
    goal: str,
    phase: str,
    owned_files: list[str],
    completed: list[dict[str, Any]],
    pending: list[dict[str, Any]],
    constraints_digest: str,
    next_check: str,
    receipts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write a complete, integrity-hashed phase handoff JSON atomically."""
    if not goal.strip() or not phase.strip() or not constraints_digest.strip() or not next_check.strip():
        raise ValueError("Handoff requires non-empty goal, phase, constraints_digest, and next_check.")
    norm_completed = []
    for item in completed:
        entry = dict(item)
        entry.setdefault("hash", _task_hash(entry))
        norm_completed.append(entry)
    payload: dict[str, Any] = {
        "schema_version": 2,
        "goal": goal.strip(),
        "phase": phase.strip(),
        "owned_files": list(owned_files),
        "completed": norm_completed,
        "pending": list(pending),
        "constraints_digest": constraints_digest.strip(),
        "next_check": next_check.strip(),
        "receipts": list(receipts or []),
        "updated_at": round(time.time(), 3),
    }
    payload["integrity_sha256"] = _canonical_hash(payload)

    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(target)
    return payload


def read_phase_handoff(path: str | Path) -> dict[str, Any]:
    """Load and cryptographically verify a phase handoff file. Fails closed on lossy/truncated data."""
    target = Path(path).expanduser()
    if not target.is_file():
        raise ValueError(f"Handoff file missing: {target}")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"Lossy or non-JSON handoff rejected: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Handoff payload must be a JSON object.")
    missing = [k for k in REQUIRED_FIELDS if k not in data]
    if missing:
        raise ValueError(f"Incomplete handoff rejected; missing fields: {missing}")
    expected = str(data.get("integrity_sha256") or "")
    actual = _canonical_hash(data)
    if not expected or expected != actual:
        raise ValueError(f"Handoff integrity mismatch: expected {expected[:12]}, got {actual[:12]}")
    return data


def apply_mid_task_pivot(
    path: str | Path,
    *,
    updated_pending: list[dict[str, Any]],
    added_tasks: list[dict[str, Any]] | None = None,
    new_phase: str | None = None,
) -> dict[str, Any]:
    """Incorporate mid-task requirement updates while preserving all completed tasks byte-identically."""
    current = read_phase_handoff(path)
    preserved_completed = list(current["completed"])
    merged_pending = list(updated_pending) + list(added_tasks or [])
    return write_phase_handoff(
        path,
        goal=current["goal"],
        phase=new_phase or current["phase"],
        owned_files=current["owned_files"],
        completed=preserved_completed,
        pending=merged_pending,
        constraints_digest=current["constraints_digest"],
        next_check=current["next_check"],
        receipts=current["receipts"],
    )
