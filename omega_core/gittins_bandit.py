"""OMEGA Bayesian Bandit Gittins Index & Cost-Aware Stopping Engine ($0 stdlib).

Implements GittinsEval (arXiv:2609.25645) & Cost-Aware Prefix Stopping (arXiv:2607.27083):
- Computes Bayesian Gittins Index approximations for Beta-Bernoulli & Gaussian arms
  under discount factor gamma in (0, 1).
- Decides optimal next allocation (EXPLORE / COMMIT / KILL_NOW) and cost-aware
  prefix stopping depth across competing plays, models, or research lanes.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any


def gittins_index_beta(
    alpha: float,
    beta: float,
    *,
    gamma: float = 0.90,
    cost: float = 1.0,
) -> float:
    """Whittle/Brezzi-Lai closed-form Gittins Index approximation for Beta(alpha, beta)."""
    a = max(1e-3, float(alpha))
    b = max(1e-3, float(beta))
    g = min(0.999, max(0.05, float(gamma)))
    c = max(1e-4, float(cost))
    n = a + b
    mean = a / n
    var = (a * b) / (n * n * (n + 1.0))
    # Brezzi-Lai (2002) index uplift: mu + sqrt(var) * psi(1 / (n * -ln(gamma)))
    s = 1.0 / max(1e-6, n * (-math.log(g)))
    if s <= 0.2:
        psi = math.sqrt(s / 2.0)
    elif s <= 1.0:
        psi = 0.49 - 0.11 / math.sqrt(s)
    elif s <= 5.0:
        psi = 0.63 - 0.26 / math.sqrt(s)
    elif s <= 15.0:
        psi = 0.77 - 0.58 / math.sqrt(s)
    else:
        psi = math.sqrt(max(0.0, 2.0 * math.log(s) - math.log(max(1.0, math.log(s))) - math.log(16.0 * math.pi)))
    raw_idx = min(1.0, mean + math.sqrt(max(0.0, var)) * max(0.0, psi))
    return round(raw_idx / c, 6)


def allocate_arms(
    arms: Sequence[Mapping[str, Any]],
    *,
    gamma: float = 0.90,
    kill_threshold: float = 0.18,
    commit_lcb_threshold: float = 0.65,
) -> dict[str, Any]:
    """Rank competing plays/lanes by Gittins Index and assign COMMIT / EXPLORE / KILL_NOW."""
    scored: list[dict[str, Any]] = []
    for arm in arms:
        name = str(arm.get("name") or "arm")
        succ = max(0.0, float(arm.get("successes", 0.0)))
        fail = max(0.0, float(arm.get("failures", 0.0)))
        prior_a = max(0.1, float(arm.get("prior_alpha", 1.0)))
        prior_b = max(0.1, float(arm.get("prior_beta", 1.0)))
        cost = max(0.05, float(arm.get("cost", 1.0)))

        a = prior_a + succ
        b = prior_b + fail
        mean = a / (a + b)
        std = math.sqrt((a * b) / (((a + b) ** 2) * (a + b + 1.0)))
        lcb = max(0.0, mean - 1.645 * std)
        g_idx = gittins_index_beta(a, b, gamma=gamma, cost=cost)

        if g_idx < kill_threshold and (succ + fail) >= 2:
            action = "KILL_NOW"
        elif lcb >= commit_lcb_threshold:
            action = "COMMIT"
        else:
            action = "EXPLORE"

        scored.append({
            "name": name,
            "gittins_index": g_idx,
            "posterior_mean": round(mean, 4),
            "lcb_95": round(lcb, 4),
            "trials": int(succ + fail),
            "cost": cost,
            "action": action,
        })

    scored.sort(key=lambda r: (-r["gittins_index"], -r["lcb_95"]))
    best = scored[0] if scored else None
    return {
        "ok": True,
        "best_arm": best["name"] if best else "",
        "recommended_action": best["action"] if best else "STOP",
        "kill_list": [r["name"] for r in scored if r["action"] == "KILL_NOW"],
        "rankings": scored,
    }


def optimal_prefix_stop(
    marginal_gains: Sequence[float],
    step_costs: Sequence[float],
    *,
    cost_weight: float = 1.0,
) -> dict[str, Any]:
    """CAM-DF cost-aware prefix stopping: stop at depth t maximizing cumulative gain - cost."""
    n = min(len(marginal_gains), len(step_costs))
    best_t = 0
    best_u = 0.0
    cum_g = 0.0
    cum_c = 0.0
    trajectory: list[dict[str, float]] = [{"depth": 0, "utility": 0.0}]
    for i in range(n):
        cum_g += float(marginal_gains[i])
        cum_c += float(step_costs[i]) * float(cost_weight)
        u = cum_g - cum_c
        trajectory.append({"depth": i + 1, "utility": round(u, 6)})
        if u > best_u:
            best_u = u
            best_t = i + 1
    return {
        "ok": True,
        "stop_depth": best_t,
        "max_steps": n,
        "best_utility": round(best_u, 6),
        "saved_steps": max(0, n - best_t),
        "trajectory": trajectory,
    }
