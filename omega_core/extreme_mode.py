"""Extreme / absolutely-delusional mode latch.

The OS latches the mode; the model cannot quietly downgrade it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths

TRIGGER_RX = re.compile(
    r"(?:/be-delusional|most extreme|absolutely delusional|delusional|shatter the ceiling|"
    r"grandest|1000x|100x|maximize|fully realize the potential)", re.IGNORECASE)

STAGES = [
    "objective", "veto_scan", "move37", "orthogonal_sweep", "recombination",
    "escalation", "ceiling_or_win", "launch", "verify", "land", "live_proof", "compound",
]


def detect(text: str) -> bool:
    return bool(TRIGGER_RX.search(text or ""))


def state_path(paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.state_dir, "extreme_mode.json")


def state(paths: OmegaPaths | None = None) -> dict[str, Any]:
    try:
        with open(state_path(paths), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"latched": False, "stages": {}}


def latch(goal: str, paths: OmegaPaths | None = None, conv_id: str = "") -> dict[str, Any]:
    st = {
        "latched": True,
        "conv_id": str(conv_id or ""),
        "goal": goal[:1200],
        "goal_hash": hashlib.sha256(goal.encode("utf-8")).hexdigest()[:16],
        "ts": time.time(),
        "stages": {},
    }
    atomic_json_write(state_path(paths), st, indent=1)
    return st


def mark(stage: str, evidence: str = "", paths: OmegaPaths | None = None) -> dict[str, Any]:
    st = state(paths)
    if not st.get("latched"):
        st = latch(stage, paths)
    st.setdefault("stages", {})[stage] = {"evidence": evidence[:400], "ts": time.time()}
    atomic_json_write(state_path(paths), st, indent=1)
    return st


def clear(paths: OmegaPaths | None = None) -> None:
    atomic_json_write(state_path(paths), {"latched": False, "stages": {}}, indent=1)


def anchor_block(paths: OmegaPaths | None = None, *, budget: int = 700, conv_id: str = "") -> str:
    """Chat-scoped: only the conversation that latched the mode sees it (no bleed into new chats)."""
    st = state(paths)
    if not st.get("latched") or not conv_id or st.get("conv_id") != conv_id:
        return ""
    done = [s for s in STAGES if s in (st.get("stages") or {})]
    todo = [s for s in STAGES if s not in (st.get("stages") or {})]
    txt = (
        "<extreme_mode latched>\n"
        f"Goal hash: {st.get('goal_hash','')}. Do not soften or redefine this goal.\n"
        f"Stages done: {', '.join(done) or 'none'}\n"
        f"Stages remaining: {', '.join(todo)}\n"
        "Kill the obvious answer. Non-consensus, 10x-100x, live proof. "
        "Stopping below target requires a verified ceiling with causal proof.\n"
        "Self-arm before building: run omega goal --drive '<deliverable>' "
        "--until '<fast pass/fail shell check>' --conv <this chat>. "
        "You cannot finish until that check exits 0; the user never writes checks.\n"
        "</extreme_mode latched>"
    )
    return txt[:budget]
