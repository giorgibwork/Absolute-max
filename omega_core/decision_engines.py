"""Quantitative non-consensus reasoning & decision engines for OMEGA v21 ($0, pure stdlib).

Extends omega_core/bayesian_engine.py without duplication:
1. Sequential Bayesian Experimental Design / Expected Information Gain (BED-LLM / CA-BED)
2. Wald's SPRT + Anytime-Valid e-values (zero p-hacking continuous peeking)
3. Extremizing Forecast Aggregation (Baron et al., 2014; Satopaa et al., 2015)
4. Conformal Prediction Shortlist Sets (Cresswell et al., ICML/PMLR v235, 2024)
5. Mechanical / Actuarial Weighted Scoring + 1-Factor Flip Sensitivity (Grove et al., 2000)
6. Structural Causal DAG Confounder / Mediator / Collider Check (Pearl)
7. Ergodicity Economics (Time-Average Growth vs Ensemble EV + Absorbing Ruin Floor)
8. Fermi / Reference-Class Uncertainty Propagation
"""
from __future__ import annotations

import math
from typing import Any
from collections.abc import Mapping, Sequence


def _entropy_bits(probs: Sequence[float]) -> float:
    h = 0.0
    for p in probs:
        if p > 1e-15:
            h -= p * math.log2(p)
    return h


def _normalize_dist(d: Mapping[str, float]) -> dict[str, float]:
    clean = {str(k): max(0.0, float(v)) for k, v in d.items() if math.isfinite(float(v))}
    total = sum(clean.values())
    if total <= 0.0:
        n = max(1, len(clean))
        return {k: 1.0 / n for k in clean}
    return {k: v / total for k, v in clean.items()}


def eig_select_next_test(
    priors: Mapping[str, float],
    candidate_tests: list[dict[str, Any]],
) -> dict[str, Any]:
    """Select the next test maximizing Expected Information Gain I(H; O | test) in bits.

    Each candidate test dict:
      {"name": str, "cost": float (default 1.0),
       "likelihoods": {outcome_name: {hypothesis_name: P(outcome | hypothesis)}}}
    """
    p_h = _normalize_dist(priors)
    h_prior = _entropy_bits(list(p_h.values()))
    ranked: list[dict[str, Any]] = []

    for test in candidate_tests:
        name = str(test.get("name", "unnamed_test"))
        try:
            raw_cost = float(test.get("cost", 1.0))
        except (TypeError, ValueError):
            raw_cost = 1.0
        cost = max(1e-6, raw_cost if math.isfinite(raw_cost) else 1.0)
        lik_map: Mapping[str, Mapping[str, float]] = test.get("likelihoods") or {}
        outcomes = list(lik_map.keys()) if isinstance(lik_map, Mapping) else []
        if not outcomes:
            expected_post_entropy = h_prior
            eig_bits = 0.0
        else:
            # Ensure columns sum to 1 per hypothesis if unnormalized
            norm_lik: dict[str, dict[str, float]] = {o: {} for o in outcomes}
            for h in p_h:
                vals: dict[Any, float] = {}
                for o in outcomes:
                    omap = lik_map.get(o) if isinstance(lik_map.get(o), Mapping) else {}
                    try:
                        rv = float(omap.get(h, 0.0))
                    except (TypeError, ValueError):
                        rv = 0.0
                    vals[o] = max(0.0, rv) if math.isfinite(rv) else 0.0
                col_sum = sum(vals.values())
                for o in outcomes:
                    norm_lik[o][h] = (vals[o] / col_sum) if col_sum > 0 else (1.0 / len(outcomes))

            expected_post_entropy = 0.0
            for o in outcomes:
                p_o = sum(p_h[h] * norm_lik[o][h] for h in p_h)
                if p_o <= 1e-15:
                    continue
                post_o = [(p_h[h] * norm_lik[o][h]) / p_o for h in p_h]
                expected_post_entropy += p_o * _entropy_bits(post_o)

            eig_bits = max(0.0, h_prior - expected_post_entropy)
        ranked.append({
            "name": name,
            "eig_bits": round(eig_bits, 6),
            "cost": cost,
            "eig_per_cost": round(eig_bits / cost, 6),
            "expected_post_entropy": round(expected_post_entropy, 6),
        })

    ranked.sort(key=lambda r: (r["eig_per_cost"], r["eig_bits"]), reverse=True)
    return {
        "ok": True,
        "prior_entropy_bits": round(h_prior, 6),
        "best_test": ranked[0]["name"] if ranked else None,
        "ranked_tests": ranked,
    }


