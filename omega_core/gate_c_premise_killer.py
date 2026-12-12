"""Gate C: Outer-Loop Premise-Killer, Mechanistic Depth Scorer & Rule-Distillation Engine."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Callable

MECHANISTIC_PATTERNS = (
    # Equations / mathematical relations (e.g., R = E1 * l3, F/kg >= 1.25)
    re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{0,12}\s*(?:=|<=|>=|<|>)\s*[-+0-9A-Za-z_(]"),
    # Physical / biomechanical / hardware units & exact thresholds
    re.compile(
        r"\b\d+(?:\.\d+)?\s*(?:°|deg|ms|s|Hz|kHz|N/mm|N·m|Nm|kg|µV|uV|mm|cm|%|GEL|GBP|USD)(?!\w)",
        re.IGNORECASE,
    ),
    # Statutory / regulatory / API / schema references
    re.compile(
        r"\b(?:Appendix\s+[A-Z0-9]+|Paragraph\s+[A-Z0-9.]+|Section\s+\d+|"
        r"p\s*<\s*0\.\d+|HTTP\s+\d{3}|[a-z_]+\.[a-z_]+\(\)|/[a-z0-9_-]+/[a-z0-9_-]+)\b",
        re.IGNORECASE,
    ),
)

TEMPLATE_DRIFT_PHRASES = (
    "stress-test a checklist",
    "stress test a checklist",
    "generic template",
    "general guidelines",
    "best practices",
    "wrapper around",
    "consult a professional",
    "one-size-fits-all",
    "standard framework",
    "it depends on your goals",
)


@dataclass(frozen=True)
class GateCAudit:
    passed: bool
    mechanistic_hits: int
    template_drift_flags: list[str]
    deficits: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def audit_mechanistic_depth(
    draft: str,
    *,
    min_mechanistic_hits: int = 4,
) -> GateCAudit:
    """Mechanically score whether a draft operates at low-level primitives vs. template fluff."""
    text = draft or ""
    lower = text.lower()
    hits = sum(len(pat.findall(text)) for pat in MECHANISTIC_PATTERNS)
    drift_flags = [p for p in TEMPLATE_DRIFT_PHRASES if p in lower]
    deficits: list[str] = []
    if hits < min_mechanistic_hits:
        deficits.append(f"low_mechanistic_density:{hits}<{min_mechanistic_hits}")
    if drift_flags:
        deficits.append(f"template_drift:{','.join(drift_flags)}")
    return GateCAudit(
        passed=not deficits,
        mechanistic_hits=hits,
        template_drift_flags=drift_flags,
        deficits=deficits,
    )


def build_premise_killer_prompt(
    task: str,
    draft: str,
    profile_summary: str,
    audit: GateCAudit,
) -> str:
    """Build a zero-politeness outer-loop critique prompt for a separate free Kilo model."""
    return (
        "ROLE: Hostile Outer-Loop Premise-Killer. Zero politeness. Do not praise.\n"
        f"USER PROFILE CONSTRAINTS: {profile_summary}\n"
        f"TASK: {task}\n"
        f"MECHANICAL AUDIT: {json.dumps(audit.to_dict(), ensure_ascii=False)}\n"
        "RETURN ONLY COMPACT JSON "
        '{"kill_frame": bool, "lazy_default": str, "missing_primitives": [str], "upgraded_invariant": str}:\n'
        "1. FRAME-KILL: Where did the draft patch/stress-test a generic template instead of building a ground-up engine?\n"
        "2. DEPTH-FLOOR: Which raw low-level primitives (equations, joint angles, force-time thresholds, statutory paragraphs, API/hardware internals) are missing?\n"
        "3. HOSTILE-USER PUSHBACK: What exact 1-sentence objection would the user raise to make this 10x deeper and more custom?\n"
        f"DRAFT:\n{draft}\n"
    )


def distill_rule_event(
    log_path: Path | str,
    *,
    trigger: str,
    lazy_default: str,
    upgraded_invariant: str,
) -> dict[str, Any]:
    """Append a structured failure-to-rule record so recurring lazy patterns become permanent gates."""
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    event = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "trigger": trigger.strip(),
        "lazy_default": lazy_default.strip(),
        "upgraded_invariant": upgraded_invariant.strip(),
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    return event


def propose_rubric_patches(
    log_path: Path | str,
    *,
    min_occurrences: int = 2,
) -> list[dict[str, Any]]:
    """Surface recurring failure modes that qualify for promotion into hard code gates."""
    path = Path(log_path)
    if not path.exists():
        return []
    counts: Counter[tuple[str, str]] = Counter()
    triggers: dict[tuple[str, str], list[str]] = {}
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            key = (row["lazy_default"], row["upgraded_invariant"])
            counts[key] += 1
            triggers.setdefault(key, []).append(row["trigger"])
    proposals = []
    for (lazy_default, invariant), count in counts.most_common():
        if count >= min_occurrences:
            proposals.append(
                {
                    "occurrences": count,
                    "lazy_default": lazy_default,
                    "upgraded_invariant": invariant,
                    "sample_triggers": triggers[(lazy_default, invariant)][:3],
                }
            )
    return proposals


def run_gate_c_loop(
    *,
    task: str,
    initial_draft: str,
    profile_summary: str,
    call_critic_fn: Callable[[str], dict[str, Any]],
    call_rewrite_fn: Callable[[str, dict[str, Any]], str],
    log_path: Path | str | None = None,
    max_iters: int = 2,
    min_mechanistic_hits: int = 4,
) -> dict[str, Any]:
    """Execute the outer-loop Premise-Killer + auto-rewrite cycle."""
    draft = initial_draft
    rewrites = 0
    history: list[dict[str, Any]] = []
    for _ in range(max_iters):
        audit = audit_mechanistic_depth(draft, min_mechanistic_hits=min_mechanistic_hits)
        critic_prompt = build_premise_killer_prompt(task, draft, profile_summary, audit)
        verdict = call_critic_fn(critic_prompt) or {}
        kill_frame = bool(verdict.get("kill_frame", False))
        history.append({"audit": audit.to_dict(), "verdict": verdict})
        if audit.passed and not kill_frame:
            return {
                "passed": True,
                "rewrites": rewrites,
                "final_draft": draft,
                "final_audit": audit.to_dict(),
                "history": history,
            }
        if log_path is not None and verdict.get("lazy_default"):
            distill_rule_event(
                log_path,
                trigger=task[:120],
                lazy_default=str(verdict.get("lazy_default", "")),
                upgraded_invariant=str(verdict.get("upgraded_invariant", "enforce_low_level_engine")),
            )
        draft = call_rewrite_fn(draft, verdict)
        rewrites += 1
    final_audit = audit_mechanistic_depth(draft, min_mechanistic_hits=min_mechanistic_hits)
    return {
        "passed": final_audit.passed,
        "rewrites": rewrites,
        "final_draft": draft,
        "final_audit": final_audit.to_dict(),
        "history": history,
    }
