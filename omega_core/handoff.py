"""Structured Phase Handoff & Mid-Task Pivot Engine (Gemini 4 Neon Principle #5 & #8).

Replaces lossy mid-task text compaction with deterministic, hash-verified JSON
phase handoffs that survive fresh subprocesses and protect completed work from
being clobbered during mid-task requirement pivots.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import stat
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


def _require_non_empty_str(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Handoff field '{name}' must be a non-empty string.")
    return value.strip()


def _require_list(name: str, value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"Handoff field '{name}' must be a list.")
    return value


def _require_dict_list(name: str, value: Any) -> list[dict[str, Any]]:
    items = _require_list(name, value)
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"Handoff field '{name}' entry at index {idx} must be a dict.")
    return items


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
    norm_goal = _require_non_empty_str("goal", goal)
    norm_phase = _require_non_empty_str("phase", phase)
    norm_constraints_digest = _require_non_empty_str("constraints_digest", constraints_digest)
    norm_next_check = _require_non_empty_str("next_check", next_check)

    valid_owned_files = _require_list("owned_files", owned_files)
    valid_completed = _require_dict_list("completed", completed)
    valid_pending = _require_dict_list("pending", pending)
    valid_receipts = [] if receipts is None else _require_list("receipts", receipts)

    norm_completed = []
    for item in valid_completed:
        entry = copy.deepcopy(item)
        entry.setdefault("hash", _task_hash(entry))
        norm_completed.append(entry)
    payload: dict[str, Any] = {
        "schema_version": 2,
        "goal": norm_goal,
        "phase": norm_phase,
        "owned_files": copy.deepcopy(valid_owned_files),
        "completed": norm_completed,
        "pending": copy.deepcopy(valid_pending),
        "constraints_digest": norm_constraints_digest,
        "next_check": norm_next_check,
        "receipts": copy.deepcopy(valid_receipts),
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
    try:
        st = target.stat()
    except OSError as exc:
        raise ValueError(f"Handoff file missing: {target}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Handoff path must be a regular file: {target}")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"Lossy or non-JSON handoff rejected: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Handoff payload must be a JSON object.")
    missing = [k for k in REQUIRED_FIELDS if k not in data]
    if missing:
        raise ValueError(f"Incomplete handoff rejected; missing fields: {missing}")
    schema_version = data.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int) or schema_version != 2:
        raise ValueError(f"Invalid handoff schema_version: {schema_version!r} (expected int 2).")
    _require_dict_list("completed", data.get("completed"))
    _require_dict_list("pending", data.get("pending"))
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
    valid_updated_pending = _require_dict_list("updated_pending", updated_pending)
    valid_added_tasks = [] if added_tasks is None else _require_dict_list("added_tasks", added_tasks)

    current = read_phase_handoff(path)
    preserved_completed = copy.deepcopy(current["completed"])
    preserved_receipts = copy.deepcopy(current["receipts"])
    merged_pending = copy.deepcopy(valid_updated_pending) + copy.deepcopy(valid_added_tasks)
    return write_phase_handoff(
        path,
        goal=current["goal"],
        phase=new_phase or current["phase"],
        owned_files=copy.deepcopy(current["owned_files"]),
        completed=preserved_completed,
        pending=merged_pending,
        constraints_digest=current["constraints_digest"],
        next_check=current["next_check"],
        receipts=preserved_receipts,
    )
