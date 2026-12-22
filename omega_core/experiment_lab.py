"""OMEGA Experimental Intelligence Lab & Durable SIGKILL-Resumable Lifecycle ($0 pure stdlib).

Implements Phase II Iteration 7 + Iteration 11 requirements from OMEGA_APEX_PHASE2_PLAN.md:
1. Durable SQLite WAL + atomic JSON-receipt experiment state under
   ``OMEGA_HOME/state/experiments/`` (via ``get_paths().state_dir``, never ``/tmp``):
   - ``prepare(...)``: atomically writes experiment metadata and a deterministic
     randomized interleaved trial schedule.
   - ``status(experiment_id)``: returns exact progress, completed/pending trials,
     source receipts, per-arm variance stats, and mid-flight interruption detection.
   - ``resume(experiment_id, runner_map)``: resumes from the exact next uncompleted
     trial with zero duplicate trial commits (idempotent per ``trial_index``).
   - ``record_trial(...)``: idempotent transactional trial commit + receipt sync.
   - ``record_source_receipt(...)``: cryptographic SHA-256 + byte count + UTC timestamp
     + source_family provenance receipt.
   - ``complete_or_reject(...)``: statistical verification, negative-control
     contamination gate, stall detection, belief update, and final verdict.
2. Scientific Experiment Engine (``run_discriminating_experiment``):
   - Ranks competing mechanisms by ``cost_of_information``
     (``expected_info_gain / max(cost_ms, 1.0)``) and tests the cheapest
     discriminating experiment first.
   - Runs repeated measurements (default ``n_trials >= 5``) in seeded randomized
     block order interleaving baseline, candidate, and negative control.
   - Computes median, mean, std, p95, Welch's t-statistic & exact two-sided p-value,
     seeded bootstrap 95% confidence interval (``bootstrap_ci``), and Cohen's d.
     Returns ``"insufficient_samples"`` when ``n < 3`` (never invents false precision).
   - Runs negative-control contamination checks, ablation, and sensitivity analysis.
   - Enforces explicit rejection criteria and returns ``"RETAIN"``, ``"REJECT"``,
     ``"INVESTIGATE"``, or ``"PIVOT_REQUIRED"`` (auto-triggered when stalled across
     ``>= 2`` consecutive non-improving rounds).
   - Updates a persistent Bayesian belief ledger (``update_beliefs``) with
     provenance and resource tracking (``wall_ms``, ``peak_kb``).
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import os
import random
import resource
import sqlite3
import statistics
import time
import tracemalloc
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omega_core import OmegaPaths, ensure_dirs, get_paths
from omega_core.belief_calibrator import capped_belief_update
from omega_core.db import open_sqlite
from omega_core.errors import swallow

__all__ = [
    "VERDICTS",
    "DEFAULT_REJECTION_CRITERIA",
    "experiments_dir",
    "prepare",
    "status",
    "record_trial",
    "record_source_receipt",
    "resume",
    "complete_or_reject",
    "cost_of_information",
    "bootstrap_ci",
    "bootstrap_diff_ci",
    "summarize_samples",
    "compare_arms",
    "check_negative_control",
    "run_ablation",
    "run_sensitivity_analysis",
    "update_beliefs",
    "get_belief",
    "list_beliefs",
    "run_discriminating_experiment",
]

VERDICTS: tuple[str, ...] = ("RETAIN", "REJECT", "INVESTIGATE", "PIVOT_REQUIRED")

DEFAULT_REJECTION_CRITERIA: dict[str, Any] = {
    "min_lift": 0.05,
    "min_relative_lift": 0.0,
    "min_effect_size": 0.30,
    "max_p_value": 0.05,
    "max_negative_control_lift": 0.05,
    "require_negative_control": False,
    "require_ci_excludes_zero": True,
    "reject_on_budget_exceeded": False,
    "max_sensitivity_flip_rate": 0.50,
}

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS experiments (
    experiment_id TEXT PRIMARY KEY,
    hypothesis TEXT NOT NULL,
    hypothesis_key TEXT NOT NULL,
    competing_mechanisms_json TEXT NOT NULL,
    baseline_fn_name TEXT NOT NULL,
    negative_control_fn_name TEXT NOT NULL DEFAULT '',
    rejection_criteria_json TEXT NOT NULL,
    budget_ms REAL NOT NULL,
    seed INTEGER NOT NULL,
    n_trials INTEGER NOT NULL,
    higher_is_better INTEGER NOT NULL DEFAULT 1,
    trial_plan_json TEXT NOT NULL,
    state TEXT NOT NULL,
    verdict TEXT DEFAULT NULL,
    resume_count INTEGER NOT NULL DEFAULT 0,
    interrupted_detected INTEGER NOT NULL DEFAULT 0,
    wall_ms REAL NOT NULL DEFAULT 0.0,
    peak_kb REAL NOT NULL DEFAULT 0.0,
    summary_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS trials (
    experiment_id TEXT NOT NULL,
    trial_index INTEGER NOT NULL,
    round_index INTEGER NOT NULL DEFAULT 0,
    arm TEXT NOT NULL,
    arm_role TEXT NOT NULL,
    fn_name TEXT NOT NULL DEFAULT '',
    metric_value REAL NOT NULL,
    wall_ms REAL NOT NULL DEFAULT 0.0,
    peak_kb REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'ok',
    error TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    recorded_at REAL NOT NULL,
    PRIMARY KEY (experiment_id, trial_index)
);

CREATE INDEX IF NOT EXISTS idx_trials_exp_arm ON trials(experiment_id, arm);

CREATE TABLE IF NOT EXISTS source_receipts (
    receipt_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    url_or_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    byte_count INTEGER NOT NULL,
    method TEXT NOT NULL,
    source_family TEXT NOT NULL,
    recorded_at REAL NOT NULL,
    iso_timestamp TEXT NOT NULL,
    UNIQUE (experiment_id, url_or_path, sha256)
);

CREATE INDEX IF NOT EXISTS idx_receipts_exp ON source_receipts(experiment_id);

CREATE TABLE IF NOT EXISTS belief_ledger (
    belief_id TEXT PRIMARY KEY,
    hypothesis_key TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    experiment_id TEXT NOT NULL,
    prior_prob REAL NOT NULL,
    posterior_prob REAL NOT NULL,
    likelihood_ratio REAL NOT NULL,
    source_reliability REAL NOT NULL,
    verdict TEXT NOT NULL,
    improved INTEGER NOT NULL,
    round_number INTEGER NOT NULL,
    consecutive_non_improving INTEGER NOT NULL,
    pivot_required INTEGER NOT NULL DEFAULT 0,
    pivot_recommendation TEXT NOT NULL DEFAULT '',
    evidence_sha256s_json TEXT NOT NULL DEFAULT '[]',
    wall_ms REAL NOT NULL DEFAULT 0.0,
    peak_kb REAL NOT NULL DEFAULT 0.0,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_belief_key ON belief_ledger(hypothesis_key, round_number);
"""


# ---------------------------------------------------------------------------
# Path, JSON, SQLite & Resource Helpers
# ---------------------------------------------------------------------------


def _resolve_paths(paths: OmegaPaths | None = None, omega_home: str | None = None) -> OmegaPaths:
    if paths is not None:
        return paths
    if omega_home is not None:
        os.makedirs(os.path.abspath(os.path.expanduser(omega_home)), exist_ok=True)
        return get_paths(omega_home=omega_home)
    return get_paths()


def experiments_dir(paths: OmegaPaths | None = None, omega_home: str | None = None) -> Path:
    """Return ``<state_dir>/experiments`` directory, creating it if needed."""
    p = _resolve_paths(paths=paths, omega_home=omega_home)
    ensure_dirs(p)
    exp_dir = Path(p.state_dir) / "experiments"
    exp_dir.mkdir(parents=True, exist_ok=True)
    return exp_dir


def _db_path(paths: OmegaPaths | None = None, omega_home: str | None = None) -> Path:
    return experiments_dir(paths=paths, omega_home=omega_home) / "experiments.db"


def _safe_slug(name: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in ("-", "_", ".")) else "_" for ch in str(name).strip())
    cleaned = cleaned.strip("._") or "experiment"
    if cleaned != str(name).strip() or len(cleaned) > 80:
        digest = hashlib.sha256(str(name).encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned[:70]}_{digest}"
    return cleaned


def _receipt_path(experiment_id: str, paths: OmegaPaths | None = None, omega_home: str | None = None) -> Path:
    return experiments_dir(paths=paths, omega_home=omega_home) / f"{_safe_slug(experiment_id)}.receipt.json"


def _sanitize_for_json(obj: Any) -> Any:
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): _sanitize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_for_json(v) for v in obj]
    return obj


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    payload = json.dumps(_sanitize_for_json(data), ensure_ascii=False, indent=2, sort_keys=True)
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA_SQL)


def _open_db(
    paths: OmegaPaths | None = None,
    omega_home: str | None = None,
    *,
    read_only: bool = False,
):
    dbp = _db_path(paths=paths, omega_home=omega_home)
    if read_only and not dbp.exists():
        raise FileNotFoundError(str(dbp))
    return open_sqlite(dbp, read_only=read_only, wal=True, row_factory=sqlite3.Row)


def _utc_iso(ts: float | None = None) -> str:
    t = time.time() if ts is None else float(ts)
    return datetime.fromtimestamp(t, tz=UTC).isoformat()


def _hypothesis_key_for(hypothesis: str, explicit_key: str | None = None) -> str:
    if explicit_key and str(explicit_key).strip():
        return str(explicit_key).strip()
    norm = " ".join(str(hypothesis or "").lower().split())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _rss_kb() -> float:
    try:
        return float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except Exception as exc:
        swallow("experiment_lab_rusage", exc, hot=True)
        return 0.0


