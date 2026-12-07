"""Thinking allocator for the model running inside OMEGA OS.

Scores task complexity and allocates a thinking budget. Trivial tasks get
near-zero thinking; hard tasks get deep. Prevents overthinking basics and
underthinking non-obvious mechanics. Zero-token, deterministic.

This makes the MODEL allocate cognition efficiently — not the open core.
"""
from __future__ import annotations

import re
from typing import Any


# Signals that a task is TRIVIAL — near-zero thinking budget
TRIVIAL_RX = re.compile(
    r"\b(?:hello|hi|hey|thanks|thank you|ok|yes|no|good|great|nice|cool|"
    r"what is|who is|where is|when is|define|meaning of)\b",
    re.IGNORECASE,
)

# Signals that a task is COMPLEX — deep thinking budget
COMPLEX_RX = re.compile(
    r"\b(?:architecture|refactor|algorithm|optimize|security|vulnerability|"
    r"race condition|deadlock|memory leak|concurrency|distributed|consensus|"
    r"cryptograph|authentication|authorization|exploit|payload|reverse|"
    r"kernel|driver|bootloop|brick|root|su\b|adb\b|rish\b|axsh\b|"
    r"multi-agent|recursive|self-improv|non-consensus|adversarial|"
    r"premortem|root.cause|regression|edge case|formal|prove|verify)\b",
    re.IGNORECASE,
)

# Tier-1 Override: explicit slash commands & high-scope system/planning directives NEVER get trivialized
DEEP_OVERRIDE_RX = re.compile(
    r"(?:^|\s)/(?:plan|be-delusional|boost|goal|grill-me|teamwork)\b|"
    r"\b(?:plan\s+out|everything\s+that\s+needs\s+fixing|fix\s+everything|"
    r"full\s+audit|architect|redesign|100x|1000x|maximize|make\s+our\s+os|"
    r"audit|benchmark|optimize|deep\s+research|hyperresearch)\b",
    re.IGNORECASE,
)

# Signals code/shell mutation — moderate-high thinking (verification needed)
MUTATION_RX = re.compile(
    r"\b(?:edit|write|delete|install|compile|build|deploy|patch|fix|"
    r"rewrite|refactor|migrate)\b",
    re.IGNORECASE,
)

# Budget tiers (thinking_ms, description)
TIER_TRIVIAL = {"thinking_ms": 50,  "tier": "trivial",  "desc": "near-zero thinking"}
TIER_STANDARD = {"thinking_ms": 500, "tier": "standard", "desc": "normal reasoning"}
TIER_DEEP = {"thinking_ms": 2000,   "tier": "deep",     "desc": "deep reasoning"}
TIER_MAX = {"thinking_ms": 5000,    "tier": "max",      "desc": "maximum reasoning"}


def allocate_thinking(user_input: str) -> dict[str, Any]:
    """Score task complexity and return a thinking budget."""
    from . import strip_expansion_blocks

    txt = strip_expansion_blocks(user_input or "")
    score = 0
    signals: list[str] = []

    # Voice notes arrive as literal "Voice note" (2 words) in hook payloads -> NEVER trivialize!
    is_voice = bool(re.fullmatch(r"voice\s+note(?:\s*\([^)]+\))?", txt.strip(), re.IGNORECASE))
    if is_voice or not txt.strip():
        score += 4
        signals.append("voice_note_deep_floor")

    has_override = bool(DEEP_OVERRIDE_RX.search(txt))
    has_complex = bool(COMPLEX_RX.search(txt))
    has_mutation = bool(MUTATION_RX.search(txt))

    if has_override:
        score += 4
        signals.append("deep_override")
    if has_complex:
        score += 3
        signals.append("complex_signal")
    if has_mutation:
        score += 2
        signals.append("mutation_signal")

    # Greetings ("hey", "ok") only push toward trivial when no substantive signal is present
    if not (is_voice or has_override or has_complex or has_mutation) and TRIVIAL_RX.search(txt):
        score -= 2
        signals.append("trivial_signal")

    # Length heuristic — longer, more detailed requests tend to be complex
    if len(txt) > 500:
        score += 1
        signals.append("long_request")
    if len(txt) > 1500:
        score += 1
        signals.append("very_long_request")

    # Multi-part / list requests are more complex
    if re.search(r"^\s*[\d\-\*]\s", txt, re.MULTILINE):
        score += 1
        signals.append("multi_part")

    # Guarantee Tier-1 overrides never drop below deep (score >= 4)
    if has_override and score < 4:
        score = 4

    # Map score to tier
    if score <= 0:
        tier = TIER_TRIVIAL
    elif score <= 2:
        tier = TIER_STANDARD
    elif score <= 4:
        tier = TIER_DEEP
    else:
        tier = TIER_MAX

    return {
        "ok": True,
        "score": score,
        "tier": tier["tier"],
        "thinking_ms": tier["thinking_ms"],
        "desc": tier["desc"],
        "signals": signals,
        "input_chars": len(txt),
    }


def thinking_directive(user_input: str) -> str:
    """Render the thinking allocation directive injected before I think."""
    alloc = allocate_thinking(user_input)
    if alloc["tier"] == "trivial":
        return (
            f"<thinking_alloc tier='{alloc['tier']}' ms={alloc['thinking_ms']}>"
            "Trivial task — near-zero thinking. Answer directly, no over-analysis."
            "</thinking_alloc>"
        )
    return (
        f"<thinking_alloc tier='{alloc['tier']}' ms={alloc['thinking_ms']} score={alloc['score']}>"
        f"Allocate {alloc['desc']} ({alloc['thinking_ms']}ms thinking). "
        f"Signals: {', '.join(alloc['signals'])}."
        "</thinking_alloc>"
    )
