"""Durable goal checkpoint for cross-compaction continuity (OMEGA APEX v9.5)."""
from __future__ import annotations

import json
import os
import time
from typing import Any

from omega_core.errors import swallow as _omega_swallow

from . import OmegaPaths, ensure_dirs, get_paths, locked_file_op
from .llm_pool import warm_urlopen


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
            with open(ap, encoding="utf-8") as f:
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
    sm = g.get("synced_modules") or {}
    if sm:
        parts = [f"floor={sm.get('principal_floor')}"]
        if sm.get("max_hours_to_close") is not None:
            parts.append(f"max_h={sm.get('max_hours_to_close')}")
        if sm.get("max_stake") is not None:
            parts.append(f"max_stake={sm.get('max_stake')}")
        parts.append(f"daemon={sm.get('services_up')}")
        lines.append("SYNC: " + " | ".join(parts))
    text = "\n".join(lines)
    return text[:max_chars]


def sync_goal(
    goal: str,
    *,
    max_hours_to_close: float | None = None,
    max_stake: float | None = None,
    assumptions: list[str] | None = None,
    check_daemon: bool = True,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Synchronize all core OMEGA modules around a single active goal.

    Compiles pinned rules, audits the goal from first principles (slop/assumptions/
    temporary limits), locks optional time/stake bounds into action_constraints.json
    for pre_tool_guard, checks live Rust omega-daemon health, and writes one shared
    checkpoint into goal_state.json so every module and turn reads the same state.
    """
    import urllib.request

    from omega_core.daemon_auth import auth_headers
    from omega_core.first_principles import audit_first_principles, compile_pinned_constraints

    p = paths or get_paths()
    g_text = str(goal or "").strip()
    if not g_text:
        return {"ok": False, "error": "goal must be non-empty"}

    # 1. Compile 26 pinned rules -> action_constraints.json
    c_path = os.path.join(p.state_dir, "action_constraints.json")
    comp = compile_pinned_constraints(out_path=c_path)
    constraints = dict(comp["compiled"])
    if max_hours_to_close is not None:
        constraints["max_hours_to_close"] = float(max_hours_to_close)
    if max_stake is not None:
        constraints["max_stake"] = float(max_stake)
    tmp_c = c_path + ".tmp"
    with open(tmp_c, "w", encoding="utf-8") as cf:
        json.dump(constraints, cf, indent=2, ensure_ascii=False)
        cf.write("\n")
    os.replace(tmp_c, c_path)

    # 2. First-principles audit (irreducible / inherited / temporary / banned slop)
    fp = audit_first_principles(g_text, assumptions=assumptions or [])

    # 3. Live Rust daemon health snapshot
    daemon_ok = False
    services_up = 0
    services_total = 0
    if check_daemon:
        try:
            request = urllib.request.Request("http://127.0.0.1:4444/api/health", headers=auth_headers())
            with warm_urlopen(request, timeout=4) as resp:
                h = json.loads(resp.read().decode("utf-8", errors="replace"))
            svcs = h.get("services") or []
            services_total = len(svcs)
            services_up = sum(1 for s in svcs if s.get("up") and not s.get("circuit_open"))
            daemon_ok = bool(h.get("ok")) and services_up == services_total and services_total >= 4
        except Exception as _exc:
            _omega_swallow("goal_sync_daemon", _exc, hot=True)

    # 4. Save unified state snapshot into goal_state.json
    ap = goal_state_path(p)

    def _op() -> dict[str, Any]:
        state = load_goal_state(p)
        state["objective"] = g_text
        state["updated_at"] = int(time.time())
        state["synced_modules"] = {
            "first_principles_ok": bool(fp.get("ok")),
            "axiom_violations": fp.get("axiom_violations") or [],
            "temporary_constraints": [t.get("id") for t in (fp.get("temporary_constraints") or [])],
            "principal_floor": constraints.get("principal_floor", 2000.0),
            "max_hours_to_close": constraints.get("max_hours_to_close"),
            "max_stake": constraints.get("max_stake"),
            "daemon_ok": daemon_ok,
            "services_up": f"{services_up}/{services_total}",
            "constraints_path": c_path,
            "research_stealth": "scrapling_bridge",
            "e2e_gate": "omega e2e",
        }
        tmp = ap + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
        os.replace(tmp, ap)
        return state

    state = locked_file_op(ap + ".lock", _op)
    return {
        "ok": bool(fp.get("ok")),
        "goal": g_text,
        "slop_blocked": not bool(fp.get("ok")),
        "axiom_violations": fp.get("axiom_violations") or [],
        "temporary_constraints": fp.get("temporary_constraints") or [],
        "principal_floor": constraints.get("principal_floor", 2000.0),
        "max_hours_to_close": constraints.get("max_hours_to_close"),
        "max_stake": constraints.get("max_stake"),
        "daemon_ok": daemon_ok,
        "services_up": f"{services_up}/{services_total}",
        "constraints_path": c_path,
        "goal_state_path": ap,
        "synced_modules": state["synced_modules"],
    }


def extract_bounds_from_text(text: str) -> tuple[float | None, float | None]:
    """Extract explicit time-window (hours) and stake bounds from plain user text."""
    import re

    t = str(text or "")
    max_h: float | None = None
    max_s: float | None = None

    m_h = re.search(
        r"(?:<=|under|within|less\s+than|at\s+most|max(?:imum)?)\s*(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours)\b",
        t,
        re.IGNORECASE,
    )
    if m_h:
        max_h = float(m_h.group(1))
    else:
        m_m = re.search(
            r"(?:<=|under|within|less\s+than|at\s+most|max(?:imum)?)\s*(\d+(?:\.\d+)?)\s*(?:m|min|mins|minute|minutes)\b",
            t,
            re.IGNORECASE,
        )
        if m_m:
            max_h = round(float(m_m.group(1)) / 60.0, 4)

    m_s = re.search(
        r"(?:max(?:imum)?|at\s+most|<=|under|cap(?:ped)?\s+at)\s+(?:stake\s+)?(?:\$|usd\s*|gel\s*)(\d+(?:\.\d+)?)",
        t,
        re.IGNORECASE,
    )
    if not m_s:
        m_s = re.search(
            r"(?:max(?:imum)?|at\s+most|<=|under|cap(?:ped)?\s+at)\s+(?:stake\s+)?(\d+(?:\.\d+)?)\s*(?:usd|gel|\$|stake)\b",
            t,
            re.IGNORECASE,
        )
    if m_s:
        max_s = float(m_s.group(1))
    return max_h, max_s
