"""Durable goal checkpoint for cross-compaction continuity (OMEGA APEX v9.5)."""
from __future__ import annotations

import json
import os
import time
from typing import Any

from omega_core.errors import swallow as _omega_swallow

from . import OmegaPaths, ensure_dirs, get_paths, locked_file_op


def goal_state_path(paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.state_dir, "goal_state.json")


def _default() -> dict[str, Any]:
    return {"objective": "", "done": [], "next": [], "decisions": [], "benchmarks": {}, "head": "", "updated_at": 0}


def load_goal_state(paths: OmegaPaths | None = None) -> dict[str, Any]:
    ap = goal_state_path(paths)
    base = _default()
    if os.path.exists(ap):
        try:
            with open(ap, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for k in list(base.keys()):
                    if k in data and data[k] is not None:
                        base[k] = data[k]
                for k, v in data.items():
                    if k not in base:
                        base[k] = v
        except Exception as _exc:
            _omega_swallow("goal_state", _exc)
    return base


def _dedup_append(lst: list, items) -> list:
    if isinstance(items, str):
        items = [items]
    for it in (items or []):
        if it is None:
            continue
        s = str(it).strip()
        if s and s not in lst:
            lst.append(s)
    return lst


def update_goal_state(*, objective=None, done=None, next_steps=None, decisions=None, benchmarks=None, head=None, paths=None, replace_next=True) -> dict[str, Any]:
    p = paths or get_paths()
    ap = goal_state_path(p)

    def _op() -> dict[str, Any]:
        state = load_goal_state(p)
        if objective is not None:
            state["objective"] = str(objective).strip()
        if done is not None:
            _dedup_append(state.setdefault("done", []), done)
        if next_steps is not None:
            if replace_next:
                state["next"] = []
            _dedup_append(state.setdefault("next", []), next_steps)
        if decisions is not None:
            _dedup_append(state.setdefault("decisions", []), decisions)
        if benchmarks:
            state.setdefault("benchmarks", {}).update(benchmarks)
        if head is not None:
            state["head"] = str(head).strip()
        state["updated_at"] = int(time.time())
        tmp = ap + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
        os.replace(tmp, ap)
        return state

    return locked_file_op(ap + ".lock", _op)


def clear_goal_state(paths=None) -> dict[str, Any]:
    p = paths or get_paths()
    ap = goal_state_path(p)
    state = _default()
    tmp = ap + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(tmp, ap)
    return state


def format_goal_block(goal=None, max_chars: int = 600) -> str:
    g = goal or _default()
    lines = ["[Omega Goal State - Durable Across Compaction]"]
    if g.get("objective"):
        lines.append(f"GOAL: {g['objective']}")
    if g.get("done"):
        lines.append("DONE: " + " | ".join(str(x)[:80] for x in g["done"][-6:]))
    if g.get("next"):
        lines.append("NEXT: " + " | ".join(str(x)[:80] for x in g["next"][-6:]))
    if g.get("decisions"):
        lines.append("DECISIONS: " + " | ".join(str(x)[:80] for x in g["decisions"][-6:]))
    if g.get("benchmarks"):
        bm = ", ".join(f"{k}={v}" for k, v in list(g["benchmarks"].items())[-6:])
        lines.append(f"BENCH: {bm}")
    if g.get("head"):
        lines.append(f"HEAD: {g['head']}")
    text = "\n".join(lines)
    return text[:max_chars]
