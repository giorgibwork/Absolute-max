#!/usr/bin/env python3
"""omega_arsenal — unified exocortex door for the full OMEGA cognitive arsenal.

One clean JSON door (library + CLI) over the 4 fused nuclear engines:

  alien_space (non_consensus_v2) / bayesian_engine / decision_engines /
  veriharness

State lives under ``<singularity_root>/arsenal/`` (``history.jsonl``,
``last_runs.json``, ``health.json``) using the exact ``singularity_root()``
pattern from ``mind_mirror.py``: atomic writes (tmp file in same dir +
``os.replace``), never a system temp root, and the module works both from
``Absolute-max/exocortex/`` and when copied to
``/sdcard/Documents/OmegaVault/omega_shared/exocortex/`` (it auto-adds
``~/projects/Absolute-max`` — and its own repo root when present — to
``sys.path`` so ``omega_core`` imports resolve either way).

Offline contract: every entry point runs deterministically without network
when ``--offline`` is passed or ``OMEGA_HOME`` marks an isolated sandbox;
API/503/429 failures always degrade to the engines' deterministic offline
fallbacks instead of raising.

CLI (all print clean JSON to stdout, exit 0 on success)::

    health
    apex --goal "<goal>" [--offline] [--feral]
    alien --goal "<goal>" [--offline]
    feral "<goal>" [--offline]
    prescreen --text "<copied_text>"
    bayes --topic "<topic>" [--priors '<json>'] [--evidence '<json>'] [--options '<json>']
    decide --mode eig|sprt|ergodicity|conformal|fermi [--payload '<json>']
    verify --text "<claim_or_draft>"
    status
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import tempfile
import time
from typing import Any


def _repo_root() -> str:
    """Return the Absolute-max repository root containing ``omega_core``."""
    derived = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for cand in (derived, os.path.expanduser("~/projects/Absolute-max")):
        if cand and os.path.isdir(os.path.join(cand, "omega_core")):
            return cand
    return derived or os.getcwd()


def _bootstrap_sys_path() -> None:
    """Make ``omega_core`` importable from the repo or a shared-copy location."""
    derived = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for cand in (derived, os.path.expanduser("~/projects/Absolute-max")):
        if cand and os.path.isdir(os.path.join(cand, "omega_core")) and cand not in sys.path:
            sys.path.insert(0, cand)


_bootstrap_sys_path()

ENGINE_NAMES = [
    "alien_space",
    "bayesian_engine",
    "decision_engines",
    "veriharness",
]


# ---------------------------------------------------------------------------
# Storage (exact singularity_root() pattern from mind_mirror.py)
# ---------------------------------------------------------------------------

def singularity_root() -> str:
    """Shared root: OMEGA_SHARED_ROOT > derived from OMEGA_QUEUE > sdcard > ~/.antigem/omega."""
    shared = os.environ.get("OMEGA_SHARED_ROOT")
    if shared:
        return shared
    queue = os.environ.get("OMEGA_QUEUE")
    if queue:
        return os.path.dirname(os.path.dirname(os.path.abspath(queue)))
    sdcard = "/sdcard/Documents/OmegaVault/omega_shared"
    if os.path.exists(sdcard):
        return sdcard
    return os.path.expanduser("~/.antigem/omega")


def arsenal_dir() -> str:
    return os.path.join(singularity_root(), "arsenal")


def history_path() -> str:
    return os.path.join(arsenal_dir(), "history.jsonl")


def last_runs_path() -> str:
    return os.path.join(arsenal_dir(), "last_runs.json")


def health_path() -> str:
    return os.path.join(arsenal_dir(), "health.json")


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _atomic_write_text(path: str, text: str) -> None:
    _ensure_dir(os.path.dirname(path) or ".")
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _atomic_write_json(path: str, data: Any) -> None:
    _atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True, default=str))


def _append_jsonl(path: str, record: dict) -> None:
    _ensure_dir(os.path.dirname(path) or ".")
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def _read_jsonl(path: str) -> list:
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except (json.JSONDecodeError, ValueError):
                continue
    return rows


def _read_json(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, ValueError, OSError):
        return default


def _persist(kind: str, result: dict) -> dict:
    """Append to history.jsonl + update last_runs.json (atomic). Returns result."""
    record = {"ts": time.time(), "kind": kind, "ok": bool(result.get("ok", True)), "result": result}
    _append_jsonl(history_path(), record)
    stored = _read_json(last_runs_path(), {})
    if not isinstance(stored, dict):
        stored = {}
    runs = stored.get("runs")
    if not isinstance(runs, dict):
        runs = {}
    runs[kind] = record
    stored = {"updated_ts": time.time(), "runs": runs}
    _atomic_write_json(last_runs_path(), stored)
    return result


def _maybe_json(value: Any):
    """Accept an already-parsed object or a JSON string; return parsed value."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        return json.loads(text)
    return value


# ---------------------------------------------------------------------------
# Health — real micro-invocations on all 4 fused engines (offline-safe)
# ---------------------------------------------------------------------------

def _check_alien_space() -> str:
    from omega_core import non_consensus_v2 as nc

    decomp = nc.decompose_move37_axes("probe kernel benchmark goal", use_llm=False)
    axes = decomp.get("axes") or []
    banned = decomp.get("banned_consensus") or []
    vs = nc.verbalized_sample_candidates("probe kernel benchmark goal", k=5, use_llm=False)
    winner = vs.get("alien_space_winner") or {}
    if len(axes) < 4 or len(banned) < 3 or float(winner.get("prior_p") or 1.0) > 0.15:
        raise RuntimeError(f"alien_space probe weak: axes={len(axes)} banned={len(banned)} winner={winner.get('prior_p')}")
    return f"axes={len(axes)} banned={len(banned)} tail_prior={winner.get('prior_p')}"


def _check_bayesian_engine() -> str:
    from omega_core import bayesian_engine as be

    res = be.bayesian_update(
        [{"id": "H1", "label": "route a", "prior": 0.6}, {"id": "H2", "label": "route b", "prior": 0.4}],
        [{"evidence": "probe", "likelihoods": {"H1": 0.8, "H2": 0.3}}],
        use_decision1=False,
        topic="health-probe",
    )
    posts = res.get("posteriors") or {}
    if not res.get("ok") or "H_other" not in posts or abs(sum(posts.values()) - 1.0) > 1e-6:
        raise RuntimeError(f"bayesian probe weak: {posts}")
    return f"top={res.get('top_hypothesis')} H_other={round(float(posts.get('H_other', 0.0)), 4)}"


def _check_decision_engines() -> str:
    from omega_core import decision_engines as de

    eig = de.eig_select_next_test(
        {"H1": 0.5, "H2": 0.5},
        [{"name": "t1", "cost": 1.0, "likelihoods": {"pos": {"H1": 0.9, "H2": 0.1}, "neg": {"H1": 0.1, "H2": 0.9}}}],
    )
    fermi = de.fermi_decompose([{"low": 2, "high": 4}, {"low": 3, "high": 5}])
    if not eig.get("ok") or eig.get("best_test") != "t1" or not fermi.get("ok"):
        raise RuntimeError(f"decision_engines probe weak: eig={eig.get('best_test')} fermi_ok={fermi.get('ok')}")
    return f"eig_best={eig.get('best_test')} fermi_mid={fermi.get('mid')}"


def _check_veriharness() -> str:
    from omega_core import veriharness as vh

    text = "Fixed omega_core/non_consensus_v2.py and all 12 tests pass in 30 ms"
    claims = vh.extract_claims(text)
    challenge = vh.challenge_consensus(text, claims, use_llm=False)
    if not claims or not isinstance(challenge.get("challenges"), list):
        raise RuntimeError("veriharness probe returned no claims/challenges")
    return f"claims={len(claims)} challenges={len(challenge.get('challenges') or [])}"


_ENGINE_CHECKS = {
    "alien_space": _check_alien_space,
    "bayesian_engine": _check_bayesian_engine,
    "decision_engines": _check_decision_engines,
    "veriharness": _check_veriharness,
}


