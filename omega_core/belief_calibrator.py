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
