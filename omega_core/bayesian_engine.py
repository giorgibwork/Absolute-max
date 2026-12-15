"""Production Bayesian reasoning, VOI, minimax-regret and Kelly sizing engine.

Pure-stdlib, numerically stable (log-sum-exp) belief updates with an explicit
``H_other`` tail hypothesis, Cromwell's-rule likelihood clamping, optional
zero-output-token Decision-1 likelihood elicitation, value-of-information
ranking, Savage minimax regret with a hard ruin-floor veto, fractional Kelly
sizing, and a persistent SQLite-WAL belief / Brier-score calibration ledger.

Every fallible boundary routes through :func:`omega_core.errors.swallow`;
no exception is ever silently dropped.
"""
from __future__ import annotations

import inspect
import json
import math
import os
import sqlite3
import time
import uuid
from typing import Any
from collections.abc import Mapping

from . import OmegaPaths, ensure_dirs, get_paths
from . import decisions as _decisions_module
from .decisions import decide
from .errors import swallow

__all__ = [
    "shannon_entropy",
    "kl_divergence",
    "bayesian_update",
    "expected_value_of_information",
    "minimax_regret_and_kelly",
    "resolve_belief",
    "calibration_summary",
    "calibration_report",
]

# Patchable Decision-1 entry point: tests may replace either
# ``omega_core.bayesian_engine.decide`` or ``omega_core.decisions.decide``.
_ORIGINAL_DECIDE = decide

H_OTHER_ID = "H_other"
H_OTHER_PRIOR = 0.08
CROMWELL_MIN = 0.02
CROMWELL_MAX = 0.98
_EPS = 1e-12

_BELIEFS_DDL = """
CREATE TABLE IF NOT EXISTS beliefs(
    belief_id TEXT PRIMARY KEY,
    topic TEXT,
    hypotheses_json TEXT,
    posteriors_json TEXT,
    outcome TEXT DEFAULT '',
    brier_score REAL,
    created_at REAL,
    resolved_at REAL
)
"""


class _IdStr(str):
    """Identifier string that also carries mapping-style access to its record.

    ``_IdStr("risky", {"option": "risky", ...}) == "risky"`` and
    ``_IdStr("risky", ...)["option"] == "risky"``, so winners / top
    hypotheses can be consumed either as plain ids or as records.
    """

    def __new__(cls, value: Any, metadata: Mapping[str, Any] | None = None):
        obj = super().__new__(cls, str(value))
        meta: dict[str, Any] = dict(metadata or {})
        meta.setdefault("id", str(value))
        obj._meta = meta  # type: ignore[attr-defined]
        return obj

    def __getitem__(self, key: Any) -> Any:  # type: ignore[override]
        if isinstance(key, str):
            meta = getattr(self, "_meta", {})
            if key in meta:
                return meta[key]
        return super().__getitem__(key)  # type: ignore[index]

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, "_meta", {}).get(key, default)

    def keys(self):  # type: ignore[override]
        return getattr(self, "_meta", {}).keys()

    def items(self):  # type: ignore[override]
        return getattr(self, "_meta", {}).items()

    def values(self):  # type: ignore[override]
        return getattr(self, "_meta", {}).values()

    def __contains__(self, key: object) -> bool:
        if isinstance(key, str) and key in getattr(self, "_meta", {}):
            return True
        return super().__contains__(key)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Small numeric helpers
# ---------------------------------------------------------------------------