def health() -> dict:
    """Live-test all 4 fused engines with real micro-invocations; write health.json."""
    engines: list[dict] = []
    for name in ENGINE_NAMES:
        t0 = time.perf_counter()
        try:
            detail = _ENGINE_CHECKS[name]()
            engines.append({
                "name": name, "ok": True, "detail": str(detail),
                "ms": round((time.perf_counter() - t0) * 1000, 3),
            })
        except Exception as exc:  # health reports, never crashes the door
            engines.append({
                "name": name, "ok": False, "detail": f"{type(exc).__name__}: {exc}"[:300],
                "ms": round((time.perf_counter() - t0) * 1000, 3),
            })
    healthy = sum(1 for e in engines if e["ok"])
    result = {
        "ok": healthy == len(ENGINE_NAMES),
        "healthy": healthy,
        "total": len(ENGINE_NAMES),
        "engines": engines,
        "root": singularity_root(),
        "arsenal_dir": arsenal_dir(),
        "ts": time.time(),
    }
    _atomic_write_json(health_path(), result)
    return _persist("health", result)


# ---------------------------------------------------------------------------
# alien — Alien Space / Move-37 (offline deterministic fallback, never crashes)
# ---------------------------------------------------------------------------

_CANONICAL_AXES = ["contract_dissolution", "control_inversion", "substrate_subsidy", "asymmetry_arbitrage"]


