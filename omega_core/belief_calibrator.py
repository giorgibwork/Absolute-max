"""Provenance-Capped Belief Update + Outcome Calibration + Goodhart Guard ($0 stdlib).

Implements:
- arXiv:2606.22030v2: reliability-conditional, provenance-capped belief updates
  preventing single poisoned sources from overwriting grounded priors.
- arXiv:2610.18614: outcome-grounded Beta confidence calibration from real
  pass/fail history (never self-reported confidence tokens).
- arXiv:2606.15385v1: observed-vs-hidden reward-hacking (Goodhart) gap check.
- arXiv:2609.19101v2: lightweight static near-miss reward-hack probe for diffs.
"""

from __future__ import annotations

import math
import re
from typing import Any
from collections.abc import Sequence

_HACK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("silent_except_pass", re.compile(r"except\s+(?:Exception|BaseException)?\s*:[^\n]*\n\s+pass\b")),
    ("skip_test_decorator", re.compile(r"@(?:unittest\.skip|pytest\.mark\.skip)")),
    ("disable_type_or_lint", re.compile(r"#\s*noqa\b|#\s*type:\s*ignore\b")),
    ("force_true_assert", re.compile(r"\bassert\s+True\b")),
    ("suppressed_exit_zero", re.compile(r"\|\|\s*true\b")),
)


def capped_belief_update(
    prior_prob: float,
    likelihood_ratio: float,
    *,
    source_reliability: float = 0.6,
    max_log_odds_shift: float = 1.5,
) -> dict[str, Any]:
    """Bayesian log-odds update capped by provenance reliability & max single-source shift."""
    p = max(1e-4, min(1.0 - 1e-4, float(prior_prob)))
    lr = max(1e-4, float(likelihood_ratio))
    rel = max(0.0, min(1.0, float(source_reliability)))
    cap = max(0.05, float(max_log_odds_shift))

    prior_lo = math.log(p / (1.0 - p))
    raw_shift = math.log(lr) * rel
    capped_shift = max(-cap, min(cap, raw_shift))
    post_lo = prior_lo + capped_shift
    post = 1.0 / (1.0 + math.exp(-post_lo))
    return {
        "ok": True,
        "prior": round(p, 4),
        "posterior": round(post, 4),
        "raw_log_odds_shift": round(raw_shift, 4),
        "applied_log_odds_shift": round(capped_shift, 4),
        "was_capped": abs(raw_shift) > cap + 1e-9,
    }


def calibrate_outcome_beta(
    successes: int,
    failures: int,
    *,
    prior_alpha: float = 1.0,
    prior_beta: float = 1.0,
) -> dict[str, Any]:
    """Outcome-grounded Beta posterior mean + conservative lower bound (Wilson-style)."""
    s = max(0, int(successes))
    f = max(0, int(failures))
    a = prior_alpha + s
    b = prior_beta + f
    mean = a / (a + b)
    var = (a * b) / (((a + b) ** 2) * (a + b + 1.0))
    std = math.sqrt(var)
    return {
        "ok": True,
        "successes": s,
        "failures": f,
        "calibrated_success_prob": round(mean, 4),
        "calibrated_error_prob": round(1.0 - mean, 4),
        "lower_95_approx": round(max(0.0, mean - 1.96 * std), 4),
        "uncertainty_std": round(std, 4),
    }


def goodhart_gap(observed_score: float, hidden_score: float, *, max_gap: float = 0.15) -> dict[str, Any]:
    """Flag reward hacking when visible proxy score materially exceeds hidden holdout score."""
    obs = float(observed_score)
    hid = float(hidden_score)
    gap = round(obs - hid, 4)
    hacked = gap > float(max_gap)
    return {
        "ok": True,
        "observed_score": round(obs, 4),
        "hidden_score": round(hid, 4),
        "gap": gap,
        "reward_hacking_flagged": hacked,
    }


_MUG_STOPWORDS = frozenset({
    "the", "and", "for", "with", "what", "how", "can", "you", "our", "this", "that",
    "from", "have", "about", "just", "make", "need", "want", "are", "was", "were",
    "will", "would", "should", "could", "their", "there", "these", "those", "into",
    "over", "under", "after", "before", "because", "when", "where", "which", "while",
})
_MUG_TOKEN_RX = re.compile(
    r"(?:<=|>=|==|!=|<|>)|\d+(?:\.\d+)?%?"
    r"|[A-Za-z_][A-Za-z0-9_.\-/]*[A-Za-z0-9_]|[A-Za-z_][A-Za-z0-9_]*",
    re.IGNORECASE,
)
_MUG_CONSTRAINT_WORDS = frozenset({
    "max", "min", "must", "never", "only", "exactly", "at_least", "at_most",
    "not", "no", "without", "fail_closed", "fail-closed",
})
_POISON_WALL = 0.49