def sprt_evaluate(
    log_likelihood_ratios: Sequence[float],
    *,
    alpha: float = 0.05,
    beta: float = 0.10,
) -> dict[str, Any]:
    """Wald's Sequential Probability Ratio Test (exact stopping bounds, zero p-hacking)."""
    a = min(max(float(alpha), 1e-9), 0.49)
    b = min(max(float(beta), 1e-9), 0.49)
    upper = math.log((1.0 - b) / a)
    lower = math.log(b / (1.0 - a))

    running = 0.0
    decision = "continue"
    stopped_at: int | None = None
    for idx, val in enumerate(log_likelihood_ratios, start=1):
        fv = float(val)
        if not math.isfinite(fv):
            continue
        running += fv
        if running >= upper:
            decision = "reject_H0"
            stopped_at = idx
            break
        if running <= lower:
            decision = "accept_H0"
            stopped_at = idx
            break

    return {
        "ok": True,
        "decision": decision,
        "stopped_at_step": stopped_at,
        "steps_seen": len(log_likelihood_ratios),
        "log_lr": round(running, 6),
        "upper_bound": round(upper, 6),
        "lower_bound": round(lower, 6),
        "alpha": a,
        "beta": b,
    }


def e_value_sequential(e_values: Sequence[float], *, alpha: float = 0.05) -> dict[str, Any]:
    """Anytime-valid sequential test using e-value product supermartingale M_t = prod(E_i)."""
    a = min(max(float(alpha), 1e-9), 0.5)
    threshold = 1.0 / a
    log_m = 0.0
    rejected = False
    stopped_at: int | None = None
    for idx, ev in enumerate(e_values, start=1):
        v = max(1e-15, float(ev))
        log_m += math.log(v)
        if log_m >= math.log(threshold):
            rejected = True
            stopped_at = idx
            break
    m_val = math.exp(min(log_m, 700.0))
    return {
        "ok": True,
        "reject_H0": rejected,
        "stopped_at_step": stopped_at,
        "supermartingale_M": round(m_val, 6),
        "threshold": round(threshold, 6),
        "alpha": a,
    }


def extremize_forecasts(
    probs: Sequence[float],
    *,
    alpha: float = 1.73,
    overlap: float = 0.0,
) -> dict[str, Any]:
    """Baron et al. (2014) / Satopaa et al. (2015) extremizing transform for independent forecasts.

    overlap in [0, 1]: 0 = fully independent sources (full alpha), 1 = identical sources (alpha -> 1.0).
    """
    clean = [min(max(float(p), 0.0), 1.0) for p in probs if math.isfinite(float(p))]
    if not clean:
        return {"ok": False, "error": "no_valid_probabilities"}
    mean_p = sum(clean) / len(clean)
    ov = min(max(float(overlap), 0.0), 1.0)
    eff_a = 1.0 + (max(1.0, float(alpha)) - 1.0) * (1.0 - ov)
    if mean_p <= 0.0:
        ext = 0.0
    elif mean_p >= 1.0:
        ext = 1.0
    else:
        num = mean_p ** eff_a
        den = num + ((1.0 - mean_p) ** eff_a)
        ext = num / den if den > 0 else mean_p
    return {
        "ok": True,
        "n_sources": len(clean),
        "simple_mean": round(mean_p, 6),
        "effective_alpha": round(eff_a, 4),
        "extremized": round(ext, 6),
    }


def conformal_shortlist(
    candidate_scores: Mapping[str, float],
    *,
    q_hat: float = 0.35,
) -> dict[str, Any]:
    """Cresswell et al. (ICML 2024) conformal prediction set: include y iff (1 - score(y)) <= q_hat."""
    q = min(max(float(q_hat), 0.0), 1.0)
    scored = sorted(
        [(str(k), min(max(float(v), 0.0), 1.0)) for k, v in candidate_scores.items()],
        key=lambda kv: kv[1],
        reverse=True,
    )
    surviving = [k for k, s in scored if (1.0 - s) <= q]
    if not surviving and scored:
        surviving = [scored[0][0]]
    return {
        "ok": True,
        "q_hat": q,
        "shortlist": surviving,
        "shortlist_size": len(surviving),
        "ranked": [{"option": k, "score": round(s, 4), "nonconformity": round(1.0 - s, 4)} for k, s in scored],
    }


