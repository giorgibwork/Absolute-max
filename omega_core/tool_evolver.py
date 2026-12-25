"""OMEGA Tool Evolver — AIRun Failure-Driven Tool Evolution + ToolDerive/EGCA Backward Chaining.

Two zero-LLM deterministic primitives distilled from v5.49:
  1. AIRun (`mine_tool_failures` / `evolve_tool_guards` / `get_active_guard_hint`):
     Reads `errors.jsonl`, clusters repeated `(tool, error_class)` failure modes,
     and compiles deterministic pre-check hints & guard rules into
     `~/.antigem/state/tool_evolution.json` so agents stop repeating the same
     tool-argument mistakes.
  2. ToolDerive / EGCA (`resolve_prerequisite_chain`):
     Typed capability graph over OMEGA's tools that reasons backward from a
     target output type to compute the exact missing prerequisite tool sequence.
"""
from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path
from typing import Any

from omega_core import atomic_json_write

ERRORS_JSONL = Path.home() / ".antigem" / "state" / "errors.jsonl"
EVOLUTION_PATH = Path.home() / ".antigem" / "state" / "tool_evolution.json"

# Known deterministic corrective hints for recurring error classes
_REMEDIATION_MAP: dict[str, str] = {
    "DESTRUCTIVE": "Do not run destructive delete/reset commands; use reversible edits or explicit confirmation.",
    "PATH_OUTSIDE_HOME": "Android non-root runtime: never write to /tmp or system paths; use $TMPDIR or ~.",
    "POST_TEST_DRIFT": "Code changed after tests ran; re-run targeted tests to refresh the worktree SHA-256 receipt.",
    "MISSING_TESTS": "Run real verification tests after editing code before attempting to stop.",
    "SECRET_LEAK": "Never read or echo ~/.mcp_secret, ~/.omega_env, or ~/.ssh credentials.",
    "TIMEOUT": "Pass an explicit bounded timeout and avoid unbounded shell loops or full-disk scans.",
    "HTTP_429": "Provider hit rate limit (429); rotate immediately to the next live 200-OK provider lane.",
    "HOOK_SLOW": "Batch edits instead of rapid micro-writes to keep hook latency low.",
    "TOOL_ERROR": "Verify file path exists (or check docs/AOCI_MAP.txt) before reading or editing.",
    "HOOK_BLOCK": "Check caller ring and safety guard constraints before retrying the blocked tool.",
}

# Typed capability graph: output_artifact -> (tool_name, required_inputs)
TOOL_IO_GRAPH: dict[str, dict[str, Any]] = {
    "repo_map": {
        "tool": "context_frames.write_aoci_map",
        "requires": ["repo_root"],
    },
    "symbol_graph": {
        "tool": "omega_codegraph.index",
        "requires": ["repo_root"],
    },
    "worktree_fingerprint": {
        "tool": "worktree_gate.worktree_fingerprint",
        "requires": ["repo_root"],
    },
    "verified_quote": {
        "tool": "worktree_gate.verify_verbatim_quote",
        "requires": ["file_path", "quote_text"],
    },
    "verified_diff": {
        "tool": "outer_loop.evaluate_patch_candidate",
        "requires": ["repo_root", "diff_text", "worktree_fingerprint"],
    },
    "promoted_core_skill": {
        "tool": "rsi_gates.slow_sleep_promote",
        "requires": ["verified_diff", "hidden_holdout_scores"],
    },
    "live_url_evidence": {
        "tool": "omega_research.fetch",
        "requires": ["url"],
    },
    "verified_research_report": {
        "tool": "omega_research.research",
        "requires": ["query", "live_url_evidence"],
    },
}