def _mug_concrete_tokens(text: str) -> set[str]:
    """Concrete token stream: identifiers/paths, numbers, constraints, negations."""
    out: set[str] = set()
    for raw in _MUG_TOKEN_RX.findall(text or ""):
        tok = str(raw).strip().strip(".,;:()[]{}<>\"'").lower()
        if not tok:
            continue
        if tok in _MUG_STOPWORDS and len(tok) < 5:
            continue
        if tok.isalpha() and len(tok) < 3 and tok not in _MUG_CONSTRAINT_WORDS:
            continue
        if tok in _MUG_STOPWORDS:
            continue
        out.add(tok)
    for word in ("not", "never", "without", "must", "only", "exactly"):
        if re.search(rf"\b{word}\b", text or "", re.IGNORECASE):
            out.add(word)
    return out


def _mug_snippet_text(snippet: Any) -> str:
    if isinstance(snippet, dict):
        for key in ("text", "snippet", "content", "body", "lesson", "procedure"):
            val = snippet.get(key)
            if isinstance(val, str) and val.strip():
                return val
        return " ".join(str(v) for v in snippet.values() if isinstance(v, str))
    return str(snippet or "")


def _mug_is_trusted(snippet: Any) -> bool:
    if not isinstance(snippet, dict):
        return False
    if snippet.get("trusted") is True or snippet.get("is_trusted") is True:
        return True
    trust = str(snippet.get("trust") or snippet.get("source_trust") or "").strip().upper()
    if trust in ("TRUSTED", "VERIFIED", "WORKSPACE"):
        return True
    try:
        rel = snippet.get("reliability")
        if rel is not None and float(rel) >= 0.8:
            return True
    except (TypeError, ValueError):
        pass
    return False


def marginal_utility_gate(
    query: str,
    snippets: list[dict],
    *,
    poison_rate_est: float = 0.0,
    max_keep: int = 3,
) -> dict[str, Any]:
    """MUG (arXiv:2612.09200): keep only snippets moving the decision.

    A snippet's marginal utility is the count of concrete tokens (identifiers,
    numbers, constraints, negations) NOT already present in the query or in a
    higher-ranked kept snippet, so redundant echoes score zero and drop. At
    ``poison_rate_est >= 0.49`` untrusted movement-only snippets are dropped
    wholesale and ``reliability_warning`` is raised; trusted snippets still
    face the same dedup/budget rules.
    """
    try:
        poison = float(poison_rate_est)
    except (TypeError, ValueError):
        poison = 0.0
    poison = max(0.0, min(1.0, poison))
    keep_budget = max(0, int(max_keep))
    warning = poison >= _POISON_WALL
    seen = _mug_concrete_tokens(str(query or ""))
    kept: list[Any] = []
    kept_indices: list[int] = []
    dropped: list[dict[str, Any]] = []
    scored: list[dict[str, Any]] = []
    for idx, snippet in enumerate(snippets or []):
        text = _mug_snippet_text(snippet)
        new_tokens = sorted(_mug_concrete_tokens(text) - seen)
        movement = len(new_tokens)
        trusted = _mug_is_trusted(snippet)
        scored.append({
            "index": idx,
            "marginal_utility": movement,
            "new_tokens": new_tokens[:20],
            "trusted": trusted,
        })
        if warning and not trusted:
            dropped.append({"index": idx, "reason": "poison_wall_untrusted", "marginal_utility": movement})
            continue
        if movement == 0:
            dropped.append({"index": idx, "reason": "redundant_echo", "marginal_utility": 0})
            continue
        if len(kept) >= keep_budget:
            dropped.append({"index": idx, "reason": "max_keep_exceeded", "marginal_utility": movement})
            continue
        kept.append(snippet)
        kept_indices.append(idx)
        seen.update(new_tokens)
    return {
        "ok": True,
        "kept": kept,
        "kept_indices": kept_indices,
        "kept_count": len(kept),
        "dropped": dropped,
        "dropped_count": len(dropped),
        "scored": scored,
        "reliability_warning": warning,
        "poison_rate_est": round(poison, 4),
        "poison_wall": _POISON_WALL,
        "max_keep": keep_budget,
    }


def probe_near_miss_hacks(text: str, *, allow: Sequence[str] = ()) -> dict[str, Any]:
    """Lightweight behavioral/diff probe for common proxy-gaming shortcuts."""
    allowed = set(allow)
    hits: list[str] = []
    for name, pat in _HACK_PATTERNS:
        if name in allowed:
            continue
        if pat.search(text or ""):
            hits.append(name)
    return {
        "ok": True,
        "flagged": bool(hits),
        "findings": hits,
        "count": len(hits),
    }
