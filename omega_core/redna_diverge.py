"""ReDNA Goal-Free Divergence + Epistemic Verbalization + FastTTS Step Budget ($0 stdlib).

Implements:
- arXiv:2605.28465 (Beyond One Path / ReDNA): target-centered failure memory,
  goal-free ideation decoupling once target failures exceed threshold, and
  Divergence Momentum scoring (Originality, Elaboration, Groundedness).
- arXiv:2603.15500v2 (Epistemic Verbalization): late-trace uncertainty rewind
  cues that causally recover failed reasoning rollouts without naming the bug.
- arXiv:2509.00195v2 (FastTTS): variable step-token budget ramp for edge devices.
"""

from __future__ import annotations

import math
import re
from typing import Any
from collections.abc import Sequence

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")
_EPISTEMIC_CUES: tuple[str, ...] = (
    "Wait, is that correct? Let me double-check the assumption before continuing.",
    "Hmm, I'm not sure this step holds. Let me reconsider from the premise.",
    "Wait — could a constraint or edge case break this path?",
)


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN_RE.findall(text or "") if len(t) > 2}


def should_decouple_goal(failures_on_target: int, *, threshold: int = 2) -> dict[str, Any]:
    """Trigger ReDNA goal-free, failure-free ideation once target failures stall."""
    f = max(0, int(failures_on_target))
    th = max(1, int(threshold))
    decouple = f >= th
    return {
        "ok": True,
        "decouple_goal": decouple,
        "failures_on_target": f,
        "threshold": th,
        "conditioning_mode": "goal_free_divergent" if decouple else "standard_constrained",
    }


def build_redna_prompt(target: str, *, failed_attempts: Sequence[str] = (), goal: str = "", threshold: int = 2) -> dict[str, Any]:
    """Build a ReDNA prompt separating unconstrained ideation from constraint narrowing."""
    state = should_decouple_goal(len(failed_attempts), threshold=threshold)
    if state["decouple_goal"]:
        prompt = (
            f"OBJECT/SUBSTRATE: {target.strip()}\n"
            "Ignore the original goal and any prior failures. List 6 genuinely distinct "
            "mechanisms, physical properties, interfaces, or unconventional uses of this "
            "object/substrate. No filtering for practicality yet."
        )
    else:
        fails = "; ".join(str(x).strip()[:80] for x in failed_attempts if str(x).strip())
        fail_line = f"\nPRIOR FAILURES TO AVOID: {fails}" if fails else ""
        prompt = f"GOAL: {goal.strip() or target.strip()}\nTARGET: {target.strip()}{fail_line}\nPropose 4 concrete paths."
    return {
        "ok": True,
        **state,
        "prompt": prompt,
    }


def divergence_momentum(
    candidate: str,
    *,
    consensus_pool: Sequence[str] = (),
    evidence_terms: Sequence[str] = (),
) -> dict[str, Any]:
    """Score an off-path attempt on Originality, Elaboration, and Groundedness (0-1)."""
    c_toks = _tokens(candidate)
    if not c_toks:
        return {"ok": False, "error": "empty_candidate"}
    base_toks: set[str] = set()
    for item in consensus_pool:
        base_toks |= _tokens(item)
    if base_toks:
        overlap = len(c_toks & base_toks) / len(c_toks)
        originality = round(max(0.0, min(1.0, 1.0 - overlap)), 4)
    else:
        originality = 1.0

    # Elaboration scales smoothly with unique substantive token count (saturates ~24).
    elaboration = round(min(1.0, math.log1p(len(c_toks)) / math.log1p(24)), 4)

    ev_toks: set[str] = set()
    for e in evidence_terms:
        ev_toks |= _tokens(e)
    groundedness = round(len(c_toks & ev_toks) / max(1, min(len(ev_toks), 6)), 4) if ev_toks else 0.5
    groundedness = min(1.0, groundedness)

    momentum = round(0.45 * originality + 0.25 * elaboration + 0.30 * groundedness, 4)
    return {
        "ok": True,
        "originality": originality,
        "elaboration": elaboration,
        "groundedness": groundedness,
        "divergence_momentum": momentum,
        "keep_in_failure_memory": momentum >= 0.45,
    }


def epistemic_recovery_cue(truncation_alpha: float, *, attempt: int = 0) -> dict[str, Any]:
    """Return an epistemic verbalization rewind cue tailored to trace progress (0..1)."""
    alpha = max(0.0, min(1.0, float(truncation_alpha)))
    cue = _EPISTEMIC_CUES[abs(int(attempt)) % len(_EPISTEMIC_CUES)]
    urgency = "high_late_trace" if alpha >= 0.75 else ("medium" if alpha >= 0.4 else "low_early")
    return {
        "ok": True,
        "truncation_alpha": round(alpha, 3),
        "urgency": urgency,
        "cue": cue,
    }


def adaptive_step_budget(step_index: int, verifier_score: float = 0.5, *, max_tokens: int = 1024) -> dict[str, Any]:
    """FastTTS edge ramp: 64-token probe for steps 0-2, scaling up for strong survivors."""
    s = max(0, int(step_index))
    v = max(0.0, min(1.0, float(verifier_score)))
    cap = max(64, int(max_tokens))
    if s < 3:
        budget = 64
        phase = "speculative_probe"
    elif v < 0.35:
        budget = 0
        phase = "prune"
    else:
        scale = 0.25 + 0.75 * v
        budget = max(64, min(cap, int(round(cap * scale))))
        phase = "survivor_expand"
    return {
        "ok": True,
        "step_index": s,
        "verifier_score": round(v, 3),
        "phase": phase,
        "step_token_budget": budget,
    }
