"""OMEGA Active-EFE: Active Inference & Expected Free Energy Router ($0 stdlib).

Implements principled difficulty-gated routing and epistemic+pragmatic action
selection (ODAR arXiv:2602.23681; FEP-Agent NeurIPS 2026):
- Estimates task difficulty d(x) in [0, 1] from structural complexity signals
  (multi-constraint count, code/math/adversarial tokens, horizon length) and maps
  to compute tiers:
    d < 0.30  -> "simple" (fast local / single-shot)
    0.30..0.7 -> "medium" (standard cloud free pool + 1 verification pass)
    d >= 0.70 -> "hard"   (deep research + DRO-RoBAS + multi-step verification)
- Scores candidate actions/queries by Expected Free Energy:
    G(pi) = -epistemic_value (expected KL uncertainty reduction)
            -pragmatic_value (expected alignment with target outcome distribution)
            +compute_cost_penalty
  Lower G(pi) = strictly better policy (more information + closer to goal per unit cost).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

_HARD_SIGNALS = re.compile(
    r"\b(?:prove|proof|derivation|theorem|architecture|distributed|concurrency|race\s+condition|"
    r"adversarial|exploit|formal|benchmark|optimize|migration|refactor|multi[- ]?step|"
    r"counterfactual|bayesian|minimax|conformal|non[- ]?consensus|end[- ]?to[- ]?end|"
    r"ergodic|drawdown|amplification|durability|side[- ]?channel|post[- ]?quantum|work[- ]?stealing|"
    r"io_uring|ebpf|conntrack|compliance|obligations|kinetics|biomechanics|combustion|"
    r"trade[- ]?offs?|mechanisms?|vulnerabilities|wear\s+leveling|tail\s+latency|fsync|kelly)\b",
    re.IGNORECASE,
)
_MED_SIGNALS = re.compile(
    r"\b(?:compare|research|analyze|evaluate|investigate|debug|patch|fix|test|verify|audit|design|plan|build|"
    r"script|api|database|sql|regex|latency|cache|fallback|mitigation|allocation|throughput|bandwidth|"
    r"scheduler|flash\s+storage|kernel|eccentric|isometric|tendon|taxation|tax\s+regime|transparency|vs\.?|versus)\b",
    re.IGNORECASE,
)


def estimate_difficulty(prompt: str) -> dict[str, Any]:
    """Amortized difficulty estimator d(x) in [0, 1] mapping to ODAR compute tiers."""
    text = (prompt or "").strip()
    if not text:
        return {"difficulty": 0.0, "tier": "simple", "hard_hits": 0, "med_hits": 0, "word_count": 0}

    words = text.split()
    wc = len(words)
    hard_hits = len(_HARD_SIGNALS.findall(text))
    med_hits = len(_MED_SIGNALS.findall(text))
    clauses = len(re.findall(r"[,;:\n]|\band\b|\bbut\b|\bwhile\b|\bunless\b", text, re.IGNORECASE))

    score = 0.0
    score += min(0.25, wc / 120.0)
    score += min(0.70, hard_hits * 0.26)
    score += min(0.28, med_hits * 0.11)
    score += min(0.15, clauses * 0.03)
    d = round(max(0.0, min(1.0, score)), 4)

    if d < 0.30:
        tier = "simple"
    elif d < 0.70:
        tier = "medium"
    else:
        tier = "hard"

    return {
        "difficulty": d,
        "tier": tier,
        "hard_hits": hard_hits,
        "med_hits": med_hits,
        "word_count": wc,
    }


def _kl_div(q: Sequence[float], p: Sequence[float]) -> float:
    eps = 1e-12
    total = 0.0
    for qi, pi in zip(q, p):
        if qi > eps:
            total += qi * math.log(qi / max(pi, eps))
    return max(0.0, total)


def expected_free_energy(
    prior_beliefs: Mapping[str, float],
    predicted_posteriors: Sequence[tuple[float, Mapping[str, float]]],
    outcome_probs: Mapping[str, float],
    target_prefs: Mapping[str, float],
    *,
    compute_cost: float = 0.0,
    epistemic_weight: float = 1.0,
    pragmatic_weight: float = 1.0,
) -> dict[str, float]:
    """Compute Expected Free Energy G(pi): lower is better.

    - epistemic_value: E_o[ KL(q(s|o,pi) || p(s)) ] (information gain)
    - pragmatic_risk:  KL(p(o|pi) || p*(o))         (divergence from preferred outcomes)
    - G = pragmatic_weight * pragmatic_risk - epistemic_weight * epistemic_value + compute_cost
    """
    states = list(prior_beliefs.keys())
    p_sum = sum(max(0.0, float(prior_beliefs[s])) for s in states) or 1.0
    p_vec = [max(0.0, float(prior_beliefs[s])) / p_sum for s in states]

    epistemic = 0.0
    for obs_prob, post in predicted_posteriors:
        w = max(0.0, float(obs_prob))
        if w <= 0.0:
            continue
        q_sum = sum(max(0.0, float(post.get(s, 0.0))) for s in states) or 1.0
        q_vec = [max(0.0, float(post.get(s, 0.0))) / q_sum for s in states]
        epistemic += w * _kl_div(q_vec, p_vec)

    outcomes = list(target_prefs.keys())
    o_sum = sum(max(0.0, float(outcome_probs.get(o, 0.0))) for o in outcomes) or 1.0
    t_sum = sum(max(0.0, float(target_prefs[o])) for o in outcomes) or 1.0
    o_vec = [max(0.0, float(outcome_probs.get(o, 0.0))) / o_sum for o in outcomes]
    t_vec = [max(0.0, float(target_prefs[o])) / t_sum for o in outcomes]
    pragmatic_risk = _kl_div(o_vec, t_vec)

    g_val = pragmatic_weight * pragmatic_risk - epistemic_weight * epistemic + float(compute_cost)
    return {
        "G": round(g_val, 6),
        "epistemic_value": round(epistemic, 6),
        "pragmatic_risk": round(pragmatic_risk, 6),
        "compute_cost": round(float(compute_cost), 6),
    }


_IRREVERSIBLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("git_push", re.compile(r"\bgit\s+push\b", re.IGNORECASE)),
    ("rm_rf", re.compile(r"\brm\s+-[a-z]*r[a-z]*f?\b|\brm\s+-[a-z]*f[a-z]*r\b|\brm\s+-rf\b|\brmtree\b|shutil\.rmtree", re.IGNORECASE)),
    ("delete_file", re.compile(r"\b(?:delete|remove_file|unlink)\b", re.IGNORECASE)),
    ("send_email", re.compile(r"\bsend_?(?:e_?mail|mail|message)\b|\bsendmail\b", re.IGNORECASE)),
    ("transfer", re.compile(r"\btransfer(?:ring|red|s)?\b", re.IGNORECASE)),
    ("pay", re.compile(r"\b(?:pay|payment|pay_out|payout|place_order|buy_now)\b", re.IGNORECASE)),
    ("publish", re.compile(r"\bpublish(?:ing|ed|es)?\b|\bpublish_\w+", re.IGNORECASE)),
    ("deploy", re.compile(r"\bdeploy(?:ing|ment|ed)?\b", re.IGNORECASE)),
    ("chmod", re.compile(r"\bchmod\b|os\.chmod", re.IGNORECASE)),
    ("install", re.compile(r"\b(?:pip|pip3|bpip|apt(?:-get)?|npm|pnpm|yarn)\s+install\b|\binstall(?:ing)?\s+(?:package|pkg|module|binary)\b|\bsetup\.py\s+install\b", re.IGNORECASE)),
    ("external_send", re.compile(r"\b(?:curl|wget)\b[^\n]*(?:-X\s*POST|-d\s|data=|--data)", re.IGNORECASE)),
)
_IRREVERSIBLE_TOOL_NAMES = frozenset({
    "push", "delete", "remove", "rm", "send_email", "send_mail", "transfer",
    "pay", "publish", "deploy", "chmod", "install", "external_send",
})
_REVERSIBLE_TOOL_HINTS = (
    "read", "view", "search", "grep", "glob", "list", "test", "lint",
    "compile", "py_compile", "check", "edit", "write", "patch", "inspect",
)
_REVERSIBLE_CMD_RX = re.compile(
    r"\b(?:pytest|unittest|py_compile|ruff\s+check|mypy|compile|lint)\b", re.IGNORECASE
)


def _irreversibility_blob(action: Mapping[str, Any]) -> tuple[str, str, str]:
    tool_parts: list[str] = []
    detail_parts: list[str] = []
    for key in ("tool", "action", "type", "name", "operation", "op"):
        val = action.get(key)
        if isinstance(val, str) and val.strip():
            tool_parts.append(val)
    for key in ("command", "cmd", "shell", "script"):
        val = action.get(key)
        if isinstance(val, str) and val.strip():
            detail_parts.append(val)
    path_val = action.get("path") or action.get("file") or action.get("target") or ""
    if isinstance(path_val, str) and path_val.strip():
        detail_parts.append(path_val)
    if not tool_parts and not detail_parts:
        for val in action.values():
            if isinstance(val, str) and val.strip():
                detail_parts.append(val)
    return " ".join(tool_parts), " ".join(detail_parts), " ".join(tool_parts + detail_parts)


def classify_irreversibility(action: dict) -> dict[str, Any]:
    """HybridSpec-CUA (arXiv:2612.00870) gate: reversible vs irreversible risk.

    Reversible: reads, worktree/sandbox edits, tests, lint, compile.
    Irreversible: push, delete, ``rm -rf``, send_email, transfer, pay,
    publish, deploy, chmod, install. Virtual-overlay deletes (tool name
    contains ``virtual``) stay reversible because nothing on disk changes
    until an explicit commit.
    """
    if not isinstance(action, dict):
        return {
            "irreversible": True, "risk_reasons": ["invalid_action:not_a_dict"],
            "reviewer_required": True, "speculative_ok": False,
        }
    tool_blob, detail_blob, blob = _irreversibility_blob(action)
    tool_l = tool_blob.lower()
    reasons: list[str] = []
    is_virtual = "virtual" in tool_l
    for name, pat in _IRREVERSIBLE_PATTERNS:
        if name == "delete_file" and is_virtual:
            continue
        if pat.search(blob):
            reasons.append(name)
    tool_tokens = set(re.split(r"[^a-z0-9_]+", tool_l))
    named = sorted(tool_tokens & _IRREVERSIBLE_TOOL_NAMES)
    if named and not (is_virtual and named == ["delete"]):
        for name in named:
            reason = f"tool:{name}"
            if reason not in reasons:
                reasons.append(reason)
    # A bare delete/remove tool on a real path is irreversible even without
    # the word "delete" in a command string.
    if tool_tokens & {"delete", "remove", "rm"} and not is_virtual and "delete_file" not in reasons:
        reasons.append("delete_file")
    reversible_hint = any(h in tool_l for h in _REVERSIBLE_TOOL_HINTS) or bool(
        _REVERSIBLE_CMD_RX.search(detail_blob)
    )
    # Read-only tools never become irreversible from a filename alone
    # (e.g. reading ``publish_notes.md``); command-bearing blobs still gate.
    if tool_l and any(h in tool_l for h in ("read", "view", "search", "grep", "glob", "list", "inspect")) and not detail_blob.strip().endswith((".py", ".md", ".txt", ".json")):
        reasons = [r for r in reasons if r in ("git_push", "rm_rf", "send_email", "transfer", "pay", "publish", "deploy", "chmod", "install", "external_send")]
    path_only_read = bool(detail_blob) and not any(
        k in action for k in ("command", "cmd", "shell", "script")
    ) and tool_tokens & {"read", "view", "inspect", "search", "grep", "glob", "list"}
    if path_only_read:
        reasons = []
    irreversible = bool(reasons)
    return {
        "irreversible": irreversible,
        "risk_reasons": reasons,
        "reviewer_required": irreversible,
        "speculative_ok": not irreversible,
        "reversible_hint": bool(reversible_hint and not irreversible),
    }


def select_best_policy(policies: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Select the policy minimizing Expected Free Energy G(pi)."""
    scored: list[dict[str, Any]] = []
    for pol in policies:
        efe = expected_free_energy(
            pol["prior_beliefs"],
            pol["predicted_posteriors"],
            pol["outcome_probs"],
            pol["target_prefs"],
            compute_cost=float(pol.get("compute_cost", 0.0)),
            epistemic_weight=float(pol.get("epistemic_weight", 1.0)),
            pragmatic_weight=float(pol.get("pragmatic_weight", 1.0)),
        )
        scored.append({"name": pol["name"], **efe})
    scored.sort(key=lambda r: r["G"])
    return {
        "ok": True,
        "best_policy": scored[0]["name"] if scored else "",
        "rankings": scored,
    }
