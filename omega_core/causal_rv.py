"""OMEGA Causal Do-Calculus & Confounder Robustness Engine ($0 stdlib).

Implements Cinelli-Hazlett (2020/2025/2026) Omitted-Variable Sensitivity Bounds
(RV_q, arXiv:2507.23743) and Pearl's Backdoor / Collider DAG audit:
- Quantifies the exact minimum confounder strength (partial R^2) required to
  reduce a claimed causal effect to zero or reverse its sign.
- Detects backdoor confounders and collider bias in directed causal graphs.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any


def robustness_value(
    t_stat: float,
    dof: int,
    *,
    q: float = 1.0,
) -> dict[str, Any]:
    """Compute Cinelli-Hazlett Robustness Value RV_q from t-statistic and degrees of freedom.

    RV_q is the minimum partial R^2 that an unmeasured confounder U must explain
    in BOTH treatment D and outcome Y to reduce the estimated effect by fraction q
    (q=1.0 -> reduce effect to 0). Higher RV_q = harder for confounders to kill the claim.
    """
    t = abs(float(t_stat))
    df = max(1, int(dof))
    qf = max(0.01, min(1.0, float(q)))
    r2_yd_x = (t * t) / (t * t + df)
    f_val = math.sqrt(max(0.0, r2_yd_x / max(1e-12, 1.0 - r2_yd_x)))
    fq = qf * f_val
    rv = 0.5 * (math.sqrt(fq**4 + 4.0 * fq**2) - fq**2)
    rv = max(0.0, min(1.0, rv))

    if rv < 0.05:
        verdict = "FRAGILE_CONFOUNDER_RISK"
    elif rv < 0.15:
        verdict = "MODERATE_ROBUSTNESS"
    else:
        verdict = "STRONG_CAUSAL_SIGNAL"

    return {
        "ok": True,
        "partial_r2": round(r2_yd_x, 6),
        "robustness_value_rv": round(rv, 6),
        "robustness_pct": round(rv * 100.0, 2),
        "q_reduction": qf,
        "verdict": verdict,
        "interpretation": (
            f"An unmeasured confounder must explain >={rv * 100.0:.1f}% of residual variance "
            "in BOTH treatment and outcome to wipe out the claimed effect."
        ),
    }


def audit_causal_dag(
    edges: Sequence[tuple[str, str]],
    treatment: str,
    outcome: str,
    *,
    conditioned_on: Sequence[str] = (),
) -> dict[str, Any]:
    """Identify backdoor confounders, mediators, and collider-bias traps in a causal DAG."""
    parents: dict[str, set[str]] = {}
    children: dict[str, set[str]] = {}
    nodes: set[str] = {treatment, outcome}
    for u, v in edges:
        parents.setdefault(v, set()).add(u)
        children.setdefault(u, set()).add(v)
        nodes.add(u)
        nodes.add(v)

    def _ancestors(node: str) -> set[str]:
        seen: set[str] = set()
        stack = list(parents.get(node, ()))
        while stack:
            cur = stack.pop()
            if cur not in seen:
                seen.add(cur)
                stack.extend(parents.get(cur, ()))
        return seen

    def _descendants(node: str) -> set[str]:
        seen: set[str] = set()
        stack = list(children.get(node, ()))
        while stack:
            cur = stack.pop()
            if cur not in seen:
                seen.add(cur)
                stack.extend(children.get(cur, ()))
        return seen

    anc_t = _ancestors(treatment)
    anc_y = _ancestors(outcome)
    desc_t = _descendants(treatment)
    cond = set(conditioned_on)

    confounders = sorted((anc_t & anc_y) - {treatment, outcome})
    mediators = sorted((desc_t & anc_y) - {treatment, outcome})
    # Colliders: nodes with >=2 parents that are descendants of both treatment and outcome (or ancestors)
    colliders = sorted(
        n for n in nodes - {treatment, outcome}
        if len(parents.get(n, ())) >= 2 and (treatment in _ancestors(n) and outcome in _ancestors(n))
    )

    unadjusted_confounders = [c for c in confounders if c not in cond]
    collider_bias_triggered = [c for c in colliders if c in cond]
    mediator_overcontrol = [m for m in mediators if m in cond]

    identifiable = (not unadjusted_confounders) and (not collider_bias_triggered) and (not mediator_overcontrol)
    return {
        "ok": True,
        "treatment": treatment,
        "outcome": outcome,
        "identifiable_do_effect": identifiable,
        "confounders": confounders,
        "unadjusted_confounders": unadjusted_confounders,
        "mediators": mediators,
        "mediator_overcontrol": mediator_overcontrol,
        "colliders": colliders,
        "collider_bias_triggered": collider_bias_triggered,
        "recommended_adjustment_set": confounders,
    }
