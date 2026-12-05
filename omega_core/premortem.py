"""Premortem simulator for the model running inside OMEGA OS.

Before ANY code edit, file write, or shell mutation, simulate failure modes
and pick the robust path. Returns a robustness score; block or flag if below
threshold. Code-enforced, deterministic, <5ms.

This makes the MODEL reason before it acts — not after.
"""
from __future__ import annotations

import re
from typing import Any


# Mutation targets that are high-risk
HIGH_RISK_PATHS = re.compile(
    r"(?:omega_core/(?:critic|kernel|router|cli|codemode)\.py|omega_core/__init__\.py|native/omega_(?:pre|post)_tool\.c|~/\.gemini/|~/\.config/opencode/|~/\.omega_env)",
    re.IGNORECASE,
)

# Patterns that signal a risky edit
RISKY_PATTERNS = [
    (re.compile(r"except\s+Exception\s*:\s*pass", re.IGNORECASE), "silent exception swallowing"),
    (re.compile(r"os\.execv|subprocess\.(?:run|Popen|call)|os\.system", re.IGNORECASE), "shell/subprocess execution"),
    (re.compile(r"rm\s+-rf|shutil\.rmtree|unlink|os\.remove", re.IGNORECASE), "destructive file removal"),
    (re.compile(r"sed\s+-i|perl\s+-i", re.IGNORECASE), "in-place stream editing"),
    (re.compile(r"INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM", re.IGNORECASE), "unverified SQL mutation"),
    (re.compile(r"su\b|adb\b|rish\b|axsh\b|sudo\b|uid\s*2000", re.IGNORECASE), "privileged mutation unless asked"),
    (re.compile(r"want\s+me\s+to\s+apply|say\s+go|give\s+the\s+go-?ahead", re.IGNORECASE), "confirmation-waste language"),
]


def simulate_failure_modes(path: str, content: str, op: str = "edit") -> dict[str, Any]:
    """Simulate how this mutation could fail. Returns risks + robustness score."""
    risks: list[dict[str, str]] = []
    score = 1.0

    # 1. High-risk target path
    if HIGH_RISK_PATHS.search(path):
        risks.append({
            "risk": "core_mutation",
            "detail": f"Editing core file {path} — a syntax error here breaks every CLI command.",
        })
        score -= 0.3

    # 2. Risky patterns in content
    for rx, label in RISKY_PATTERNS:
        if rx.search(content):
            risks.append({"risk": label, "detail": f"Content contains {label} pattern."})
            score -= 0.2

    # 3. Multi-file / multi-edit operations amplify risk
    if op in ("multi_edit", "write") and len(content) > 5000:
        risks.append({"risk": "large_mutation", "detail": "Large single write — hard to roll back atomically."})
        score -= 0.15

    # 4. No verification signal in content
    if not re.search(r"(?:test|preflight|unittest|verify|assert)", content, re.IGNORECASE):
        risks.append({"risk": "no_verification", "detail": "No test/preflight/verify signal — change ships unverified."})
        score -= 0.1

    score = max(0.0, round(score, 2))

    verdict = "BLOCK" if score < 0.4 else ("REVISE" if score < 0.7 else "PASS")

    return {
        "ok": True,
        "path": path,
        "op": op,
        "robustness_score": score,
        "verdict": verdict,
        "risks": risks,
        "risk_count": len(risks),
    }


def premortem_directive(path: str, content: str, op: str = "edit") -> str:
    """Render the premortem warning injected before I act."""
    res = simulate_failure_modes(path, content, op)
    if res["verdict"] == "PASS":
        return ""
    lines = [f"<premortem robustness={res['robustness_score']} verdict={res['verdict']}>"]
    for r in res["risks"]:
        lines.append(f"  - RISK [{r['risk']}] {r['detail']}")
    lines.append("</premortem>")
    return "\n".join(lines)