def _invoke_callable(fn: Callable[..., Any], *, trial_index: int = 0, seed: int = 42, arm: str = "", params: Any = None, inputs: Any = None) -> Any:
    """Invoke a runner function with only the parameters it accepts."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn()

    avail: dict[str, Any] = {
        "trial_index": trial_index,
        "seed": seed,
        "arm": arm,
        "params": params,
        "inputs": inputs,
    }
    bound_kwargs: dict[str, Any] = {}
    positional_params: list[inspect.Parameter] = []
    accepts_var_kw = False

    for pname, param in sig.parameters.items():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            accepts_var_kw = True
        elif param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            if pname in avail:
                bound_kwargs[pname] = avail[pname]
            elif param.default is inspect.Parameter.empty:
                positional_params.append(param)
        elif param.kind == inspect.Parameter.KEYWORD_ONLY and pname in avail:
            bound_kwargs[pname] = avail[pname]

    if accepts_var_kw and not bound_kwargs and not positional_params:
        return fn(trial_index=trial_index, seed=seed, arm=arm, params=params, inputs=inputs)
    if positional_params and len(positional_params) == 1 and not bound_kwargs:
        arg = inputs if inputs is not None else (params if params is not None else trial_index)
        return fn(arg)
    return fn(**bound_kwargs)


def _extract_metric_result(raw: Any) -> tuple[float, float | None, float | None, dict[str, Any]]:
    """Extract (metric_value, wall_ms_override, peak_kb_override, metadata) from callable output."""
    if isinstance(raw, Mapping):
        val = None
        for key in ("metric", "metric_value", "value", "score", "result", "latency_ms"):
            if key in raw and raw[key] is not None:
                val = float(raw[key])
                break
        if val is None:
            raise ValueError(f"Runner returned mapping without numeric metric field: {list(raw.keys())}")
        wall_ms = float(raw["wall_ms"]) if raw.get("wall_ms") is not None else None
        peak_kb = float(raw["peak_kb"]) if raw.get("peak_kb") is not None else None
        meta = dict(raw.get("metadata") or {})
        for extra_k in ("notes", "status"):
            if extra_k in raw and extra_k not in meta:
                meta[extra_k] = raw[extra_k]
        return val, wall_ms, peak_kb, meta
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        fval = float(raw)
        if not math.isfinite(fval):
            raise ValueError(f"Non-finite metric value: {raw!r}")
        return fval, None, None, {}
    raise TypeError(f"Runner must return float/int or dict with metric, got {type(raw).__name__}")


# ---------------------------------------------------------------------------
# Pure-Stdlib Statistical Engine (No False Precision)
# ---------------------------------------------------------------------------


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for incomplete beta function (Numerical Recipes §6.4)."""
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-30
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _reg_inc_beta(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function I_x(a, b) in [0, 1]."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return max(0.0, min(1.0, bt * _betacf(a, b, x) / a))
    return max(0.0, min(1.0, 1.0 - bt * _betacf(b, a, 1.0 - x) / b))


def _student_t_two_sided_p(t_stat: float, df: float) -> float:
    if not math.isfinite(t_stat) or not math.isfinite(df) or df <= 0.0:
        return 1.0
    if t_stat == 0.0:
        return 1.0
    x = df / (df + t_stat * t_stat)
    return max(0.0, min(1.0, _reg_inc_beta(0.5 * df, 0.5, x)))


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 0:
        raise ValueError("Cannot compute percentile of empty sequence")
    if n == 1:
        return float(sorted_vals[0])
    pos = max(0.0, min(1.0, q)) * (n - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def bootstrap_ci(
    samples: Sequence[float],
    *,
    stat: str = "mean",
    n_boot: int = 1000,
    ci: float = 0.95,
    seed: int = 42,
) -> dict[str, Any]:
    """Deterministic seeded bootstrap confidence interval (returns insufficient_samples if n < 3)."""
    clean = [float(x) for x in samples if math.isfinite(float(x))]
    n = len(clean)
    if n < 3:
        return {
            "ok": False,
            "status": "insufficient_samples",
            "n": n,
            "stat": stat,
            "estimate": statistics.mean(clean) if clean else None,
            "lower": None,
            "upper": None,
            "ci_level": ci,
        }

    fn = statistics.median if stat == "median" else statistics.mean
    point = float(fn(clean))
    rng = random.Random(seed)
    boots: list[float] = []
    iters = max(100, int(n_boot))
    for _ in range(iters):
        draw = rng.choices(clean, k=n)
        boots.append(float(fn(draw)))
    boots.sort()
    alpha = max(1e-6, min(0.5, 1.0 - float(ci)))
    lo = _percentile(boots, alpha / 2.0)
    hi = _percentile(boots, 1.0 - alpha / 2.0)
    return {
        "ok": True,
        "status": "ok",
        "n": n,
        "stat": stat,
        "estimate": round(point, 6),
        "lower": round(lo, 6),
        "upper": round(hi, 6),
        "ci_level": float(ci),
        "n_boot": iters,
    }


def bootstrap_diff_ci(
    treatment: Sequence[float],
    baseline: Sequence[float],
    *,
    higher_is_better: bool = True,
    stat: str = "mean",
    n_boot: int = 1000,
    ci: float = 0.95,
    seed: int = 42,
) -> dict[str, Any]:
    """Seeded bootstrap CI on signed improvement (treatment - baseline, negated if lower is better)."""
    t_clean = [float(x) for x in treatment if math.isfinite(float(x))]
    b_clean = [float(x) for x in baseline if math.isfinite(float(x))]
    if len(t_clean) < 3 or len(b_clean) < 3:
        return {
            "ok": False,
            "status": "insufficient_samples",
            "n_treatment": len(t_clean),
            "n_baseline": len(b_clean),
            "estimate": None,
            "lower": None,
            "upper": None,
            "excludes_zero_positive": False,
            "ci_level": float(ci),
        }

    sign = 1.0 if higher_is_better else -1.0
    fn = statistics.median if stat == "median" else statistics.mean
    point = sign * (float(fn(t_clean)) - float(fn(b_clean)))
    rng = random.Random(seed)
    nt, nb = len(t_clean), len(b_clean)
    iters = max(100, int(n_boot))
    diffs: list[float] = []
    for _ in range(iters):
        dt = rng.choices(t_clean, k=nt)
        db = rng.choices(b_clean, k=nb)
        diffs.append(sign * (float(fn(dt)) - float(fn(db))))
    diffs.sort()
    alpha = max(1e-6, min(0.5, 1.0 - float(ci)))
    lo = _percentile(diffs, alpha / 2.0)
    hi = _percentile(diffs, 1.0 - alpha / 2.0)
    return {
        "ok": True,
        "status": "ok",
        "n_treatment": nt,
        "n_baseline": nb,
        "stat": stat,
        "estimate": round(point, 6),
        "lower": round(lo, 6),
        "upper": round(hi, 6),
        "excludes_zero_positive": lo > 0.0,
        "excludes_zero": (lo > 0.0) or (hi < 0.0),
        "ci_level": float(ci),
        "n_boot": iters,
    }


def summarize_samples(
    samples: Sequence[float],
    *,
    seed: int = 42,
    n_boot: int = 1000,
) -> dict[str, Any]:
    """Compute median, mean, std, p95, and bootstrap 95% CI; never invents precision for n < 3."""
    clean = [float(x) for x in samples if math.isfinite(float(x))]
    n = len(clean)
    if n == 0:
        return {
            "status": "insufficient_samples",
            "sufficient": False,
            "n": 0,
            "median": None,
            "mean": None,
            "std": None,
            "p95": None,
            "bootstrap_ci": None,
        }
    med = float(statistics.median(clean))
    avg = float(statistics.mean(clean))
    if n < 3:
        return {
            "status": "insufficient_samples",
            "sufficient": False,
            "n": n,
            "median": round(med, 6),
            "mean": round(avg, 6),
            "std": None,
            "p95": None,
            "bootstrap_ci": {"status": "insufficient_samples", "n": n, "lower": None, "upper": None},
        }
    sorted_vals = sorted(clean)
    sd = float(statistics.stdev(clean))
    p95 = _percentile(sorted_vals, 0.95)
    bci = bootstrap_ci(clean, stat="mean", n_boot=n_boot, ci=0.95, seed=seed)
    return {
        "status": "ok",
        "sufficient": True,
        "n": n,
        "median": round(med, 6),
        "mean": round(avg, 6),
        "std": round(sd, 6),
        "p95": round(p95, 6),
        "min": round(sorted_vals[0], 6),
        "max": round(sorted_vals[-1], 6),
        "bootstrap_ci": bci,
    }


def compare_arms(
    treatment: Sequence[float],
    baseline: Sequence[float],
    *,
    higher_is_better: bool = True,
    seed: int = 42,
    n_boot: int = 1000,
) -> dict[str, Any]:
    """Compare treatment vs baseline with Welch's t-test, p-value, Cohen's d, and bootstrap diff CI."""
    t_clean = [float(x) for x in treatment if math.isfinite(float(x))]
    b_clean = [float(x) for x in baseline if math.isfinite(float(x))]
    nt, nb = len(t_clean), len(b_clean)
    if nt < 3 or nb < 3:
        return {
            "status": "insufficient_samples",
            "sufficient": False,
            "n_treatment": nt,
            "n_baseline": nb,
            "signed_lift": None,
            "relative_lift": None,
            "welch_t": None,
            "welch_df": None,
            "p_value": None,
            "cohens_d": None,
            "bootstrap_diff_ci": {"status": "insufficient_samples", "lower": None, "upper": None},
        }

    sign = 1.0 if higher_is_better else -1.0
    t_mean = float(statistics.mean(t_clean))
    b_mean = float(statistics.mean(b_clean))
    t_med = float(statistics.median(t_clean))
    b_med = float(statistics.median(b_clean))
    t_var = float(statistics.variance(t_clean))
    b_var = float(statistics.variance(b_clean))

    raw_diff = t_mean - b_mean
    signed_lift = sign * raw_diff
    denom = abs(b_mean)
    relative_lift = (signed_lift / denom) if denom > 1e-12 else (0.0 if abs(signed_lift) <= 1e-12 else sign * 1.0)

    pooled_num = (nt - 1) * t_var + (nb - 1) * b_var
    pooled_den = nt + nb - 2
    pooled_sd = math.sqrt(pooled_num / pooled_den) if pooled_den > 0 else 0.0

    se_sq = (t_var / nt) + (b_var / nb)
    zero_variance = False
    if se_sq <= 1e-24:
        zero_variance = True
        if abs(signed_lift) <= 1e-12:
            welch_t = 0.0
            welch_df = float(nt + nb - 2)
            p_value = 1.0
            cohens_d = 0.0
        else:
            welch_t = math.copysign(1e6, signed_lift)
            welch_df = float(nt + nb - 2)
            p_value = 0.0
            cohens_d = math.copysign(10.0, signed_lift)
    else:
        se = math.sqrt(se_sq)
        welch_t = signed_lift / se
        df_den = ((t_var / nt) ** 2) / (nt - 1) + ((b_var / nb) ** 2) / (nb - 1)
        welch_df = (se_sq * se_sq) / df_den if df_den > 1e-24 else float(nt + nb - 2)
        p_value = _student_t_two_sided_p(welch_t, welch_df)
        cohens_d = (signed_lift / pooled_sd) if pooled_sd > 1e-12 else math.copysign(10.0, signed_lift)

    diff_ci = bootstrap_diff_ci(
        t_clean,
        b_clean,
        higher_is_better=higher_is_better,
        stat="mean",
        n_boot=n_boot,
        ci=0.95,
        seed=seed,
    )

    return {
        "status": "ok",
        "sufficient": True,
        "n_treatment": nt,
        "n_baseline": nb,
        "higher_is_better": higher_is_better,
        "treatment_mean": round(t_mean, 6),
        "baseline_mean": round(b_mean, 6),
        "treatment_median": round(t_med, 6),
        "baseline_median": round(b_med, 6),
        "signed_lift": round(signed_lift, 6),
        "median_signed_lift": round(sign * (t_med - b_med), 6),
        "relative_lift": round(relative_lift, 6),
        "welch_t": round(welch_t, 6),
        "welch_df": round(welch_df, 4),
        "p_value": round(p_value, 6),
        "cohens_d": round(cohens_d, 6),
        "zero_variance": zero_variance,
        "bootstrap_diff_ci": diff_ci,
    }


def check_negative_control(
    baseline_samples: Sequence[float],
    negative_control_samples: Sequence[float],
    *,
    higher_is_better: bool = True,
    max_spurious_lift: float = 0.05,
    alpha: float = 0.05,
    min_effect_size: float = 0.30,
    seed: int = 42,
) -> dict[str, Any]:
    """Flag contamination if negative control exhibits significant spurious lift over baseline."""
    if not negative_control_samples:
        return {
            "status": "not_run",
            "conclusive": False,
            "contaminated": False,
            "reason": "no_negative_control_samples",
        }
    comp = compare_arms(
        negative_control_samples,
        baseline_samples,
        higher_is_better=higher_is_better,
        seed=seed,
    )
    if comp["status"] != "ok":
        return {
            "status": "insufficient_samples",
            "conclusive": False,
            "contaminated": False,
            "comparison": comp,
            "reason": "insufficient_samples",
        }

    lift = float(comp["signed_lift"])
    p_val = float(comp["p_value"])
    d_val = float(comp["cohens_d"])
    ci_pos = bool((comp.get("bootstrap_diff_ci") or {}).get("excludes_zero_positive"))

    spurious_lift = lift > float(max_spurious_lift)
    statistically_significant = (p_val <= float(alpha)) or (ci_pos and d_val >= float(min_effect_size))
    contaminated = bool(spurious_lift and statistically_significant)
    return {
        "status": "contaminated" if contaminated else "clean",
        "conclusive": True,
        "contaminated": contaminated,
        "spurious_lift": round(lift, 6),
        "p_value": round(p_val, 6),
        "cohens_d": round(d_val, 6),
        "max_spurious_lift": float(max_spurious_lift),
        "comparison": comp,
        "reason": "negative_control_spurious_lift" if contaminated else "negative_control_clean",
    }


# ---------------------------------------------------------------------------
# Cost-of-Information, Ablation & Sensitivity Analysis
# ---------------------------------------------------------------------------


def _normalize_mechanism_spec(item: Any, idx: int = 0) -> dict[str, Any]:
    if isinstance(item, str):
        return {
            "name": item,
            "fn_name": item,
            "expected_info_gain": 0.5,
            "cost_ms": 10.0,
            "params": {},
        }
    if isinstance(item, tuple) and len(item) == 2 and callable(item[1]):
        name = str(item[0])
        return {
            "name": name,
            "fn_name": name,
            "fn": item[1],
            "expected_info_gain": 0.5,
            "cost_ms": 10.0,
            "params": {},
        }
    if isinstance(item, Mapping):
        fn = item.get("fn")
        fn_name = str(item.get("fn_name") or item.get("name") or getattr(fn, "__name__", f"mechanism_{idx}"))
        name = str(item.get("name") or fn_name)
        eig = float(item.get("expected_info_gain", item.get("eig", 0.5)))
        cost = float(item.get("cost_ms", item.get("cost", 10.0)))
        out: dict[str, Any] = {
            "name": name,
            "fn_name": fn_name,
            "expected_info_gain": max(0.0, eig),
            "cost_ms": max(0.0, cost),
            "params": dict(item.get("params") or {}),
        }
        if callable(fn):
            out["fn"] = fn
        if "ablation_components" in item:
            out["ablation_components"] = item["ablation_components"]
        if "sensitivity_params" in item:
            out["sensitivity_params"] = item["sensitivity_params"]
        return out
    raise TypeError(f"Unsupported mechanism specification: {type(item).__name__}")


def cost_of_information(candidates: Sequence[Any]) -> list[dict[str, Any]]:
    """Rank competing mechanisms by ``expected_info_gain / max(cost_ms, 1.0)`` descending."""
    ranked: list[dict[str, Any]] = []
    for idx, raw in enumerate(candidates):
        spec = _normalize_mechanism_spec(raw, idx=idx)
        eig = float(spec["expected_info_gain"])
        cost_ms = float(spec["cost_ms"])
        coi_score = eig / max(cost_ms, 1.0)
        ranked.append({
            "name": spec["name"],
            "fn_name": spec["fn_name"],
            "expected_info_gain": round(eig, 6),
            "cost_ms": round(cost_ms, 4),
            "coi_score": round(coi_score, 6),
            "params": spec["params"],
        })
    ranked.sort(key=lambda r: (-r["coi_score"], r["cost_ms"], -r["expected_info_gain"], r["name"]))
    return ranked


def run_ablation(
    fn: Callable[..., Any],
    inputs: Any = None,
    *,
    components: Sequence[str] | Mapping[str, Callable[..., Any]] | None = None,
    base_params: Mapping[str, Any] | None = None,
    higher_is_better: bool = True,
    seed: int = 42,
) -> dict[str, Any]:
    """Measure performance delta when each named component is ablated (removed/disabled)."""
    sign = 1.0 if higher_is_better else -1.0
    raw_full = _invoke_callable(fn, trial_index=0, seed=seed, arm="full", params=dict(base_params or {}), inputs=inputs)
    full_val, _, _, _ = _extract_metric_result(raw_full)

    if not components:
        return {
            "status": "not_configured",
            "full_metric": round(full_val, 6),
            "ablations": [],
            "essential_components": [],
            "redundant_components": [],
        }

    ablations: list[dict[str, Any]] = []
    essential: list[str] = []
    redundant: list[str] = []

    if isinstance(components, Mapping):
        items = list(components.items())
        for comp_name, ablated_fn in items:
            raw_ab = _invoke_callable(ablated_fn, trial_index=0, seed=seed, arm=f"ablate:{comp_name}", params=dict(base_params or {}), inputs=inputs)
            ab_val, _, _, _ = _extract_metric_result(raw_ab)
            drop = sign * (full_val - ab_val)
            is_essential = drop > 1e-6
            if is_essential:
                essential.append(str(comp_name))
            else:
                redundant.append(str(comp_name))
            ablations.append({
                "component": str(comp_name),
                "ablated_metric": round(ab_val, 6),
                "performance_drop": round(drop, 6),
                "essential": is_essential,
            })
    else:
        for comp_name in components:
            comp_str = str(comp_name)
            p = dict(base_params or {})
            p["ablate"] = comp_str
            p[f"use_{comp_str}"] = False
            p["disabled_components"] = [comp_str]
            raw_ab = _invoke_callable(fn, trial_index=0, seed=seed, arm=f"ablate:{comp_str}", params=p, inputs=inputs)
            ab_val, _, _, _ = _extract_metric_result(raw_ab)
            drop = sign * (full_val - ab_val)
            is_essential = drop > 1e-6
            if is_essential:
                essential.append(comp_str)
            else:
                redundant.append(comp_str)
            ablations.append({
                "component": comp_str,
                "ablated_metric": round(ab_val, 6),
                "performance_drop": round(drop, 6),
                "essential": is_essential,
            })

    return {
        "status": "ok",
        "full_metric": round(full_val, 6),
        "ablations": ablations,
        "essential_components": essential,
        "redundant_components": redundant,
    }


def run_sensitivity_analysis(
    fn: Callable[..., Any],
    inputs: Any = None,
    *,
    base_params: Mapping[str, float] | None = None,
    baseline_mean: float | None = None,
    deltas: Sequence[float] = (-0.20, -0.10, 0.10, 0.20),
    higher_is_better: bool = True,
    seed: int = 42,
) -> dict[str, Any]:
    """Perturb numeric parameters (or leave-one-out on sequence inputs) and track stability."""
    sign = 1.0 if higher_is_better else -1.0
    raw_base = _invoke_callable(fn, trial_index=0, seed=seed, arm="sensitivity_base", params=dict(base_params or {}), inputs=inputs)
    nominal_val, _, _, _ = _extract_metric_result(raw_base)
    ref_baseline = nominal_val if baseline_mean is None else float(baseline_mean)
    nominal_gain = sign * (nominal_val - ref_baseline)

    perturbations: list[dict[str, Any]] = []
    values: list[float] = [nominal_val]
    sign_flips = 0

    numeric_params = {
        str(k): float(v)
        for k, v in (base_params or {}).items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }

    if numeric_params:
        for pname, pval in numeric_params.items():
            for d in deltas:
                new_val = pval * (1.0 + float(d)) if abs(pval) > 1e-12 else float(d)
                p_copy = dict(base_params or {})
                p_copy[pname] = new_val
                raw_p = _invoke_callable(fn, trial_index=0, seed=seed, arm=f"sens:{pname}", params=p_copy, inputs=inputs)
                val_p, _, _, _ = _extract_metric_result(raw_p)
                values.append(val_p)
                gain_p = sign * (val_p - ref_baseline)
                flipped = (nominal_gain > 0 and gain_p <= 0) or (nominal_gain < 0 and gain_p >= 0)
                if flipped:
                    sign_flips += 1
                perturbations.append({
                    "mode": "param_perturbation",
                    "param": pname,
                    "delta_fraction": float(d),
                    "param_value": round(new_val, 6),
                    "metric_value": round(val_p, 6),
                    "sign_flipped": flipped,
                })
    elif isinstance(inputs, Sequence) and not isinstance(inputs, (str, bytes, bytearray)) and len(inputs) >= 3:
        seq = list(inputs)
        for idx in range(len(seq)):
            loo = seq[:idx] + seq[idx + 1 :]
            raw_p = _invoke_callable(fn, trial_index=idx, seed=seed, arm="sens:loo", params=dict(base_params or {}), inputs=loo)
            val_p, _, _, _ = _extract_metric_result(raw_p)
            values.append(val_p)
            gain_p = sign * (val_p - ref_baseline)
            flipped = (nominal_gain > 0 and gain_p <= 0) or (nominal_gain < 0 and gain_p >= 0)
            if flipped:
                sign_flips += 1
            perturbations.append({
                "mode": "leave_one_out_input",
                "omitted_index": idx,
                "metric_value": round(val_p, 6),
                "sign_flipped": flipped,
            })
    else:
        return {
            "status": "not_applicable",
            "nominal_metric": round(nominal_val, 6),
            "perturbations": [],
            "n_perturbations": 0,
            "flip_rate": 0.0,
            "sign_flip_detected": False,
            "metric_range": 0.0,
            "metric_std": 0.0,
        }

    n_pert = len(perturbations)
    flip_rate = sign_flips / max(1, n_pert)
    sd = float(statistics.stdev(values)) if len(values) >= 2 else 0.0
    rng_val = max(values) - min(values)
    return {
        "status": "ok",
        "nominal_metric": round(nominal_val, 6),
        "n_perturbations": n_pert,
        "perturbations": perturbations,
        "sign_flips": sign_flips,
        "flip_rate": round(flip_rate, 4),
        "sign_flip_detected": sign_flips > 0,
        "metric_min": round(min(values), 6),
        "metric_max": round(max(values), 6),
        "metric_range": round(rng_val, 6),
        "metric_std": round(sd, 6),
    }


# ---------------------------------------------------------------------------
# Persistent Bayesian Belief Ledger
# ---------------------------------------------------------------------------


def update_beliefs(
    hypothesis_key: str,
    *,
    hypothesis: str = "",
    experiment_id: str = "",
    verdict: str = "INVESTIGATE",
    improved: bool = False,
    prior_prob: float | None = None,
    likelihood_ratio: float = 1.0,
    source_reliability: float = 0.8,
    evidence_sha256s: Sequence[str] = (),
    wall_ms: float = 0.0,
    peak_kb: float = 0.0,
    paths: OmegaPaths | None = None,
    omega_home: str | None = None,
) -> dict[str, Any]:
    """Update persistent Bayesian belief ledger with provenance, stall tracking, and pivot detection."""
    h_key = str(hypothesis_key).strip() or _hypothesis_key_for(hypothesis)
    now = time.time()
    belief_id = f"bel_{uuid.uuid4().hex[:12]}"

    with _open_db(paths=paths, omega_home=omega_home) as conn:
        _init_db(conn)
        prev = conn.execute(
            """
            SELECT posterior_prob, round_number, consecutive_non_improving
            FROM belief_ledger
            WHERE hypothesis_key = ?
            ORDER BY round_number DESC, created_at DESC
            LIMIT 1
            """,
            (h_key,),
        ).fetchone()

        eff_prior = float(prior_prob) if prior_prob is not None else (float(prev["posterior_prob"]) if prev else 0.5)
        round_num = (int(prev["round_number"]) + 1) if prev else 1
        prev_stalled = int(prev["consecutive_non_improving"]) if prev else 0
        consec_non_improving = 0 if improved else (prev_stalled + 1)

        cal = capped_belief_update(
            eff_prior,
            likelihood_ratio,
            source_reliability=source_reliability,
        )
        posterior = float(cal["posterior"])

        pivot_required = bool(not improved and consec_non_improving >= 2)
        pivot_recommendation = ""
        if pivot_required:
            pivot_recommendation = (
                f"Hypothesis '{h_key}' stalled for {consec_non_improving} consecutive non-improving rounds "
                "(verdict="
                f"{verdict}). Pivot problem representation, causal mechanism, or core architecture "
                "instead of continuing incremental parameter tuning."
            )

        conn.execute(
            """
            INSERT INTO belief_ledger(
                belief_id, hypothesis_key, hypothesis, experiment_id,
                prior_prob, posterior_prob, likelihood_ratio, source_reliability,
                verdict, improved, round_number, consecutive_non_improving,
                pivot_required, pivot_recommendation, evidence_sha256s_json,
                wall_ms, peak_kb, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                belief_id,
                h_key,
                str(hypothesis),
                str(experiment_id),
                eff_prior,
                posterior,
                float(likelihood_ratio),
                float(source_reliability),
                str(verdict),
                1 if improved else 0,
                round_num,
                consec_non_improving,
                1 if pivot_required else 0,
                pivot_recommendation,
                json.dumps(list(evidence_sha256s)),
                float(wall_ms),
                float(peak_kb),
                now,
            ),
        )

    return {
        "ok": True,
        "belief_id": belief_id,
        "hypothesis_key": h_key,
        "experiment_id": experiment_id,
        "prior_prob": round(eff_prior, 4),
        "posterior_prob": round(posterior, 4),
        "likelihood_ratio": round(float(likelihood_ratio), 4),
        "source_reliability": round(float(source_reliability), 4),
        "was_capped": bool(cal.get("was_capped")),
        "verdict": verdict,
        "improved": bool(improved),
        "round_number": round_num,
        "consecutive_non_improving": consec_non_improving,
        "pivot_required": pivot_required,
        "pivot_recommendation": pivot_recommendation,
        "evidence_sha256s": list(evidence_sha256s),
        "wall_ms": round(float(wall_ms), 3),
        "peak_kb": round(float(peak_kb), 2),
        "created_at": now,
    }


def get_belief(
    hypothesis_key: str,
    *,
    paths: OmegaPaths | None = None,
    omega_home: str | None = None,
) -> dict[str, Any]:
    """Retrieve latest belief ledger state and history for ``hypothesis_key``."""
    try:
        with _open_db(paths=paths, omega_home=omega_home, read_only=True) as conn:
            rows = conn.execute(
                "SELECT * FROM belief_ledger WHERE hypothesis_key = ? ORDER BY round_number ASC, created_at ASC",
                (str(hypothesis_key),),
            ).fetchall()
    except FileNotFoundError:
        return {"ok": False, "error": "belief_not_found", "hypothesis_key": hypothesis_key}
    if not rows:
        return {"ok": False, "error": "belief_not_found", "hypothesis_key": hypothesis_key}
    history = [dict(r) for r in rows]
    latest = history[-1]
    return {
        "ok": True,
        "hypothesis_key": hypothesis_key,
        "latest": latest,
        "rounds": len(history),
        "history": history,
    }


def list_beliefs(
    *,
    paths: OmegaPaths | None = None,
    omega_home: str | None = None,
) -> list[dict[str, Any]]:
    """Return latest belief entries across all tracked hypothesis keys."""
    try:
        with _open_db(paths=paths, omega_home=omega_home, read_only=True) as conn:
            rows = conn.execute(
                """
                SELECT b.*
                FROM belief_ledger b
                INNER JOIN (
                    SELECT hypothesis_key, MAX(round_number) AS max_round
                    FROM belief_ledger
                    GROUP BY hypothesis_key
                ) latest
                ON b.hypothesis_key = latest.hypothesis_key AND b.round_number = latest.max_round
                ORDER BY b.created_at DESC
                """
            ).fetchall()
    except FileNotFoundError:
        return []
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Durable SIGKILL-Resumable Experiment Lifecycle
# ---------------------------------------------------------------------------


def _build_trial_plan(
    mechanisms: Sequence[Mapping[str, Any]],
    baseline_fn_name: str,
    negative_control_fn_name: str,
    *,
    n_trials: int,
    seed: int,
) -> list[dict[str, Any]]:
    """Generate a seeded randomized block schedule interleaving baseline, candidates, and negative control."""
    arms: list[dict[str, str]] = [
        {"arm": str(baseline_fn_name), "arm_role": "baseline", "fn_name": str(baseline_fn_name)},
    ]
    for m in mechanisms:
        arms.append({
            "arm": str(m["name"]),
            "arm_role": "candidate",
            "fn_name": str(m.get("fn_name") or m["name"]),
        })
    if negative_control_fn_name:
        arms.append({
            "arm": str(negative_control_fn_name),
            "arm_role": "negative_control",
            "fn_name": str(negative_control_fn_name),
        })

    rng = random.Random(int(seed))
    plan: list[dict[str, Any]] = []
    idx = 0
    for round_idx in range(int(n_trials)):
        block = [dict(a) for a in arms]
        rng.shuffle(block)
        for item in block:
            plan.append({
                "trial_index": idx,
                "round_index": round_idx,
                "arm": item["arm"],
                "arm_role": item["arm_role"],
                "fn_name": item["fn_name"],
            })
            idx += 1
    return plan


def _sync_receipt_from_conn(
    conn: sqlite3.Connection,
    experiment_id: str,
    *,
    paths: OmegaPaths | None = None,
    omega_home: str | None = None,
) -> dict[str, Any]:
    exp_row = conn.execute("SELECT * FROM experiments WHERE experiment_id = ?", (experiment_id,)).fetchone()
    if exp_row is None:
        raise KeyError(f"Experiment not found: {experiment_id}")

    trial_rows = conn.execute(
        "SELECT * FROM trials WHERE experiment_id = ? ORDER BY trial_index ASC",
        (experiment_id,),
    ).fetchall()
    receipt_rows = conn.execute(
        "SELECT * FROM source_receipts WHERE experiment_id = ? ORDER BY recorded_at ASC",
        (experiment_id,),
    ).fetchall()

    trial_plan = json.loads(exp_row["trial_plan_json"])
    completed_trials = [
        {
            "trial_index": int(r["trial_index"]),
            "round_index": int(r["round_index"]),
            "arm": str(r["arm"]),
            "arm_role": str(r["arm_role"]),
            "fn_name": str(r["fn_name"]),
            "metric_value": float(r["metric_value"]),
            "wall_ms": float(r["wall_ms"]),
            "peak_kb": float(r["peak_kb"]),
            "status": str(r["status"]),
            "error": str(r["error"]),
            "metadata": json.loads(r["metadata_json"] or "{}"),
            "recorded_at": float(r["recorded_at"]),
        }
        for r in trial_rows
    ]
    completed_indices = {t["trial_index"] for t in completed_trials}
    pending_trials = [t for t in trial_plan if int(t["trial_index"]) not in completed_indices]

    source_receipts = [
        {
            "receipt_id": str(r["receipt_id"]),
            "url_or_path": str(r["url_or_path"]),
            "sha256": str(r["sha256"]),
            "byte_count": int(r["byte_count"]),
            "method": str(r["method"]),
            "source_family": str(r["source_family"]),
            "recorded_at": float(r["recorded_at"]),
            "iso_timestamp": str(r["iso_timestamp"]),
        }
        for r in receipt_rows
    ]

    total = len(trial_plan)
    done = len(completed_trials)
    state = str(exp_row["state"])
    interrupted_mid_flight = bool(
        (state == "RUNNING" and done < total)
        or (state == "PREPARED" and 0 < done < total)
    )

    arm_values: dict[str, list[float]] = {}
    for t in completed_trials:
        if t["status"] == "ok":
            arm_values.setdefault(t["arm"], []).append(float(t["metric_value"]))

    seed = int(exp_row["seed"])
    variance_stats = {
        arm: summarize_samples(vals, seed=seed)
        for arm, vals in arm_values.items()
    }

    rpath = _receipt_path(experiment_id, paths=paths, omega_home=omega_home)
    payload: dict[str, Any] = {
        "ok": True,
        "experiment_id": str(exp_row["experiment_id"]),
        "hypothesis": str(exp_row["hypothesis"]),
        "hypothesis_key": str(exp_row["hypothesis_key"]),
        "competing_mechanisms": json.loads(exp_row["competing_mechanisms_json"]),
        "baseline_fn_name": str(exp_row["baseline_fn_name"]),
        "negative_control_fn_name": str(exp_row["negative_control_fn_name"]),
        "rejection_criteria": json.loads(exp_row["rejection_criteria_json"]),
        "budget_ms": float(exp_row["budget_ms"]),
        "seed": seed,
        "n_trials": int(exp_row["n_trials"]),
        "higher_is_better": bool(exp_row["higher_is_better"]),
        "state": state,
        "verdict": exp_row["verdict"],
        "resume_count": int(exp_row["resume_count"]),
        "interrupted_detected": bool(exp_row["interrupted_detected"]),
        "interrupted_mid_flight": interrupted_mid_flight,
        "total_trials": total,
        "completed_count": done,
        "pending_count": len(pending_trials),
        "progress": round(done / total, 4) if total > 0 else 1.0,
        "completed_trials": completed_trials,
        "pending_trials": pending_trials,
        "source_receipts": source_receipts,
        "source_families": sorted({r["source_family"] for r in source_receipts}),
        "variance_stats": variance_stats,
        "elapsed_wall_ms": round(float(exp_row["wall_ms"]), 3),
        "peak_kb": round(float(exp_row["peak_kb"]), 2),
        "summary": json.loads(exp_row["summary_json"] or "{}"),
        "created_at": float(exp_row["created_at"]),
        "updated_at": float(exp_row["updated_at"]),
        "receipt_path": str(rpath),
        "db_path": str(_db_path(paths=paths, omega_home=omega_home)),
    }
    _atomic_write_json(rpath, payload)
    return payload


def prepare(
    experiment_id: str,
    hypothesis: str,
    competing_mechanisms: Sequence[Any],
    baseline_fn_name: str,
    rejection_criteria: Mapping[str, Any] | None = None,
    *,
    budget_ms: float = 5000.0,
    seed: int = 42,
    n_trials: int = 5,
    negative_control_fn_name: str = "negative_control",
    higher_is_better: bool = True,
    hypothesis_key: str | None = None,
    overwrite: bool = False,
    paths: OmegaPaths | None = None,
    omega_home: str | None = None,
) -> dict[str, Any]:
    """Atomically initialize durable experiment state in SQLite WAL + JSON receipt."""
    if not str(experiment_id).strip():
        raise ValueError("experiment_id must be non-empty")
    if int(n_trials) < 1:
        raise ValueError("n_trials must be >= 1")

    mechs = [_normalize_mechanism_spec(m, idx=i) for i, m in enumerate(competing_mechanisms)]
    # Strip non-JSON callable references before persisting
    serializable_mechs = [
        {k: v for k, v in m.items() if k != "fn" and not callable(v)}
        for m in mechs
    ]
    criteria = dict(DEFAULT_REJECTION_CRITERIA)
    if rejection_criteria:
        criteria.update(dict(rejection_criteria))

    trial_plan = _build_trial_plan(
        serializable_mechs,
        baseline_fn_name=str(baseline_fn_name),
        negative_control_fn_name=str(negative_control_fn_name or ""),
        n_trials=int(n_trials),
        seed=int(seed),
    )

    h_key = _hypothesis_key_for(hypothesis, explicit_key=hypothesis_key)
    now = time.time()

    with _open_db(paths=paths, omega_home=omega_home) as conn:
        _init_db(conn)
        existing = conn.execute(
            "SELECT experiment_id FROM experiments WHERE experiment_id = ?",
            (str(experiment_id),),
        ).fetchone()
        if existing is not None:
            if not overwrite:
                raise ValueError(f"Experiment {experiment_id!r} already exists")
            conn.execute("DELETE FROM trials WHERE experiment_id = ?", (str(experiment_id),))
            conn.execute("DELETE FROM source_receipts WHERE experiment_id = ?", (str(experiment_id),))
            conn.execute("DELETE FROM experiments WHERE experiment_id = ?", (str(experiment_id),))

        conn.execute(
            """
            INSERT INTO experiments(
                experiment_id, hypothesis, hypothesis_key, competing_mechanisms_json,
                baseline_fn_name, negative_control_fn_name, rejection_criteria_json,
                budget_ms, seed, n_trials, higher_is_better, trial_plan_json,
                state, verdict, resume_count, interrupted_detected,
                wall_ms, peak_kb, summary_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PREPARED', NULL, 0, 0, 0.0, 0.0, '{}', ?, ?)
            """,
            (
                str(experiment_id),
                str(hypothesis),
                h_key,
                json.dumps(serializable_mechs),
                str(baseline_fn_name),
                str(negative_control_fn_name or ""),
                json.dumps(criteria),
                float(budget_ms),
                int(seed),
                int(n_trials),
                1 if higher_is_better else 0,
                json.dumps(trial_plan),
                now,
                now,
            ),
        )
        receipt = _sync_receipt_from_conn(conn, str(experiment_id), paths=paths, omega_home=omega_home)
    receipt["trial_plan"] = trial_plan
    return receipt


def status(
    experiment_id: str,
    *,
    paths: OmegaPaths | None = None,
    omega_home: str | None = None,
) -> dict[str, Any]:
    """Return exact experiment progress, completed/pending trials, receipts, variance stats, and interruption flag."""
    try:
        with _open_db(paths=paths, omega_home=omega_home, read_only=True) as conn:
            exp_row = conn.execute(
                "SELECT * FROM experiments WHERE experiment_id = ?",
                (str(experiment_id),),
            ).fetchone()
            if exp_row is None:
                return {"ok": False, "error": "experiment_not_found", "experiment_id": experiment_id}
            trial_rows = conn.execute(
                "SELECT * FROM trials WHERE experiment_id = ? ORDER BY trial_index ASC",
                (str(experiment_id),),
            ).fetchall()
            receipt_rows = conn.execute(
                "SELECT * FROM source_receipts WHERE experiment_id = ? ORDER BY recorded_at ASC",
                (str(experiment_id),),
            ).fetchall()
    except FileNotFoundError:
        return {"ok": False, "error": "experiment_not_found", "experiment_id": experiment_id}
    except sqlite3.OperationalError:
        return {"ok": False, "error": "experiment_not_found", "experiment_id": experiment_id}

    trial_plan = json.loads(exp_row["trial_plan_json"])
    completed_trials = [
        {
            "trial_index": int(r["trial_index"]),
            "round_index": int(r["round_index"]),
            "arm": str(r["arm"]),
            "arm_role": str(r["arm_role"]),
            "fn_name": str(r["fn_name"]),
            "metric_value": float(r["metric_value"]),
            "wall_ms": float(r["wall_ms"]),
            "peak_kb": float(r["peak_kb"]),
            "status": str(r["status"]),
            "error": str(r["error"]),
            "metadata": json.loads(r["metadata_json"] or "{}"),
            "recorded_at": float(r["recorded_at"]),
        }
        for r in trial_rows
    ]
    completed_indices = {t["trial_index"] for t in completed_trials}
    pending_trials = [t for t in trial_plan if int(t["trial_index"]) not in completed_indices]
    source_receipts = [
        {
            "receipt_id": str(r["receipt_id"]),
            "url_or_path": str(r["url_or_path"]),
            "sha256": str(r["sha256"]),
            "byte_count": int(r["byte_count"]),
            "method": str(r["method"]),
            "source_family": str(r["source_family"]),
            "recorded_at": float(r["recorded_at"]),
            "iso_timestamp": str(r["iso_timestamp"]),
        }
        for r in receipt_rows
    ]

    total = len(trial_plan)
    done = len(completed_trials)
    state = str(exp_row["state"])
    interrupted_mid_flight = bool(
        (state == "RUNNING" and done < total)
        or (state == "PREPARED" and 0 < done < total)
    )

    arm_values: dict[str, list[float]] = {}
    for t in completed_trials:
        if t["status"] == "ok":
            arm_values.setdefault(t["arm"], []).append(float(t["metric_value"]))
    seed = int(exp_row["seed"])
    variance_stats = {arm: summarize_samples(vals, seed=seed) for arm, vals in arm_values.items()}

    return {
        "ok": True,
        "experiment_id": str(exp_row["experiment_id"]),
        "hypothesis": str(exp_row["hypothesis"]),
        "hypothesis_key": str(exp_row["hypothesis_key"]),
        "state": state,
        "verdict": exp_row["verdict"],
        "resume_count": int(exp_row["resume_count"]),
        "interrupted_detected": bool(exp_row["interrupted_detected"]),
        "interrupted_mid_flight": interrupted_mid_flight,
        "total_trials": total,
        "completed_count": done,
        "pending_count": len(pending_trials),
        "progress": round(done / total, 4) if total > 0 else 1.0,
        "completed_trials": completed_trials,
        "pending_trials": pending_trials,
        "source_receipts": source_receipts,
        "source_families": sorted({r["source_family"] for r in source_receipts}),
        "variance_stats": variance_stats,
        "budget_ms": float(exp_row["budget_ms"]),
        "elapsed_wall_ms": round(float(exp_row["wall_ms"]), 3),
        "peak_kb": round(float(exp_row["peak_kb"]), 2),
        "summary": json.loads(exp_row["summary_json"] or "{}"),
        "receipt_path": str(_receipt_path(experiment_id, paths=paths, omega_home=omega_home)),
        "db_path": str(_db_path(paths=paths, omega_home=omega_home)),
    }


def record_trial(
    experiment_id: str,
    trial_index: int,
    arm: str,
    metric_value: float,
    *,
    round_index: int = 0,
    arm_role: str = "candidate",
    fn_name: str = "",
    wall_ms: float = 0.0,
    peak_kb: float = 0.0,
    status_str: str = "ok",
    error: str = "",
    metadata: Mapping[str, Any] | None = None,
    sync_receipt: bool = True,
    paths: OmegaPaths | None = None,
    omega_home: str | None = None,
) -> dict[str, Any]:
    """Commit a single trial idempotently per (experiment_id, trial_index) in SQLite WAL."""
    now = time.time()
    fmetric = float(metric_value)
    if not math.isfinite(fmetric):
        raise ValueError(f"metric_value must be finite, got {metric_value!r}")

    with _open_db(paths=paths, omega_home=omega_home) as conn:
        _init_db(conn)
        exp = conn.execute(
            "SELECT wall_ms, peak_kb FROM experiments WHERE experiment_id = ?",
            (str(experiment_id),),
        ).fetchone()
        if exp is None:
            raise KeyError(f"Experiment not found: {experiment_id}")

        cur = conn.execute(
            """
            INSERT OR IGNORE INTO trials(
                experiment_id, trial_index, round_index, arm, arm_role, fn_name,
                metric_value, wall_ms, peak_kb, status, error, metadata_json, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(experiment_id),
                int(trial_index),
                int(round_index),
                str(arm),
                str(arm_role),
                str(fn_name or arm),
                fmetric,
                float(wall_ms),
                float(peak_kb),
                str(status_str),
                str(error),
                json.dumps(_sanitize_for_json(dict(metadata or {}))),
                now,
            ),
        )
        duplicate_ignored = cur.rowcount == 0
        if not duplicate_ignored:
            new_wall = float(exp["wall_ms"]) + float(wall_ms)
            new_peak = max(float(exp["peak_kb"]), float(peak_kb))
            conn.execute(
                "UPDATE experiments SET wall_ms = ?, peak_kb = ?, updated_at = ? WHERE experiment_id = ?",
                (new_wall, new_peak, now, str(experiment_id)),
            )
        if sync_receipt:
            _sync_receipt_from_conn(conn, str(experiment_id), paths=paths, omega_home=omega_home)

    return {
        "ok": True,
        "experiment_id": str(experiment_id),
        "trial_index": int(trial_index),
        "arm": str(arm),
        "metric_value": fmetric,
        "duplicate_ignored": duplicate_ignored,
        "recorded_at": now,
    }


def record_source_receipt(
    experiment_id: str,
    url_or_path: str,
    content_bytes: bytes | bytearray | str,
    method: str,
    source_family: str,
    *,
    paths: OmegaPaths | None = None,
    omega_home: str | None = None,
) -> dict[str, Any]:
    """Persist cryptographic SHA-256, byte count, timestamp, and source family for a source claim."""
    if isinstance(content_bytes, str):
        raw = content_bytes.encode("utf-8")
    elif isinstance(content_bytes, (bytes, bytearray)):
        raw = bytes(content_bytes)
    else:
        raise TypeError(f"content_bytes must be bytes/bytearray/str, got {type(content_bytes).__name__}")

    sha256 = hashlib.sha256(raw).hexdigest()
    byte_count = len(raw)
    now = time.time()
    iso_ts = _utc_iso(now)
    receipt_id = f"src_{sha256[:12]}"

    with _open_db(paths=paths, omega_home=omega_home) as conn:
        _init_db(conn)
        exp = conn.execute(
            "SELECT experiment_id FROM experiments WHERE experiment_id = ?",
            (str(experiment_id),),
        ).fetchone()
        if exp is None:
            raise KeyError(f"Experiment not found: {experiment_id}")

        conn.execute(
            """
            INSERT OR IGNORE INTO source_receipts(
                receipt_id, experiment_id, url_or_path, sha256,
                byte_count, method, source_family, recorded_at, iso_timestamp
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                receipt_id,
                str(experiment_id),
                str(url_or_path),
                sha256,
                byte_count,
                str(method),
                str(source_family),
                now,
                iso_ts,
            ),
        )
        row = conn.execute(
            """
            SELECT * FROM source_receipts
            WHERE experiment_id = ? AND url_or_path = ? AND sha256 = ?
            """,
            (str(experiment_id), str(url_or_path), sha256),
        ).fetchone()
        _sync_receipt_from_conn(conn, str(experiment_id), paths=paths, omega_home=omega_home)

    return {
        "ok": True,
        "receipt_id": str(row["receipt_id"]) if row else receipt_id,
        "experiment_id": str(experiment_id),
        "url_or_path": str(url_or_path),
        "sha256": sha256,
        "byte_count": byte_count,
        "method": str(method),
        "source_family": str(source_family),
        "timestamp": float(row["recorded_at"]) if row else now,
        "iso_timestamp": str(row["iso_timestamp"]) if row else iso_ts,
    }


def resume(
    experiment_id: str,
    runner_map: Mapping[str, Callable[..., Any]],
    *,
    inputs: Any = None,
    max_trials: int | None = None,
    enforce_budget: bool = True,
    auto_complete: bool = False,
    on_after_trial: Callable[[int, dict[str, Any]], None] | None = None,
    paths: OmegaPaths | None = None,
    omega_home: str | None = None,
) -> dict[str, Any]:
    """Resume from exact next uncompleted trial with zero duplicate trial commits."""
    with _open_db(paths=paths, omega_home=omega_home) as conn:
        _init_db(conn)
        exp = conn.execute(
            "SELECT * FROM experiments WHERE experiment_id = ?",
            (str(experiment_id),),
        ).fetchone()
        if exp is None:
            raise KeyError(f"Experiment not found: {experiment_id}")

        prior_state = str(exp["state"])
        was_interrupted = prior_state == "RUNNING"
        seed = int(exp["seed"])
        budget_ms = float(exp["budget_ms"])
        elapsed_so_far = float(exp["wall_ms"])
        trial_plan = json.loads(exp["trial_plan_json"])
        mechs = {str(m["name"]): m for m in json.loads(exp["competing_mechanisms_json"])}

        done_rows = conn.execute(
            "SELECT trial_index FROM trials WHERE experiment_id = ?",
            (str(experiment_id),),
        ).fetchall()
        done_indices = {int(r["trial_index"]) for r in done_rows}
        pending = [t for t in trial_plan if int(t["trial_index"]) not in done_indices]

        if pending:
            new_resume = int(exp["resume_count"]) + (1 if (was_interrupted or done_indices) else 0)
            interrupted_flag = 1 if (exp["interrupted_detected"] or was_interrupted) else 0
            conn.execute(
                """
                UPDATE experiments
                SET state = 'RUNNING', resume_count = ?, interrupted_detected = ?, updated_at = ?
                WHERE experiment_id = ?
                """,
                (new_resume, interrupted_flag, time.time(), str(experiment_id)),
            )
            _sync_receipt_from_conn(conn, str(experiment_id), paths=paths, omega_home=omega_home)

    completed_now = 0
    budget_exhausted = False
    executed_indices: list[int] = []

    for spec in pending:
        if max_trials is not None and completed_now >= int(max_trials):
            break
        if enforce_budget and budget_ms > 0 and elapsed_so_far >= budget_ms and (len(done_indices) + completed_now) > 0:
            budget_exhausted = True
            break

        t_idx = int(spec["trial_index"])
        arm = str(spec["arm"])
        fn_name = str(spec["fn_name"])
        arm_role = str(spec["arm_role"])
        round_idx = int(spec["round_index"])
        fn = runner_map.get(fn_name) or runner_map.get(arm)
        if fn is None:
            raise KeyError(f"runner_map missing callable for arm={arm!r} (fn_name={fn_name!r})")

        params = (mechs.get(arm) or {}).get("params") or {}
        started_trace = False
        if not tracemalloc.is_tracing():
            tracemalloc.start()
            started_trace = True
        else:
            tracemalloc.reset_peak()

        t0 = time.perf_counter()
        raw_out = _invoke_callable(
            fn,
            trial_index=t_idx,
            seed=seed + t_idx,
            arm=arm,
            params=params,
            inputs=inputs,
        )
        measured_ms = (time.perf_counter() - t0) * 1000.0
        _, peak_bytes = tracemalloc.get_traced_memory()
        if started_trace:
            tracemalloc.stop()

        metric_val, wall_override, peak_override, meta = _extract_metric_result(raw_out)
        trial_wall_ms = wall_override if wall_override is not None else measured_ms
        trial_peak_kb = peak_override if peak_override is not None else max(peak_bytes / 1024.0, _rss_kb())

        rec = record_trial(
            experiment_id,
            t_idx,
            arm,
            metric_val,
            round_index=round_idx,
            arm_role=arm_role,
            fn_name=fn_name,
            wall_ms=trial_wall_ms,
            peak_kb=trial_peak_kb,
            metadata=meta,
            sync_receipt=True,
            paths=paths,
            omega_home=omega_home,
        )
        elapsed_so_far += trial_wall_ms
        completed_now += 1
        executed_indices.append(t_idx)
        if on_after_trial is not None:
            on_after_trial(t_idx, rec)

    st = status(experiment_id, paths=paths, omega_home=omega_home)
    all_done = st["pending_count"] == 0
    completion: dict[str, Any] | None = None
    if auto_complete and all_done:
        completion = complete_or_reject(experiment_id, paths=paths, omega_home=omega_home)

    return {
        "ok": True,
        "experiment_id": experiment_id,
        "was_interrupted": was_interrupted,
        "resumed_from_trial_index": executed_indices[0] if executed_indices else None,
        "executed_trial_indices": executed_indices,
        "completed_now": completed_now,
        "total_completed": st["completed_count"],
        "pending_count": st["pending_count"],
        "total_trials": st["total_trials"],
        "all_trials_completed": all_done,
        "budget_exhausted": budget_exhausted,
        "elapsed_wall_ms": st["elapsed_wall_ms"],
        "peak_kb": st["peak_kb"],
        "completion": completion,
    }


def complete_or_reject(
    experiment_id: str,
    *,
    hypothesis_key: str | None = None,
    prior_prob: float | None = None,
    source_reliability: float = 0.85,
    sensitivity_results: Mapping[str, Any] | None = None,
    ablation_results: Mapping[str, Any] | None = None,
    update_belief_ledger: bool = True,
    paths: OmegaPaths | None = None,
    omega_home: str | None = None,
) -> dict[str, Any]:
    """Evaluate completed trials against rejection criteria, check contamination/stalls, and finalize verdict."""
    st = status(experiment_id, paths=paths, omega_home=omega_home)
    if not st.get("ok"):
        return st

    with _open_db(paths=paths, omega_home=omega_home) as conn:
        _init_db(conn)
        exp = conn.execute(
            "SELECT * FROM experiments WHERE experiment_id = ?",
            (str(experiment_id),),
        ).fetchone()
        if exp is None:
            return {"ok": False, "error": "experiment_not_found", "experiment_id": experiment_id}
        criteria = json.loads(exp["rejection_criteria_json"])
        higher_is_better = bool(exp["higher_is_better"])
        seed = int(exp["seed"])
        baseline_name = str(exp["baseline_fn_name"])
        neg_name = str(exp["negative_control_fn_name"])
        h_key = str(hypothesis_key or exp["hypothesis_key"])
        hypothesis = str(exp["hypothesis"])
        budget_ms = float(exp["budget_ms"])

    completed = st["completed_trials"]
    by_arm_vals: dict[str, list[float]] = {}
    cand_arms: list[str] = []
    for t in completed:
        if t["status"] != "ok":
            continue
        arm = str(t["arm"])
        by_arm_vals.setdefault(arm, []).append(float(t["metric_value"]))
        if t["arm_role"] == "candidate" and arm not in cand_arms:
            cand_arms.append(arm)

    baseline_vals = by_arm_vals.get(baseline_name, [])
    neg_vals = by_arm_vals.get(neg_name, []) if neg_name else []

    arm_stats = {arm: summarize_samples(vals, seed=seed) for arm, vals in by_arm_vals.items()}
    comparisons: dict[str, dict[str, Any]] = {
        arm: compare_arms(by_arm_vals.get(arm, []), baseline_vals, higher_is_better=higher_is_better, seed=seed)
        for arm in cand_arms
    }

    neg_check = check_negative_control(
        baseline_vals,
        neg_vals,
        higher_is_better=higher_is_better,
        max_spurious_lift=float(criteria.get("max_negative_control_lift", 0.05)),
        alpha=float(criteria.get("max_p_value", 0.05)),
        min_effect_size=float(criteria.get("min_effect_size", 0.30)),
        seed=seed,
    )

    # Pick best candidate by signed_lift (when available)
    best_arm: str | None = None
    best_comp: dict[str, Any] | None = None
    for arm, comp in comparisons.items():
        if comp["status"] != "ok":
            if best_arm is None:
                best_arm, best_comp = arm, comp
            continue
        if best_comp is None or best_comp["status"] != "ok" or float(comp["signed_lift"]) > float(best_comp["signed_lift"]):
            best_arm, best_comp = arm, comp

    rejection_reasons: list[str] = []
    investigate_reasons: list[str] = []
    min_lift = float(criteria.get("min_lift", 0.05))
    min_rel_lift = float(criteria.get("min_relative_lift", 0.0))
    min_d = float(criteria.get("min_effect_size", 0.30))
    max_p = float(criteria.get("max_p_value", 0.05))
    req_neg = bool(criteria.get("require_negative_control", False))
    req_ci = bool(criteria.get("require_ci_excludes_zero", True))
    max_flip_rate = float(criteria.get("max_sensitivity_flip_rate", 0.50))
    budget_exceeded = bool(budget_ms > 0 and st["elapsed_wall_ms"] > budget_ms)

    contaminated = bool(neg_check.get("contaminated"))
    if contaminated:
        rejection_reasons.append("negative_control_contamination")

    if req_neg and neg_check.get("status") in ("not_run", "insufficient_samples"):
        investigate_reasons.append(f"negative_control_{neg_check.get('status')}")

    if budget_exceeded and bool(criteria.get("reject_on_budget_exceeded", False)):
        rejection_reasons.append("budget_exceeded")

    if best_comp is None or best_comp.get("status") != "ok":
        investigate_reasons.append("insufficient_samples")
    else:
        lift = float(best_comp["signed_lift"])
        rel_lift = float(best_comp["relative_lift"])
        p_val = float(best_comp["p_value"])
        d_val = float(best_comp["cohens_d"])
        ci_ok = bool((best_comp.get("bootstrap_diff_ci") or {}).get("excludes_zero_positive"))

        if lift < min_lift:
            rejection_reasons.append(f"signed_lift_below_min({lift:.4f}<{min_lift})")
        if rel_lift < min_rel_lift:
            rejection_reasons.append(f"relative_lift_below_min({rel_lift:.4f}<{min_rel_lift})")
        if d_val < min_d:
            rejection_reasons.append(f"effect_size_below_min({d_val:.4f}<{min_d})")
        if p_val > max_p:
            if lift >= min_lift and d_val >= min_d:
                investigate_reasons.append(f"p_value_inconclusive({p_val:.4f}>{max_p})")
            else:
                rejection_reasons.append(f"p_value_above_max({p_val:.4f}>{max_p})")
        if req_ci and not ci_ok and not rejection_reasons:
            investigate_reasons.append("bootstrap_diff_ci_includes_zero")

    if sensitivity_results and sensitivity_results.get("status") == "ok":
        flip_rate = float(sensitivity_results.get("flip_rate", 0.0))
        if flip_rate > max_flip_rate:
            investigate_reasons.append(f"sensitivity_fragile(flip_rate={flip_rate:.2f}>{max_flip_rate})")

    if contaminated or (rejection_reasons and not investigate_reasons):
        verdict = "REJECT"
        improved = False
    elif investigate_reasons or rejection_reasons:
        verdict = "INVESTIGATE"
        improved = False
    else:
        verdict = "RETAIN"
        improved = True

    # Compute likelihood ratio from observed outcome for Bayesian belief update
    if contaminated:
        lr = 0.2
    elif verdict == "RETAIN" and best_comp is not None:
        lr = min(10.0, max(1.5, 1.0 + float(best_comp.get("cohens_d") or 0.5) * 2.0))
    elif verdict == "REJECT":
        lr = 0.35
    else:
        lr = 0.85

    evidence_shas = [r["sha256"] for r in st["source_receipts"]]
    belief_update: dict[str, Any] | None = None
    if update_belief_ledger:
        belief_update = update_beliefs(
            h_key,
            hypothesis=hypothesis,
            experiment_id=experiment_id,
            verdict=verdict,
            improved=improved,
            prior_prob=prior_prob,
            likelihood_ratio=lr,
            source_reliability=source_reliability,
            evidence_sha256s=evidence_shas,
            wall_ms=st["elapsed_wall_ms"],
            peak_kb=st["peak_kb"],
            paths=paths,
            omega_home=omega_home,
        )
        if belief_update.get("pivot_required"):
            verdict = "PIVOT_REQUIRED"
            # Also reflect final escalated verdict on the latest belief row
            with _open_db(paths=paths, omega_home=omega_home) as conn:
                conn.execute(
                    "UPDATE belief_ledger SET verdict = ? WHERE belief_id = ?",
                    (verdict, belief_update["belief_id"]),
                )
            belief_update["verdict"] = verdict

    summary = {
        "verdict": verdict,
        "best_candidate": best_arm,
        "best_comparison": best_comp,
        "arm_stats": arm_stats,
        "comparisons": comparisons,
        "negative_control": neg_check,
        "rejection_reasons": rejection_reasons,
        "investigate_reasons": investigate_reasons,
        "budget_exceeded": budget_exceeded,
        "ablation": dict(ablation_results) if ablation_results else None,
        "sensitivity": dict(sensitivity_results) if sensitivity_results else None,
        "belief_update": belief_update,
        "pivot_required": verdict == "PIVOT_REQUIRED",
        "pivot_recommendation": (belief_update or {}).get("pivot_recommendation", ""),
    }

    with _open_db(paths=paths, omega_home=omega_home) as conn:
        conn.execute(
            """
            UPDATE experiments
            SET state = ?, verdict = ?, summary_json = ?, updated_at = ?
            WHERE experiment_id = ?
            """,
            (
                verdict,
                verdict,
                json.dumps(_sanitize_for_json(summary)),
                time.time(),
                str(experiment_id),
            ),
        )
        final_receipt = _sync_receipt_from_conn(conn, str(experiment_id), paths=paths, omega_home=omega_home)

    return {
        "ok": True,
        "experiment_id": experiment_id,
        "hypothesis": hypothesis,
        "hypothesis_key": h_key,
        "verdict": verdict,
        "best_candidate": best_arm,
        "best_comparison": best_comp,
        "arm_stats": arm_stats,
        "comparisons": comparisons,
        "negative_control": neg_check,
        "rejection_reasons": rejection_reasons,
        "investigate_reasons": investigate_reasons,
        "ablation": summary["ablation"],
        "sensitivity": summary["sensitivity"],
        "belief_update": belief_update,
        "pivot_required": summary["pivot_required"],
        "pivot_recommendation": summary["pivot_recommendation"],
        "source_receipts": st["source_receipts"],
        "source_families": st["source_families"],
        "wall_ms": st["elapsed_wall_ms"],
        "peak_kb": st["peak_kb"],
        "receipt_path": final_receipt["receipt_path"],
        "db_path": final_receipt["db_path"],
    }


# ---------------------------------------------------------------------------
# High-Level Scientific Experiment Engine
# ---------------------------------------------------------------------------


def _normalize_arm(arm_spec: Callable[..., Any] | Mapping[str, Any], default_name: str) -> tuple[str, Callable[..., Any], dict[str, Any]]:
    if callable(arm_spec):
        name = getattr(arm_spec, "__name__", default_name) or default_name
        if name == "<lambda>":
            name = default_name
        return name, arm_spec, {}
    if isinstance(arm_spec, Mapping):
        fn = arm_spec.get("fn")
        if not callable(fn):
            raise TypeError(f"Arm specification {arm_spec!r} missing callable 'fn'")
        name = str(arm_spec.get("name") or getattr(fn, "__name__", default_name) or default_name)
        return name, fn, dict(arm_spec.get("params") or {})
    raise TypeError(f"Expected callable or mapping for arm, got {type(arm_spec).__name__}")


def run_discriminating_experiment(
    experiment_id: str,
    hypothesis: str,
    competing_mechanisms: Sequence[Any],
    baseline: Callable[..., Any] | Mapping[str, Any],
    negative_control: Callable[..., Any] | Mapping[str, Any] | None = None,
    inputs: Any = None,
    *,
    rejection_criteria: Mapping[str, Any] | None = None,
    n_trials: int = 5,
    budget_ms: float = 5000.0,
    seed: int = 42,
    higher_is_better: bool = True,
    source_receipts: Sequence[Mapping[str, Any]] | None = None,
    ablation_components: Sequence[str] | Mapping[str, Callable[..., Any]] | None = None,
    sensitivity_params: Mapping[str, float] | None = None,
    hypothesis_key: str | None = None,
    prior_prob: float | None = None,
    source_reliability: float = 0.85,
    run_all_mechanisms: bool = False,
    overwrite: bool = True,
    paths: OmegaPaths | None = None,
    omega_home: str | None = None,
) -> dict[str, Any]:
    """Run a full discriminating experiment: CoI ranking -> randomized trials -> negative control -> ablation/sensitivity -> verdict -> belief update."""
    if not competing_mechanisms:
        raise ValueError("competing_mechanisms must contain at least one candidate")

    normalized_mechs = [_normalize_mechanism_spec(m, idx=i) for i, m in enumerate(competing_mechanisms)]
    coi_ranking = cost_of_information(normalized_mechs)
    ranked_names = [r["name"] for r in coi_ranking]
    mech_by_name = {m["name"]: m for m in normalized_mechs}

    selected_names = ranked_names if run_all_mechanisms else ranked_names[:1]
    selected_mechs = [mech_by_name[n] for n in selected_names]

    base_name, base_fn, _ = _normalize_arm(baseline, "baseline")
    runner_map: dict[str, Callable[..., Any]] = {base_name: base_fn}
    for m in selected_mechs:
        fn = m.get("fn")
        if not callable(fn):
            raise TypeError(f"Mechanism {m['name']!r} missing callable 'fn'")
        runner_map[m["fn_name"]] = fn
        runner_map[m["name"]] = fn

    neg_name = ""
    if negative_control is not None:
        neg_name, neg_fn, _ = _normalize_arm(negative_control, "negative_control")
        if neg_name == base_name:
            neg_name = "negative_control"
        runner_map[neg_name] = neg_fn

    prepare(
        experiment_id,
        hypothesis,
        selected_mechs,
        base_name,
        rejection_criteria=rejection_criteria,
        budget_ms=budget_ms,
        seed=seed,
        n_trials=n_trials,
        negative_control_fn_name=neg_name,
        higher_is_better=higher_is_better,
        hypothesis_key=hypothesis_key,
        overwrite=overwrite,
        paths=paths,
        omega_home=omega_home,
    )

    if source_receipts:
        for sr in source_receipts:
            record_source_receipt(
                experiment_id,
                str(sr["url_or_path"]),
                sr["content_bytes"],
                str(sr.get("method", "direct_observation")),
                str(sr.get("source_family", "primary_measurement")),
                paths=paths,
                omega_home=omega_home,
            )

    res = resume(
        experiment_id,
        runner_map,
        inputs=inputs,
        enforce_budget=False,
        auto_complete=False,
        paths=paths,
        omega_home=omega_home,
    )

    # Run ablation and sensitivity analysis on the top-ranked (or best) candidate mechanism
    lead_mech = selected_mechs[0]
    lead_fn = lead_mech["fn"]
    lead_ab_comps = ablation_components if ablation_components is not None else lead_mech.get("ablation_components")
    lead_sens_params = sensitivity_params if sensitivity_params is not None else (
        lead_mech.get("sensitivity_params") or lead_mech.get("params") or None
    )

    ablation_out = run_ablation(
        lead_fn,
        inputs=inputs,
        components=lead_ab_comps,
        base_params=lead_mech.get("params"),
        higher_is_better=higher_is_better,
        seed=seed,
    )

    st_pre = status(experiment_id, paths=paths, omega_home=omega_home)
    base_mean = (st_pre["variance_stats"].get(base_name) or {}).get("mean")
    sensitivity_out = run_sensitivity_analysis(
        lead_fn,
        inputs=inputs,
        base_params=lead_sens_params,
        baseline_mean=base_mean,
        higher_is_better=higher_is_better,
        seed=seed,
    )

    final = complete_or_reject(
        experiment_id,
        hypothesis_key=hypothesis_key,
        prior_prob=prior_prob,
        source_reliability=source_reliability,
        sensitivity_results=sensitivity_out,
        ablation_results=ablation_out,
        update_belief_ledger=True,
        paths=paths,
        omega_home=omega_home,
    )
    final["coi_ranking"] = coi_ranking
    final["selected_mechanism"] = selected_names[0]
    final["selected_mechanisms"] = selected_names
    final["trials_executed"] = res["completed_now"]
    return final


# ---------------------------------------------------------------------------
# Runnable Self-Check
# ---------------------------------------------------------------------------


def _self_check() -> dict[str, Any]:
    import tempfile

    base_tmp = os.environ.get("TMPDIR") or os.path.join(os.path.expanduser("~"), ".antigem", "vfs")
    os.makedirs(base_tmp, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="omega_exp_lab_", dir=base_tmp) as tmp_home:
        def _runner_baseline(trial_index: int = 0, seed: int = 42) -> float:
            rng = random.Random(seed + 1000 + trial_index)
            return 100.0 + rng.gauss(0.0, 1.5)

        def _runner_fast_cache(trial_index: int = 0, seed: int = 42, params: Mapping[str, Any] | None = None) -> float:
            rng = random.Random(seed + 2000 + trial_index)
            p = dict(params or {})
            if p.get("ablate") == "cache_index":
                return 99.5 + rng.gauss(0.0, 1.2)
            gain = 22.0 * (float(p.get("prefetch_depth", 1.0)) / 1.0)
            return 100.0 - gain + rng.gauss(0.0, 1.2)

        def _runner_neg_control(trial_index: int = 0, seed: int = 42) -> float:
            rng = random.Random(seed + 3000 + trial_index)
            return 100.2 + rng.gauss(0.0, 1.5)

        exp_id = "selfcheck_sigkill_resume"
        prepare(
            exp_id,
            "Cache-indexed fast lookup reduces p95 latency by >=15ms",
            [{"name": "fast_cache", "expected_info_gain": 0.9, "cost_ms": 4.0, "params": {"prefetch_depth": 1.0}}],
            "baseline",
            rejection_criteria={"min_lift": 5.0, "min_effect_size": 0.8, "max_p_value": 0.05},
            seed=17,
            n_trials=5,
            higher_is_better=False,
            omega_home=tmp_home,
        )
        receipt = record_source_receipt(
            exp_id,
            "https://example.org/primary-benchmark.json",
            b'{"benchmark":"lookup_p95","unit":"ms"}',
            "primary_benchmark",
            "local_microbench_suite",
            omega_home=tmp_home,
        )

        runners = {
            "baseline": _runner_baseline,
            "fast_cache": _runner_fast_cache,
            "negative_control": _runner_neg_control,
        }
        part1 = resume(exp_id, runners, max_trials=4, omega_home=tmp_home)
        mid_st = status(exp_id, omega_home=tmp_home)
        assert mid_st["interrupted_mid_flight"] is True
        assert mid_st["completed_count"] == 4

        part2 = resume(exp_id, runners, omega_home=tmp_home)
        # Idempotency check: re-recording already committed trial_index=0 must not duplicate
        dup = record_trial(exp_id, 0, "baseline", 9999.0, omega_home=tmp_home)
        assert dup["duplicate_ignored"] is True

        verdict_res = complete_or_reject(exp_id, omega_home=tmp_home)
        assert verdict_res["verdict"] == "RETAIN", f"Unexpected verdict: {verdict_res}"

        # Contaminated negative control check
        contam = run_discriminating_experiment(
            "selfcheck_contam",
            "Contamination guard catches spurious negative control lift",
            [{"name": "cand_x", "fn": lambda trial_index=0: 120.0 + (trial_index % 3) * 0.2, "expected_info_gain": 0.8, "cost_ms": 2.0}],
            baseline=lambda trial_index=0: 100.0 + (trial_index % 3) * 0.2,
            negative_control=lambda trial_index=0: 118.0 + (trial_index % 3) * 0.2,
            n_trials=5,
            seed=99,
            higher_is_better=True,
            omega_home=tmp_home,
        )
        assert contam["verdict"] == "REJECT"
        assert contam["negative_control"]["contaminated"] is True

        # Insufficient samples check (n < 3 must return "insufficient_samples")
        insuff = summarize_samples([10.0, 12.0])
        assert insuff["status"] == "insufficient_samples"

        # Stall -> PIVOT_REQUIRED after >= 2 non-improving rounds
        for r_idx in range(2):
            run_discriminating_experiment(
                f"selfcheck_stall_{r_idx}",
                "Stalled hypothesis triggers representation pivot",
                [{"name": "weak", "fn": lambda trial_index=0: 100.0 + (trial_index % 2) * 0.1, "expected_info_gain": 0.6, "cost_ms": 5.0}],
                baseline=lambda trial_index=0: 100.0 + (trial_index % 2) * 0.1,
                negative_control=lambda trial_index=0: 100.0,
                hypothesis_key="stalled_hyp_key",
                n_trials=5,
                seed=7 + r_idx,
                omega_home=tmp_home,
            )
        b_state = get_belief("stalled_hyp_key", omega_home=tmp_home)
        assert b_state["latest"]["verdict"] == "PIVOT_REQUIRED"

        return {
            "ok": True,
            "partial_completed": part1["completed_now"],
            "resumed_completed": part2["completed_now"],
            "interrupted_mid_flight_detected": mid_st["interrupted_mid_flight"],
            "duplicate_ignored": dup["duplicate_ignored"],
            "receipt_sha256": receipt["sha256"][:16],
            "clean_verdict": verdict_res["verdict"],
            "contaminated_verdict": contam["verdict"],
            "insufficient_samples_status": insuff["status"],
            "stall_verdict": b_state["latest"]["verdict"],
        }


if __name__ == "__main__":
    print(json.dumps(_self_check(), indent=2, sort_keys=True))