def _finite_float(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        swallow("bayesian_float", exc, hot=True)
        return float(default)
    if not math.isfinite(out):
        return float(default)
    return out


def _clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def _clamp_cromwell(x: float) -> float:
    return _clamp(x, CROMWELL_MIN, CROMWELL_MAX)


def _log_sum_exp(values: list[float]) -> float:
    if not values:
        return float("-inf")
    top = max(values)
    if top == float("-inf"):
        return top
    total = 0.0
    for v in values:
        total += math.exp(v - top) if v != float("-inf") else 0.0
    return top + math.log(total) if total > 0.0 else float("-inf")


def shannon_entropy(probs: dict[str, float]) -> float:
    """Shannon entropy in bits (base 2) of a probability mapping."""
    if not probs:
        return 0.0
    total = 0.0
    if isinstance(probs, Mapping):
        items = list(probs.values())
    elif isinstance(probs, (list, tuple)):
        items = list(probs)
    else:
        swallow(
            "bayesian_entropy_type",
            TypeError(f"probs is {type(probs).__name__}, not a mapping"),
            hot=True,
        )
        return 0.0
    for raw in items:
        p = _finite_float(raw, 0.0)
        if p > 0.0:
            total -= p * math.log2(p)
    return total


def kl_divergence(post: dict[str, float], prior: dict[str, float]) -> float:
    """KL(post || prior) in bits (base 2), summed over the union of keys."""
    post = post or {}
    prior = prior or {}
    keys = list(dict.fromkeys([*post.keys(), *prior.keys()]))
    total = 0.0
    for key in keys:
        p = _finite_float(post.get(key, 0.0), 0.0)
        if p <= 0.0:
            continue
        q = _finite_float(prior.get(key, 0.0), 0.0)
        q = max(q, _EPS)
        total += p * math.log2(p / q)
    return total


def _normalize_hypotheses(
    hypotheses: Any, *, append_other: bool
) -> tuple[list[str], dict[str, str], dict[str, float], list[dict[str, Any]]]:
    """Return (ids, labels, normalized priors, normalized hypothesis records)."""
    items: list[Any] = []
    if isinstance(hypotheses, Mapping) and "id" in hypotheses:
        items = [hypotheses]
    elif isinstance(hypotheses, Mapping):
        for key, val in hypotheses.items():
            if isinstance(val, Mapping):
                rec = dict(val)
                rec.setdefault("id", str(key))
                items.append(rec)
            else:
                items.append({"id": str(key), "label": str(key), "prior": val})
    elif isinstance(hypotheses, (list, tuple)):
        items = list(hypotheses)

    labels: dict[str, str] = {}
    raw: dict[str, float] = {}
    order: list[str] = []
    for idx, item in enumerate(items):
        if isinstance(item, Mapping):
            hid = str(item.get("id") or item.get("hypothesis_id") or item.get("name") or "").strip()
            if not hid:
                hid = f"H{idx + 1}"
            label = str(item.get("label") or item.get("name") or hid)
            prior_val: Any = 1.0
            for key in ("prior", "posterior", "probability", "prob", "p", "weight"):
                if key in item and item.get(key) is not None:
                    prior_val = item.get(key)
                    break
        elif isinstance(item, str):
            hid = item.strip() or f"H{idx + 1}"
            label = hid
            prior_val = 1.0
        else:
            swallow(
                "bayesian_hypothesis_type",
                TypeError(f"unsupported hypothesis item: {type(item).__name__}"),
                hot=True,
            )
            continue
        prior_f = max(_finite_float(prior_val, 1.0), 0.0)
        if hid in raw:
            raw[hid] += prior_f
        else:
            raw[hid] = prior_f
            labels[hid] = label
            order.append(hid)

    if not order:
        return [], {}, {}, []

    clamped = {hid: max(raw.get(hid, 0.0), 0.0) for hid in order}

    if append_other:
        user_ids = [hid for hid in order if hid != H_OTHER_ID]
        if not user_ids:
            priors = {H_OTHER_ID: 1.0}
        else:
            user_sum = sum(clamped[hid] for hid in user_ids)
            if user_sum <= 0.0:
                user_norm = {hid: 1.0 / len(user_ids) for hid in user_ids}
            else:
                user_norm = {hid: clamped[hid] / user_sum for hid in user_ids}
            if H_OTHER_ID in clamped:
                explicit_other = clamped[H_OTHER_ID]
                total_all = user_sum + explicit_other
                explicit_prop = (explicit_other / total_all) if total_all > 0.0 else 0.0
                other_mass = min(max(explicit_prop, H_OTHER_PRIOR), 1.0 - _EPS)
            else:
                labels[H_OTHER_ID] = "Other / none of the above"
                order.append(H_OTHER_ID)
                other_mass = H_OTHER_PRIOR
            user_mass = 1.0 - other_mass
            user_floored = {hid: max(user_norm[hid], _EPS) for hid in user_ids}
            uf_total = sum(user_floored.values())
            priors = {hid: (user_floored[hid] / uf_total) * user_mass for hid in user_ids}
            priors[H_OTHER_ID] = other_mass
    else:
        total_raw = sum(clamped.values())
        if total_raw <= 0.0:
            clamped = {hid: 1.0 for hid in order}
        floored = {hid: max(clamped[hid], _EPS) for hid in order}
        floor_total = sum(floored.values())
        priors = {hid: floored[hid] / floor_total for hid in order}

    records = [
        {"id": hid, "label": labels.get(hid, hid), "prior": priors[hid]} for hid in order
    ]
    return order, labels, priors, records


def _evidence_label(item: Any) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, Mapping):
        for key in ("evidence", "label", "text", "description", "observation", "title", "name"):
            val = item.get(key)
            if val:
                return str(val)
        try:
            return json.dumps(dict(item), sort_keys=True, ensure_ascii=False)[:500]
        except (TypeError, ValueError) as exc:
            swallow("bayesian_evidence_label", exc, hot=True)
            return str(item)
    return str(item)


def _explicit_likelihoods(item: Any) -> Mapping[str, Any] | None:
    if not isinstance(item, Mapping):
        return None
    for key in ("likelihoods", "likelihood", "likelihood_by_hypothesis", "probabilities"):
        val = item.get(key)
        if isinstance(val, Mapping):
            return val
    return None


# ---------------------------------------------------------------------------
# Persistent SQLite-WAL belief ledger
# ---------------------------------------------------------------------------

