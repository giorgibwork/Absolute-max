"""Goal drive: a persistent, fail-closed command that keeps work alive until met.

`omega goal --drive "objective" --until "shell command"` blocks Stop while the
acceptance command fails. It survives compaction, model swaps and new chats.
Operator cancel: `omega goal --drive-stop`.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from .errors import swallow as _omega_swallow


def drive_path(paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.state_dir, "goal_drive.json")


def load(paths: OmegaPaths | None = None) -> dict[str, Any]:
    dp = drive_path(paths)
    if not os.path.isfile(dp):
        return {"active": False, "objective": "", "until": "", "attempts": 0}
    try:
        with open(dp, encoding="utf-8") as f:
            d = __import__("json").load(f)
        if isinstance(d, dict):
            return d
    except Exception as _exc:
        _omega_swallow("goal_drive", _exc)
    return {"active": False, "objective": "", "until": "", "attempts": 0}


def set_drive(objective: str, until_cmd: str, *, max_attempts: int = 100,
              paths: OmegaPaths | None = None, conv_id: str = "") -> dict[str, Any]:
    d = {
        "active": True,
        "conv_id": str(conv_id or os.environ.get("OMEGA_CONV_ID", "")),
        "objective": str(objective)[:1200],
        "until": str(until_cmd)[:1200],
        "max_attempts": max(1, int(max_attempts)),
        "attempts": 0,
        "last_checked": 0,
        "last_output": "",
        "created": time.time(),
    }
    atomic_json_write(drive_path(paths), d, indent=1)
    return d


def clear_drive(paths: OmegaPaths | None = None) -> dict[str, Any]:
    d = load(paths)
    d.update({"active": False, "completed_at": time.time()})
    atomic_json_write(drive_path(paths), d, indent=1)
    return d


def _shell() -> str:
    return shutil.which("bash") or shutil.which("zsh") or os.environ.get("SHELL") or "sh"


def check(paths: OmegaPaths | None = None, *, force: bool = False) -> dict[str, Any]:
    """Run the acceptance command (bounded). Exit 0 means the goal is met."""
    d = load(paths)
    if not d.get("active"):
        return {"active": False, "met": False, "reason": "no active drive"}
    now = time.time()
    if not force and now - float(d.get("last_checked") or 0) < 15:
        return {"active": True, "met": False, "reason": "recent check pending",
                "objective": d.get("objective", ""), "until": d.get("until", "")}
    out = ""
    rc = 1
    try:
        r = subprocess.run([_shell(), "-c", str(d.get("until") or "false")],
                           capture_output=True, text=True, timeout=90,
                           cwd=(paths or get_paths()).repo_root)
        rc = r.returncode
        out = ((r.stdout or "") + (r.stderr or "")).strip()[-400:]
    except subprocess.TimeoutExpired:
        out = "acceptance command timed out"
    except Exception as _exc:
        out = type(_exc).__name__
    d["last_checked"] = now
    d["last_output"] = out
    d["attempts"] = int(d.get("attempts") or 0) + 1
    if rc == 0:
        d["active"] = False
        d["completed_at"] = now
        atomic_json_write(drive_path(paths), d, indent=1)
        return {"active": False, "met": True, "reason": "acceptance met", "output": out}
    exhausted = d["attempts"] >= int(d.get("max_attempts") or 100)
    if exhausted:
        d["active"] = False
    atomic_json_write(drive_path(paths), d, indent=1)
    return {
        "active": not exhausted, "met": False, "exhausted": exhausted,
        "reason": ("goal drive acceptance not met" if not exhausted else "goal drive attempt limit reached"),
        "objective": d.get("objective", ""), "until": d.get("until", ""),
        "attempts": d["attempts"], "output": out,
    }


def block(paths: OmegaPaths | None = None, conv_id: str = "") -> str:
    """Chat-scoped: inject only into the owning conversation, never into unrelated new chats."""
    d = load(paths)
    if not d.get("active") or not conv_id or d.get("conv_id") != conv_id:
        return ""
    txt = (
        "<goal_drive ACTIVE>\n"
        f"Objective: {d.get('objective','')}\n"
        f"Acceptance command: {d.get('until','')}\n"
        "Stop is blocked until the acceptance command exits 0. Continue working.\n"
        "</goal_drive ACTIVE>"
    )
    return txt[:900]