def _normalize_axes(axes: Any, goal: str) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for ax in axes or []:
        if not isinstance(ax, dict):
            continue
        name = str(ax.get("axis") or ax.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append({
            "axis": name,
            "angle": str(ax.get("angle") or ax.get("mechanism") or name)[:300],
            "query_en": str(ax.get("query_en") or ax.get("query") or goal[:60])[:200],
        })
    if len(out) < 4:  # supplement from the deterministic decomposition
        from omega_core import non_consensus_v2 as nc

        for ax in nc.decompose_move37_axes(goal, use_llm=False).get("axes") or []:
            if len(out) >= 4:
                break
            name = str(ax.get("axis") or "")
            if name and name not in seen:
                seen.add(name)
                out.append({
                    "axis": name,
                    "angle": str(ax.get("angle") or name)[:300],
                    "query_en": str(ax.get("query_en") or goal[:60])[:200],
                })
    return out[:4]


def _offline_alien_result(goal: str, reason: str = "") -> dict:
    from omega_core import non_consensus_v2 as nc

    decomp = nc.decompose_move37_axes(goal, use_llm=False)
    vs = nc.verbalized_sample_candidates(goal, k=5, use_llm=False)
    winner = vs.get("alien_space_winner") or {}
    cands = vs.get("candidates") or []
    survivors = []
    pool = [c for c in cands if float(c.get("prior_p") or 1.0) <= 0.15] or ([winner] if winner else [])
    for c in pool:
        survivors.append({
            "move": str(c.get("label") or winner.get("label") or goal[:80]),
            "axis": str(c.get("label") or "alien_tail")[:80],
            "mechanism": str(c.get("mechanism") or "")[:400],
            "url": "",
            "prior_p": c.get("prior_p"),
            "first_48h_test": str(c.get("falsifier") or "Ship cheapest killable prototype within 48h")[:300],
        })
    if not survivors and winner:
        survivors = [{
            "move": str(winner.get("label") or goal[:80]), "axis": "alien_tail",
            "mechanism": str(winner.get("mechanism") or "")[:400], "url": "",
            "prior_p": winner.get("prior_p"),
            "first_48h_test": str(winner.get("falsifier") or "Ship cheapest killable prototype within 48h")[:300],
        }]
    kill_log = [
        {"option": str(b)[:300], "why_killed": "Banned consensus default: mainstream/obvious answer named by Move-37 decomposition."}
        for b in (decomp.get("banned_consensus") or [])
    ]
    for c in cands:
        if float(c.get("prior_p") or 0.0) >= 0.30:
            kill_log.append({
                "option": str(c.get("label") or "")[:200],
                "why_killed": "Consensus head of distribution killed in favour of the alien tail: "
                              + str(c.get("falsifier") or "no falsifiable edge within 48h")[:250],
            })
    first_test = survivors[0].get("first_48h_test") if survivors else "Ship cheapest killable prototype within 48h"
    return {
        "ok": True,
        "goal": goal,
        "mode": "offline_fallback" if reason else "offline",
        "source": decomp.get("source") or vs.get("source") or "deterministic_move37",
        "banned_consensus": [str(b) for b in (decomp.get("banned_consensus") or [])],
        "hidden_defaults": [str(h) for h in (decomp.get("hidden_defaults") or [])],
        "axes": _normalize_axes(decomp.get("axes"), goal),
        "native_queries": {"zh": decomp.get("native_zh", ""), "ru": decomp.get("native_ru", "")},
        "survivors": survivors,
        "kill_log": kill_log,
        "candidates": cands,
        "alien_space_winner": winner,
        "first_48h_test": first_test,
        "falsification_test": first_test,
        "prosecutor_mode": "offline_deterministic",
        **({"fallback_reason": str(reason)[:300]} if reason else {}),
    }


def _run_alien(goal: str, offline: bool = False) -> dict:
    """Alien Space discovery without persisting (``alien``/``apex`` own persistence)."""
    goal = str(goal or "").strip()
    if not goal:
        return {"ok": False, "error": "goal_required"}
    if offline or os.environ.get("OMEGA_HOME"):
        return _offline_alien_result(goal)
    try:
        from omega_core import non_consensus_v2 as nc

        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as _pool:
            _f_live = _pool.submit(nc.run_non_consensus_v2, goal, use_llm=True)
            _f_vs = _pool.submit(nc.verbalized_sample_candidates, goal, k=5, use_llm=True)
            live = _f_live.result()
            vs = _f_vs.result()
        winner = vs.get("alien_space_winner") or {}
        cands = vs.get("candidates") or []
        survivors = []
        for s in live.get("survivors") or []:
            if not isinstance(s, dict):
                continue
            url = str(s.get("url") or "")
            raw_prior = s.get("prior_p")
            if raw_prior is None:
                raw_prior = 0.15 if url else 0.25
            survivors.append({
                "move": str(s.get("move") or s.get("title") or goal[:80])[:300],
                "axis": str(s.get("axis") or s.get("source") or "live")[:120],
                "mechanism": str(s.get("mechanism") or s.get("snippet") or "")[:400],
                "url": url,
                "prior_p": raw_prior,
                "first_48h_test": str(s.get("first_48h_test") or "Verify primary eligibility & ship minimal PoC in 48h")[:300],
            })
        banned = [str(b) for b in (live.get("banned_consensus") or [])]
        hidden = [str(h) for h in (live.get("hidden_defaults") or [])]
        if not banned:
            decomp_fb = nc.decompose_move37_axes(goal, use_llm=False)
            banned = [str(b) for b in (decomp_fb.get("banned_consensus") or [])]
            if not hidden:
                hidden = [str(h) for h in (decomp_fb.get("hidden_defaults") or [])]
        kill_log = [s for s in (live.get("kill_log") or []) if isinstance(s, dict)]
        if not kill_log:
            kill_log = [
                {"option": b[:300], "why_killed": "Banned consensus default: mainstream/obvious answer named by Move-37 decomposition."}
                for b in banned
            ]
            for c in cands:
                if isinstance(c, dict) and float(c.get("prior_p") or 0.0) >= 0.30:
                    kill_log.append({
                        "option": str(c.get("label") or "")[:200],
                        "why_killed": "Consensus head of distribution killed in favour of the alien tail: "
                                      + str(c.get("falsifier") or "no falsifiable edge within 48h")[:250],
                    })
        if not survivors:
            return _offline_alien_result(goal, reason="live_result_thin")
        first_test = survivors[0]["first_48h_test"]
        neg = live.get("active_negative_constraints")
        if neg is None:
            try:
                neg = nc.match_negative_constraints(goal, limit=6)
            except Exception:
                neg = []
        return {
            "ok": True,
            "goal": goal,
            "mode": "live",
            "source": "non_consensus_v2_live",
            "banned_consensus": banned,
            "hidden_defaults": hidden,
            "axes": _normalize_axes(live.get("axes"), goal),
            "native_queries": live.get("native_queries") or {"zh": "", "ru": ""},
            "active_negative_constraints": neg or [],
            "primary_evidence_count": live.get("primary_evidence_count", len(survivors)),
            "survivors": survivors,
            "kill_log": kill_log,
            "candidates": cands,
            "alien_space_winner": winner,
            "first_48h_test": first_test,
            "falsification_test": first_test,
            "prosecutor_mode": live.get("prosecutor_mode") or "live",
        }
    except Exception as exc:  # 503/429/quota/malformed: deterministic fallback, never crash
        return _offline_alien_result(goal, reason=f"{type(exc).__name__}: {exc}")


def alien(goal: str, offline: bool = False) -> dict:
    """Move-37 / Alien Space discovery; offline (or OMEGA_HOME sandbox) never networks."""
    result = _run_alien(goal, offline=offline)
    if not result.get("ok"):
        return result
    return _persist("alien", result)


def feral(goal: str, offline: bool = False) -> dict:
    """Alien Space v3 Feral Recombinator: 2-Room swarm -> Cold Guillotine.

    Offline (or OMEGA_HOME sandbox with unmocked seams) is deterministic and
    never networks; online fans out 4 feral generators in parallel.
    """
    from omega_core import non_consensus_v2 as nc

    goal = str(goal or "").strip()
    if not goal:
        return {"ok": False, "error": "goal_required"}
    result = nc.run_feral_100x_swarm(goal, offline=offline)
    if not isinstance(result, dict):
        return {"ok": False, "error": "feral_unavailable"}
    return _persist("feral", result)


def prescreen(text: str) -> dict:
    """Decision-2 clipboard pre-screen (0 output tokens).

    Scores one copied text for scout-worthiness in ONE batched Decision-2
    call (``prune_context_batch``, threshold 0.70). Offline/keyless runs
    fail closed with ``kept=False``. Persisted via ``_persist`` so
    the AntiGem watcher reads the verdict back from ``last_runs.json``;
    ``text_hash`` matches the Kotlin ``Contract.textHash`` normalization
    (lowercase, whitespace-collapsed, SHA-256 hex) for race detection.
    """
    import hashlib

    raw = str(text or "")
    normalized = " ".join(raw.lower().split())
    text_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    if not normalized:
        return _persist("prescreen", {
            "ok": False, "text_hash": text_hash, "kept": False, "score": None,
            "skipped": True, "pruned": False, "model": "", "threshold": 0.70,
            "empty": True, "error": "empty_input",
        })
    from omega_core.decisions import prune_context_batch

    verdict = prune_context_batch(
        "OMEGA scout signal: a copied repo link, tool, buyer post, or AI/tech item worth scouting",
        [raw[:2000]],
        threshold=0.70,
    )
    scores = verdict.get("all_scores") or verdict.get("scores") or []
    result = {
        "ok": bool(verdict.get("ok", False)),
        "text_hash": text_hash,
        "kept": bool(verdict.get("ok", False)) and int(verdict.get("kept_count") or 0) > 0,
        "score": scores[0] if scores else None,
        "skipped": bool(verdict.get("skipped")),
        "pruned": bool(verdict.get("pruned")),
        "model": str(verdict.get("model") or ""),
        "threshold": verdict.get("threshold"),
        "error": verdict.get("error", ""),
    }
    return _persist("prescreen", result)


def _record_feral_winner_to_om(goal: str, feral_res: dict) -> bool:
    winner = feral_res.get("proven_winner") if isinstance(feral_res, dict) else None
    if not isinstance(winner, dict) or not winner:
        return False
    _om = None
    try:
        import observational_memory as _om  # type: ignore
    except ImportError:
        try:
            from exocortex import observational_memory as _om  # type: ignore
        except Exception:
            _om = None
    if _om is None or not callable(getattr(_om, "observe", None)):
        return False
    leap = feral_res.get("unasked_100x_leap") or {}
    leap_tag = str(leap.get("tag") or "") if isinstance(leap, dict) else ""
    entry = (
        f"Feral Play for '{str(goal or '')[:100]}': "
        f"{str(winner.get('label') or winner.get('mechanism') or '')[:160]} "
        f"(generator={winner.get('generator')}, prior_p={winner.get('prior_p')}, "
        f"fired_count={feral_res.get('fired_count')}"
        + (f", unasked_leap={leap_tag}" if leap_tag else "")
        + ")"
    )
    try:
        om_res = _om.observe([entry], root=singularity_root(), force=True) or {}
        return bool(om_res.get("ok") and int(om_res.get("added") or 0) > 0)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# apex — THE CHAINED ORACLE PIPELINE (Alien -> Bayesian/EIG/Ruin -> VeriHarness)
# ---------------------------------------------------------------------------

_RUIN_FLOOR_GEL = 2000.0
_RUIN_CAPITAL_GEL = 2500.0  # 2000 GEL ring-fenced principal + 500 GEL risk budget
_RUIN_SAFE_NEGATIONS_RE = re.compile(
    r"\b(?:unleveraged|non[\s\-]?leveraged|no\s+leverage|without\s+leverage|"
    r"zero\s+leverage|0x\s*leverage|non[\s\-]?margin|no\s+margin|without\s+margin|"
    r"principal[\s\-]?free|principal[\s\-]?protected|protect(?:ing)?\s+principal|"
    r"ring[\s\-]?fence(?:d)?\s+principal|no\s+borrow(?:ing)?|without\s+borrow(?:ing)?|"
    r"non[\s\-]?gamble|not\s+a\s+gamble)\b",
    re.IGNORECASE,
)
_RUIN_RISK_RE = re.compile(
    r"\b(?:all[\s\-]in|gambl(?:e|ing)|wager(?:ing)?|bet\s+all|bet\s+everything|"
    r"leveraged?|margin(?:\s+(?:trade|trading|call|loan|account))?|"
    r"borrow(?:ed|ing)?(?:\s+(?:money|funds|capital|principal|to\s+bet|to\s+trade))?|"
    r"perps?|perpetuals?|ruin|liquidat(?:e|ion)|bankrupt(?:cy)?|"
    r"(?:lose|risk|bet|stake|put)\s+(?:the\s+)?(?:whole\s+|entire\s+)?principal)\b",
    re.IGNORECASE,
)
_RUIN_LEVERAGE_X_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*x\b(?!\s*(?:faster|slower|speedup|better|worse|cheaper|smaller|larger|improvement|more|less|reduction))",
    re.IGNORECASE,
)
_RUIN_PCT_STAKE_RE = re.compile(
    r"(?:\b(?:wager|bet|stake|risk|invest|allocate|commit|put)\s+(\d+(?:\.\d+)?)\s*%)|"
    r"(\d+(?:\.\d+)?)\s*%\s*(?:of\s+)?(?:capital|bankroll|principal|funds|gel|portfolio)",
    re.IGNORECASE,
)
_RUIN_GEL_RISK_RE = re.compile(
    r"\b(?:wager|bet|stake|risk|lose|loss|borrow|spend|invest|put)\s+(\d+(?:,\d{3})*(?:\.\d+)?)\s*gel\b",
    re.IGNORECASE,
)