def mechanical_score(
    options: Mapping[str, Mapping[str, float]],
    weights: Mapping[str, float],
) -> dict[str, Any]:
    """Grove et al. (2000) mechanical weighted rubric + 1-factor sensitivity flip check."""
    w_norm = _normalize_dist(weights)
    totals: dict[str, float] = {}
    for opt, scores in options.items():
        totals[str(opt)] = sum(w_norm.get(k, 0.0) * float(scores.get(k, 0.0)) for k in w_norm)

    ranked = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    winner = ranked[0][0] if ranked else None
    flip_drivers: list[dict[str, Any]] = []
    if len(ranked) >= 2:
        runner_up = ranked[1][0]
        gap = ranked[0][1] - ranked[1][1]
        for crit in w_norm:
            w_score = float(options[winner].get(crit, 0.0))
            r_score = float(options[runner_up].get(crit, 0.0))
            if r_score > w_score:
                flip_drivers.append({
                    "criterion": crit,
                    "runner_up_advantage": round(r_score - w_score, 4),
                    "current_weight": round(w_norm[crit], 4),
                    "gap_to_winner": round(gap, 4),
                })
        flip_drivers.sort(key=lambda x: x["runner_up_advantage"], reverse=True)

    return {
        "ok": True,
        "winner": winner,
        "ranking": [{"option": k, "score": round(v, 6)} for k, v in ranked],
        "normalized_weights": {k: round(v, 4) for k, v in w_norm.items()},
        "top_flip_drivers": flip_drivers[:3],
    }


def causal_dag_check(
    edges: Sequence[tuple[str, str] | Sequence[str]],
    treatment: str,
    outcome: str,
) -> dict[str, Any]:
    """Lightweight Structural Causal Model (DAG) check for confounders, mediators, and colliders."""
    parents: dict[str, set[str]] = {}
    children: dict[str, set[str]] = {}
    nodes: set[str] = {treatment, outcome}
    for pair in edges:
        if len(pair) != 2:
            continue
        u, v = str(pair[0]), str(pair[1])
        nodes.add(u)
        nodes.add(v)
        children.setdefault(u, set()).add(v)
        parents.setdefault(v, set()).add(u)

    def ancestors(start: str) -> set[str]:
        seen: set[str] = set()
        stack = list(parents.get(start, ()))
        while stack:
            cur = stack.pop()
            if cur not in seen:
                seen.add(cur)
                stack.extend(parents.get(cur, ()))
        return seen

    def descendants(start: str) -> set[str]:
        seen: set[str] = set()
        stack = list(children.get(start, ()))
        while stack:
            cur = stack.pop()
            if cur not in seen:
                seen.add(cur)
                stack.extend(children.get(cur, ()))
        return seen

    anc_x = ancestors(treatment)
    anc_y = ancestors(outcome)
    desc_x = descendants(treatment)
    desc_y = descendants(outcome)

    confounders = sorted((anc_x & anc_y) - {treatment, outcome})
    mediators = sorted((desc_x & anc_y) - {treatment, outcome})
    colliders = sorted((desc_x & desc_y) - {treatment, outcome})
    direct_or_mediated_path = outcome in desc_x

    return {
        "ok": True,
        "treatment": treatment,
        "outcome": outcome,
        "has_causal_path": direct_or_mediated_path,
        "confounders_adjust_for": confounders,
        "mediators_do_not_adjust": mediators,
        "colliders_do_not_condition": colliders,
        "warning": (
            f"Confounded by {confounders}: raw correlation is biased until you adjust/control for them."
            if confounders
            else ("No causal path from treatment to outcome in DAG." if not direct_or_mediated_path else "Clean causal path.")
        ),
    }


