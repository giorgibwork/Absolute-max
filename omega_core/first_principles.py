#!/usr/bin/env python3
"""First-Principles Enforcement & Action-Constraint Compiler (OMEGA OS).

Turns the calibrated Master Operator Axioms into executable deterministic code:
  1. `compile_pinned_constraints()` compiles `~/.antigem/memory/pinned_constraints.json`
     into `~/.antigem/state/action_constraints.json` (principal_floor, hard bounds,
     and proposal-level forbidden terms).
  2. `audit_first_principles()` decomposes any goal/solution into:
       - irreducible_constraints (math/physics/hard platform limits)
       - inherited_assumptions (consensus habits to challenge before copying)
       - temporary_constraints (free-tier / phone-only limits + outgrow vectors)
       - axiom_violations (slop, swarms, blind deletion, vanity unit-count flexing)
       - e2e_falsification_required (concrete live pass/fail test required)
  3. `check_candidate()` evaluates a JSON action/trade/plan against the live
     compiled constraints + optional explicit overrides (fail-closed via tx_gate).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from omega_core.tx_gate import enforce_action_constraints

_DEFAULT_PINNED = Path.home() / ".antigem" / "memory" / "pinned_constraints.json"
_DEFAULT_COMPILED = Path.home() / ".antigem" / "state" / "action_constraints.json"

_TEMP_CONSTRAINT_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    (
        re.compile(r"\b(?:free[- ]tier|\$0|zero[- ]cost|no[- ]budget)\b", re.IGNORECASE),
        "free_tier_ceiling",
        "Temporary constraint: use free pools now, earmark first validated revenue to buy compute/APIs/VPS.",
    ),
    (
        re.compile(r"\b(?:phone[- ]only|android[- ]only|termux|poco f6)\b", re.IGNORECASE),
        "phone_only_hardware",
        "Temporary constraint: offload Rust/APK builds to GitHub Actions now; graduate to desktop/VPS once revenue funds it.",
    ),
    (
        re.compile(r"\b(?:no sdk|no rust toolchain|no root|non-root)\b", re.IGNORECASE),
        "local_toolchain_gap",
        "Use remote CI cross-compilation or verified .venv/system Python lanes; treat local gap as routing, not inability.",
    ),
]

_INHERITED_ASSUMPTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\b(?:everyone uses|best practice|industry standard|standard approach|usually|typically)\b", re.IGNORECASE),
        "Consensus habit cited — verify it still holds from physics/data for THIS target.",
    ),
    (
        re.compile(r"\b(?:wait years|long term|slow and steady|gradually)\b", re.IGNORECASE),
        "Slow-compounding assumption — check for orthogonal high-leverage feedback loops first.",
    ),
    (
        re.compile(r"\b(?:delete everything|rewrite from scratch|strip down to)\b", re.IGNORECASE),
        "Blind-deletion reflex — check Axiom #1 (integration & compounding over blind deletion).",
    ),
    (
        re.compile(r"\b(?:unit tests? pass(?:ed)?|hundreds of tests?|\d{3}/\d{3})\b", re.IGNORECASE),
        "Vanity unit-count signal — require a live end-to-end functional test (`omega e2e`) instead.",
    ),
]

_SLOP_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"\bcold[- ]email", re.IGNORECASE), "BANNED_SLOP", "cold-email agency cliche"),
    (re.compile(r"\bgeneric\s+scraper|\bapify\s+scraper", re.IGNORECASE), "BANNED_SLOP", "generic scraper cliche"),
    (re.compile(r"\bmulti[- ]agent\s+swarm|\bagent\s+swarm", re.IGNORECASE), "BANNED_SWARM", "bloated unchecked multi-agent swarm"),
    (re.compile(r"\bez[- ]bar\b|\bmid[- ]cable", re.IGNORECASE), "BANNED_EQUIPMENT", "rejected gym equipment"),
    (re.compile(r"\bspeed_mode\b|POWER_PERFORMANCE_MODE_OPEN", re.IGNORECASE), "BANNED_DEVICE_FLAG", "rejected MIUI flag"),
]

_PROPOSAL_FORBIDDEN_TERMS = [
    "cold-email",
    "apify scraper",
    "agent swarm",
    "ez-bar",
    "mid-cable",
    "speed_mode",
    "POWER_PERFORMANCE_MODE_OPEN",
]


def _extract_principal_floor(pinned: list[str]) -> float:
    for line in pinned:
        m = re.search(r"ring-fenced\s+([\d,]+(?:\.\d+)?)\s*GEL", line, re.IGNORECASE)
        if m:
            return float(m.group(1).replace(",", ""))
    return 2000.0


def compile_pinned_constraints(
    pinned_path: str | Path | None = None,
    out_path: str | Path | None = None,
) -> dict[str, Any]:
    """Compile `~/.antigem/memory/pinned_constraints.json` into deterministic JSON."""
    src = Path(pinned_path) if pinned_path else _DEFAULT_PINNED
    dst = Path(out_path) if out_path else _DEFAULT_COMPILED
    pinned: list[str] = []
    if src.is_file():
        raw = json.loads(src.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            pinned = [str(x) for x in raw]

    principal_floor = _extract_principal_floor(pinned)
    compiled: dict[str, Any] = {
        "schema_version": 1,
        "source": str(src),
        "pinned_count": len(pinned),
        "principal_floor": principal_floor,
        "proposal_forbidden_terms": list(_PROPOSAL_FORBIDDEN_TERMS),
        "require_live_e2e_receipt": True,
        "no_agent_swarms": True,
        "no_fast_skim_research": True,
    }
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp")
    tmp.write_text(json.dumps(compiled, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, dst)
    return {"ok": True, "path": str(dst), "compiled": compiled}


def load_compiled_constraints(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else _DEFAULT_COMPILED
    if not p.is_file():
        return compile_pinned_constraints(out_path=p)["compiled"]
    data = json.loads(p.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def audit_first_principles(
    goal: str,
    *,
    assumptions: list[str] | None = None,
    proposed_solution: str = "",
) -> dict[str, Any]:
    """Break a goal/solution down to irreducible truths, assumptions & temp constraints."""
    combined = " ".join(x for x in [goal, proposed_solution, *(assumptions or [])] if x).strip()
    temp_constraints = [
        {"id": cid, "outgrow_path": path}
        for rx, cid, path in _TEMP_CONSTRAINT_PATTERNS
        if rx.search(combined)
    ]
    inherited_flags = [
        {"match": rx.search(combined).group(0), "challenge": msg}  # type: ignore[union-attr]
        for rx, msg in _INHERITED_ASSUMPTION_PATTERNS
        if rx.search(combined)
    ]
    violations = [
        {"code": code, "detail": detail}
        for rx, code, detail in _SLOP_PATTERNS
        if rx.search(combined)
    ]
    for a in assumptions or []:
        if a.strip():
            inherited_flags.append({
                "match": a.strip()[:120],
                "challenge": "Explicitly test whether this assumption is irreducible or inherited habit.",
            })

    irreducible = [
        "Hard math/physics/API contracts and explicit user numeric/time/scope bounds.",
        f"Ring-fenced principal floor: {load_compiled_constraints().get('principal_floor', 2000.0):.0f} GEL.",
    ]
    ok = len(violations) == 0
    return {
        "ok": ok,
        "goal": goal.strip(),
        "irreducible_constraints": irreducible,
        "inherited_assumptions": inherited_flags,
        "temporary_constraints": temp_constraints,
        "axiom_violations": violations,
        "e2e_falsification_required": "Declare a live zero-mock pass/fail command (e.g. `omega e2e`) before claiming done.",
    }


def check_candidate(
    candidate: dict[str, Any],
    *,
    max_hours_to_close: float | None = None,
    max_stake: float | None = None,
    constraints_path: str | Path | None = None,
) -> dict[str, Any]:
    """Check an action/market/plan candidate against compiled pinned constraints (fail-closed)."""
    base = load_compiled_constraints(constraints_path)
    eff: dict[str, Any] = {
        "principal_floor": base.get("principal_floor", 2000.0),
        "forbidden_terms": base.get("proposal_forbidden_terms") or list(_PROPOSAL_FORBIDDEN_TERMS),
    }
    if max_hours_to_close is not None:
        eff["max_hours_to_close"] = float(max_hours_to_close)
    if max_stake is not None:
        eff["max_stake"] = float(max_stake)
    return enforce_action_constraints(candidate, eff)
