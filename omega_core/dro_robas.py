"""OMEGA DRO-RoBAS: Distributionally Robust Bayesian Ambiguity Sets ($0 stdlib).

Upgrades discrete Bayesian decision-making to survive misspecified priors and
noisy likelihoods (Entropy 2026, 28, 430; DRBC arXiv:2506.19294):
- Wraps any posterior distribution p over states in a KL-divergence ambiguity ball
  U_KL(p, delta) = { q : KL(q || p) <= delta }.
- Solves the exact convex dual for worst-case expected utility inside the ball:
    inf_{q in U_KL(p, delta)} E_q[u(a, S)]
    = sup_{lam > 0} { -lam * delta - lam * log( sum_s p_s * exp(-u(a, s) / lam) ) }
- Also computes L1/Total-Variation worst-case expected payoff, the Optimizer's-Curse
  gap (naive_ev - robust_ev), and hard ruin-floor vetoes.
"""

from __future__ import annotations

import math
from typing import Any
from collections.abc import Mapping, Sequence


def _normalize_probs(states: Sequence[str], probs: Mapping[str, float]) -> dict[str, float]:
    raw = {s: max(0.0, float(probs.get(s, 0.0))) for s in states}
    total = sum(raw.values())
    if total <= 0.0:
        n = max(1, len(states))
        return {s: 1.0 / n for s in states}
    return {s: v / total for s, v in raw.items()}


def kl_worst_case_ev(
    probs: Mapping[str, float],
    payoffs: Mapping[str, float],
    radius_delta: float = 0.15,
) -> float:
    """Exact worst-case expected payoff over KL-ball {q : KL(q || p) <= radius_delta}."""
    states = [s for s, p in probs.items() if p > 0.0]
    if not states:
        return 0.0
    p_vec = [probs[s] for s in states]
    u_vec = [float(payoffs.get(s, 0.0)) for s in states]

    naive_ev = sum(p * u for p, u in zip(p_vec, u_vec))
    u_min = min(u_vec)
    u_max = max(u_vec)
    if radius_delta <= 1e-12 or abs(u_max - u_min) <= 1e-12:
        return naive_ev

    # Dual objective g(lam) = -lam * delta - lam * log(sum p_i exp(-u_i / lam))
    # Numerically stabilized with shift m = min(u_i) -> -u_i/lam = -(u_i - m)/lam - m/lam
    def dual_obj(lam: float) -> float:
        if lam <= 1e-9:
            return u_min
        exps = [p * math.exp(-(u - u_min) / lam) for p, u in zip(p_vec, u_vec)]
        s = sum(exps)
        if s <= 0.0:
            return u_min
        return u_min - lam * radius_delta - lam * math.log(s)

    # Search log-lambda via golden-section search over [1e-4 * span, 1e4 * span]
    span = max(1.0, u_max - u_min)
    lo = math.log(1e-4 * span)
    hi = math.log(1e4 * span)
    phi = (math.sqrt(5.0) - 1.0) / 2.0

    c = hi - phi * (hi - lo)
    d = lo + phi * (hi - lo)
    fc = dual_obj(math.exp(c))
    fd = dual_obj(math.exp(d))
    for _ in range(64):
        if fc < fd:
            lo = c
            c = d
            fc = fd
            d = lo + phi * (hi - lo)
            fd = dual_obj(math.exp(d))
        else:
            hi = d
            d = c
            fd = fc
            c = hi - phi * (hi - lo)
            fc = dual_obj(math.exp(c))

    best = max(u_min, fc, fd, dual_obj(math.exp(0.5 * (lo + hi))))
    return min(naive_ev, best)


def tv_worst_case_ev(
    probs: Mapping[str, float],
    payoffs: Mapping[str, float],
    tv_radius: float = 0.15,
) -> float:
    """Exact worst-case expected payoff over Total-Variation ball {q : 0.5*||q-p||_1 <= tv_radius}."""
    states = [s for s, p in probs.items() if p > 0.0]
    if not states:
        return 0.0
    eps = max(0.0, min(1.0, float(tv_radius)))
    # Shift up to `eps` mass from highest-payoff states to the lowest-payoff state
    ordered = sorted(states, key=lambda s: float(payoffs.get(s, 0.0)), reverse=True)
    worst_state = ordered[-1]
    q = dict(probs)
    rem = eps
    for s in ordered[:-1]:
        if rem <= 0.0:
            break
        take = min(q[s], rem)
        q[s] -= take
        q[worst_state] += take
        rem -= take
    return sum(q[s] * float(payoffs.get(s, 0.0)) for s in states)


def evaluate_dro_robas(
    options: Sequence[str],
    states: Sequence[str],
    posterior_probs: Mapping[str, float],
    payoff_matrix: Mapping[str, Mapping[str, float]],
    *,
    radius_delta: float = 0.15,
    bankroll: float = 0.0,
    ruin_floor: float = 0.0,
) -> dict[str, Any]:
    """Rank options under DRO-RoBAS (KL + TV ambiguity balls) with ruin-floor vetoes."""
    p = _normalize_probs(states, posterior_probs)
    rows: list[dict[str, Any]] = []
    for opt in options:
        payoffs = payoff_matrix.get(opt, {})
        naive_ev = sum(p[s] * float(payoffs.get(s, 0.0)) for s in states)
        kl_ev = kl_worst_case_ev(p, payoffs, radius_delta=radius_delta)
        tv_ev = tv_worst_case_ev(p, payoffs, tv_radius=min(1.0, math.sqrt(0.5 * max(0.0, radius_delta))))
        worst_outcome = min(float(payoffs.get(s, 0.0)) for s in states) if states else 0.0
        ruin_vetoed = bool(bankroll > 0.0 and ruin_floor > 0.0 and (bankroll + worst_outcome) < ruin_floor)
        rows.append({
            "option": opt,
            "naive_bayes_ev": round(naive_ev, 4),
            "dro_kl_ev": round(kl_ev, 4),
            "dro_tv_ev": round(tv_ev, 4),
            "optimizers_curse_gap": round(naive_ev - kl_ev, 4),
            "worst_state_payoff": round(worst_outcome, 4),
            "ruin_vetoed": ruin_vetoed,
        })

    survivors = [r for r in rows if not r["ruin_vetoed"]]
    survivors.sort(key=lambda r: r["dro_kl_ev"], reverse=True)
    naive_best = max(rows, key=lambda r: r["naive_bayes_ev"])["option"] if rows else ""
    dro_best = survivors[0]["option"] if survivors else ""

    return {
        "ok": True,
        "radius_delta": radius_delta,
        "normalized_posterior": {k: round(v, 4) for k, v in p.items()},
        "naive_bayes_winner": naive_best,
        "dro_robas_winner": dro_best,
        "winner_flipped_by_robustness": bool(dro_best and naive_best and dro_best != naive_best),
        "all_ruin_vetoed": len(survivors) == 0 and len(rows) > 0,
        "rankings": sorted(rows, key=lambda r: (r["ruin_vetoed"], -r["dro_kl_ev"])),
    }