def _belief_db_path(paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    return os.path.join(p.state_dir, "bayes_beliefs.db")


def _connect_beliefs(paths: OmegaPaths | None = None) -> sqlite3.Connection:
    p = paths or get_paths()
    try:
        ensure_dirs(p)
    except Exception as exc:
        # A duck-typed paths object may lack fields ensure_dirs expects;
        # the belief DB only needs state_dir to exist.
        swallow("bayesian_ensure_dirs", exc, hot=True)
        os.makedirs(p.state_dir, exist_ok=True)
    con = sqlite3.connect(_belief_db_path(p), timeout=5.0)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA busy_timeout=5000")
        con.execute(_BELIEFS_DDL)
        con.commit()
    except Exception:
        con.close()
        raise
    return con


def _record_belief(
    paths: OmegaPaths | None,
    belief_id: str,
    topic: str,
    hypotheses_records: list[dict[str, Any]],
    posteriors: dict[str, float],
) -> bool:
    con: sqlite3.Connection | None = None
    try:
        con = _connect_beliefs(paths)
        cur = con.execute(
            "INSERT INTO beliefs"
            " (belief_id, topic, hypotheses_json, posteriors_json, outcome,"
            "  brier_score, created_at, resolved_at)"
            " VALUES (?, ?, ?, ?, '', NULL, ?, NULL)",
            (
                belief_id,
                topic or "",
                json.dumps(hypotheses_records, ensure_ascii=False),
                json.dumps(posteriors, ensure_ascii=False),
                time.time(),
            ),
        )
        con.commit()
        if cur.rowcount != 1:
            swallow(
                "bayesian_record_rowcount",
                RuntimeError(f"belief insert rowcount={cur.rowcount}"),
                hot=True,
            )
            return False
        return True
    except Exception as exc:
        swallow("bayesian_record", exc)
        return False
    finally:
        if con is not None:
            try:
                con.close()
            except Exception as close_exc:
                swallow("bayesian_record_close", close_exc, hot=True)


# ---------------------------------------------------------------------------
# Decision-1 likelihood elicitation (one batched, zero-output-token pass)
# ---------------------------------------------------------------------------

def _resolve_decide():
    patched_local = globals().get("decide")
    if patched_local is not None and patched_local is not _ORIGINAL_DECIDE:
        return patched_local
    patched_module = getattr(_decisions_module, "decide", None)
    if patched_module is not None and patched_module is not _ORIGINAL_DECIDE:
        return patched_module
    return patched_local or patched_module or _ORIGINAL_DECIDE


def _extract_probability(entry: Any) -> float | None:
    """Extract a probability, reading ``noul`` strictly before any fallback."""
    if isinstance(entry, bool):
        return 1.0 if entry else 0.0
    if isinstance(entry, (int, float)):
        return _finite_float(entry, 0.5)
    if isinstance(entry, Mapping):
        # noul FIRST: a low noul (e.g. 0.05) must never be overridden by a
        # high confidence (e.g. 0.99) sitting next to it.
        if entry.get("noul") is not None:
            return _finite_float(entry.get("noul"), 0.5)
        for key in ("probability", "prob", "p", "likelihood", "value", "score", "confidence", "answer"):
            val = entry.get(key)
            if val is None:
                continue
            if isinstance(val, bool):
                return 1.0 if val else 0.0
            if isinstance(val, (int, float)):
                return _finite_float(val, 0.5)
            try:
                return float(str(val))
            except (TypeError, ValueError) as exc:
                swallow("bayesian_decide_value", exc, hot=True)
                continue
        choice = entry.get("choice")
        if isinstance(choice, bool):
            return 1.0 if choice else 0.0
        if isinstance(choice, (int, float)):
            return _finite_float(choice, 0.5)
        if isinstance(choice, str) and choice.strip().lower() in ("yes", "true", "y"):
            return 1.0
        if isinstance(choice, str) and choice.strip().lower() in ("no", "false", "n"):
            return 0.0
    return None


def _call_decide(fn: Any, input_text: str, questions: dict[str, dict[str, Any]], paths: OmegaPaths | None) -> Any:
    accepts_paths = True
    try:
        params = inspect.signature(fn).parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        accepts_paths = ("paths" in params) or has_var_kw
    except (TypeError, ValueError) as exc:
        swallow("bayesian_decide_signature", exc, hot=True)
        accepts_paths = True
    if accepts_paths:
        try:
            return fn(input_text, questions, paths=paths)
        except TypeError as exc:
            swallow("bayesian_decide_typeerror", exc, hot=True)
            return fn(input_text, questions)
    return fn(input_text, questions)


def _batch_decision_likelihoods(
    needed: list[tuple[int, int, str]],
    evidence_labels: list[str],
    ids: list[str],
    labels: dict[str, str],
    topic: str,
    paths: OmegaPaths | None,
) -> dict[tuple[int, str], float]:
    """One batched Decision-1 pass over every (evidence, hypothesis) pair."""
    if not needed:
        return {}
    lines: list[str] = []
    if topic:
        lines.append(f"Topic: {topic}")
    lines.append("Hypotheses:")
    for i, hid in enumerate(ids):
        lines.append(f"- [H{i}] {hid}: {labels.get(hid, hid)}")
    lines.append("Evidence:")
    for j, text in enumerate(evidence_labels):
        lines.append(f"- [E{j}] {text}")
    lines.append("For each pair estimate P(evidence | hypothesis).")

    questions: dict[str, dict[str, Any]] = {}
    for j, i, hid in needed:
        key = f"e{j}_h{i}"
        questions[key] = {
            "type": "noul",
            "instructions": (
                f"If hypothesis [{hid}: {labels.get(hid, hid)}] were true, "
                f"how likely would we be to observe evidence [{evidence_labels[j]}]?"
            ),
        }

    fn = _resolve_decide()
    try:
        res = _call_decide(fn, "\n".join(lines), questions, paths)
    except Exception as exc:
        swallow("bayesian_decide_call", exc)
        return {}

    answers: Mapping[str, Any] = {}
    if isinstance(res, Mapping):
        raw = res.get("answers")
        if isinstance(raw, Mapping):
            answers = raw
        elif any(k in res for k in questions):
            answers = res
        elif res.get("ok") is False:
            swallow(
                "bayesian_decide_not_ok",
                RuntimeError(str(res.get("error") or "decide returned ok=False")[:200]),
                hot=True,
            )
            return {}

    out: dict[tuple[int, str], float] = {}
    for j, i, hid in needed:
        entry: Any = None
        for key in (
            f"e{j}_h{i}",
            f"e{j}_{hid}",
            f"q{j}_{i}",
            f"q{j}_h{i}",
            f"lik_e{j}_h{i}",
            f"e{j}_hypothesis{i}",
            f"e{j}_hyp{i}",
            f"evidence{j}_hypothesis{i}",
            hid,
            f"{j}_{i}",
        ):
            if key in answers:
                entry = answers.get(key)
                break
        prob = _extract_probability(entry)
        out[(j, hid)] = _clamp_cromwell(prob if prob is not None else 0.5)
    return out


# ---------------------------------------------------------------------------
# Core Bayesian update
# ---------------------------------------------------------------------------

def bayesian_update(
    hypotheses: list[dict[str, Any]],
    evidence_items: list[dict[str, Any] | str],
    *,
    use_decision1: bool = True,
    damping: float = 0.75,
    topic: str = "",
    paths: OmegaPaths | None = None,
    record: bool = False,
) -> dict[str, Any]:
    """Damped log-odds Bayesian update with an explicit ``H_other`` tail.

    Priors are normalized to sum to 1.0; ``H_other`` (raw prior 0.08) is
    appended when absent so beliefs never collapse onto a closed world.
    Explicit likelihoods are clamped to Cromwell's rule ``[0.02, 0.98]``.
    ``log_post[h] = log(prior[h]) + damping * sum_j log P(E_j | H)``,
    normalized with log-sum-exp.
    """
    t0 = time.perf_counter()
    p = paths or get_paths()
    ids, labels, priors, records = _normalize_hypotheses(hypotheses, append_other=True)
    if not ids:
        return {
            "ok": False,
            "error": "hypotheses must be a non-empty list",
            "priors": {},
            "posteriors": {},
            "entropy_before": 0.0,
            "entropy_after": 0.0,
            "bits_reduced": 0.0,
            "kl_bits": 0.0,
            "top_hypothesis": None,
            "bayes_factor_1v2": 1.0,
            "bayes_factor_top_vs_second": 1.0,
            "output_tokens": 0,
            "belief_id": "",
            "recorded": False,
            "ms": round((time.perf_counter() - t0) * 1000, 3),
        }

    damping_f = _finite_float(damping, 0.75)
    if damping_f < 0.0:
        damping_f = 0.0
    entropy_before = shannon_entropy(priors)

    # Tolerate a single bare evidence item.
    items = [evidence_items] if isinstance(evidence_items, (str, Mapping)) else list(evidence_items or [])
    evidence_labels = [_evidence_label(it) for it in items]

    # Likelihood matrix: explicit per-item, else pending Decision-1 / neutral.
    lik_matrix: list[dict[str, float | None]] = []
    needed: list[tuple[int, int, str]] = []
    for j, item in enumerate(items):
        explicit = _explicit_likelihoods(item)
        row: dict[str, float | None] = {}
        if explicit is not None:
            for hid in ids:
                if hid in explicit:
                    raw_val = explicit.get(hid)
                elif labels.get(hid, hid) in explicit:
                    raw_val = explicit.get(labels.get(hid, hid))
                else:
                    raw_val = 0.5
                row[hid] = _clamp_cromwell(_finite_float(raw_val, 0.5))
        else:
            for i, hid in enumerate(ids):
                row[hid] = None
                if use_decision1:
                    needed.append((j, i, hid))
        lik_matrix.append(row)

    # Contract: Decision-1 is only consulted when OMEGA_HOME is unset
    # (a set OMEGA_HOME marks an isolated/test home; stay offline there).
    if needed and use_decision1 and not os.environ.get("OMEGA_HOME"):
        try:
            decided = _batch_decision_likelihoods(
                needed, evidence_labels, ids, labels, topic or "", p
            )
        except Exception as exc:
            swallow("bayesian_decide_batch", exc)
            decided = {}
        for j, _i, hid in needed:
            lik_matrix[j][hid] = decided.get((j, hid), 0.5)

    for row in lik_matrix:
        for hid in ids:
            if row.get(hid) is None:
                row[hid] = 0.5

    log_post: dict[str, float] = {}
    for hid in ids:
        acc = math.log(max(priors.get(hid, _EPS), _EPS))
        lik_sum = 0.0
        for row in lik_matrix:
            lik = _clamp_cromwell(_finite_float(row.get(hid, 0.5), 0.5))
            lik_sum += math.log(lik)
        log_post[hid] = acc + damping_f * lik_sum

    lse = _log_sum_exp([log_post[hid] for hid in ids])
    posteriors: dict[str, float] = {}
    for hid in ids:
        posteriors[hid] = math.exp(log_post[hid] - lse) if lse != float("-inf") else priors.get(hid, 0.0)
    post_total = sum(posteriors.values())
    # pragma: no cover - log-sum-exp guarantees a positive total
    posteriors = {hid: posteriors[hid] / post_total for hid in ids} if post_total > 0.0 else dict(priors)

    entropy_after = shannon_entropy(posteriors)
    bits_reduced = entropy_before - entropy_after
    kl_bits = kl_divergence(posteriors, priors)

    ranked_ids = sorted(ids, key=lambda h: posteriors.get(h, 0.0), reverse=True)
    top_id = ranked_ids[0] if ranked_ids else None
    top_entry: dict[str, Any] = {}
    if top_id is not None:
        top_entry = {
            "id": top_id,
            "label": labels.get(top_id, top_id),
            "prior": priors.get(top_id, 0.0),
            "posterior": posteriors.get(top_id, 0.0),
            "probability": posteriors.get(top_id, 0.0),
        }
    top_hypothesis: Any = _IdStr(top_id, top_entry) if top_id is not None else None

    if len(ranked_ids) >= 2:
        first, second = ranked_ids[0], ranked_ids[1]
        bf_log = (
            math.log(max(posteriors.get(first, 0.0), _EPS))
            - math.log(max(posteriors.get(second, 0.0), _EPS))
            - math.log(max(priors.get(first, 0.0), _EPS))
            + math.log(max(priors.get(second, 0.0), _EPS))
        )
        bayes_factor = math.exp(_clamp(bf_log, -50.0, 50.0))
    else:
        bayes_factor = 1.0

    belief_id = ""
    recorded = False
    if record:
        belief_id = f"belief_{uuid.uuid4().hex}"
        recorded = _record_belief(p, belief_id, topic or "", records, posteriors)

    plain_likelihoods = [
        {hid: _finite_float(row.get(hid, 0.5), 0.5) for hid in ids} for row in lik_matrix
    ]
    return {
        "ok": True,
        "topic": topic or "",
        "priors": priors,
        "posteriors": posteriors,
        "hypotheses": records,
        "labels": labels,
        "likelihoods": plain_likelihoods,
        "evidence": evidence_labels,
        "entropy_before": entropy_before,
        "entropy_after": entropy_after,
        "bits_reduced": bits_reduced,
        "entropy_reduction": bits_reduced,
        "kl_bits": kl_bits,
        "top_hypothesis": top_hypothesis,
        "bayes_factor_1v2": bayes_factor,
        "bayes_factor_top_vs_second": bayes_factor,
        "bayes_factor": bayes_factor,
        "damping": damping_f,
        "output_tokens": 0,
        "belief_id": belief_id,
        "recorded": recorded,
        "ms": round((time.perf_counter() - t0) * 1000, 3),
    }


# ---------------------------------------------------------------------------
# Value of information
# ---------------------------------------------------------------------------

def expected_value_of_information(
    hypotheses: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    candidate_tests: list[dict[str, Any]],
) -> dict[str, Any]:
    """Exact binary-test VOI / EVPI ranking by value per minute."""
    t0 = time.perf_counter()
    ids, labels, priors, records = _normalize_hypotheses(hypotheses, append_other=False)

    action_rows: list[tuple[str, dict[str, float]]] = []
    raw_actions: list[Any] = []
    if isinstance(actions, Mapping):
        for aid, payoffs in actions.items():
            if isinstance(payoffs, Mapping):
                raw_actions.append({"id": str(aid), "payoffs": dict(payoffs)})
    elif isinstance(actions, (list, tuple)):
        raw_actions = list(actions)
    for idx, item in enumerate(raw_actions):
        if isinstance(item, Mapping):
            aid = str(item.get("id") or item.get("action") or item.get("name") or f"a{idx}")
            payoffs_raw = item.get("payoffs") or item.get("payoff") or {}
            if not isinstance(payoffs_raw, Mapping):
                payoffs_raw = {
                    k: v for k, v in item.items() if k in priors and isinstance(v, (int, float))
                }
            payoffs = {hid: _finite_float(payoffs_raw.get(hid, 0.0), 0.0) for hid in ids}
        else:
            swallow(
                "bayesian_action_type",
                TypeError(f"unsupported action item: {type(item).__name__}"),
                hot=True,
            )
            continue
        action_rows.append((aid, payoffs))

    def best_ev_under(post: Mapping[str, float]) -> float:
        if not action_rows:
            return 0.0
        return max(
            sum(_finite_float(post.get(hid, 0.0), 0.0) * pay.get(hid, 0.0) for hid in ids)
            for _aid, pay in action_rows
        )

    baseline_ev = best_ev_under(priors) if ids else 0.0
    if ids and action_rows:
        perfect_ev = sum(
            priors.get(hid, 0.0) * max(pay.get(hid, 0.0) for _aid, pay in action_rows)
            for hid in ids
        )
    else:
        perfect_ev = baseline_ev
    evpi = perfect_ev - baseline_ev

    ranked_tests: list[dict[str, Any]] = []
    raw_tests: list[Any] = list(candidate_tests) if isinstance(candidate_tests, (list, tuple)) else []
    for idx, test in enumerate(raw_tests):
        if not isinstance(test, Mapping):
            swallow(
                "bayesian_test_type",
                TypeError(f"unsupported candidate test: {type(test).__name__}"),
                hot=True,
            )
            continue
        tid = str(test.get("id") or test.get("test_id") or test.get("name") or f"t{idx}")
        label = str(test.get("label") or test.get("name") or tid)
        target = str(
            test.get("target_h")
            or test.get("target")
            or test.get("target_hypothesis")
            or test.get("hypothesis")
            or test.get("h_id")
            or (ids[0] if ids else "")
        )
        if target not in priors:
            for _hid, _label in labels.items():
                if _label == target:
                    target = _hid
                    break
        sens = _clamp(_finite_float(test.get("sensitivity", 0.5), 0.5), 0.0, 1.0)
        spec = _clamp(_finite_float(test.get("specificity", 0.5), 0.5), 0.0, 1.0)
        cost_raw: Any = 1.0
        for key in ("cost_mins", "cost_min", "cost_minutes", "cost", "minutes"):
            if test.get(key) is not None:
                cost_raw = test.get(key)
                break
        cost_mins = _finite_float(cost_raw, 1.0)

        lik_pos = {hid: (sens if hid == target else 1.0 - spec) for hid in ids}
        lik_neg = {hid: ((1.0 - sens) if hid == target else spec) for hid in ids}
        p_pos = sum(priors.get(hid, 0.0) * lik_pos[hid] for hid in ids)
        p_neg = sum(priors.get(hid, 0.0) * lik_neg[hid] for hid in ids)

        post_pos = {hid: priors.get(hid, 0.0) * lik_pos[hid] / p_pos for hid in ids} if p_pos > _EPS else dict(priors)
        post_neg = {hid: priors.get(hid, 0.0) * lik_neg[hid] / p_neg for hid in ids} if p_neg > _EPS else dict(priors)

        post_test_ev = p_pos * best_ev_under(post_pos) + p_neg * best_ev_under(post_neg)
        voi = post_test_ev - baseline_ev
        voi_per_min = voi / max(cost_mins, 0.1)
        ranked_tests.append({
            "id": tid,
            "test_id": tid,
            "label": label,
            "name": label,
            "target_h": target,
            "sensitivity": sens,
            "specificity": spec,
            "cost_mins": cost_mins,
            "cost_minutes": cost_mins,
            "voi": voi,
            "expected_voi": voi,
            "value_of_information": voi,
            "voi_per_min": voi_per_min,
            "voi_per_minute": voi_per_min,
            "post_test_ev": post_test_ev,
            "expected_post_test_ev": post_test_ev,
            "p_positive": p_pos,
            "prob_positive": p_pos,
            "p_negative": p_neg,
            "prob_negative": p_neg,
            "posterior_positive": post_pos,
            "posterior_negative": post_neg,
        })

    ranked_tests.sort(key=lambda e: (-e["voi_per_min"], -e["voi"], str(e["id"])))
    best_entry = ranked_tests[0] if ranked_tests else None
    best_test: Any = _IdStr(best_entry["id"], best_entry) if best_entry is not None else None

    return {
        "ok": bool(ids and action_rows),
        "priors": priors,
        "hypotheses": records,
        "baseline_ev": baseline_ev,
        "baseline_expected_value": baseline_ev,
        "evpi": evpi,
        "value_of_perfect_information": evpi,
        "best_test": best_test,
        "best_test_id": str(best_entry["id"]) if best_entry is not None else None,
        "ranked_tests": ranked_tests,
        "output_tokens": 0,
        "ms": round((time.perf_counter() - t0) * 1000, 3),
    }


# ---------------------------------------------------------------------------
# Minimax regret + ruin-floor veto + fractional Kelly
# ---------------------------------------------------------------------------

def _id_list(values: Any) -> list[str]:
    out: list[str] = []
    if isinstance(values, (list, tuple)):
        for idx, item in enumerate(values):
            if isinstance(item, Mapping):
                out.append(str(item.get("id") or item.get("name") or item.get("option") or f"o{idx}"))
            else:
                out.append(str(item))
    return out


def minimax_regret_and_kelly(
    options: list[str],
    states: list[str],
    state_probs: dict[str, float],
    payoff_matrix: dict[str, dict[str, float]],
    *,
    bankroll: float = 0.0,
    ruin_floor: float = 0.0,
    kelly_fraction: float = 0.25,
    payoff_mode: str = "amount",
) -> dict[str, Any]:
    """Savage minimax-regret table with hard ruin-floor veto and Kelly stakes."""
    t0 = time.perf_counter()
    opts = _id_list(options)
    sts = _id_list(states)

    probs: dict[str, float] = {}
    if isinstance(state_probs, Mapping):
        for st in sts:
            probs[st] = max(_finite_float(state_probs.get(st, 0.0), 0.0), 0.0)
    elif isinstance(state_probs, (list, tuple)):
        for i, st in enumerate(sts):
            probs[st] = max(_finite_float(state_probs[i], 0.0), 0.0) if i < len(state_probs) else 0.0
    else:
        probs = {st: 0.0 for st in sts}
    prob_total = sum(probs.values())
    if prob_total > 0.0:
        probs = {st: probs.get(st, 0.0) / prob_total for st in sts}
    elif sts:
        probs = {st: 1.0 / len(sts) for st in sts}

    payoffs: dict[str, dict[str, float]] = {opt: {st: 0.0 for st in sts} for opt in opts}
    if isinstance(payoff_matrix, Mapping):
        for opt in opts:
            row = payoff_matrix.get(opt)
            if isinstance(row, Mapping):
                for st in sts:
                    payoffs[opt][st] = _finite_float(row.get(st, 0.0), 0.0)
            elif isinstance(row, (list, tuple)):
                for si, st in enumerate(sts):
                    payoffs[opt][st] = _finite_float(row[si], 0.0) if si < len(row) else 0.0
    elif isinstance(payoff_matrix, (list, tuple)):
        for oi, opt in enumerate(opts):
            if oi >= len(payoff_matrix):
                break
            row = payoff_matrix[oi]
            if isinstance(row, Mapping):
                for st in sts:
                    payoffs[opt][st] = _finite_float(row.get(st, 0.0), 0.0)
            elif isinstance(row, (list, tuple)):
                for si, st in enumerate(sts):
                    payoffs[opt][st] = _finite_float(row[si], 0.0) if si < len(row) else 0.0

    best_by_state = {
        st: max((payoffs[opt][st] for opt in opts), default=0.0) for st in sts
    }
    bankroll_f = _finite_float(bankroll, 0.0)
    ruin_f = _finite_float(ruin_floor, 0.0)
    kelly_multiplier = _clamp(_finite_float(kelly_fraction, 0.25), 0.0, 1.0)

    table: list[dict[str, Any]] = []
    regret_matrix: dict[str, dict[str, float]] = {}
    ev_by_option: dict[str, float] = {}
    for opt in opts:
        ev = sum(probs.get(st, 0.0) * payoffs[opt][st] for st in sts)
        regret = {st: best_by_state.get(st, 0.0) - payoffs[opt][st] for st in sts}
        max_regret = max(regret.values(), default=0.0)
        worst_case = min((payoffs[opt][st] for st in sts), default=0.0)
        worst_state = min(sts, key=lambda st: payoffs[opt][st]) if sts else None

        worst_capital = bankroll_f * (1.0 + worst_case) if payoff_mode == "multiplier" else bankroll_f + worst_case
        vetoed = bool(
            bankroll_f > 0.0 and ruin_f > 0.0 and (bankroll_f < ruin_f or worst_capital < ruin_f)
        )
        veto_reason = "RUIN_FLOOR_BREACH" if vetoed else ""

        # Fractional Kelly from binary win/loss mass: b = avg-win / avg-loss.
        pos_mass = sum(probs.get(st, 0.0) for st in sts if payoffs[opt][st] > 0.0)
        neg_mass = sum(probs.get(st, 0.0) for st in sts if payoffs[opt][st] < 0.0)
        kelly_full = 0.0
        if pos_mass > 0.0 and neg_mass > 0.0:
            avg_win = (
                sum(probs.get(st, 0.0) * payoffs[opt][st] for st in sts if payoffs[opt][st] > 0.0)
                / pos_mass
            )
            avg_loss = (
                sum(probs.get(st, 0.0) * (-payoffs[opt][st]) for st in sts if payoffs[opt][st] < 0.0)
                / neg_mass
            )
            if avg_loss > 0.0 and avg_win > 0.0:
                odds_b = avg_win / avg_loss
                kelly_full = _clamp((odds_b * pos_mass - neg_mass) / odds_b, 0.0, 1.0)
        kelly_frac_used = _clamp(kelly_full * kelly_multiplier, 0.0, 1.0)
        if vetoed or bankroll_f <= 0.0:
            kelly_stake = 0.0
        else:
            raw_stake = bankroll_f * kelly_frac_used
            kelly_stake = min(raw_stake, max(0.0, bankroll_f - ruin_f)) if ruin_f > 0.0 else raw_stake

        entry: dict[str, Any] = {
            "id": opt,
            "option": opt,
            "option_id": opt,
            "ev": ev,
            "expected_value": ev,
            "regret": regret,
            "regrets": regret,
            "max_regret": max_regret,
            "worst_case_payoff": worst_case,
            "worst_case": worst_case,
            "worst_case_state": worst_state,
            "payoffs": dict(payoffs[opt]),
            "vetoed": vetoed,
            "veto_reason": veto_reason,
            "veto": veto_reason,
            "kelly_full_fraction": kelly_full,
            "kelly_fraction": kelly_frac_used,
            "kelly_stake_fraction": kelly_frac_used,
            "stake_fraction": kelly_frac_used,
            "kelly_multiplier": kelly_multiplier,
            "kelly_stake": kelly_stake,
            "stake": kelly_stake,
            "win_prob": pos_mass,
            "loss_prob": neg_mass,
        }
        table.append(entry)
        regret_matrix[opt] = regret
        ev_by_option[opt] = ev

    live = [entry for entry in table if not entry["vetoed"]]
    vetoed_entries = [entry for entry in table if entry["vetoed"]]

    ev_winner_entry = max(live, key=lambda e: e["ev"]) if live else None
    regret_sorted = sorted(
        live,
        key=lambda e: (e["max_regret"], -e["ev"], opts.index(str(e["option"]))),
    )
    minimax_entry = regret_sorted[0] if regret_sorted else None

    def _winner(entry: dict[str, Any] | None) -> Any:
        if entry is None:
            return None
        return _IdStr(str(entry["option"]), entry)

    return {
        "ok": bool(opts and sts),
        "ev_winner": _winner(ev_winner_entry),
        "minimax_regret_winner": _winner(minimax_entry),
        "minimax_winner": _winner(minimax_entry),
        "vetoed_options": [
            _IdStr(str(e["option"]), e) for e in vetoed_entries
        ],
        "table": table,
        "regret_matrix": regret_matrix,
        "ev": ev_by_option,
        "state_probs": probs,
        "bankroll": bankroll_f,
        "ruin_floor": ruin_f,
        "kelly_fraction": kelly_multiplier,
        "kelly_multiplier": kelly_multiplier,
        "output_tokens": 0,
        "ms": round((time.perf_counter() - t0) * 1000, 3),
    }


# ---------------------------------------------------------------------------
# Brier-score resolution & calibration summary
# ---------------------------------------------------------------------------

def resolve_belief(
    belief_id: str,
    outcome_h_id: str, *,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Resolve a recorded belief; exact multi-class Brier score."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    con: sqlite3.Connection | None = None
    try:
        con = _connect_beliefs(p)
        row = con.execute(
            "SELECT posteriors_json FROM beliefs WHERE belief_id = ?", (belief_id,)
        ).fetchone()
        if row is None:
            return {
                "ok": False,
                "error": "belief_not_found",
                "belief_id": belief_id,
                "outcome": outcome_h_id,
                "brier_score": None,
                "ms": round((time.perf_counter() - t0) * 1000, 3),
            }
        try:
            posteriors = json.loads(row[0] or "{}")
        except (TypeError, ValueError) as exc:
            swallow("bayesian_resolve_json", exc)
            posteriors = {}
        if not isinstance(posteriors, Mapping):
            swallow(
                "bayesian_resolve_posteriors_type",
                TypeError(f"posteriors is {type(posteriors).__name__}, not a mapping"),
                hot=True,
            )
            posteriors = {}

        keys = list(dict.fromkeys([*posteriors.keys(), outcome_h_id]))
        brier = 0.0
        for key in keys:
            prob = _finite_float(posteriors.get(key, 0.0), 0.0)
            y = 1.0 if key == outcome_h_id else 0.0
            brier += (prob - y) ** 2

        now = time.time()
        cur = con.execute(
            "UPDATE beliefs SET outcome = ?, brier_score = ?, resolved_at = ?"
            " WHERE belief_id = ?",
            (outcome_h_id, brier, now, belief_id),
        )
        con.commit()
        if cur.rowcount != 1:
            swallow(
                "bayesian_resolve_rowcount",
                RuntimeError(f"belief update rowcount={cur.rowcount}"),
                hot=True,
            )
            return {
                "ok": False,
                "error": "belief_update_failed",
                "belief_id": belief_id,
                "outcome": outcome_h_id,
                "brier_score": brier,
                "ms": round((time.perf_counter() - t0) * 1000, 3),
            }
        return {
            "ok": True,
            "belief_id": belief_id,
            "outcome": outcome_h_id,
            "outcome_h_id": outcome_h_id,
            "brier_score": brier,
            "posteriors": dict(posteriors),
            "resolved_at": now,
            "ms": round((time.perf_counter() - t0) * 1000, 3),
        }
    except Exception as exc:
        swallow("bayesian_resolve", exc)
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}"[:300],
            "belief_id": belief_id,
            "outcome": outcome_h_id,
            "brier_score": None,
            "ms": round((time.perf_counter() - t0) * 1000, 3),
        }
    finally:
        if con is not None:
            try:
                con.close()
            except Exception as close_exc:
                swallow("bayesian_resolve_close", close_exc, hot=True)


