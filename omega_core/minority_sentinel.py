"""Minority Sentinel + Dissent Stopping + Split Control ($0 stdlib).

Implements:
- arXiv:2606.29270v1 (Minority Sentinel, SIGIR AgentSearch 2026): overturns
  biased majority votes via behavioral debate fingerprints instead of LLM judges.
- arXiv:2612.03780v1 (Dissent): stops multi-agent debate only when marginal new
  information drops below threshold, preserving evidence-backed dissent.
- arXiv:2611.21651 (Consistency Is Not Correction): splits control into
  resample / escalate / abstain instead of one conflated threshold.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any
from collections.abc import Sequence

_URL_OR_NUM_RE = re.compile(r"https?://\S+|\b\d+(?:\.\d+)?%?\b")
_TOK_RE = re.compile(r"[a-zA-Z0-9_]{3,}")


def _citation_density(text: str) -> float:
    toks = _TOK_RE.findall(text or "")
    if not toks:
        return 0.0
    ev = len(_URL_OR_NUM_RE.findall(text or ""))
    return min(1.0, ev / max(1.0, len(toks) / 12.0))


def audit_debate_minority(responses: Sequence[dict[str, Any] | str]) -> dict[str, Any]:
    """Detect whether a dissenting minority should overturn majority voting.

    Each item: {"agent": str, "answer": str, "rationale": str, "flipped": bool (optional)}
    or a plain string (auto-normalized to {"agent", "answer", "rationale", "flipped"}).
    """
    if not responses:
        return {"ok": False, "error": "empty_responses"}

    norm: list[dict[str, Any]] = []
    for idx, item in enumerate(responses):
        if isinstance(item, dict):
            norm.append(item)
        else:
            txt = str(item or "").strip()
            norm.append({"agent": f"agent_{idx}", "answer": txt, "rationale": txt, "flipped": False})
    responses = norm

    counts = Counter(str(r.get("answer") or "").strip().lower() for r in responses)
    maj_ans, maj_cnt = counts.most_common(1)[0]
    total = len(responses)
    if len(counts) == 1:
        return {
            "ok": True,
            "majority_answer": maj_ans,
            "majority_share": 1.0,
            "overturn_recommended": False,
            "selected_answer": maj_ans,
            "minority_score": 0.0,
        }

    # Behavioral fingerprint for majority vs strongest minority
    maj_items = [r for r in responses if str(r.get("answer") or "").strip().lower() == maj_ans]
    min_items = [r for r in responses if str(r.get("answer") or "").strip().lower() != maj_ans]
    maj_ev = sum(_citation_density(str(r.get("rationale") or "")) for r in maj_items) / len(maj_items)
    maj_flips = sum(1 for r in maj_items if r.get("flipped")) / len(maj_items)

    best_min_score = -1.0
    best_min_ans = ""
    for ans, _ in counts.most_common()[1:]:
        group = [r for r in min_items if str(r.get("answer") or "").strip().lower() == ans]
        ev = sum(_citation_density(str(r.get("rationale") or "")) for r in group) / len(group)
        persistence = sum(1 for r in group if not r.get("flipped")) / len(group)
        ev_adv = max(0.0, ev - maj_ev)
        # Reward minority that persists with higher concrete evidence than a conforming majority.
        score = round(min(1.0, 0.55 * ev_adv + 0.25 * persistence + 0.20 * maj_flips), 4)
        if score > best_min_score:
            best_min_score = score
            best_min_ans = ans

    overturn = best_min_score >= 0.42
    return {
        "ok": True,
        "majority_answer": maj_ans,
        "majority_share": round(maj_cnt / total, 4),
        "minority_candidate": best_min_ans,
        "minority_score": round(max(0.0, best_min_score), 4),
        "majority_evidence_density": round(maj_ev, 4),
        "overturn_recommended": overturn,
        "selected_answer": best_min_ans if overturn else maj_ans,
    }


def should_stop_debate(
    prev_round_texts: Sequence[str],
    curr_round_texts: Sequence[str],
    *,
    min_info_gain: float = 0.08,
    round_num: int = 1,
    max_rounds: int = 4,
) -> dict[str, Any]:
    """Dissent stopping rule: halt only on max_rounds or near-zero novel evidence tokens."""
    if round_num >= max_rounds:
        return {"ok": True, "stop": True, "reason": "max_rounds_reached", "info_gain": 0.0}
    prev_toks = {t.lower() for s in prev_round_texts for t in _TOK_RE.findall(s or "")}
    curr_toks = {t.lower() for s in curr_round_texts for t in _TOK_RE.findall(s or "")}
    if not curr_toks:
        return {"ok": True, "stop": True, "reason": "empty_round", "info_gain": 0.0}
    novel = curr_toks - prev_toks
    gain = round(len(novel) / max(1, len(curr_toks)), 4)
    stop = gain < float(min_info_gain)
    return {
        "ok": True,
        "stop": stop,
        "reason": "no_new_information" if stop else "preserve_dissent_continue",
        "info_gain": gain,
        "novel_token_count": len(novel),
    }


def split_control_action(
    agreement_rate: float,
    calibrated_error_prob: float,
    evidence_count: int,
    *,
    reversible: bool = True,
) -> dict[str, Any]:
    """Decouple resampling, escalation, and abstention instead of using one confidence knob."""
    agr = max(0.0, min(1.0, float(agreement_rate)))
    err = max(0.0, min(1.0, float(calibrated_error_prob)))
    ev = max(0, int(evidence_count))
    if not reversible and err >= 0.25 or ev == 0 and err >= 0.35:
        action = "abstain_and_ask_user"
        target = "user"
    elif agr < 0.65 and err < 0.55:
        action = "resample_locally"
        target = "gemini-helium"
    elif err >= 0.50:
        action = "escalate_frontier"
        target = "gemini-4-neon-high"
    else:
        action = "accept"
        target = "none"
    # Entropy proxy over agreement/disagreement
    p = max(1e-6, min(1.0 - 1e-6, agr))
    entropy = round(-(p * math.log2(p) + (1.0 - p) * math.log2(1.0 - p)), 4)
    return {
        "ok": True,
        "action": action,
        "target": target,
        "disagreement_entropy_bits": entropy,
    }