def _ruin_check_for_survivor(move_text: str, posterior: float, *, first_48h_test: str = "") -> dict:
    """Ergodicity ruin-floor check for one play; RUIN_VETO if worst case breaches 2000 GEL or negative growth."""
    from omega_core import decision_engines as de

    p = max(0.01, min(0.99, float(posterior or 0.01)))
    combined = f"{move_text or ''} {first_48h_test or ''}".strip()
    cleaned = _RUIN_SAFE_NEGATIONS_RE.sub(" ", combined)
    risky = bool(_RUIN_RISK_RE.search(cleaned))
    for m in _RUIN_LEVERAGE_X_RE.finditer(cleaned):
        try:
            if float(m.group(1)) >= 2.0:
                risky = True
                break
        except ValueError:
            continue
    stake = 0.25
    for m in _RUIN_PCT_STAKE_RE.finditer(cleaned):
        raw_pct = m.group(1) or m.group(2)
        if raw_pct:
            try:
                frac = float(raw_pct) / 100.0
                if frac > 0.20:
                    stake = max(stake, min(1.0, frac))
                    if frac >= 0.50:
                        risky = True
            except ValueError:
                pass
    for m in _RUIN_GEL_RISK_RE.finditer(cleaned):
        try:
            gel_amt = float(m.group(1).replace(",", ""))
            if gel_amt > (_RUIN_CAPITAL_GEL - _RUIN_FLOOR_GEL):
                stake = max(stake, min(1.0, gel_amt / _RUIN_CAPITAL_GEL))
                risky = True
        except ValueError:
            pass
    downside = -1.0 if risky else -0.4
    check = de.ergodic_ruin_check(
        [{"prob": p, "return_mult": 1.0}, {"prob": 1.0 - p, "return_mult": downside}],
        stake_fraction=stake,
        current_capital=_RUIN_CAPITAL_GEL,
        ruin_floor=_RUIN_FLOOR_GEL,
    )
    tag_pct = check.get("time_average_growth_pct")
    neg_growth = (tag_pct is not None and float(tag_pct) < 0.0)
    verdict = str(check.get("verdict") or "")
    veto = bool(
        not check.get("ok")
        or check.get("ruin_breached")
        or verdict != "SAFE_GROWTH"
        or neg_growth
    )
    if veto and verdict == "SAFE_GROWTH" and neg_growth:
        flag = "ERGODIC_TRAP"
    elif veto:
        flag = "RUIN_VETO"
    else:
        flag = "SAFE"
    return {
        **check,
        "ruin_floor": _RUIN_FLOOR_GEL,
        "current_capital": _RUIN_CAPITAL_GEL,
        "stake_fraction": stake,
        "downside_return_mult": downside,
        "flag": flag,
        "RUIN_VETO": veto,
        "vetoed": veto,
    }


def _matches_negative_constraint(blob: str, constraint: dict) -> bool:
    banned = str(constraint.get("banned") or "").strip().lower()
    if not banned:
        return False
    low = blob.lower()
    if len(banned) >= 4 and banned in low:
        return True
    stop = {"with", "from", "that", "this", "into", "your", "never", "stop", "using", "suggest", "avoid"}
    b_words = {w for w in re.findall(r"[a-z0-9_]{4,}", banned) if w not in stop}
    if not b_words:
        return False
    m_words = set(re.findall(r"[a-z0-9_]{4,}", low))
    overlap = len(b_words & m_words)
    return overlap >= min(2, len(b_words))


def _score_survivors_with_bayes(
    survivors: list[dict],
    goal: str,
    *,
    negative_constraints: list[dict] | None = None,
    record_belief: bool = False,
    organism_paths=None,
) -> dict:
    """Bayesian posteriors (H_other preserved) + EIG + ruin-floor & constraint veto per survivor."""
    from omega_core import bayesian_engine as be
    from omega_core import decision_engines as de

    def _is_valid_survivor(s: dict) -> bool:
        mv = str(s.get("move") or "").strip().lower()
        mech = str(s.get("mechanism") or "").strip().lower()
        url = str(s.get("url") or "").strip().lower()
        if not mv or mech in {"[removed]", "[deleted]", "removed", "deleted"}:
            return False
        return not (mv.startswith("[for hire]") or ("reddit.com/r/forhire" in url and "[for hire]" in mv))

    pool = [dict(s) for s in (survivors or []) if isinstance(s, dict) and _is_valid_survivor(s)][:6] or [{
        "move": goal[:120] or "goal play", "mechanism": "", "url": "", "prior_p": 0.5,
        "first_48h_test": "Ship cheapest killable prototype within 48h",
    }]
    if negative_constraints is None:
        try:
            from omega_core import non_consensus_v2 as nc

            negative_constraints = nc.match_negative_constraints(goal, limit=6)
        except Exception:
            negative_constraints = []
    try:
        from omega_core.organism import source_priors_for

        source_priors = source_priors_for(
            [str(s.get("url") or "") for s in pool if s.get("url")], paths=organism_paths,
        )
    except Exception:
        source_priors = {}
    hypotheses: list[dict] = []
    likelihoods: dict[str, float] = {"H_other": 0.20}
    for idx, s in enumerate(pool):
        sid = f"S{idx + 1}"
        prior_p = s.get("prior_p")
        try:
            prior_p_f = float(prior_p) if prior_p is not None else 0.5
        except (TypeError, ValueError):
            prior_p_f = 0.5
        source_url = str(s.get("url") or "")
        source_prior = source_priors.get(source_url) or {}
        if source_prior.get("source") != "default":
            utility = float(source_prior.get("utility") or 0.5)
            prior_p_f = max(0.01, min(0.99, prior_p_f + (0.5 - utility)))
            s["organism_source_utility"] = round(utility, 6)
        weight = max(0.10, 1.0 - prior_p_f)
        hypotheses.append({"id": sid, "label": str(s.get("move") or sid)[:120], "prior": round(weight, 4)})
        lik = 0.60
        if s.get("url"):
            lik += 0.20  # live primary evidence attached
        if prior_p_f <= 0.15:
            lik += 0.10  # alien-tail leverage prior
        likelihoods[sid] = round(min(0.95, lik), 4)
    update = be.bayesian_update(
        hypotheses,
        [{"evidence": "alien_space_survivor_evidence", "likelihoods": likelihoods}],
        use_decision1=False,
        topic=goal[:120],
        record=bool(record_belief),
    )
    posteriors = update.get("posteriors") or {}
    # Expected Information Gain over falsification tests (one binary test per survivor).
    candidate_tests = []
    for idx, s in enumerate(pool):
        sid = f"S{idx + 1}"
        pos = {f"S{j + 1}": (0.9 if j == idx else 0.1) for j in range(len(pool))}
        neg = {f"S{j + 1}": (0.1 if j == idx else 0.45) for j in range(len(pool))}
        if "H_other" in posteriors:
            pos["H_other"] = 0.1
            neg["H_other"] = 0.45
        candidate_tests.append({
            "name": f"falsify_{sid}", "cost": 1.0,
            "likelihoods": {"pos": pos, "neg": neg},
        })
    eig = de.eig_select_next_test(
        {k: float(v) for k, v in posteriors.items() if isinstance(v, (int, float))},
        candidate_tests,
    ) if posteriors else {"ok": False, "best_test": None, "ranked_tests": []}
    eig_by_test = {
        str(r.get("name")): r for r in (eig.get("ranked_tests") or []) if isinstance(r, dict)
    }
    scored: list[dict] = []
    ruin_vetoed: list[str] = []
    constraint_vetoed: list[str] = []
    simplex_scale = max(1.0, len(pool) / 2.0)
    for idx, s in enumerate(pool):
        sid = f"S{idx + 1}"
        posterior = float(posteriors.get(sid) or 0.0)
        standalone_p = min(0.95, posterior * simplex_scale)
        first_48h = str(s.get("first_48h_test") or "Ship cheapest killable prototype within 48h")[:300]
        move_text = f"{s.get('move') or ''} {s.get('mechanism') or ''}"
        ruin = _ruin_check_for_survivor(move_text, standalone_p, first_48h_test=first_48h)
        neg_hit = any(
            _matches_negative_constraint(f"{move_text} {first_48h}", c)
            for c in (negative_constraints or [])
            if isinstance(c, dict)
        )
        if neg_hit:
            ruin["RUIN_VETO"] = True
            ruin["vetoed"] = True
            ruin["negative_constraint_veto"] = True
            ruin["flag"] = "CONSTRAINT_VETO"
            constraint_vetoed.append(str(s.get("move") or sid))
        if ruin.get("RUIN_VETO"):
            ruin_vetoed.append(str(s.get("move") or sid))
        test_row = eig_by_test.get(f"falsify_{sid}") or {}
        scored.append({
            "id": sid,
            "move": str(s.get("move") or sid)[:300],
            "axis": str(s.get("axis") or "")[:120],
            "mechanism": str(s.get("mechanism") or "")[:400],
            "url": str(s.get("url") or ""),
            "organism_source_utility": s.get("organism_source_utility"),
            "prior_p": s.get("prior_p"),
            "posterior": round(posterior, 6),
            "posterior_probability": round(posterior, 6),
            "eig_bits": test_row.get("eig_bits"),
            "expected_information_gain_bits": test_row.get("eig_bits"),
            "first_48h_test": first_48h,
            "ruin_floor_check": ruin,
            "ruin_flag": ruin.get("flag"),
            "negative_constraint_veto": neg_hit,
            "RUIN_VETO": bool(ruin.get("RUIN_VETO")),
            "vetoed": bool(ruin.get("RUIN_VETO")),
        })
    scored.sort(key=lambda r: (bool(r["RUIN_VETO"]), -float(r["posterior"] or 0.0)))
    return {
        "ok": bool(update.get("ok")),
        "posteriors": posteriors,
        "H_other_posterior": posteriors.get("H_other"),
        "priors": update.get("priors") or {},
        "top_hypothesis": str(update["top_hypothesis"]) if update.get("top_hypothesis") is not None else None,
        "entropy_before": update.get("entropy_before"),
        "entropy_after": update.get("entropy_after"),
        "bits_reduced": update.get("bits_reduced"),
        "belief_id": update.get("belief_id") or "",
        "belief_recorded": bool(update.get("recorded")),
        "scored_survivors": scored,
        "eig": eig,
        "expected_information_gain": eig,
        "ruin_vetoed": ruin_vetoed,
        "constraint_vetoed": constraint_vetoed,
        "ruin_floor_gel": _RUIN_FLOOR_GEL,
    }


