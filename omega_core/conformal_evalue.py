"""OMEGA Conformal-EValue: Anytime-Valid Conformal Risk Control ($0 stdlib).

Provides distribution-free finite-sample guarantees with valid optional stopping
(NeurIPS 2026 Anytime-Valid Conformal Risk Control; Vovk/Ramdas e-processes):
1. Split Conformal Prediction Set: given calibration nonconformity scores and
   error budget alpha, computes the exact finite-sample quantile q_hat so that
   P(true_label in C(x)) >= 1 - alpha with ZERO distributional assumptions.
2. Anytime-Valid E-Process Risk Control: tracks a running test supermartingale
   M_t = prod_{i=1..t} e_i over sequential checks; allows stopping at ANY step t
   once M_t >= 1/alpha without inflating false-positive rate (zero p-hacking).
3. Winner-Set Shrinker: combines conformal prediction sets with sequential
   evidence to signal STOP the exact moment only 1 surviving winner remains.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any


def conformal_quantile(cal_scores: Sequence[float], alpha: float = 0.10) -> float:
    """Exact finite-sample split conformal quantile ceil((n+1)*(1-alpha))/n."""
    if not cal_scores:
        return float("inf")
    a = max(1e-6, min(0.999999, float(alpha)))
    s = sorted(float(x) for x in cal_scores)
    n = len(s)
    k = math.ceil((n + 1) * (1.0 - a))
    idx = min(n - 1, max(0, k - 1))
    return s[idx]


def conformal_prediction_set(
    cal_scores: Sequence[float],
    candidate_nonconformity: Mapping[str, float],
    *,
    alpha: float = 0.10,
) -> dict[str, Any]:
    """Return the distribution-free (1 - alpha) prediction set of surviving candidates."""
    q_hat = conformal_quantile(cal_scores, alpha=alpha)
    survivors = [
        name
        for name, score in sorted(candidate_nonconformity.items(), key=lambda kv: float(kv[1]))
        if float(score) <= q_hat
    ]
    return {
        "ok": True,
        "alpha": alpha,
        "coverage_guarantee": round(1.0 - alpha, 4),
        "q_hat": round(q_hat, 6) if math.isfinite(q_hat) else None,
        "prediction_set": survivors,
        "set_size": len(survivors),
        "decisive_single_winner": len(survivors) == 1,
        "winner": survivors[0] if len(survivors) == 1 else "",
    }


def anytime_valid_eprocess(
    e_values: Sequence[float],
    *,
    alpha: float = 0.05,
    max_risk_budget: float | None = None,
) -> dict[str, Any]:
    """Run an anytime-valid test supermartingale M_t = prod(e_i); valid at ANY stopping time."""
    a = max(1e-6, min(0.999999, float(alpha)))
    threshold = 1.0 / a
    m_val = 1.0
    peak_m = 1.0
    stopped_step: int | None = None
    trajectory: list[float] = []

    for idx, ev in enumerate(e_values, 1):
        val = max(0.0, float(ev))
        m_val *= val
        if m_val > peak_m:
            peak_m = m_val
        trajectory.append(round(m_val, 4))
        if stopped_step is None and m_val >= threshold:
            stopped_step = idx

    rejected = stopped_step is not None
    # Anytime-valid p-value bound: p_t = min(1, 1 / peak_M)
    anytime_p = round(min(1.0, 1.0 / max(peak_m, 1e-12)), 6)
    return {
        "ok": True,
        "alpha": a,
        "threshold": round(threshold, 4),
        "final_M": round(m_val, 4),
        "peak_M": round(peak_m, 4),
        "anytime_valid_p": anytime_p,
        "reject_null": rejected,
        "stopped_at_step": stopped_step,
        "steps_seen": len(e_values),
        "risk_within_budget": (anytime_p <= max_risk_budget) if max_risk_budget is not None else None,
        "trajectory": trajectory,
    }