def calibration_summary(*, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Resolved count and mean Brier score over the belief ledger."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    con: sqlite3.Connection | None = None
    try:
        con = _connect_beliefs(p)
        row = con.execute(
            "SELECT COUNT(*), COUNT(brier_score), AVG(brier_score) FROM beliefs"
        ).fetchone()
        total = int(row[0] or 0) if row else 0
        resolved = int(row[1] or 0) if row else 0
        mean_brier = float(row[2]) if row and row[2] is not None else 0.0
        return {
            "ok": True,
            "resolved_count": resolved,
            "mean_brier_score": mean_brier,
            "mean_brier": mean_brier,
            "total_count": total,
            "unresolved_count": total - resolved,
            "ms": round((time.perf_counter() - t0) * 1000, 3),
        }
    except Exception as exc:
        swallow("bayesian_calibration", exc)
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}"[:300],
            "resolved_count": 0,
            "mean_brier_score": 0.0,
            "mean_brier": 0.0,
            "total_count": 0,
            "unresolved_count": 0,
            "ms": round((time.perf_counter() - t0) * 1000, 3),
        }
    finally:
        if con is not None:
            try:
                con.close()
            except Exception as close_exc:
                swallow("bayesian_calibration_close", close_exc, hot=True)


# Alias used by CLI dispatchers that look up a calibration *report*.
calibration_report = calibration_summary
