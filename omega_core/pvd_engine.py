"""OMEGA Prover-Verifier Deliberation Engine ($0 stdlib).

Implements zero-knowledge Prover-Verifier Deliberation (arXiv:2605.25133) &
Decoupled Prover-Verifier Games (arXiv:2602.23248):
- Prover and Verifier maintain strictly separated histories (Verifier sees only
  atomic verifiable sub-claims, never Prover's raw chain-of-thought).
- Tracks Accept + No Change (ANC): an answer only earns high confidence if it
  survives all verifier challenges with ZERO answer revision.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Any

_VAGUE_RE = re.compile(
    r"\b(?:probably|maybe|might|could be|generally|usually|somehow|trust me|obviously|everyone knows)\b",
    re.IGNORECASE,
)


def extract_atomic_subclaims(statement: str, subclaims: Sequence[str] | None = None) -> list[str]:
    """Return 1..5 clean atomic verifiable sub-claims stripped of chain-of-thought."""
    if subclaims:
        return [str(c).strip() for c in subclaims if str(c).strip()][:5]
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", (statement or "").strip()) if len(p.strip()) >= 12]
    return parts[:5]


def verify_subclaims_local(
    answer: str,
    subclaims: Sequence[str],
    *,
    evidence_blobs: Sequence[str] = (),
) -> dict[str, Any]:
    """Deterministic zero-knowledge verifier: inspects only atomic sub-claims."""
    claims = [str(c).strip() for c in subclaims if str(c).strip()]
    if not answer.strip() or not claims:
        return {
            "verdict": "Reject",
            "weakest_claim": "",
            "reason": "Missing answer or atomic verifiable sub-claims.",
            "claim_scores": [],
        }

    ev_text = " ".join(str(e) for e in evidence_blobs).lower()
    scored: list[dict[str, Any]] = []
    for c in claims:
        score = 1.0
        reasons: list[str] = []
        if _VAGUE_RE.search(c):
            score -= 0.45
            reasons.append("hedged_or_unfalsifiable")
        if len(c) < 18:
            score -= 0.25
            reasons.append("too_short_to_verify")
        if ev_text:
            toks = [t for t in re.findall(r"[a-z0-9_]{4,}", c.lower()) if t not in {"this", "that", "with", "from", "have", "will", "were", "been"}]
            if toks:
                hits = sum(1 for t in toks if t in ev_text)
                ov = hits / len(toks)
                if ov < 0.25:
                    score -= 0.40
                    reasons.append(f"low_evidence_overlap({ov:.2f})")
        scored.append({"claim": c, "score": round(max(0.0, score), 3), "issues": reasons})

    worst = min(scored, key=lambda x: x["score"])
    if worst["score"] < 0.35:
        return {
            "verdict": "Reject",
            "weakest_claim": worst["claim"],
            "reason": f"Sub-claim failed verification: {', '.join(worst['issues']) or 'unsupported'}",
            "claim_scores": scored,
        }
    if worst["score"] < 0.70:
        return {
            "verdict": "Challenge",
            "weakest_claim": worst["claim"],
            "reason": f"Challenge weakest sub-claim: {', '.join(worst['issues'])}",
            "claim_scores": scored,
        }
    return {
        "verdict": "Accept",
        "weakest_claim": "",
        "reason": "All atomic sub-claims specific and supported.",
        "claim_scores": scored,
    }


def run_deliberation(
    initial_answer: str,
    initial_subclaims: Sequence[str],
    *,
    evidence_blobs: Sequence[str] = (),
    prover_respond: Callable[[str, str], tuple[str, Sequence[str]]] | None = None,
    max_rounds: int = 3,
) -> dict[str, Any]:
    """Run zero-knowledge Prover-Verifier Deliberation and compute ANC signal."""
    orig_norm = re.sub(r"\s+", " ", (initial_answer or "").strip()).lower()
    cur_answer = (initial_answer or "").strip()
    cur_claims = extract_atomic_subclaims(cur_answer, initial_subclaims)
    revised = False
    rounds: list[dict[str, Any]] = []
    terminal = "Fatigue"

    for r_idx in range(1, max(1, int(max_rounds)) + 1):
        v_res = verify_subclaims_local(cur_answer, cur_claims, evidence_blobs=evidence_blobs)
        verdict = v_res["verdict"]
        rounds.append({"round": r_idx, "verdict": verdict, "weakest_claim": v_res["weakest_claim"], "reason": v_res["reason"]})
        if verdict in ("Accept", "Reject"):
            terminal = verdict
            break
        if prover_respond is None:
            terminal = "Fatigue"
            break
        new_ans, new_claims = prover_respond(v_res["weakest_claim"], v_res["reason"])
        if re.sub(r"\s+", " ", (new_ans or "").strip()).lower() != orig_norm:
            revised = True
        cur_answer = (new_ans or "").strip()
        cur_claims = extract_atomic_subclaims(cur_answer, new_claims)

    anc = terminal == "Accept" and not revised
    confidence_tier = "HIGH_ANC" if anc else ("MEDIUM_REVISED" if terminal == "Accept" else "ABSTAIN_OR_REJECT")
    return {
        "ok": True,
        "terminal_verdict": terminal,
        "accept_no_change": anc,
        "answer_revised": revised,
        "confidence_tier": confidence_tier,
        "final_answer": cur_answer,
        "rounds_used": len(rounds),
        "rounds": rounds,
    }