def apex(
    goal: str,
    offline: bool = False,
    *,
    record_memory: bool = True,
    conviction_floor: float = 0.15,
    feral_mode: bool = False,
    organism_paths=None,
    synthetic: bool = False,
) -> dict:
    """THE CHAINED ORACLE PIPELINE: Alien Space -> Bayesian VOI/EIG + ruin-floor -> VeriHarness BS-check.

    Persists one structured record to ``arsenal/history.jsonl`` + ``last_runs.json``.
    """
    from omega_core import active_efe, conformal_evalue, dro_robas, veriharness as vh
    from omega_core.qd_evolve import MAPElitesArchive

    t0 = time.perf_counter()
    goal = str(goal or "").strip()
    if not goal:
        return {"ok": False, "error": "goal_required"}
    # 0. Active-EFE difficulty-gated routing (ODAR)
    efe_routing = active_efe.estimate_difficulty(goal)
    # 1. Alien Space (non_consensus_v2): banned defaults + 4 axes + survivors/kill log.
    alien_result = _run_alien(goal, offline=offline)
    if not alien_result.get("ok"):
        return alien_result
    survivors = alien_result.get("survivors") or []
    # 2. Bayesian VOI/EIG + ergodicity ruin-floor (2000 GEL principal protected).
    _asw = alien_result.get("alien_space_winner") or {}
    if isinstance(_asw, dict) and _asw.get("label") and _asw.get("mechanism"):
        _asw_entry = {
            "move": str(_asw.get("label")),
            "axis": "alien_space_winner",
            "mechanism": str(_asw.get("mechanism")),
            "url": str(_asw.get("url") or ""),
            "prior_p": _asw.get("prior_p", 0.06),
            "first_48h_test": str(_asw.get("falsifier") or alien_result.get("first_48h_test") or "Run <24h falsification test"),
        }
        _existing_moves = {str(x.get("move") or "").lower() for x in survivors if isinstance(x, dict)}
        if _asw_entry["move"].lower() not in _existing_moves:
            survivors = [_asw_entry] + list(survivors)
    scoring = _score_survivors_with_bayes(
        survivors,
        goal,
        negative_constraints=alien_result.get("active_negative_constraints"),
        record_belief=bool(record_memory), organism_paths=organism_paths,
    )
    scored = scoring.get("scored_survivors") or []
    # 2b. DRO-RoBAS worst-case valuation + Conformal E-Process + QD MAP-Elites archive
    dro_res: dict[str, Any] = {"ok": False, "reason": "no_survivors"}
    conformal_gate: dict[str, Any] = {"ok": False, "reason": "no_survivors"}
    qd_summary: dict[str, Any] = {"ok": False, "reason": "no_survivors"}
    if scored:
        _opt_names = [str(s.get("id") or f"s{i}") for i, s in enumerate(scored)]
        _payoff_mat: dict[str, dict[str, float]] = {}
        _nonconf: dict[str, float] = {}
        _e_vals: list[float] = []
        _qd_arch = MAPElitesArchive(os.path.join(singularity_root(), "arsenal", "qd_archive.json"), bins_x=4, bins_y=4)
        _qd_accepted = 0
        for i, s in enumerate(scored):
            _oid = _opt_names[i]
            _post = max(0.01, min(0.99, float(s.get("posterior") or 0.25)))
            _eig = max(0.0, float(s.get("eig_bits") or 0.1))
            _ruin = bool(s.get("RUIN_VETO"))
            _payoff_mat[_oid] = {
                "favorable": round(100.0 * (0.5 + _post + 0.25 * _eig), 2),
                "adverse": -800.0 if _ruin else round(-120.0 * (1.0 - _post), 2),
            }
            _nonconf[_oid] = round(1.0 - _post, 4)
            _e_vals.append(round(0.6 + 2.4 * _post, 4))
            _qdr = _qd_arch.submit(
                candidate_id=f"{goal[:24]}:{_oid}",
                payload={"goal": goal[:120], "move": str(s.get("move") or "")[:200]},
                fitness=round(_post + 0.1 * _eig, 4),
                behavior_x=min(1.0, _post),
                behavior_y=min(1.0, _eig / 2.0),
            )
            if _qdr.get("accepted"):
                _qd_accepted += 1
        dro_res = dro_robas.evaluate_dro_robas(
            options=_opt_names,
            states=["favorable", "adverse"],
            posterior_probs={"favorable": 0.65, "adverse": 0.35},
            payoff_matrix=_payoff_mat,
            radius_delta=0.20,
            bankroll=float(_RUIN_FLOOR_GEL),
            ruin_floor=float(_RUIN_FLOOR_GEL) * 0.75,
        )
        _cal = [0.15, 0.25, 0.35, 0.45, 0.55, 0.65, 0.75, 0.85, 0.92]
        _cset = conformal_evalue.conformal_prediction_set(_cal, _nonconf, alpha=0.20)
        _eproc = conformal_evalue.anytime_valid_eprocess(_e_vals, alpha=0.05)
        conformal_gate = {"ok": True, "prediction_set": _cset, "eprocess": _eproc}
        qd_summary = {
            "ok": True,
            "submitted": len(scored),
            "accepted": _qd_accepted,
            "coverage": _qd_arch.coverage(),
            "qd_score": _qd_arch.qd_score(),
            "best_overall": (_qd_arch.best_overall() or {}).get("id", ""),
        }
    winner = next((s for s in scored if not s.get("RUIN_VETO")), None)
    ruin_veto_all = winner is None
    if ruin_veto_all:
        winning_play = None
        win_text = f"GOAL: {goal} | ALL SURVIVORS RUIN-VETOED (2000 GEL floor protected)"
        base_test = str(alien_result.get("first_48h_test") or "ship cheapest killable prototype")
    else:
        winning_play = {
            "move": winner.get("move") or goal[:200],
            "mechanism": winner.get("mechanism") or "",
            "url": winner.get("url") or "",
            "posterior": winner.get("posterior"),
            "first_48h_test": winner.get("first_48h_test") or alien_result.get("first_48h_test") or "",
        }
        win_text = (
            f"GOAL: {goal} WINNING PLAY: {winning_play['move']}. "
            f"{winning_play['mechanism']} Test: {winning_play['first_48h_test']}"
        )
        base_test = str(winning_play["first_48h_test"] or "ship cheapest killable prototype")
    # 3. Full VeriHarness check (workspace probes + math verification + Lane 2).
    vh_res = vh.verify_output(
        win_text, workspace=_repo_root(), run_probes=True, use_llm=False,
        model=str(alien_result.get("model") or "alien_space"),
        source=str((winning_play or {}).get("url") or "non_consensus_v2"),
        paths=organism_paths, synthetic=synthetic,
    )
    claims = vh_res.get("claims") or []
    challenges = vh_res.get("consensus_challenges") or []
    verdict = str(vh_res.get("verdict") or "CHALLENGED")
    high_sev = int(vh_res.get("high_severity") or 0)
    math_ver = vh_res.get("math_verification") or {"ok": True, "checked": 0, "verified": [], "refuted": []}
    probe = ""
    for ch in challenges:
        if isinstance(ch, dict) and ch.get("falsification_probe"):
            probe = str(ch["falsification_probe"])
            break
    base_24h = base_test.replace("48h", "24h").replace("48 h", "24 h")
    cheapest_lt24h = f"<24h cheapest falsification: {base_24h}" + (f" | Probe: {probe}" if probe else "")
    bs_check = {
        "ok": bool(verdict != "REFUTED" and high_sev == 0),
        "veriharness_ok": bool(vh_res.get("ok")),
        "verdict": verdict,
        "grounding_score": vh_res.get("grounding_score"),
        "text": win_text[:2000],
        "claims": claims,
        "claim_count": len(claims),
        "verified_claims": vh_res.get("verified_claims") or [],
        "refuted_claims": vh_res.get("refuted_claims") or [],
        "unverified_claims": vh_res.get("unverified_claims") or [],
        "math_verification": math_ver,
        "challenges": challenges,
        "challenge_count": len(challenges),
        "high_severity": high_sev,
        "has_evidence": bool(vh_res.get("has_evidence")),
        "cheapest_falsification_test_lt24h": cheapest_lt24h,
        "falsification_test_lt24h": cheapest_lt24h,
    }
    apex_ok = bool((not ruin_veto_all) and verdict != "REFUTED")
    om_recorded = False
    if (
        record_memory
        and apex_ok
        and winner is not None
        and high_sev == 0
        and float(winner.get("posterior") or 0.0) >= float(conviction_floor)
        and float((winner.get("ruin_floor_check") or {}).get("time_average_growth_pct") or 0.0) >= 0.0
    ):
        _om = None
        try:
            import observational_memory as _om  # type: ignore
        except ImportError:
            try:
                from exocortex import observational_memory as _om  # type: ignore
            except Exception:
                _om = None
        if _om is not None and callable(getattr(_om, "observe", None)):
            try:
                entry = (
                    f"Apex Play for '{goal[:100]}': "
                    f"{str(winning_play['move'])[:160]} "
                    f"(posterior={winner.get('posterior')}, eig={winner.get('eig_bits')}, verdict={verdict})"
                )
                om_res = _om.observe([entry], root=singularity_root(), force=True) or {}
                om_recorded = bool(om_res.get("ok") and int(om_res.get("added") or 0) > 0)
            except Exception:
                om_recorded = False
    # Alien Space v3 feral mode: 2-Room swarm + Cold Guillotine merged in.
    feral_res: dict[str, Any] = {}
    feral_om_recorded = False
    if feral_mode:
        try:
            feral_res = feral(goal, offline=offline) or {}
        except Exception:
            feral_res = {"ok": False, "error": "feral_unavailable"}
        if not isinstance(feral_res, dict):
            feral_res = {"ok": False, "error": "feral_unavailable"}
        if record_memory and feral_res.get("proven_winner"):
            feral_om_recorded = _record_feral_winner_to_om(goal, feral_res)
    result: dict[str, Any] = {
        "ok": apex_ok,
        **({"error": "all_survivors_ruin_vetoed"} if ruin_veto_all else ({"error": "veriharness_refuted"} if verdict == "REFUTED" else {})),
        "goal": goal,
        "offline": bool(offline or os.environ.get("OMEGA_HOME")),
        "mode": alien_result.get("mode") or ("offline" if offline else "live"),
        "ms": round((time.perf_counter() - t0) * 1000, 3),
        # Stage 1 — Alien Space
        "alien_space": alien_result,
        "banned_consensus": alien_result.get("banned_consensus") or [],
        "hidden_defaults": alien_result.get("hidden_defaults") or [],
        "axes": alien_result.get("axes") or [],
        "survivors": survivors,
        "kill_log": alien_result.get("kill_log") or [],
        "alien_space_winner": alien_result.get("alien_space_winner") or {},
        "first_48h_test": alien_result.get("first_48h_test") or "",
        # Stage 2 — Bayesian VOI/EIG + ruin floor
        "bayesian": scoring,
        "posteriors": scoring.get("posteriors") or {},
        "H_other_posterior": scoring.get("H_other_posterior"),
        "scored_survivors": scored,
        "eig": scoring.get("eig") or {},
        "expected_information_gain": scoring.get("expected_information_gain") or {},
        "ruin_floor_gel": _RUIN_FLOOR_GEL,
        "ruin_floor": _RUIN_FLOOR_GEL,
        "ruin_vetoed": scoring.get("ruin_vetoed") or [],
        "ruin_veto_all": ruin_veto_all,
        "ruin_blocked": ruin_veto_all,
        "belief_id": scoring.get("belief_id") or "",
        "om_recorded": bool(om_recorded or feral_om_recorded),
        "feral_mode": bool(feral_mode),
        "feral": feral_res,
        "feral_survivors": feral_res.get("survivors") or [],
        "feral_proven_winner": feral_res.get("proven_winner"),
        "unasked_100x_leap": feral_res.get("unasked_100x_leap"),
        "feral_fired_count": feral_res.get("fired_count", 0),
        "fired_count": feral_res.get("fired_count", 0) if feral_mode else 0,
        "fired_graveyard": feral_res.get("fired_graveyard") or [],
        "feral_om_recorded": bool(feral_om_recorded),
        "ergodicity": {
            sid_row["id"]: sid_row.get("ruin_floor_check")
            for sid_row in scored
        },
        # Winning play (first non-vetoed survivor by posterior; None if all vetoed)
        "winner": winner,
        "winning_play": winning_play,
        "winning_survivor": winner,
        # Stage 3 — VeriHarness BS-check
        "verdict": verdict,
        "veriharness_ok": bool(vh_res.get("ok")),
        "grounding_score": vh_res.get("grounding_score"),
        "refuted_claims": vh_res.get("refuted_claims") or [],
        "math_verification": math_ver,
        "bs_check": bs_check,
        "veriharness": bs_check,
        "verify": bs_check,
        "cheapest_falsification_test_lt24h": cheapest_lt24h,
        "falsification_test_lt24h": cheapest_lt24h,
        "falsification_test": cheapest_lt24h,
        # Stage 4 — Next-Gen Engines (Active-EFE, DRO-RoBAS, Conformal E-Process, QD MAP-Elites)
        "efe_routing": efe_routing,
        "dro_robas": dro_res,
        "conformal_gate": conformal_gate,
        "qd_archive": qd_summary,
        "gittins_allocation": (
            __import__("omega_core.gittins_bandit", fromlist=["allocate_arms"]).allocate_arms([
                {
                    "name": str(s.get("id") or f"S{i+1}"),
                    "successes": max(0.0, float(s.get("posterior") or 0.1) * 5.0),
                    "failures": max(0.0, (1.0 - float(s.get("posterior") or 0.1)) * 5.0),
                    "cost": 1.0,
                }
                for i, s in enumerate((scored or [])[:5])
            ]) if scored else {"ok": False}
        ),
        "pvd_check": (
            __import__("omega_core.pvd_engine", fromlist=["run_deliberation"]).run_deliberation(
                str((winning_play or {}).get("move") or ""),
                [
                    str((winning_play or {}).get("mechanism") or ""),
                    str((winning_play or {}).get("first_48h_test") or ""),
                ],
                evidence_blobs=[str(winning_play or "")],
                max_rounds=1,
            ) if winning_play else {"ok": False}
        ),
    }
    try:
        from omega_core.organism import record_evolution_outcome, record_truth_outcome

        outcome = "win" if apex_ok else "failure"
        source = str((winning_play or {}).get("url") or "non_consensus_v2")
        result["organism_outcome"] = record_evolution_outcome(
            "omega_arsenal", source, outcome, metric=result["ms"], question=goal,
            paths=organism_paths, synthetic=synthetic,
        )
        record_truth_outcome(
            model=str(alien_result.get("model") or "alien_space"), source=source,
            outcome=outcome, metric=result["ms"], paths=organism_paths,
            synthetic=synthetic,
        )
    except Exception as exc:
        result["organism_outcome"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    return _persist("apex", result)


# ---------------------------------------------------------------------------
# bayes — Bayesian update (+ minimax-regret / Kelly when options supplied)
# ---------------------------------------------------------------------------

def _default_hypotheses(topic: str) -> list[dict]:
    return [
        {"id": "H1", "label": f"Mainstream route for: {topic[:80]}", "prior": 0.45},
        {"id": "H2", "label": f"Orthogonal Move-37 lever for: {topic[:80]}", "prior": 0.35},
        {"id": "H3", "label": f"Adjacent-domain import for: {topic[:80]}", "prior": 0.12},
    ]


def _default_evidence(hypotheses: Any) -> list[dict]:
    ids: list[str] = []
    if isinstance(hypotheses, dict):
        ids = [str(k) for k in hypotheses]
    elif isinstance(hypotheses, (list, tuple)):
        for i, h in enumerate(hypotheses):
            if isinstance(h, dict):
                ids.append(str(h.get("id") or h.get("name") or f"H{i + 1}"))
            else:
                ids.append(str(h))
    if not ids:
        ids = ["H1", "H2", "H3"]
    return [{"evidence": "primary-source check pending (neutral likelihoods)", "likelihoods": {i: 0.5 for i in ids}}]


def _run_minimax(options_spec: Any) -> dict:
    from omega_core import bayesian_engine as be

    spec = options_spec
    if isinstance(spec, dict) and "options" in spec:
        options = spec.get("options") or []
        states = spec.get("states") or ["good", "bad"]
        state_probs = spec.get("state_probs") or spec.get("probs") or {}
        payoff_matrix = spec.get("payoff_matrix") or spec.get("payoffs") or {}
        raw_bankroll = spec.get("bankroll")
        raw_floor = spec.get("ruin_floor")
        bankroll = float(raw_bankroll) if raw_bankroll is not None else _RUIN_CAPITAL_GEL
        ruin_floor = float(raw_floor) if raw_floor is not None else _RUIN_FLOOR_GEL if bankroll >= _RUIN_FLOOR_GEL else 0.0
        kelly_fraction = float(spec.get("kelly_fraction", 0.25))
    elif isinstance(spec, dict) and spec and all(isinstance(v, (dict, list, tuple)) for v in spec.values()):
        options = list(spec.keys())
        states = []
        for row in spec.values():
            if isinstance(row, dict):
                for st in row:
                    if st not in states:
                        states.append(st)
        states = states or ["good", "bad"]
        state_probs = {st: 1.0 / len(states) for st in states}
        payoff_matrix = spec
        bankroll, ruin_floor, kelly_fraction = _RUIN_CAPITAL_GEL, _RUIN_FLOOR_GEL, 0.25
    elif isinstance(spec, (list, tuple)) and spec:
        options = []
        for item in spec:
            if isinstance(item, dict):
                options.append(str(item.get("id") or item.get("option") or item.get("name") or ""))
            else:
                options.append(str(item))
        states = ["good", "bad"]
        state_probs = {"good": 0.5, "bad": 0.5}
        payoff_matrix = {o: {"good": 10.0, "bad": 10.0} for o in options if o}
        bankroll, ruin_floor, kelly_fraction = _RUIN_CAPITAL_GEL, _RUIN_FLOOR_GEL, 0.25
    else:
        return {"ok": False, "error": "invalid_options_spec"}
    res = be.minimax_regret_and_kelly(
        list(options), list(states), dict(state_probs), dict(payoff_matrix),
        bankroll=bankroll, ruin_floor=ruin_floor, kelly_fraction=kelly_fraction,
    )
    table = res.get("table") or []
    return {
        "ok": bool(res.get("ok")),
        "ev_winner": str(res["ev_winner"]) if res.get("ev_winner") is not None else None,
        "minimax_regret_winner": str(res["minimax_regret_winner"]) if res.get("minimax_regret_winner") is not None else None,
        "vetoed_options": [str(v) for v in (res.get("vetoed_options") or [])],
        "table": table,
        "regret_matrix": res.get("regret_matrix") or {},
        "state_probs": res.get("state_probs") or {},
        "kelly": {
            str(row.get("option")): {
                "vetoed": bool(row.get("vetoed")),
                "kelly_fraction": 0.0 if row.get("vetoed") else row.get("kelly_fraction"),
                "kelly_full_fraction": 0.0 if row.get("vetoed") else row.get("kelly_full_fraction"),
                "kelly_stake": 0.0 if row.get("vetoed") else row.get("kelly_stake"),
                "ev": row.get("ev"),
                "max_regret": row.get("max_regret"),
            }
            for row in table if isinstance(row, dict)
        },
    }


def bayes(topic: str, priors: Any = None, evidence: Any = None, options: Any = None) -> dict:
    """Bayesian belief update; topic-only quick mode uses a structured 3-hypothesis default."""
    from omega_core import bayesian_engine as be

    topic = str(topic or "").strip()
    if not topic:
        return {"ok": False, "error": "topic_required"}
    try:
        hypotheses = _maybe_json(priors) if priors is not None else _default_hypotheses(topic)
        evidence_items = _maybe_json(evidence) if evidence is not None else _default_evidence(hypotheses)
        options_parsed = _maybe_json(options) if options is not None else None
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        return {"ok": False, "error": f"invalid_json: {type(exc).__name__}: {exc}"}
    if isinstance(evidence_items, (str, dict)):
        evidence_items = [evidence_items]
    update = be.bayesian_update(hypotheses, evidence_items or [], use_decision1=False, topic=topic)
    posteriors = update.get("posteriors") or {}
    top = update.get("top_hypothesis")
    result: dict[str, Any] = {
        "ok": bool(update.get("ok")),
        "topic": topic,
        "priors": update.get("priors") or {},
        "posteriors": posteriors,
        "H_other_posterior": posteriors.get("H_other"),
        "top_hypothesis": str(top) if top is not None else None,
        "hypotheses": update.get("hypotheses") or [],
        "entropy_before": update.get("entropy_before"),
        "entropy_after": update.get("entropy_after"),
        "bits_reduced": update.get("bits_reduced"),
        "kl_bits": update.get("kl_bits"),
        "bayes_factor_top_vs_second": update.get("bayes_factor_top_vs_second"),
        "update": {
            "ok": update.get("ok"),
            "priors": update.get("priors") or {},
            "posteriors": posteriors,
            "likelihoods": update.get("likelihoods") or [],
            "evidence": update.get("evidence") or [],
        },
    }
    if options_parsed is not None:
        result["minimax"] = _run_minimax(options_parsed)
        result["ok"] = bool(result["ok"] and result["minimax"].get("ok"))
    return _persist("bayes", result)


# ---------------------------------------------------------------------------
# decide — dispatch to decision_engines with example defaults
# ---------------------------------------------------------------------------

_DECIDE_DEFAULTS: dict[str, dict] = {
    "eig": {
        "priors": {"H1": 0.5, "H2": 0.5},
        "tests": [
            {"name": "informative", "cost": 1.0, "likelihoods": {"pos": {"H1": 0.9, "H2": 0.1}, "neg": {"H1": 0.1, "H2": 0.9}}},
            {"name": "weak", "cost": 1.0, "likelihoods": {"pos": {"H1": 0.6, "H2": 0.4}, "neg": {"H1": 0.4, "H2": 0.6}}},
        ],
    },
    "sprt": {"llrs": [0.8, 0.7, 0.9, 0.6], "alpha": 0.05, "beta": 0.10},
    "ergodicity": {
        "outcomes": [{"prob": 0.5, "return_mult": 0.5}, {"prob": 0.5, "return_mult": -0.4}],
        "stake_fraction": 0.25, "current_capital": 2500.0, "ruin_floor": 2000.0,
    },
    "conformal": {"scores": {"A": 0.9, "B": 0.6, "C": 0.2}, "q_hat": 0.35},
    "fermi": {"factors": [{"low": 2, "high": 4}, {"low": 3, "high": 6}]},
}


def decide(mode: str = "eig", payload: Any = None) -> dict:
    """Dispatch to decision_engines; missing payload keys fall back to examples."""
    from omega_core import decision_engines as de

    mode = str(mode or "eig").strip().lower()
    if mode == "ergodic":
        mode = "ergodicity"
    if mode not in _DECIDE_DEFAULTS:
        return {"ok": False, "error": f"unknown_mode:{mode}", "valid_modes": sorted(_DECIDE_DEFAULTS)}
    try:
        parsed = _maybe_json(payload) if payload is not None else None
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        return {"ok": False, "mode": mode, "error": f"invalid_json: {type(exc).__name__}: {exc}"}
    if parsed is None:
        parsed = {}
    if not isinstance(parsed, dict):
        return {"ok": False, "mode": mode, "error": "payload_must_be_object"}
    merged = dict(_DECIDE_DEFAULTS[mode])
    merged.update(parsed)
    try:
        if mode == "eig":
            res = de.eig_select_next_test(merged.get("priors") or {}, merged.get("tests") or [])
        elif mode == "sprt":
            res = de.sprt_evaluate(merged.get("llrs") or [], alpha=merged.get("alpha", 0.05), beta=merged.get("beta", 0.10))
        elif mode == "ergodicity":
            res = de.ergodic_ruin_check(
                merged.get("outcomes") or [],
                stake_fraction=merged.get("stake_fraction", 0.1),
                current_capital=merged.get("current_capital", 2500.0),
                ruin_floor=merged.get("ruin_floor", 2000.0),
            )
        elif mode == "conformal":
            res = de.conformal_shortlist(merged.get("scores") or {}, q_hat=merged.get("q_hat", 0.35))
        else:  # fermi
            res = de.fermi_decompose(merged.get("factors") or [])
    except Exception as exc:
        return {"ok": False, "mode": mode, "error": f"{type(exc).__name__}: {exc}"}
    result = {"ok": bool(res.get("ok")), "mode": mode, **res}
    return _persist("decide", result)


# ---------------------------------------------------------------------------
# verify / status
# ---------------------------------------------------------------------------

def verify(text: str, *, model: str = "", source: str = "", organism_paths=None, synthetic: bool = False) -> dict:
    """Full VeriHarness verification: workspace probes + math verification + Lane 2."""
    from omega_core import veriharness as vh

    text = str(text or "")
    if not text.strip():
        return {"ok": False, "error": "text_required"}
    vh_res = vh.verify_output(
        text, workspace=_repo_root(), run_probes=True, use_llm=False,
        model=model, source=source, paths=organism_paths,
        synthetic=synthetic,
    )
    claims = vh_res.get("claims") or []
    challenges = vh_res.get("consensus_challenges") or []
    verdict = str(vh_res.get("verdict") or "CHALLENGED")
    high_sev = int(vh_res.get("high_severity") or 0)
    has_ev = bool(vh_res.get("has_evidence"))
    math_ver = vh_res.get("math_verification") or {"ok": True, "checked": 0, "verified": [], "refuted": []}
    result = {
        "ok": verdict != "REFUTED",
        "veriharness_ok": bool(vh_res.get("ok")),
        "verdict": verdict,
        "grounding_score": vh_res.get("grounding_score"),
        "text": text[:4000],
        "claims": claims,
        "claim_count": len(claims),
        "verified_claims": vh_res.get("verified_claims") or [],
        "refuted_claims": vh_res.get("refuted_claims") or [],
        "unverified_claims": vh_res.get("unverified_claims") or [],
        "math_verification": math_ver,
        "challenges": challenges,
        "challenge_count": len(challenges),
        "high_severity": high_sev,
        "has_evidence": has_ev,
        "consensus_challenge": {
            "ok": True,
            "challenges": challenges,
            "count": len(challenges),
            "high_severity": high_sev,
            "has_evidence": has_ev,
        },
    }
    return _persist("verify", result)


def status() -> dict:
    """Fast read: health.json + last 10 history entries + last_runs (no engine runs)."""
    health_data = _read_json(health_path(), None)
    history = _read_jsonl(history_path())
    stored = _read_json(last_runs_path(), {})
    runs = stored.get("runs") if isinstance(stored, dict) and isinstance(stored.get("runs"), dict) else {}
    last10 = history[-10:]
    return {
        "ok": True,
        "root": singularity_root(),
        "arsenal_dir": arsenal_dir(),
        "health": health_data if isinstance(health_data, dict) else {"ok": False, "healthy": 0, "total": 4, "engines": []},
        "health_source": "file" if isinstance(health_data, dict) else "missing",
        "history_count": len(history),
        "last_10": last10,
        "history": last10,
        "recent": last10,
        "last_runs": runs,
        "runs": runs,
        "updated_ts": time.time(),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="omega_arsenal — unified OMEGA cognitive arsenal door")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health")

    p_apex = sub.add_parser("apex")
    p_apex.add_argument("--goal", required=True)
    p_apex.add_argument("--offline", action="store_true")
    p_apex.add_argument("--feral", action="store_true")

    p_alien = sub.add_parser("alien")
    p_alien.add_argument("--goal", required=True)
    p_alien.add_argument("--offline", action="store_true")

    p_feral = sub.add_parser("feral")
    p_feral.add_argument("goal_pos", nargs="*")
    p_feral.add_argument("--goal", dest="goal_opt", default="")
    p_feral.add_argument("--offline", action="store_true")

    p_bayes = sub.add_parser("bayes")
    p_bayes.add_argument("--topic", required=True)
    p_bayes.add_argument("--priors", default=None)
    p_bayes.add_argument("--evidence", default=None)
    p_bayes.add_argument("--options", default=None)

    p_decide = sub.add_parser("decide")
    p_decide.add_argument("--mode", required=True, choices=["eig", "sprt", "ergodicity", "conformal", "fermi"])
    p_decide.add_argument("--payload", default=None)

    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--text", required=True)

    p_prescreen = sub.add_parser("prescreen")
    p_prescreen.add_argument("--text", required=True)

    sub.add_parser("status")

    args = ap.parse_args(argv)

    try:
        if args.cmd == "health":
            result = health()
        elif args.cmd == "apex":
            result = apex(args.goal, offline=bool(args.offline), feral_mode=bool(getattr(args, "feral", False)))
        elif args.cmd == "alien":
            result = alien(args.goal, offline=bool(args.offline))
        elif args.cmd == "feral":
            _goal = " ".join(getattr(args, "goal_pos", []) or []).strip() or str(getattr(args, "goal_opt", "") or "").strip()
            result = feral(_goal, offline=bool(args.offline))
        elif args.cmd == "bayes":
            result = bayes(args.topic, priors=args.priors, evidence=args.evidence, options=args.options)
        elif args.cmd == "decide":
            result = decide(args.mode, payload=args.payload)
        elif args.cmd == "verify":
            result = verify(args.text)
        elif args.cmd == "prescreen":
            result = prescreen(args.text)
        else:  # status
            result = status()
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        result = {"ok": False, "error": f"invalid_input: {type(exc).__name__}: {exc}"}

    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
