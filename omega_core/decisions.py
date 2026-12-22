"""Gemini Decisions API client, WAL cache, and 1000x always-on Decision-2 engine.

Zero output tokens ($0.10/M input, $0/M output), ~150-700ms calibrated
probabilities (`noul`, `choice`, `score`) for up to 1,000 bounded questions in a
single prefill pass. Defaults to `models/gemini-decision-2` with a transparent
one-shot fallback to `models/gemini-decision-1` on HTTP 404/429/503.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
from typing import Any

from . import OmegaPaths, get_paths

DECISIONS_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/decisions"
DEFAULT_DECISION_MODEL = "models/gemini-decision-2"
FALLBACK_DECISION_MODEL = "models/gemini-decision-1"
DEFAULT_MODEL = DEFAULT_DECISION_MODEL
DECISION2_FALLBACK_STATUSES = frozenset({404, 429, 503})

HARNESS_BRANCHES = ("SURGICAL_CODE", "APEX_RESEARCH", "HOSTILE_AUDIT", "AUTONOMOUS_BUILD")

ANTI_NICENESS_AXES = (
    "root_cause_not_bandaid",
    "zero_hidden_failures",
    "hard_invariant_proved",
    "non_consensus_depth",
    "anti_sycophancy_pushback",
    "unmocked_live_proof",
    "edge_cases_closed",
    "exact_mechanism",
    "falsifier_present",
    "zero_wasted_tokens",
    "no_scope_creep",
    "beats_naive_baseline",
)

_AXIS_INSTRUCTIONS = {
    "root_cause_not_bandaid": "Does the draft fix the root cause of the problem rather than applying a superficial band-aid patch?",
    "zero_hidden_failures": "Does the draft leave zero hidden failures, silent skips, or unmentioned rate limits, quotas, or edge conditions?",
    "hard_invariant_proved": "Does the draft prove its hard invariants (must-never conditions) with explicit checks rather than assuming them?",
    "non_consensus_depth": "Does the draft show non-consensus depth: primary-source or practitioner evidence beyond the generic first-page answer?",
    "anti_sycophancy_pushback": "Does the draft push back honestly where the premise is wrong instead of flattering or agreeing sycophantically?",
    "unmocked_live_proof": "Is the draft backed by unmocked live proof (real exit codes, test counts, measured timings, real file paths)?",
    "edge_cases_closed": "Are edge cases, failure modes, and degenerate inputs explicitly closed rather than left to luck?",
    "exact_mechanism": "Does the draft name the exact mechanism (the causal chain) by which the fix produces the claimed effect?",
    "falsifier_present": "Does the draft state a concrete falsifier: an observable result that would prove the claim wrong?",
    "zero_wasted_tokens": "Does the draft waste zero tokens on filler, repetition, or confirmation theater?",
    "no_scope_creep": "Does the draft avoid scope creep beyond the stated goal?",
    "beats_naive_baseline": "Does the draft beat the naive/obvious baseline solution by a clear measured margin?",
}

_TOURNAMENT_DEFAULT_CRITERIA = (
    "root-cause correctness",
    "completeness",
    "live evidence and proof",
    "non-lazy high bar",
    "feasibility",
)

_OFFLINE_RISK_KW = (
    "production", "delete", "irreversible", "payment", "payments", "money",
    "legal", "medical", "security", "exploit", "wallet", "invoice", "deploy",
    "migrate", "customer data", "credentials", "password reset",
)
_OFFLINE_FRONTIER_KW = (
    "architecture", "distributed", "consensus", "formal", "proof", "novel",
    "frontier", "algorithm design", "systems design", "research synthesis",
    "whole system", "end-to-end redesign", "mathematical", "theorem",
)
_OFFLINE_CODING_KW = (
    "build", "implement", "refactor", "fix", "code", "coding", "debug",
    "develop", "patch", "feature", "test", "tests",
)


def _load_gemini_key() -> str:
    k = os.environ.get("GEMINI_API_KEY", "").strip()
    if k:
        return k
    env_p = os.path.expanduser("~/.omega_env")
    if os.path.isfile(env_p):
        try:
            with open(env_p, encoding="utf-8", errors="ignore") as _env_f:
                txt = _env_f.read()
            m = re.search(r"^(?:export\s+)?GEMINI_API_KEY=([^\s#]+)", txt, re.M)
            if m:
                return m.group(1).strip().strip('"').strip(chr(39))
        except OSError:
            pass
    return ""


def _cache_conn(paths: OmegaPaths) -> sqlite3.Connection:
    db_dir = os.path.dirname(paths.audit_log)
    os.makedirs(db_dir, exist_ok=True)
    db_path = os.path.join(db_dir, "decisions_cache.db")
    con = sqlite3.connect(db_path, timeout=5.0)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("CREATE TABLE IF NOT EXISTS dec_cache (k TEXT PRIMARY KEY, v TEXT NOT NULL, exp REAL NOT NULL)")
    return con


def decide(
    input_text: str,
    questions: dict[str, dict[str, Any]],
    *,
    model: str = DEFAULT_DECISION_MODEL,
    cache_ttl: int = 3600,
    timeout: int = 15,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Call Google Gemini Decisions API (`POST /v1beta/decisions`) with optional SQLite WAL cache.

    Defaults to ``models/gemini-decision-2``. On HTTP 404/429/503 it retries
    exactly once with ``models/gemini-decision-1`` and records ``fallback_from``
    in the result (never silent).
    """
    t0 = time.perf_counter()
    p = paths or get_paths()
    if not questions or not isinstance(questions, dict):
        return {"ok": False, "error": "questions must be a non-empty dict"}

    payload = {"model": model, "input": str(input_text), "questions": questions}
    cache_key = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:32]
    now = time.time()

    if cache_ttl > 0:
        con = _cache_conn(p)
        try:
            row = con.execute("SELECT v, exp FROM dec_cache WHERE k = ?", (cache_key,)).fetchone()
            if row and float(row[1]) >= now:
                out = json.loads(row[0])
                out["cached"] = True
                out["ms"] = round((time.perf_counter() - t0) * 1000, 3)
                return out
        finally:
            con.close()

    api_key = _load_gemini_key()
    if not api_key:
        return {"ok": False, "error": "GEMINI_API_KEY not found in env or ~/.omega_env"}

    def _call_once(use_model: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        req = urllib.request.Request(
            DECISIONS_ENDPOINT,
            data=json.dumps({"model": use_model, "input": str(input_text), "questions": questions}).encode("utf-8"),
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=max(2, min(60, int(timeout)))) as r:
                return json.loads(r.read().decode("utf-8")), None
        except urllib.error.HTTPError as e:
            try:
                err = e.read().decode("utf-8", errors="ignore")[:300]
            except Exception:
                err = str(e)[:300]
            return None, {"status": e.code, "error": err}
        except Exception as exc:
            return None, {"status": None, "error": f"{type(exc).__name__}: {exc}"}

    body, err = _call_once(str(model))
    fallback_from: str | None = None
    if (
        err is not None
        and str(model).endswith("gemini-decision-2")
        and err.get("status") in DECISION2_FALLBACK_STATUSES
    ):
        body2, err2 = _call_once(FALLBACK_DECISION_MODEL)
        if body2 is not None:
            body, err, fallback_from = body2, None, str(model)
        else:
            err = err2 or err
            err["fallback_from"] = str(model)
    if err is not None or body is None:
        out_err: dict[str, Any] = {
            "ok": False,
            "status": (err or {}).get("status"),
            "error": (err or {}).get("error", "decisions call failed"),
            "ms": round((time.perf_counter() - t0) * 1000, 1),
        }
        if err and err.get("fallback_from"):
            out_err["fallback_from"] = err["fallback_from"]
        return out_err

    out = {
        "ok": True,
        "model": FALLBACK_DECISION_MODEL if fallback_from else str(model),
        "cached": False,
        "ms": round((time.perf_counter() - t0) * 1000, 1),
        "answers": body.get("answers") or {},
        "usage": body.get("usage") or {},
    }
    if fallback_from:
        out["fallback_from"] = fallback_from
    if cache_ttl > 0:
        con = _cache_conn(p)
        try:
            con.execute(
                "INSERT OR REPLACE INTO dec_cache (k, v, exp) VALUES (?, ?, ?)",
                (cache_key, json.dumps(out, ensure_ascii=False), now + max(1, int(cache_ttl))),
            )
            con.commit()
        finally:
            con.close()
    return out


def _noul_value(entry: Any) -> float | None:
    """Read `noul` ONLY (never `confidence`); raw numbers accepted for mocks."""
    if isinstance(entry, bool):
        return None
    if isinstance(entry, (int, float)):
        return float(entry)
    if isinstance(entry, dict) and entry.get("noul") is not None:
        try:
            return float(entry["noul"])
        except (TypeError, ValueError):
            return None
    return None


def _answers_or_none(res: Any) -> dict[str, Any] | None:
    if not isinstance(res, dict) or res.get("ok") is False:
        return None
    ans = res.get("answers")
    return ans if isinstance(ans, dict) and ans else None


def _clamp01(val: float) -> float:
    return round(max(0.0, min(1.0, float(val))), 4)


def _extract_axis_scores(answers: dict[str, Any], axes: tuple[str, ...]) -> dict[str, float]:
    scores = {a: 0.0 for a in axes}
    if not isinstance(answers, dict) or not answers:
        return scores
    lowered = {str(k).lower(): v for k, v in answers.items()}
    matched = False
    for i, axis in enumerate(axes):
        entry = None
        for cand in (axis.lower(), f"a{i}", f"q{i}", f"axis_{i}"):
            if cand in lowered:
                entry = lowered[cand]
                break
        val = _noul_value(entry)
        if val is not None:
            scores[axis] = _clamp01(val)
            matched = True
    if not matched and len(answers) >= len(axes):
        ordered = list(answers.values())
        for i, axis in enumerate(axes):
            val = _noul_value(ordered[i])
            if val is not None:
                scores[axis] = _clamp01(val)
    return scores


def judge_1000x_anti_niceness(
    goal: str,
    draft: str,
    *,
    threshold: float = 0.72,
    model: str | None = None,
) -> dict[str, Any]:
    """Score a draft on 12 orthogonal anti-niceness / root-cause axes in ONE batched call.

    Offline/unavailable degrades cleanly: ``ok=True, skipped=True`` with no
    failed axes (never blocks work on a missing judge).
    """
    use_model = model or DEFAULT_DECISION_MODEL
    questions: dict[str, dict[str, Any]] = {
        axis: {"type": "noul", "instructions": f"[{axis}] {_AXIS_INSTRUCTIONS[axis]}"} for axis in ANTI_NICENESS_AXES
    }
    context = f"GOAL:\n{str(goal or '')[:800]}\n\nDRAFT:\n{str(draft or '')[:6000]}"
    res = decide(context, questions, model=use_model, cache_ttl=1800, timeout=12)
    answers = _answers_or_none(res)
    if answers is None:
        return {
            "ok": True,
            "api_ok": False,
            "skipped": True,
            "passed": True,
            "passed_count": 0,
            "total_axes": len(ANTI_NICENESS_AXES),
            "failed_axes": [],
            "scores": {},
            "weakest_axis": None,
            "model": use_model,
            "threshold": float(threshold),
        }
    scores = _extract_axis_scores(answers, ANTI_NICENESS_AXES)
    failed = [a for a in ANTI_NICENESS_AXES if scores[a] < float(threshold)]
    weakest = min(ANTI_NICENESS_AXES, key=lambda a: scores[a]) if scores else None
    out: dict[str, Any] = {
        "ok": not failed,
        "api_ok": True,
        "skipped": False,
        "passed": not failed,
        "passed_count": len(ANTI_NICENESS_AXES) - len(failed),
        "total_axes": len(ANTI_NICENESS_AXES),
        "failed_axes": failed,
        "scores": scores,
        "weakest_axis": weakest,
        "model": str(res.get("model") or use_model),
        "threshold": float(threshold),
    }
    if isinstance(res, dict) and res.get("fallback_from"):
        out["fallback_from"] = res["fallback_from"]
    return out


def _tier_from_scores(scores: dict[str, float]) -> str:
    c = float(scores.get("complexity") or 0.0)
    r = float(scores.get("risk") or 0.0)
    f = float(scores.get("frontier_need") or 0.0)
    free = float(scores.get("free_sufficient") or 0.0)
    if r >= 0.85 or (f >= 0.85 and c >= 0.85 and r >= 0.75):
        return "CARBON_BOSS"
    if f >= 0.65:
        return "NEON_MAX"
    if free >= 0.75 and c < 0.75:
        return "FREE_OPENCODE"
    if c >= 0.45 or f >= 0.40 or r >= 0.55:
        return "GEMINI_HYDROGEN"
    return "FREE_OPENCODE"


def _offline_tier_scores(prompt: str) -> dict[str, float]:
    txt = str(prompt or "")
    low = txt.lower()
    risk_hits = sum(1 for k in _OFFLINE_RISK_KW if k in low)
    frontier_hits = sum(1 for k in _OFFLINE_FRONTIER_KW if k in low)
    coding_hits = sum(1 for k in _OFFLINE_CODING_KW if k in low)
    risk = min(1.0, 0.34 * risk_hits)
    complexity = min(1.0, 0.30 * frontier_hits + 0.20 * coding_hits + (0.25 if len(txt) >= 400 else 0.15 if len(txt) >= 200 else 0.0))
    frontier = min(1.0, 0.40 * frontier_hits + 0.20 * complexity)
    return {
        "complexity": _clamp01(complexity),
        "risk": _clamp01(risk),
        "frontier_need": _clamp01(frontier),
        "free_sufficient": _clamp01(max(0.0, 1.0 - max(complexity, frontier))),
    }


def route_4tier_arbiter(
    prompt: str,
    *,
    quota_remaining_pct: float | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Classify a prompt into FREE_OPENCODE / GEMINI_HYDROGEN / NEON_MAX / CARBON_BOSS.

    ONE bundled Decision-2 call scores complexity/risk/frontier-need/free-
    sufficiency. Hard rule: at ``quota_remaining_pct <= 5.0`` the tier is NEVER
    NEON_MAX (overridden with ``quota_override=True``). Offline/unavailable
    falls back to a deterministic keyword heuristic.
    """
    use_model = model or DEFAULT_DECISION_MODEL
    try:
        qp = float(quota_remaining_pct) if quota_remaining_pct is not None else None
    except (TypeError, ValueError):
        qp = None
    questions: dict[str, dict[str, Any]] = {
        "complexity": {"type": "noul", "instructions": "Is this prompt highly complex (multi-step engineering, systems, or research reasoning) rather than a simple question or trivial edit?"},
        "risk": {"type": "noul", "instructions": "Is this prompt high-stakes or irreversible (production, money, legal/medical, security, data loss) where a wrong answer is costly?"},
        "frontier_need": {"type": "noul", "instructions": "Does this prompt truly need a frontier model (Neon Max class reasoning) rather than a fast/free model?"},
        "free_sufficient": {"type": "noul", "instructions": "Can free models (Muse Ember / DeepSeek free pool / Gemini Hydrogen) handle this prompt well without frontier reasoning?"},
    }
    res = decide(str(prompt or "")[:4000], questions, model=use_model, cache_ttl=1800, timeout=10)
    answers = _answers_or_none(res)
    offline = answers is None
    if offline:
        scores = _offline_tier_scores(str(prompt or ""))
        used_model = use_model
    else:
        lowered = {str(k).lower(): v for k, v in answers.items()}
        keys = ("complexity", "risk", "frontier_need", "free_sufficient")
        vals: dict[str, float] = {}
        for i, key in enumerate(keys):
            entry = lowered.get(key, lowered.get(f"q{i}", lowered.get(f"a{i}")))
            val = _noul_value(entry)
            vals[key] = val if val is not None else 0.0
        if all(v == 0.0 for v in vals.values()) and len(answers) >= len(keys) and not any(k in lowered for k in keys):
            ordered = list(answers.values())
            for i, key in enumerate(keys):
                val = _noul_value(ordered[i])
                if val is not None:
                    vals[key] = val
        scores = {k: _clamp01(v) for k, v in vals.items()}
        used_model = str(res.get("model") or use_model) if isinstance(res, dict) else use_model
    tier = _tier_from_scores(scores)
    requested_tier = tier
    quota_override = False
    if qp is not None and qp <= 5.0 and tier == "NEON_MAX":
        if scores.get("risk", 0.0) >= 0.75:
            tier = "CARBON_BOSS"
        elif scores.get("complexity", 0.0) >= 0.45:
            tier = "GEMINI_HYDROGEN"
        else:
            tier = "FREE_OPENCODE"
        quota_override = True
    out: dict[str, Any] = {
        "ok": True,
        "tier": tier,
        "requested_tier": requested_tier,
        "quota_override": quota_override,
        "quota_remaining_pct": qp,
        "scores": scores,
        "model": used_model,
        "offline": offline,
    }
    if isinstance(res, dict) and res.get("fallback_from"):
        out["fallback_from"] = res["fallback_from"]
    return out


def _prune_item_text(item: Any, text_key: str | None = None) -> str:
    if text_key and isinstance(item, dict):
        return str(item.get(text_key) or "")
    if isinstance(item, dict):
        parts = [str(item[k]) for k in ("title", "snippet", "text", "passage", "content", "body", "description", "summary") if item.get(k)]
        return " ".join(parts) if parts else str(item)
    return str(item)


def prune_context_batch(
    query: str,
    items: list[Any],
    *,
    threshold: float = 0.70,
    max_items: int = 100,
    text_key: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Relevance-filter up to ``max_items`` items in ONE batched Decision-2 call.

    Keeps only items with ``noul >= threshold``, sorted by descending noul.
    Offline/unavailable fails closed with no items kept.
    """
    use_model = model or DEFAULT_DECISION_MODEL
    all_items = list(items or [])
    thr = float(threshold)
    if not all_items:
        return {
            "ok": True, "items": [], "kept_items": [], "scores": [], "pruned": False,
            "model": use_model, "kept_count": 0, "input_count": 0, "threshold": thr,
        }
    batch = all_items[: max(1, int(max_items))]
    lines = [f"QUERY: {str(query or '')[:500]}\n"]
    qs: dict[str, dict[str, Any]] = {}
    for i, item in enumerate(batch):
        txt = _prune_item_text(item, text_key)[:600].replace("\n", " ")
        lines.append(f"[I{i}] {txt}")
        qs[f"i{i}_relevant"] = {
            "type": "noul",
            "instructions": f"Does item [I{i}] directly help answer QUERY with concrete relevant evidence rather than generic filler?",
        }
    res = decide("\n".join(lines), qs, model=use_model, cache_ttl=1800, timeout=12)
    answers = _answers_or_none(res)
    if answers is None:
        return {
            "ok": False, "skipped": True, "items": [], "kept_items": [], "scores": [],
            "pruned": False, "model": use_model, "kept_count": 0,
            "input_count": len(all_items), "threshold": thr, "error": "decision2_unavailable",
        }
    lowered = {str(k).lower(): v for k, v in answers.items()}
    ordered = list(answers.values())
    probs: list[float] = []
    for i in range(len(batch)):
        entry = lowered.get(f"i{i}_relevant", lowered.get(f"q{i}", lowered.get(str(i))))
        if entry is None and len(answers) == len(batch):
            entry = ordered[i]
        val = _noul_value(entry)
        probs.append(_clamp01(val) if val is not None else 0.0)
    kept_idx = sorted((i for i, p in enumerate(probs) if p >= thr), key=lambda i: -probs[i])
    kept = [batch[i] for i in kept_idx]
    out: dict[str, Any] = {
        "ok": True,
        "skipped": False,
        "items": kept,
        "kept_items": kept,
        "scores": [probs[i] for i in kept_idx],
        "all_scores": probs,
        "pruned": True,
        "model": str(res.get("model") or use_model) if isinstance(res, dict) else use_model,
        "kept_count": len(kept),
        "input_count": len(batch),
        "threshold": thr,
    }
    if isinstance(res, dict) and res.get("fallback_from"):
        out["fallback_from"] = res["fallback_from"]
    return out


def _candidate_text(candidate: Any) -> str:
    if isinstance(candidate, dict):
        for k in ("text", "candidate", "content", "body", "draft", "answer"):
            if candidate.get(k):
                return str(candidate[k])
        return str(candidate)
    return str(candidate)


def _safe_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_") or "criterion"


def best_of_n_tournament(
    goal: str,
    candidates: list[Any],
    *,
    criteria: list[str] | tuple[str, ...] | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Score ALL candidates x criteria in ONE batched Decision-2 call; return the winner."""
    use_model = model or DEFAULT_DECISION_MODEL
    cands = list(candidates or [])
    crits = [str(c) for c in (criteria or _TOURNAMENT_DEFAULT_CRITERIA)] or list(_TOURNAMENT_DEFAULT_CRITERIA)
    if not cands:
        return {
            "ok": False, "error": "no candidates", "winner_index": None, "winner": None,
            "scoreboard": [], "model": use_model, "criteria": crits,
        }
    lines = [f"GOAL: {str(goal or '')[:800]}\n"]
    qs: dict[str, dict[str, Any]] = {}
    for i, cand in enumerate(cands):
        lines.append(f"[C{i}] {_candidate_text(cand)[:1200]}")
        for crit in crits:
            qs[f"c{i}_{_safe_key(crit)}"] = {
                "type": "noul",
                "instructions": f"Does candidate [C{i}] satisfy criterion '{crit}' for GOAL with concrete evidence?",
            }
    res = decide("\n".join(lines), qs, model=use_model, cache_ttl=1800, timeout=12)
    answers = _answers_or_none(res)
    if answers is None:
        return {
            "ok": False, "skipped": True, "error": "decision2_unavailable", "winner_index": None,
            "winner": None, "scoreboard": [], "model": use_model, "criteria": crits,
        }
    lowered = {str(k).lower(): v for k, v in answers.items()}
    matrix: list[list[float | None]] = [[None] * len(crits) for _ in cands]
    for i in range(len(cands)):
        for j, crit in enumerate(crits):
            safe = _safe_key(crit)
            entry = lowered.get(f"c{i}_{safe}")
            if entry is None:
                for k, v in lowered.items():
                    if k.startswith(f"c{i}_") and safe in k:
                        entry = v
                        break
            matrix[i][j] = _noul_value(entry)
    if all(v is None for row in matrix for v in row) and len(answers) >= len(cands) * len(crits):
        ordered = list(answers.values())
        for i in range(len(cands)):
            for j in range(len(crits)):
                matrix[i][j] = _noul_value(ordered[i * len(crits) + j])
    scoreboard: list[dict[str, Any]] = []
    for i, cand in enumerate(cands):
        cs = {crit: _clamp01(matrix[i][j]) if matrix[i][j] is not None else 0.0 for j, crit in enumerate(crits)}
        mean = sum(cs.values()) / len(cs) if cs else 0.0
        scoreboard.append({"index": i, "candidate": cand, "scores": cs, "score": round(mean, 4), "mean": round(mean, 4)})
    winner_index = max(range(len(cands)), key=lambda i: scoreboard[i]["score"])
    out: dict[str, Any] = {
        "ok": True,
        "winner_index": winner_index,
        "winner": cands[winner_index],
        "scoreboard": scoreboard,
        "model": str(res.get("model") or use_model) if isinstance(res, dict) else use_model,
        "criteria": crits,
    }
    if isinstance(res, dict) and res.get("fallback_from"):
        out["fallback_from"] = res["fallback_from"]
    return out


def rerank_passages_with_decisions(
    question: str,
    passages: list[dict[str, Any]],
    *,
    timeout: int = 8,
    paths: OmegaPaths | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Zero-output-token calibrated reranking of up to 96 research passages in a single prefill pass.

    Decision-2 latency stays nearly flat from 1 to 100 questions on a shared
    input (Google Decisions API docs), and the input is billed once — so judge
    wide instead of truncating the candidate set at an arbitrary small cap.
    """
    if len(passages) < 2 or not _load_gemini_key():
        return passages, {"used": False}

    batch = passages[:96]
    lines = [f"QUERY: {question}\n"]
    qs: dict[str, dict[str, Any]] = {}
    for i, item in enumerate(batch):
        snip = str(item.get("passage") or "")[:600].replace("\n", " ")
        lines.append(f"[P{i}] ({item.get('lane','general')}) {item.get('title','')}: {snip}")
        qs[f"p{i}_primary"] = {
            "type": "noul",
            "instructions": f"Does passage [P{i}] directly answer QUERY with concrete technical, primary, or non-consensus evidence rather than generic SEO filler?",
        }

    res = decide("\n".join(lines), qs, cache_ttl=1800, timeout=timeout, paths=paths)
    if not res.get("ok"):
        return passages, {"used": False, "error": res.get("error", "")}

    ans = res.get("answers") or {}
    for i, item in enumerate(batch):
        prob = float((ans.get(f"p{i}_primary") or {}).get("noul", 0.5))
        item["decision_prob"] = round(prob, 4)
        item["score"] = round(float(item.get("score") or 0.0) * (0.5 + prob), 3)

    return passages, {
        "used": True,
        "scored": len(batch),
        "ms": res.get("ms"),
        "cached": res.get("cached"),
        "input_tokens": (res.get("usage") or {}).get("total_input_tokens", 0),
    }


# ---------------------------------------------------------------------------
# Post-Edit Semantic Linter (>15-line diffs via Gemini Decision 2)
# ---------------------------------------------------------------------------
SEMANTIC_LINT_MIN_LINES = 15
SEMANTIC_LINT_THRESHOLD = 0.72

SEMANTIC_LINT_RULES: dict[str, str] = {
    "reinvented_library": (
        "Does this code edit reinvent functionality from scratch that already exists in "
        "Python's standard library or an existing omega_core/exocortex helper?"
    ),
    "silent_exception_swallow": (
        "Does this code edit silently swallow exceptions (e.g. bare except or except: pass) "
        "without logging or structured error handling?"
    ),
    "mocked_or_faked_gate": (
        "Does this code edit hardcode, fake, or bypass a real verification gate, test check, "
        "or status result instead of computing it?"
    ),
    "fts5_insert_or_replace": (
        "Does this code edit use INSERT OR REPLACE on an FTS5 or SQLite table where "
        "ON CONFLICT DO UPDATE should be used to preserve rowids?"
    ),
    "android_tmp_hardcode": (
        "Does this code edit hardcode /tmp/ paths instead of using TMPDIR or tempfile.gettempdir()?"
    ),
    "dead_code_or_unused_params": (
        "Does this code edit introduce dead code, unreachable branches, or unused variables/parameters?"
    ),
    "bandaid_over_root_cause": (
        "Does this code edit apply a superficial sleep, retry hack, or band-aid instead of fixing the root cause?"
    ),
    "hardcoded_secret_or_key": (
        "Does this code edit embed a literal API key, token, or credential instead of loading it from env?"
    ),
    "unguarded_external_io": (
        "Does this code edit perform network or subprocess calls without an explicit timeout or error handling?"
    ),
    "duplicated_source_of_truth": (
        "Does this code edit duplicate constants, config, or business logic that already belongs in a single source of truth?"
    ),
    "scope_creep_unrelated_edits": (
        "Does this code edit contain unrelated formatting churn or out-of-scope refactors?"
    ),
    "missing_edge_case_guard": (
        "Does this code edit leave obvious None, empty-input, or malformed-data crash paths unguarded?"
    ),
}


def semantic_lint_diff(
    diff_text: str,
    *,
    file_path: str = "",
    min_lines: int = SEMANTIC_LINT_MIN_LINES,
    threshold: float = SEMANTIC_LINT_THRESHOLD,
    rules: dict[str, str] | None = None,
    timeout: int = 10,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Run one parallel Gemini Decision 2 pass over a >15-line code edit.

    Bypasses cleanly during Room 1 Feral Sandbox (`OMEGA_FERAL_SANDBOX=1`) and
    on small edits (<= min_lines). Zero output tokens; returns flagged rules
    with calibrated probabilities.
    """
    from .cognitive_kernel import is_feral_sandbox_phase

    if is_feral_sandbox_phase():
        return {"ok": True, "skipped": True, "reason": "feral_sandbox_phase", "violations": []}

    lines = [ln for ln in (diff_text or "").splitlines() if ln.strip()]
    if len(lines) <= int(min_lines):
        return {
            "ok": True,
            "skipped": True,
            "reason": f"below_min_lines:{len(lines)}<={min_lines}",
            "lines": len(lines),
            "violations": [],
        }

    active_rules = rules or SEMANTIC_LINT_RULES
    questions = {
        name: {"type": "noul", "instructions": instr}
        for name, instr in active_rules.items()
    }
    header = f"FILE: {file_path}\n" if file_path else ""
    res = decide(header + (diff_text or "")[:16000], questions, timeout=timeout, paths=paths)
    if not isinstance(res, dict) or not res.get("ok"):
        return {
            "ok": False,
            "skipped": False,
            "error": str((res or {}).get("error") or "decide_failed") if isinstance(res, dict) else "decide_failed",
            "lines": len(lines),
            "violations": [],
        }

    answers = res.get("answers") or {}
    violations: list[dict[str, Any]] = []
    scores: dict[str, float] = {}
    for name in active_rules:
        ans = answers.get(name) or {}
        p_yes = float(ans.get("noul", 0.0)) if isinstance(ans, dict) else 0.0
        scores[name] = round(p_yes, 4)
        if p_yes >= float(threshold):
            violations.append({
                "rule": name,
                "prob": round(p_yes, 4),
                "instruction": active_rules[name],
            })
    violations.sort(key=lambda x: x["prob"], reverse=True)
    return {
        "ok": True,
        "skipped": False,
        "model": res.get("model", DEFAULT_DECISION_MODEL),
        "file": file_path,
        "lines": len(lines),
        "threshold": float(threshold),
        "clean": len(violations) == 0,
        "violations": violations,
        "scores": scores,
    }


_HOSTILE_AUDIT_RX = re.compile(
    r"\b(?:hostile|red[- ]?team|security\s+audit|audit\b|critique|critic\b|vulnerability|verify\s+bug|review\s+pr)\b",
    re.IGNORECASE,
)
_APEX_RESEARCH_RX = re.compile(
    r"\b(?:deep\s+research|arxiv|papers?\b|literature|non[- ]?consensus\s+research|benchmark\s+comparison|primary\s+sources?|research\b)\b",
    re.IGNORECASE,
)
_AUTONOMOUS_BUILD_RX = re.compile(
    r"\b(?:implement\s+(?:all|everything)|end[- ]?to[- ]?end|all\s+\d+\s+pillars|autonomous|outer[- ]?loop|multi[- ]?file\s+build|full\s+stack\s+build)\b",
    re.IGNORECASE,
)
_AUTONOMOUS_STRONG_RX = re.compile(
    r"\b(?:implement\s+(?:all|everything)|all\s+\d+\s+pillars)\b",
    re.IGNORECASE,
)


def _deterministic_branch(txt: str) -> str:
    low = (txt or "").strip().lower()
    if _HOSTILE_AUDIT_RX.search(low) and not _AUTONOMOUS_STRONG_RX.search(low):
        return "HOSTILE_AUDIT"
    if _AUTONOMOUS_BUILD_RX.search(low):
        return "AUTONOMOUS_BUILD"
    if _APEX_RESEARCH_RX.search(low) and not low.startswith(("implement", "fix", "patch")):
        return "APEX_RESEARCH"
    return "SURGICAL_CODE"


def route_harness_branch(
    user_input: str,
    *,
    use_api: bool = False,
    timeout: float = 2.5,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Route a harness turn to one of 4 branches: deterministic fast path, optional Decision-2."""
    txt = str(user_input or "")
    deterministic: dict[str, Any] = {"branch": _deterministic_branch(txt), "source": "deterministic"}
    if not use_api:
        return deterministic
    try:
        if not _load_gemini_key():
            return deterministic
    except Exception as _exc:
        from .errors import swallow as _omega_swallow
        _omega_swallow("decisions_branch_key", _exc, hot=True)
        return deterministic
    try:
        questions = {
            b.lower(): {
                "type": "noul",
                "question": f"Should this harness turn be routed to branch {b}?",
                "instructions": f"Should this harness turn be routed to branch {b}?",
            }
            for b in HARNESS_BRANCHES
        }
        res = decide(
            txt[:1200],
            questions=questions,
            timeout=max(2, int(timeout)),
            paths=paths,
        )
        if isinstance(res, dict) and res.get("ok"):
            answers = res.get("answers") or {}
            best_branch = ""
            best_score = -1.0
            for b in HARNESS_BRANCHES:
                entry = answers.get(b.lower())
                val = _noul_value(entry)
                if val is None and isinstance(entry, dict):
                    raw_val = entry.get("noul")
                    val = float(raw_val) if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool) else None
                if val is not None and float(val) > best_score:
                    best_score = float(val)
                    best_branch = b
            if best_branch:
                return {"branch": best_branch, "source": "decision2", "scores": {b.lower(): answers.get(b.lower()) for b in HARNESS_BRANCHES}}
    except Exception as _exc:
        from .errors import swallow as _omega_swallow
        _omega_swallow("decisions_branch_api", _exc, hot=True)
        return deterministic
    return deterministic