def ergodic_ruin_check(
    outcomes: Sequence[Mapping[str, float]],
    *,
    stake_fraction: float,
    current_capital: float,
    ruin_floor: float = 0.0,
) -> dict[str, Any]:
    """Ergodicity Economics check: multiplicative time-average growth vs ensemble EV + absorbing ruin floor.

    outcomes: [{"prob": 0.5, "return_mult": 0.5}, ...] where return_mult = +0.5 means +50% on staked fraction.
    """
    try:
        f_raw = float(stake_fraction)
        cap_raw = float(current_capital)
        floor_raw = float(ruin_floor)
    except (TypeError, ValueError):
        return {
            "ok": False, "error": "non_numeric_inputs",
            "ruin_breached": True, "verdict": "REJECT_RUIN_FLOOR",
        }
    if not (math.isfinite(f_raw) and math.isfinite(cap_raw) and math.isfinite(floor_raw)):
        return {
            "ok": False, "error": "non_finite_inputs",
            "ruin_breached": True, "verdict": "REJECT_RUIN_FLOOR",
        }
    f = min(max(f_raw, 0.0), 1.0)
    cap = max(0.0, cap_raw)
    floor = max(0.0, floor_raw)

    parsed_outcomes: list[tuple[float, float]] = []
    for o in outcomes:
        if not isinstance(o, Mapping) or "prob" not in o or "return_mult" not in o:
            return {
                "ok": False, "error": "invalid_outcome",
                "ruin_breached": True, "verdict": "REJECT_RUIN_FLOOR",
            }
        try:
            op = float(o["prob"])
            orr = float(o["return_mult"])
        except (TypeError, ValueError):
            return {
                "ok": False, "error": "non_numeric_outcome",
                "ruin_breached": True, "verdict": "REJECT_RUIN_FLOOR",
            }
        if not (math.isfinite(op) and math.isfinite(orr)) or op < 0.0:
            return {
                "ok": False, "error": "non_finite_or_negative_prob_outcome",
                "ruin_breached": True, "verdict": "REJECT_RUIN_FLOOR",
            }
        parsed_outcomes.append((op, orr))

    total_p = sum(op for op, _ in parsed_outcomes)
    if total_p <= 0.0:
        return {
            "ok": False, "error": "invalid_probabilities",
            "ruin_breached": True, "verdict": "REJECT_RUIN_FLOOR",
        }

    ev = 0.0
    log_growth = 0.0
    worst_capital = cap
    ruin_breached = cap < floor

    for op, r in parsed_outcomes:
        if op <= 0.0:
            continue
        p = op / total_p
        net_mult = 1.0 + f * r
        ev += p * (f * r)
        end_cap = cap * net_mult
        if end_cap < worst_capital:
            worst_capital = end_cap
        if end_cap < floor or net_mult <= 0.0:
            ruin_breached = True
        if net_mult <= 1e-12:
            log_growth = float("-inf")
        elif math.isfinite(log_growth):
            log_growth += p * math.log(net_mult)

    time_avg_pct = (math.exp(log_growth) - 1.0) * 100.0 if math.isfinite(log_growth) else -100.0
    return {
        "ok": True,
        "stake_fraction": round(f, 4),
        "ensemble_ev_pct": round(ev * 100.0, 4),
        "time_average_growth_pct": round(time_avg_pct, 4),
        "worst_case_capital": round(worst_capital, 2),
        "ruin_floor": round(floor, 2),
        "ruin_breached": ruin_breached,
        "ergodic_trap": (ev > 0.0 and time_avg_pct < 0.0),
        "verdict": (
            "REJECT_RUIN_FLOOR"
            if ruin_breached
            else ("REJECT_ERGODIC_TRAP" if (ev > 0.0 and time_avg_pct < 0.0) else "SAFE_GROWTH")
        ),
    }


def fermi_decompose(factors: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Fermi multiplicative decomposition with low/mid/high uncertainty propagation."""
    if not factors:
        return {"ok": False, "error": "empty_factors"}
    low = 1.0
    mid = 1.0
    high = 1.0
    for idx, f in enumerate(factors):
        if not isinstance(f, Mapping) or "low" not in f or "high" not in f:
            return {"ok": False, "error": f"invalid_factor_at_{idx}"}
        try:
            lo = float(f["low"])
            hi = float(f["high"])
            if lo > hi:
                lo, hi = hi, lo
            if "mid" in f and f["mid"] is not None:
                md = float(f["mid"])
            elif lo > 0.0 and hi > 0.0:
                md = math.sqrt(lo * hi)
            else:
                md = (lo + hi) / 2.0
        except (TypeError, ValueError):
            return {"ok": False, "error": f"non_numeric_factor_at_{idx}"}
        if not (math.isfinite(lo) and math.isfinite(md) and math.isfinite(hi)):
            return {"ok": False, "error": f"non_finite_factor_at_{idx}"}
        low *= lo
        mid *= md
        high *= hi
    return {
        "ok": True,
        "factor_count": len(factors),
        "low": round(low, 6),
        "mid": round(mid, 6),
        "high": round(high, 6),
    }
