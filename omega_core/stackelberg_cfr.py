"""OMEGA Stackelberg Leader-Follower & CFR+ Adversarial Game Engine ($0 stdlib).

Solves 2-player strategic interactions against an adaptive opponent who observes
your move and best-responds (negotiations, pricing, competitive positioning):
- Stackelberg pure commitment solver: picks the leader move maximizing payoff
  assuming the opponent plays their exact best response.
- CFR+ (Counterfactual Regret Minimization Plus): computes approximate Nash
  mixed strategy and exploitability for zero-sum / adversarial payoff matrices.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def solve_stackelberg(
    leader_actions: Sequence[str],
    follower_actions: Sequence[str],
    leader_payoffs: Sequence[Sequence[float]],
    follower_payoffs: Sequence[Sequence[float]],
) -> dict[str, Any]:
    """Find the optimal Stackelberg commitment move assuming rational follower best-response."""
    n_l = len(leader_actions)
    n_f = len(follower_actions)
    if n_l == 0 or n_f == 0:
        return {"ok": False, "error": "empty_action_space"}

    rows: list[dict[str, Any]] = []
    for i in range(n_l):
        # Follower picks j maximizing follower_payoffs[i][j] (tie-break: worst for leader = pessimistic)
        max_fp = max(float(follower_payoffs[i][j]) for j in range(n_f))
        br_indices = [j for j in range(n_f) if abs(float(follower_payoffs[i][j]) - max_fp) <= 1e-12]
        worst_j = min(br_indices, key=lambda j: float(leader_payoffs[i][j]))
        lp = float(leader_payoffs[i][worst_j])
        rows.append({
            "leader_action": str(leader_actions[i]),
            "follower_best_response": str(follower_actions[worst_j]),
            "leader_payoff": round(lp, 4),
            "follower_payoff": round(float(follower_payoffs[i][worst_j]), 4),
        })

    rows.sort(key=lambda r: -r["leader_payoff"])
    best = rows[0]
    return {
        "ok": True,
        "stackelberg_move": best["leader_action"],
        "expected_counter_move": best["follower_best_response"],
        "guaranteed_leader_payoff": best["leader_payoff"],
        "rankings": rows,
    }


def solve_cfr_plus(
    leader_actions: Sequence[str],
    opponent_actions: Sequence[str],
    payoff_matrix: Sequence[Sequence[float]],
    *,
    iterations: int = 400,
) -> dict[str, Any]:
    """Zero-sum CFR+ solver returning minimax mixed strategy and game value."""
    m = len(leader_actions)
    n = len(opponent_actions)
    if m == 0 or n == 0:
        return {"ok": False, "error": "empty_matrix"}

    reg_l = [0.0] * m
    reg_o = [0.0] * n
    sum_l = [0.0] * m
    sum_o = [0.0] * n

    def _regret_match(reg: list[float]) -> list[float]:
        pos = [max(0.0, r) for r in reg]
        s = sum(pos)
        return [p / s for p in pos] if s > 1e-12 else [1.0 / len(reg)] * len(reg)

    iters = max(20, int(iterations))
    for t in range(1, iters + 1):
        strat_l = _regret_match(reg_l)
        strat_o = _regret_match(reg_o)
        # Expected payoffs
        ev_l = [sum(float(payoff_matrix[i][j]) * strat_o[j] for j in range(n)) for i in range(m)]
        val_l = sum(strat_l[i] * ev_l[i] for i in range(m))
        ev_o = [sum(-float(payoff_matrix[i][j]) * strat_l[i] for i in range(m)) for j in range(n)]
        val_o = sum(strat_o[j] * ev_o[j] for j in range(n))
        for i in range(m):
            reg_l[i] = max(0.0, reg_l[i] + (ev_l[i] - val_l))
            sum_l[i] += t * strat_l[i]
        for j in range(n):
            reg_o[j] = max(0.0, reg_o[j] + (ev_o[j] - val_o))
            sum_o[j] += t * strat_o[j]

    tot_l = sum(sum_l) or 1.0
    tot_o = sum(sum_o) or 1.0
    avg_l = [round(x / tot_l, 4) for x in sum_l]
    avg_o = [round(x / tot_o, 4) for x in sum_o]
    game_val = sum(avg_l[i] * float(payoff_matrix[i][j]) * avg_o[j] for i in range(m) for j in range(n))
    worst_vs_br = min(sum(avg_l[i] * float(payoff_matrix[i][j]) for i in range(m)) for j in range(n))

    return {
        "ok": True,
        "leader_mixed_strategy": dict(zip(leader_actions, avg_l)),
        "opponent_mixed_strategy": dict(zip(opponent_actions, avg_o)),
        "game_value": round(game_val, 4),
        "guaranteed_minimax_floor": round(worst_vs_br, 4),
        "dominant_action": str(leader_actions[max(range(m), key=lambda i: avg_l[i])]),
        "iterations": iters,
    }
