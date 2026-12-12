"""Gate C: Outer-Loop Premise-Killer, Mechanistic Depth Scorer & Rule-Distillation Engine."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any
from collections.abc import Callable

from .errors import swallow as _swallow

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

EQUATION_RE = re.compile(
    r"\b[A-Za-z_][A-Za-z0-9_]{0,12}\s*(?:=|<=|>=|<|>)\s*[-+0-9A-Za-z_(]"
)

MECHANISTIC_PATTERNS = (
    # Universal STEM / engineering / finance / compute / physical units & thresholds
    re.compile(
        r"\b\d+(?:\.\d+)?\s*(?:°[CF]?|deg|rad|ns|us|µs|ms|s|Hz|kHz|MHz|GHz|dB|"
        r"mV|V|mA|A|mW|W|kW|Ω|ohm|N/mm|N·m|Nm|N|kPa|MPa|Pa|bar|psi|RPM|"
        r"kg|mg|µg|g|mL|L|mmol|mol|µV|uV|mm|cm|km|px|fps|bps|kbps|Mbps|Gbps|"
        r"KB|MB|GB|TB|%|GEL|GBP|USD|EUR)(?!\w)",
        re.IGNORECASE,
    ),
    # Universal statutory / standards / algorithmic / API / schema primitives
    re.compile(
        r"\b(?:Appendix\s+[A-Z0-9]+|Paragraph\s+[A-Z0-9.]+|Section\s+\d+|"
        r"Article\s+\d+|Clause\s+\d+|RFC\s*\d+|ISO\s*\d+|IEEE\s*\d+|"
        r"p\s*<\s*0\.\d+|O\([^)]{1,20}\)|HTTP\s+\d{3}|"
        r"[a-z_]+\.[a-z_]+\(\)|/[a-z0-9_-]+/[a-z0-9_-]+)(?!\w)",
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


def parse_bool(val: Any) -> bool:
    """Safely coerce LLM-returned booleans without treating 'false'/'0'/'no' as True."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes", "y")
    return False


def extract_first_json_object(raw: str) -> dict[str, Any] | None:
    """Decode the first valid JSON object from noisy LLM output (non-greedy)."""
    text = raw or ""
    decoder = json.JSONDecoder()
    idx = 0
    while True:
        start = text.find("{", idx)
        if start == -1:
            return None
        try:
            obj, _ = decoder.raw_decode(text, start)
            if isinstance(obj, dict):
                return obj
        except Exception as exc:
            _swallow("gate_c_raw_decode", exc, hot=True)
        idx = start + 1


def audit_mechanistic_depth(
    draft: str,
    *,
    min_mechanistic_hits: int = 4,
) -> GateCAudit:
    """Mechanically score whether a draft operates at low-level primitives vs. template fluff."""
    text = draft or ""
    text_no_urls = URL_RE.sub(" ", text)
    lower = text.lower()
    hits = len(EQUATION_RE.findall(text_no_urls))
    hits += sum(len(pat.findall(text_no_urls)) for pat in MECHANISTIC_PATTERNS)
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
    with path.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    continue
                lazy = str(row.get("lazy_default") or "").strip()
                inv = str(row.get("upgraded_invariant") or "").strip()
                if not lazy or not inv:
                    continue
                trig = str(row.get("trigger") or "").strip()
            except Exception as exc:
                _swallow("gate_c_corrupt_jsonl", exc, hot=True)
                continue
            key = (lazy, inv)
            counts[key] += 1
            triggers.setdefault(key, []).append(trig)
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
        kill_frame = parse_bool(verdict.get("kill_frame", False))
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
