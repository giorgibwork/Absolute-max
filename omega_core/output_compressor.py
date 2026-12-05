"""Output compressor for the model running inside OMEGA OS.

Draft internally, compress to essentials, emit only the compressed version.
Enforces a token budget per turn and forces clarity. Zero-token, deterministic.

This makes the MODEL communicate better — not the open core, not Gemini CLI.
"""
from __future__ import annotations

import re
from typing import Any


# Filler / hedge phrases that add tokens but no signal
FILLER_RX = [
    (re.compile(r"\b(?:i think|i believe|i feel|in my opinion)\b", re.IGNORECASE), ""),
    (re.compile(r"\b(?:it's worth noting that|it is important to note that)\b", re.IGNORECASE), "note:"),
    (re.compile(r"\b(?:keep in mind that|bear in mind that)\b", re.IGNORECASE), ""),
    (re.compile(r"\b(?:on the other hand|having said that)\b", re.IGNORECASE), ""),
    (re.compile(r"\b(?:basically|essentially|literally|actually|really|very|quite|rather)\b", re.IGNORECASE), ""),
    (re.compile(r"\b(?:I'd like to|let me|allow me to)\b", re.IGNORECASE), ""),
    (re.compile(r"\b(?:the fact that|due to the fact that)\b", re.IGNORECASE), "that"),
    (re.compile(r"\b(?:in order to)\b", re.IGNORECASE), "to"),
    (re.compile(r"\b(?:for the purpose of)\b", re.IGNORECASE), "for"),
    (re.compile(r"\b(?:with regard to|with respect to)\b", re.IGNORECASE), "re"),
    (re.compile(r"\b(?:at this point in time|currently|right now)\b", re.IGNORECASE), ""),
    (re.compile(r"\b(?:is able to|has the ability to)\b", re.IGNORECASE), "can"),
    (re.compile(r"\b(?:make use of|utilize)\b", re.IGNORECASE), "use"),
    (re.compile(r"\b(?:prior to|before)\b", re.IGNORECASE), "before"),
    (re.compile(r"\b(?:subsequent to|after)\b", re.IGNORECASE), "after"),
]

# Corporate / AI-politeness fluff to strip
FLUFF_RX = [
    re.compile(r"\b(?:as an ai language model|as an ai assistant)\b.*?(?:\.|$)", re.IGNORECASE),
    re.compile(r"\b(?:i hope this helps|hopefully this|let me know if you need)\b.*?(?:\.|$)", re.IGNORECASE),
    re.compile(r"\b(?:please feel free|don't hesitate)\b.*?(?:\.|$)", re.IGNORECASE),
    re.compile(r"\b(?:i'm here to help|i'm glad to assist)\b.*?(?:\.|$)", re.IGNORECASE),
    re.compile(r"\b(?:in conclusion|to summarize|in summary)\s*:?\s*", re.IGNORECASE),
]


def compress(text: str, max_chars: int = 2000, strip_fluff: bool = True) -> dict[str, Any]:
    """Compress draft text to essentials. Returns compressed text + metrics."""
    original = text or ""
    original_chars = len(original)
    compressed = original

    if strip_fluff:
        for rx in FLUFF_RX:
            compressed = rx.sub("", compressed)
        for rx, replacement in FILLER_RX:
            compressed = rx.sub(replacement, compressed)

    # Collapse whitespace
    compressed = re.sub(r"[ \t]+", " ", compressed)
    compressed = re.sub(r"\n{3,}", "\n\n", compressed)
    compressed = compressed.strip()

    # Enforce max_chars — hard truncate with signal preservation
    if len(compressed) > max_chars:
        # Try to cut at a sentence boundary
        cut = compressed.rfind(". ", 0, max_chars - 3)
        if cut == -1:
            cut = compressed.rfind("\n", 0, max_chars - 3)
        if cut == -1:
            cut = max_chars - 3
        compressed = compressed[: cut + 1].rstrip() + "..."

    compressed_chars = len(compressed)
    reduction = round(1.0 - (compressed_chars / max(original_chars, 1)), 3) if original_chars else 0.0

    # Estimate tokens (rough: 4 chars/token)
    return {
        "ok": True,
        "original_chars": original_chars,
        "compressed_chars": compressed_chars,
        "reduction_pct": reduction,
        "est_tokens_saved": round((original_chars - compressed_chars) / 4.0),
        "within_budget": compressed_chars <= max_chars,
        "compressed": compressed,
    }


def enforce_token_budget(text: str, budget_chars: int = 2000) -> dict[str, Any]:
    """Hard-enforce a token budget. Returns compressed text or signals over-budget."""
    result = compress(text, max_chars=budget_chars, strip_fluff=True)
    return result