def mine_tool_failures(
    *,
    errors_path: Path = ERRORS_JSONL,
    min_count: int = 2,
    max_lines: int = 1000,
) -> list[dict[str, Any]]:
    """Scan errors.jsonl and return recurring `(tool, error_class)` clusters."""
    if not errors_path.is_file():
        return []
    counts: Counter[tuple[str, str]] = Counter()
    samples: dict[tuple[str, str], str] = {}
    try:
        lines = errors_path.read_text(encoding="utf-8", errors="replace").splitlines()[-max_lines:]
    except OSError:
        return []
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            ev = json.loads(raw)
        except Exception:
            continue
        if not isinstance(ev, dict):
            continue
        tool = str(ev.get("tool") or ev.get("source") or "unknown").strip()
        eclass = str(ev.get("error_class") or ev.get("action_class") or ev.get("kind") or "UNKNOWN").strip().upper()
        key = (tool, eclass)
        counts[key] += 1
        if key not in samples:
            samples[key] = str(ev.get("reason") or "")[:180]

    clusters: list[dict[str, Any]] = []
    for (tool, eclass), cnt in counts.most_common():
        if cnt < min_count:
            continue
        hint = _REMEDIATION_MAP.get(
            eclass,
            f"Recurring `{eclass}` failure on `{tool}` ({cnt}x): verify arguments and preconditions before calling.",
        )
        clusters.append({
            "tool": tool,
            "error_class": eclass,
            "count": cnt,
            "hint": hint,
            "sample_reason": samples.get((tool, eclass), ""),
        })
    return clusters


def evolve_tool_guards(
    *,
    errors_path: Path = ERRORS_JSONL,
    evolution_path: Path = EVOLUTION_PATH,
    min_count: int = 2,
) -> dict[str, Any]:
    """AIRun: compile recurring tool failures into deterministic persisted guard rules."""
    clusters = mine_tool_failures(errors_path=errors_path, min_count=min_count)
    payload = {
        "updated_at": int(time.time()),
        "rule_count": len(clusters),
        "rules": clusters,
    }
    evolution_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json_write(str(evolution_path), payload)
    return payload


def get_active_guard_hint(tool_name: str, *, evolution_path: Path = EVOLUTION_PATH) -> list[str]:
    """Return active AIRun preventive hints for a given tool name."""
    if not evolution_path.is_file():
        return []
    try:
        data = json.loads(evolution_path.read_text(encoding="utf-8"))
        rules = data.get("rules") or []
    except Exception:
        return []
    tlow = (tool_name or "").strip().lower()
    return [
        str(r.get("hint") or "")
        for r in rules
        if isinstance(r, dict) and str(r.get("tool") or "").strip().lower() == tlow and r.get("hint")
    ]


def resolve_prerequisite_chain(
    goal_output: str,
    available_inputs: set[str] | list[str],
    *,
    graph: dict[str, dict[str, Any]] = TOOL_IO_GRAPH,
) -> dict[str, Any]:
    """ToolDerive / EGCA: reason backward from `goal_output` to compute the ordered prerequisite steps."""
    avail = {str(x).strip() for x in available_inputs if str(x).strip()}
    if goal_output in avail:
        return {"ok": True, "goal": goal_output, "steps": [], "missing_inputs": []}

    ordered_steps: list[dict[str, Any]] = []
    missing_leaf: list[str] = []
    visiting: set[str] = set()
    resolved: set[str] = set(avail)

    def _dfs(target: str) -> None:
        if target in resolved:
            return
        if target in visiting:
            missing_leaf.append(f"cycle:{target}")
            return
        spec = graph.get(target)
        if not spec:
            if target not in missing_leaf:
                missing_leaf.append(target)
            return
        visiting.add(target)
        for req in spec.get("requires") or []:
            _dfs(str(req))
        visiting.remove(target)
        ordered_steps.append({
            "produces": target,
            "tool": spec["tool"],
            "requires": list(spec.get("requires") or []),
        })
        resolved.add(target)

    _dfs(goal_output)
    return {
        "ok": len(missing_leaf) == 0,
        "goal": goal_output,
        "steps": ordered_steps,
        "missing_inputs": sorted(set(missing_leaf)),
    }
