"""Production 6-model free-compute orchestrator over the live OpenCode free roster.

Measured live on this device (2026-12-09) via ``opencode run -m <model>``:

- ``run_free``: single prompt with automatic failover across a role chain.
- ``dispatch_parallel``: concurrent fan-out preserving input order.
- ``code_and_verify``: closed-loop self-healing coder (model -> verify -> repair).
- ``council_vote``: parallel multi-model council adjudicated in ONE
  zero-output-token ``omega_core.decisions.decide()`` call.
- ``benchmark_free_models``: live parallel JSON accuracy/latency benchmark.

Kilo Gateway free tier (live-verified 2026-12-11):

- ``run_kilo_free``: one prompt on ``kilo-auto/free`` or any live free model.
- ``discover_kilo_free_models``: live ``GET /api/gateway/models`` free catalog
  discovery (60s cache).
- ``kilo_gateway_allowed``: strict privacy kill-switch — private prompts stay
  on OpenCode DeepSeek V4.1 Flash Free / Z.ai / Groq and never touch Kilo
  Gateway; ``run_free(..., gateway="kilo")`` enforces it.

All subprocess traffic goes through ``subprocess.run`` so unit tests can mock
it fully offline; no network is touched at import time.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC
from typing import Any

try:
    from .decisions import decide as _decide_impl
except Exception:  # pragma: no cover - decisions is a stdlib-only leaf module
    _decide_impl = None  # type: ignore[assignment]

# Patchable alias: tests may patch ``omega_core.free_compute.decide``
# or ``omega_core.decisions.decide``; ``_run_decide`` honours both targets
# (same pattern as omega_core.non_consensus_v2).
decide = _decide_impl
_ORIG_DECIDE = _decide_impl

__all__ = [
    "ALL_FREE_MODELS",
    "DEEPSEEK_V41_1214",
    "OPENCODE_FREE_POOL",
    "ROLE_CHAINS",
    "active_role_chain",
    "benchmark_free_models",
    "code_and_verify",
    "council_vote",
    "dispatch_parallel",
    "is_rate_limit_error",
    "run_deepseek_1214",
    "run_free",
    # Kilo Gateway free tier (2026-12-11)
    "KILO_BASE_URL",
    "KILO_MODELS_URL",
    "KILO_CHAT_URL",
    "KILO_AUTO_FREE",
    "PROTECTED_PRIVATE_PROVIDERS",
    "KILO_PRIVACY_KILL_SWITCH_REASON",
    "discover_kilo_free_models",
    "kilo_gateway_allowed",
    "run_kilo_free",
    "reset_kilo_models_cache",
]

# Verified live OpenCode free model roster (measured 2026-12-09).
ROLE_CHAINS: dict[str, tuple[str, ...]] = {
    "code": (
        "opencode/muse-ember-1.1-free",
        "opencode/nemotron-3.5-lightning-free",
        "opencode/deepseek-v4.1-flash-free",
    ),
    "reason": (
        "opencode/subq-savant-1.4-free",
        "opencode/deepseek-v4.1-flash-free",
        "opencode/muse-ember-1.1-free",
    ),
    "fast": (
        "opencode/nemotron-3.5-lightning-free",
        "opencode/muse-ember-1.1-free",
        "opencode/mimo-v2.6-flash-free",
    ),
    "audit": (
        "opencode/subq-savant-1.4-free",
        "opencode/mimo-v2.6-flash-free",
        "opencode/deepseek-v4.1-flash-free",
    ),
    "private": (
        "opencode/deepseek-v4.1-flash-free",
    ),
}

DEEPSEEK_V41_1214 = "opencode/deepseek-v4.1-flash-free"
MIMO_V26_FLASH_FREE = "opencode/mimo-v2.6-flash-free"
OPENCODE_FREE_POOL: tuple[str, ...] = (
    DEEPSEEK_V41_1214,
    MIMO_V26_FLASH_FREE,
    "opencode/muse-ember-1.1-free",
    "opencode/subq-savant-1.4-free",
    "opencode/nemotron-3.5-lightning-free",
)


def active_role_chain(role: str, today_iso: str | None = None) -> list[str]:
    """Return live role chain; after 2026-12-15 promotes DeepSeek V4.1 Flash (1214) to #1 coder."""
    from datetime import datetime
    day = today_iso or datetime.now(UTC).strftime("%Y-%m-%d")
    effective_role = "audit" if role == "critic" else role
    base_chain = ROLE_CHAINS.get(effective_role) or ROLE_CHAINS["code"]
    if day > "2026-12-15":
        filtered = [m for m in base_chain if "muse-ember-1.1-free" not in m]
        if effective_role in ("code", "fast") and DEEPSEEK_V41_1214 not in filtered[:1]:
            filtered = [DEEPSEEK_V41_1214] + [m for m in filtered if m != DEEPSEEK_V41_1214]
        if effective_role in ("code", "reason") and MIMO_V26_FLASH_FREE not in filtered:
            filtered.append(MIMO_V26_FLASH_FREE)
        return filtered or [DEEPSEEK_V41_1214, MIMO_V26_FLASH_FREE]
    return list(base_chain)


def run_deepseek_1214(prompt: str, *, timeout_s: int = 120, fallback: bool = True) -> dict[str, Any]:
    """Direct $0 zero-retention execution on DeepSeek-V4.1-Flash-1214 (opencode/deepseek-v4.1-flash-free)."""
    return run_free(prompt, role="reason", model=DEEPSEEK_V41_1214, timeout_s=timeout_s, fallback=fallback)

ALL_FREE_MODELS: tuple[str, ...] = (
    "opencode/muse-ember-1.1-free",
    "opencode/nemotron-3.5-lightning-free",
    "opencode/subq-savant-1.4-free",
    "opencode/mimo-v2.6-flash-free",
    "opencode/deepseek-v4.1-flash-free",
)
# flint-40b-free REMOVED from the live roster 2026-12-10: dead on two
# independent live probes (rc=1, 0 output; 1237ms SubQ probe + 706ms local
# benchmark). The roster above is live-verified only; audit chain ends at
# deepseek-v4.1-flash-free (zero-retention provider).


_DEFAULT_COUNCIL_MODELS: tuple[str, ...] = (
    "opencode/muse-ember-1.1-free",
    "opencode/subq-savant-1.4-free",
    "opencode/deepseek-v4.1-flash-free",
)

_ANSI_RE = re.compile(
    r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|\([0-9A-Za-z]|[A-Za-z=>])"
)
_BANNER_RE = re.compile(r"^\s*>\s*build\b.*$")


def _decision_value(ans: Any) -> float:
    """YES-probability in [0, 1] for one Decision-1 answer entry.

    ``noul`` is read FIRST and wins whenever present; certainty-style
    fallbacks are consulted only when no YES-probability key exists.
    Missing/unparseable values are neutral (0.5).
    """
    if isinstance(ans, (int, float)) and not isinstance(ans, bool):
        return max(0.0, min(1.0, float(ans)))
    if not isinstance(ans, dict):
        return 0.5
    value: Any = None
    if ans.get('noul') is not None:
        value = ans.get('noul')
    elif isinstance(ans.get('probabilities'), dict) and ans['probabilities'].get('yes') is not None:
        value = ans['probabilities']['yes']
    elif ans.get('score') is not None:
        value = ans.get('score')
    elif ans.get('probability') is not None:
        value = ans.get('probability')
    elif ans.get('confidence') is not None:
        value = ans.get('confidence')
    try:
        return max(0.0, min(1.0, float(value))) if value is not None else 0.5
    except (TypeError, ValueError):
        return 0.5


def _run_decide(input_text: str, questions: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Resolve ``decide()`` honouring patches on either this module or ``omega_core.decisions``."""
    patched = globals().get("decide")
    if patched is not None and patched is not _ORIG_DECIDE and callable(patched):
        return patched(input_text, questions)
    try:
        from .decisions import decide as _impl
    except Exception:
        return {"ok": False, "error": "decisions_unavailable"}
    if _impl is None or not callable(_impl):
        return {"ok": False, "error": "decisions_unavailable"}
    return _impl(input_text, questions)


def _clean_opencode_output(raw: str) -> str:
    """Strip ANSI escapes and leading ``> build · <model>`` banners; return pure model output."""
    if not raw:
        return ""
    text = _ANSI_RE.sub("", str(raw))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    idx = 0
    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped or _BANNER_RE.match(lines[idx]):
            idx += 1
            continue
        break
    return "\n".join(lines[idx:]).strip()


def _coerce_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="ignore")
    return str(value)


_RATE_LIMIT_RX = re.compile(
    r"(?:"
    r"free\s+usage\s+limit\s+reached"
    r"|connect\s+a\s+provider\s+or\s+subscribe"
    r"|subscribe\s+to\s+opencode"
    r"|rate[\s_-]*limit(?:ed|ing)?"
    r"|too\s+many\s+requests"
    r"|quota[\s_-]*exceeded"
    r"|usage\s+limit\s+(?:reached|exceeded)"
    r"|resource[\s_-]*exhausted"
    r"|insufficient[\s_-]*quota"
    r"|(?:http|status|code|error|returned|got|received|throttl\w*|limit|quota|too\s+many)[^\n]{0,40}\b429\b"
    r"|\b429\b[^\n]{0,40}(?:too\s+many|rate|limit|quota|error|throttl\w*|exceeded)"
    r"|^\s*429\s*$"
    r")",
    re.IGNORECASE | re.MULTILINE,
)


def is_rate_limit_error(*texts: Any) -> bool:
    """Return True if any text chunk contains an OpenCode/API rate-limit or quota banner."""
    for raw in texts:
        txt = _coerce_text(raw).strip()
        if not txt:
            continue
        cleaned = _ANSI_RE.sub("", txt)
        if _RATE_LIMIT_RX.search(cleaned):
            return True
        parsed = _extract_json_object(cleaned)
        if isinstance(parsed, dict) and "error" in parsed:
            err_blob = json.dumps(parsed.get("error"), ensure_ascii=False)
            if _RATE_LIMIT_RX.search(err_blob) or "429" in err_blob:
                return True
    return False


def _is_provider_error_payload(cleaned: str) -> bool:
    """Return True when cleaned output is a pure JSON error object without valid payload."""
    parsed = _extract_json_object(cleaned)
    return isinstance(parsed, dict) and "error" in parsed and len(parsed) <= 3


def _demote_rate_limited(model: str, reason: str) -> None:
    """Best-effort short-TTL drift demotion for rate-limited models."""
    try:
        from .drift_state import demote_model

        demote_model(model, reason, hard_fail=True, ttl=7200)
    except Exception as _exc:
        from .errors import swallow

        swallow("free_compute.demote_model", _exc, hot=True)


def _active_drift_demotions() -> set[str]:
    """Models demoted by omega_core.model_drift (soft OCEAN drift / hard fail).

    Lazy import avoids a module cycle (model_drift imports run_free lazily too).
    Fail-closed: any error here means NO demotions, never a broken router.
    """
    try:
        from .drift_state import (
            active_demotions,  # leaf module: no cycle with model_drift
        )

        return set(active_demotions())
    except Exception:
        return set()


def _candidate_models(role: str, model: str | None, fallback: bool) -> list[str]:
    chain = active_role_chain(role)
    if not fallback:
        return [model] if model else [chain[0]]
    candidates: list[str] = []
    if model:
        candidates.append(model)
    for entry in chain:
        if entry not in candidates:
            candidates.append(entry)
    # Drift-demoted models are skipped during failover, but an explicit
    # ``model=`` request always wins, and we never return an empty list.
    demoted = _active_drift_demotions()
    if demoted:
        kept = [c for c in candidates if c == model or c not in demoted]
        if kept:
            candidates = kept
    return candidates or [chain[0]]


def run_free(
    prompt: str,
    *,
    role: str = "code",
    model: str | None = None,
    cwd: str | None = None,
    timeout: int = 120,
    fallback: bool = True,
    gateway: str = "opencode",
    private: bool = False,
) -> dict[str, Any]:
    """Run one prompt on the free roster, failing over across the role chain.

    Candidates are ``[model] + rest of ROLE_CHAINS[role]`` when ``fallback``
    is true, else just ``[model or ROLE_CHAINS[role][0]]``. Failover happens
    on non-zero exit, timeout, spawn failure, or empty (post-clean) output.

    ``gateway="kilo"`` routes the prompt through the Kilo Gateway free tier
    (``kilo-auto/free`` or any live free model) instead of the OpenCode roster.
    Strict privacy kill-switch: if ``role == "private"`` or ``private=True``,
    the prompt is NEVER sent to Kilo Gateway — it falls back to the protected
    private lane (OpenCode DeepSeek V4.1 Flash Free / Z.ai / Groq) and the
    result carries ``privacy_kill_switch: True``.
    """
    if gateway == "kilo":
        return _run_kilo_gateway(
            prompt, role=role, model=model, cwd=cwd, timeout=timeout,
            fallback=fallback, private=private,
        )
    t0 = time.perf_counter()
    queue = list(_candidate_models(role, model, fallback))
    models_tried: list[str] = []
    last: dict[str, Any] = {
        "ok": False,
        "model_used": "",
        "role": role,
        "attempts": 0,
        "rc": 1,
        "ms": 0.0,
        "text": "",
        "stdout": "",
        "stderr": "no candidate models",
        "models_tried": [],
    }
    winner: dict[str, Any] | None = None
    demoted = _active_drift_demotions() if fallback else set()
    idx = 0
    while idx < len(queue):
        cand = queue[idx]
        idx += 1
        models_tried.append(cand)
        stdout_raw = ""
        stderr_raw = ""
        rc = 1
        try:
            proc = subprocess.run(
                ["opencode", "run", "-m", cand, str(prompt)],
                capture_output=True,
                text=True,
                timeout=int(timeout),
                cwd=cwd,
            )
            rc = int(proc.returncode)
            stdout_raw = _coerce_text(proc.stdout)
            stderr_raw = _coerce_text(proc.stderr)
        except subprocess.TimeoutExpired as exc:
            rc = 124
            stdout_raw = _coerce_text(getattr(exc, "stdout", ""))
            stderr_raw = _coerce_text(getattr(exc, "stderr", "")) or f"timed out after {timeout}s"
        except FileNotFoundError:
            rc = 127
            stderr_raw = "opencode binary not found"
        except Exception as exc:
            rc = 1
            stderr_raw = f"{type(exc).__name__}: {exc}"
        cleaned = _clean_opencode_output(stdout_raw)
        rate_limited = is_rate_limit_error(stdout_raw, stderr_raw, cleaned)
        payload_err = _is_provider_error_payload(cleaned)
        if rate_limited or payload_err:
            eff_rc = rc if rc != 0 else 1
            ok = False
            if rate_limited:
                _demote_rate_limited(cand, "rate_limit")
                if fallback and role != "private":
                    added_pool = False
                    for pool_m in OPENCODE_FREE_POOL:
                        if pool_m not in queue and pool_m not in demoted:
                            queue.append(pool_m)
                            added_pool = True
                    if not added_pool:
                        for pool_m in OPENCODE_FREE_POOL:
                            if pool_m not in queue:
                                queue.append(pool_m)
        else:
            eff_rc = rc
            ok = bool(rc == 0 and cleaned)
        last = {
            "ok": ok,
            "model_used": cand,
            "role": role,
            "attempts": len(models_tried),
            "rc": eff_rc,
            "ms": 0.0,
            "text": "" if (rate_limited or payload_err) else cleaned,
            "stdout": stdout_raw,
            "stderr": stderr_raw or (cleaned if (rate_limited or payload_err) else ""),
            "models_tried": list(models_tried),
        }
        if rate_limited:
            last["rate_limited"] = True
            last["retryable"] = True
            last["error"] = "rate_limit"
        elif payload_err:
            last["retryable"] = True
            last["error"] = "provider_error"
        if ok:
            winner = last
            break
        if rate_limited and idx < len(queue) and not os.environ.get("OMEGA_HOME"):
            time.sleep(min(0.15 * len(models_tried), 0.5))
    result = winner if winner is not None else last
    result["attempts"] = len(models_tried)
    result["models_tried"] = list(models_tried)
    result["ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return result


def _run_one_task(index: int, task: Any) -> dict[str, Any]:
    if not isinstance(task, dict):
        return {
            "ok": False, "model_used": "", "role": "code", "attempts": 0, "rc": 1,
            "ms": 0.0, "text": "", "stdout": "", "stderr": "task must be a dict",
            "id": index,
        }
    timeout = task.get("timeout", 120)
    try:
        timeout_int = int(timeout)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        timeout_int = 120
    try:
        res = run_free(
            str(task.get("prompt", "")),
            role=str(task.get("role") or "code"),
            model=task.get("model"),
            cwd=task.get("cwd"),
            timeout=timeout_int,
        )
    except Exception as exc:
        res = {
            "ok": False, "model_used": "", "role": str(task.get("role") or "code"),
            "attempts": 0, "rc": 1, "ms": 0.0, "text": "", "stdout": "",
            "stderr": f"{type(exc).__name__}: {exc}",
        }
    out = dict(res)
    out["id"] = task.get("id", index)
    return out


def dispatch_parallel(
    tasks: list[dict[str, Any]],
    *,
    max_workers: int = 4,
) -> dict[str, Any]:
    """Run task dicts concurrently; results preserve input order.

    Each task supports ``prompt``, ``role``, ``model``, ``cwd``, ``timeout``
    and ``id`` (echoed into its result; defaults to the input index).
    """
    t0 = time.perf_counter()
    task_list = list(tasks or [])
    workers = max(1, int(max_workers))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(_run_one_task, i, task) for i, task in enumerate(task_list)]
        results = [fut.result() for fut in futures]
    passed = sum(1 for r in results if r.get("ok"))
    return {
        "ok": all(bool(r.get("ok")) for r in results),
        "passed": passed,
        "total": len(task_list),
        "ms": round((time.perf_counter() - t0) * 1000, 2),
        "results": results,
    }


def _run_verify(verify_cmd: str, *, cwd: str | None, timeout: int) -> tuple[int, str]:
    """Run ``verify_cmd`` via ``bash -c``; return (rc, combined output tail)."""
    try:
        proc = subprocess.run(
            ["bash", "-c", str(verify_cmd)],
            capture_output=True,
            text=True,
            timeout=int(timeout),
            cwd=cwd,
        )
        rc = int(proc.returncode)
        stdout_raw = _coerce_text(proc.stdout)
        stderr_raw = _coerce_text(proc.stderr)
    except subprocess.TimeoutExpired as exc:
        rc = 124
        stdout_raw = _coerce_text(getattr(exc, "stdout", ""))
        stderr_raw = _coerce_text(getattr(exc, "stderr", "")) or f"verify timed out after {timeout}s"
    except FileNotFoundError:
        return 127, "bash binary not found"
    except Exception as exc:
        return 1, f"{type(exc).__name__}: {exc}"
    parts = [p for p in (stdout_raw, stderr_raw) if p]
    combined = "\n".join(parts)
    return rc, combined[-8000:]


def code_and_verify(
    prompt: str,
    verify_cmd: str,
    *,
    cwd: str | None = None,
    role: str = "code",
    model: str | None = None,
    max_retries: int = 2,
    timeout: int = 120,
    verify_timeout: int = 60,
) -> dict[str, Any]:
    """Closed-loop self-healing coder: model writes, ``verify_cmd`` gates, model repairs.

    On verify success returns immediately. On verify failure (while retries
    remain) the next ``run_free`` call gets a tight repair prompt carrying
    the exact failing command and the last 1600 chars of its output.
    A verify *timeout* (rc=124) is ambiguous — the write may have landed —
    so it is re-verified once (doubled budget) before any repair is issued
    (verify-before-retry, arXiv:2608.02645).
    """
    t0 = time.perf_counter()
    budget = max(1, int(max_retries) + 1)
    models_tried: list[str] = []
    last_res: dict[str, Any] = {}
    verify_rc = 1
    verify_combined = ""
    attempt = 0
    cur_prompt = str(prompt)
    for attempt in range(1, budget + 1):
        last_res = run_free(cur_prompt, role=role, model=model, cwd=cwd, timeout=timeout)
        res_tried = last_res.get("models_tried")
        if isinstance(res_tried, list) and res_tried:
            models_tried.extend(str(m) for m in res_tried)
        else:
            tried = _candidate_models(role, model, True)
            n_tried = int(last_res.get("attempts") or 1)
            models_tried.extend(tried[:n_tried])
        if not last_res.get("ok"):
            verify_rc = int(last_res.get("rc") or 1) or 1
            verify_combined = str(last_res.get("stderr") or last_res.get("text") or "coder failed")
            if attempt <= int(max_retries):
                cur_prompt = (
                    f"{prompt}\n\nPrevious coder attempt failed ({verify_combined[:400]}). "
                    f"Apply the smallest correct fix and ensure verify passes: {verify_cmd}"
                )
            continue
        verify_rc, verify_combined = _run_verify(verify_cmd, cwd=cwd, timeout=verify_timeout)
        _reverified = False
        if verify_rc == 124 and attempt < budget:
            # AMBIGUOUS (timeout-after-dispatch): the model's write may have
            # landed while verification itself timed out. Re-verify once with
            # a doubled budget before any repair — per Mansoor et al. 2026
            # (arXiv:2608.02645), only a confirmed-absent postcondition may
            # trigger a retry; a blind repair duplicates landed work.
            _rc2, _comb2 = _run_verify(verify_cmd, cwd=cwd, timeout=max(verify_timeout * 2, verify_timeout))
            if _rc2 == 0:
                _reverified = True
            verify_rc, verify_combined = _rc2, _comb2
        if verify_rc == 0:
            return {
                "ok": True,
                "verified": True,
                "reverified": _reverified,
                "attempts": attempt,
                "model_used": str(last_res.get("model_used") or ""),
                "models_tried": models_tried,
                "role": role,
                "rc": int(last_res.get("rc") or 0),
                "verify_rc": 0,
                "verify_tail": verify_combined[-2000:],
                "text": str(last_res.get("text") or ""),
                "stdout": str(last_res.get("stdout") or ""),
                "stderr": str(last_res.get("stderr") or ""),
                "ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        if attempt <= int(max_retries):
            tail1600 = verify_combined[-1600:]
            cur_prompt = (
                f"Your previous attempt did not pass verification. Fix the code minimally.\n"
                f"ORIGINAL TASK:\n{prompt}\n\n"
                f"FAILING VERIFY COMMAND (exact): {verify_cmd}\n\n"
                f"VERIFY OUTPUT (last 1600 chars):\n{tail1600}\n\n"
                f"Apply the smallest correct fix for exactly this failure, then stop. "
                f"The verify command above will be re-run."
            )
    return {
        "ok": False,
        "verified": False,
        "attempts": attempt,
        "model_used": str(last_res.get("model_used") or ""),
        "models_tried": models_tried,
        "role": role,
        "rc": int(last_res.get("rc") or 1),
        "verify_rc": int(verify_rc),
        "verify_tail": verify_combined[-2000:],
        "text": str(last_res.get("text") or ""),
        "stdout": str(last_res.get("stdout") or ""),
        "stderr": str(last_res.get("stderr") or ""),
        "ms": round((time.perf_counter() - t0) * 1000, 2),
    }


_DIM_SYNONYMS: dict[str, tuple[str, ...]] = {
    "mechanism": ("mechanism",),
    "falsifiability": ("falsifiability", "falsifier", "falsifiable"),
    "non_consensus": ("non_consensus", "nonconsensus", "non-consensus"),
}


def _answer_for(ans: dict[str, Any], index: int, dim: str, model: str) -> tuple[Any, bool]:
    lowered = {str(k).lower(): v for k, v in ans.items()}
    prefixes = (
        f"r{index}", f"response{index}", f"resp{index}",
        f"candidate{index}", f"model{index}", f"{index}",
    )
    keys: list[str] = []
    for prefix in prefixes:
        for syn in _DIM_SYNONYMS.get(dim, (dim,)):
            keys.append(f"{prefix}_{syn}")
    keys.append(str(model).lower())
    keys.append(f"{str(model).lower()}_{dim}")
    for key in keys:
        if key in lowered:
            return lowered[key], True
    return None, False


def _fallback_scores(alive: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Offline heuristic when decide() is unavailable: longest structured response wins."""
    scores: list[dict[str, Any]] = []
    for i, resp in enumerate(alive):
        text = str(resp.get("text") or "")
        low = text.lower()
        has_mech = ("mechanism" in low) or ("because" in low) or ("->" in text) or ("\u2192" in text)
        has_fals = (
            ("falsif" in low) or ("would fail" in low) or ("would be wrong" in low)
            or ("test:" in low)
        )
        length_score = min(1.0, len(text) / 800.0)
        mechanism = round(min(1.0, 0.25 + 0.45 * length_score + (0.2 if has_mech else 0.0)), 4)
        falsifiability = 0.9 if has_fals else 0.35
        non_consensus = round(0.35 + 0.4 * length_score, 4)
        ev = round(mechanism * falsifiability * (0.5 + 0.5 * non_consensus), 6)
        scores.append({
            "index": i,
            "model": resp.get("model_used") or resp.get("model") or "",
            "model_used": resp.get("model_used") or resp.get("model") or "",
            "mechanism": mechanism,
            "falsifiability": falsifiability,
            "non_consensus": non_consensus,
            "ev": ev,
            "source": "fallback",
        })
    return scores


def council_vote(
    question: str,
    *,
    models: list[str] | None = None,
    timeout: int = 45,
    cwd: str | None = None,
) -> dict[str, Any]:
    """Parallel 3-model council adjudicated by ONE zero-output-token decide() call.

    Each model answers concisely (mechanism + falsifier, <=120 words). All
    surviving non-empty responses are scored per model on mechanism /
    falsifiability / non_consensus; the winner maximises
    ``EV = mechanism * falsifiability * (0.5 + 0.5 * non_consensus)``.
    If decide() is unavailable/offline, the longest structured response wins.
    """
    t0 = time.perf_counter()
    if models is not None:
        council_models = list(models)
    else:
        from datetime import datetime
        if datetime.now(UTC).strftime('%Y-%m-%d') > '2026-12-15':
            council_models = [m for m in _DEFAULT_COUNCIL_MODELS if 'muse-ember-1.1-free' not in m]
            if 'opencode/nemotron-3.5-lightning-free' not in council_models:
                council_models.insert(0, 'opencode/nemotron-3.5-lightning-free')
        else:
            council_models = list(_DEFAULT_COUNCIL_MODELS)
    prompt = (
        f"Question: {question}\n"
        "Answer concisely (<=120 words total): state (1) the concrete mechanism, "
        "and (2) a falsifier - a specific observation that would prove it wrong. No filler."
    )

    def _one(m: str) -> dict[str, Any]:
        return run_free(prompt, role="reason", model=m, cwd=cwd, timeout=timeout, fallback=False)

    with ThreadPoolExecutor(max_workers=max(1, len(council_models))) as ex:
        raw_results = list(ex.map(_one, council_models))

    all_responses: list[dict[str, Any]] = []
    for m, res in zip(council_models, raw_results):
        all_responses.append({
            "model": m,
            "model_used": str(res.get("model_used") or m),
            "ok": bool(res.get("ok")),
            "rc": int(res.get("rc") or 0),
            "ms": float(res.get("ms") or 0.0),
            "text": _clean_opencode_output(str(res.get("text") or res.get("stdout") or "")),
            "stdout": str(res.get("stdout") or ""),
            "stderr": str(res.get("stderr") or ""),
        })
    alive = [r for r in all_responses if str(r.get("text") or "").strip()]
    if not alive:
        return {
            "ok": False,
            "winner_model": "",
            "winner_text": "",
            "winner_ev": 0.0,
            "scores": [],
            "responses": [],
            "decision_output_tokens": 0,
            "ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    input_lines = [f"QUESTION: {question}"]
    questions: dict[str, dict[str, Any]] = {}
    for i, resp in enumerate(alive):
        input_lines.append(f"[R{i}] ({resp['model_used']})\n{str(resp['text'])[:1500]}")
        questions[f"r{i}_mechanism"] = {
            "type": "noul",
            "instructions": f"Does response {i} state a concrete causal mechanism that explains the answer?",
        }
        questions[f"r{i}_falsifiability"] = {
            "type": "noul",
            "instructions": f"Does response {i} give a specific falsifier that would prove it wrong?",
        }
        questions[f"r{i}_non_consensus"] = {
            "type": "noul",
            "instructions": f"Is response {i} non-consensus / contrarian rather than generic mainstream advice?",
        }
    input_text = "\n\n".join(input_lines)

    scores: list[dict[str, Any]] | None = None
    try:
        dec = _run_decide(input_text, questions)
    except Exception:
        dec = {"ok": False, "error": "decide_exception"}
    ans = dec.get("answers") if isinstance(dec, dict) else None
    if dec.get("ok") is False and not isinstance(ans, dict):
        ans = None
    if isinstance(ans, dict) and ans:
        parsed: list[dict[str, Any]] = []
        any_found = False
        for i, resp in enumerate(alive):
            vals: dict[str, float] = {}
            for dim in ("mechanism", "falsifiability", "non_consensus"):
                entry, found = _answer_for(ans, i, dim, str(resp["model_used"]))
                any_found = any_found or found
                vals[dim] = _decision_value(entry) if found else 0.5
            ev = round(
                vals["mechanism"] * vals["falsifiability"] * (0.5 + 0.5 * vals["non_consensus"]), 6
            )
            parsed.append({
                "index": i,
                "model": resp["model_used"],
                "model_used": resp["model_used"],
                "mechanism": round(vals["mechanism"], 4),
                "falsifiability": round(vals["falsifiability"], 4),
                "non_consensus": round(vals["non_consensus"], 4),
                "ev": ev,
                "source": "decide",
            })
        if any_found:
            scores = parsed
    if scores is None:
        scores = _fallback_scores(alive)

    best_idx = max(range(len(scores)), key=lambda j: float(scores[j].get("ev") or 0.0))
    winner = alive[best_idx]
    return {
        "ok": True,
        "winner_model": str(winner["model_used"]),
        "winner_text": str(winner["text"]),
        "winner_ev": float(scores[best_idx].get("ev") or 0.0),
        "scores": scores,
        "responses": alive,
        "decision_output_tokens": 0,
        "ms": round((time.perf_counter() - t0) * 1000, 2),
    }


def _extract_json_object(text: str) -> Any:
    if not text:
        return None
    stripped = text.strip()
    try:
        parsed = json.loads(stripped)
        return parsed
    except (ValueError, TypeError):
        pass
    start = stripped.find("{")
    end = stripped.rfind("}")
    if 0 <= start < end:
        try:
            return json.loads(stripped[start : end + 1])
        except (ValueError, TypeError):
            return None
    return None


def benchmark_free_models(*, timeout: int = 20) -> dict[str, Any]:
    """Live-benchmark all 6 free models in parallel on JSON accuracy & latency."""
    t0 = time.perf_counter()
    prompt = 'Reply with ONLY a JSON object, no markdown, no extra text: {"answer": 42, "ok": true}'

    def _bench_one(m: str) -> dict[str, Any]:
        res = run_free(prompt, role="fast", model=m, timeout=timeout, fallback=False)
        text = str(res.get("text") or "")
        parsed = _extract_json_object(text)
        json_ok = isinstance(parsed, dict)
        correct = bool(
            (isinstance(parsed, dict) and parsed.get("answer") == 42)
            or (isinstance(parsed, (int, float)) and not isinstance(parsed, bool) and parsed == 42)
            or text.strip() == "42"
        )
        return {
            "model": m,
            "model_used": str(res.get("model_used") or m),
            "ok": bool(res.get("ok")) and correct,
            "run_ok": bool(res.get("ok")),
            "json_ok": json_ok,
            "correct": correct,
            "accuracy": 1.0 if correct else 0.0,
            "rc": int(res.get("rc") or 0),
            "ms": float(res.get("ms") or 0.0),
            "text": text,
        }

    with ThreadPoolExecutor(max_workers=len(ALL_FREE_MODELS)) as ex:
        results = list(ex.map(_bench_one, ALL_FREE_MODELS))
    passed = sum(1 for r in results if r.get("correct"))
    fastest_model = ""
    correct_results = [r for r in results if r.get("correct")]
    if correct_results:
        fastest_model = str(min(correct_results, key=lambda r: float(r.get("ms") or 0.0))["model"])
    return {
        "ok": bool(results) and passed == len(results),
        "passed": passed,
        "total": len(results),
        "ms": round((time.perf_counter() - t0) * 1000, 2),
        "models": results,
        "results": results,
        "fastest_model": fastest_model,
    }


# ---- Kilo Gateway ─────────────────────────────────────────────────────
# Live-verified 2026-12-11: GET https://api.kilo.ai/api/gateway/models (no auth)
# returns {"data": [...]} with isFree flags (11 free models; all mayTrainOnYourPrompts)
# and POST https://api.kilo.ai/api/gateway/chat/completions (anonymous, free-only,
# 200 req/hour/IP) returns OpenAI-style responses (choices[0].message.content).
# kilo-auto/free resolved server-side to reflection/beam-contributor on 2026-12-11.

KILO_BASE_URL = "https://api.kilo.ai/api/gateway"
KILO_MODELS_URL = "https://api.kilo.ai/api/gateway/models"
KILO_CHAT_URL = "https://api.kilo.ai/api/gateway/chat/completions"
KILO_AUTO_FREE = "kilo-auto/free"
KILO_FREE_CATALOG_TTL = 60  # seconds
# Lanes permitted for private prompts (strict privacy kill-switch). Z.ai and
# Groq are allow-listed but not yet wired in this module (no API keys present);
# the live executable lane is opencode/deepseek-v4.1-flash-free (zero-retention).
PROTECTED_PRIVATE_PROVIDERS = (
    "opencode/deepseek-v4.1-flash-free",
    "z.ai",
    "groq",
)
KILO_PRIVACY_KILL_SWITCH_REASON = (
    "privacy_kill_switch: private prompts stay on OpenCode DeepSeek V4.1 Flash Free / Z.ai / Groq "
    "lanes; they are never sent to Kilo Gateway (free models may log prompts and train on them)."
)
_KILO_MODELS_CACHE: dict[str, Any] = {"at": 0.0, "data": None}
_KILO_STATUS_MARKER = "\n__STATUS__"


def reset_kilo_models_cache() -> None:
    """Clear the live-catalog cache (tests + fresh discovery)."""
    _KILO_MODELS_CACHE["at"] = 0.0
    _KILO_MODELS_CACHE["data"] = None


def _split_kilo_stdout(raw: str) -> tuple[str, str]:
    """Split curl output into (body, http_status) using the ``__STATUS__`` marker."""
    idx = raw.rfind(_KILO_STATUS_MARKER)
    if idx < 0:
        return raw, ""
    return raw[:idx], raw[idx + len(_KILO_STATUS_MARKER):].strip()


def _kilo_get(url: str, timeout: int) -> tuple[int, str, str, str]:
    """GET ``url`` via curl; returns (rc, status, body, stderr). Never raises."""
    cmd = ["curl", "-sS", "-m", str(int(timeout)), "-w", "\n__STATUS__%{http_code}", url]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=int(timeout))
        rc = int(proc.returncode)
        raw = _coerce_text(proc.stdout)
        stderr_raw = _coerce_text(proc.stderr)
    except subprocess.TimeoutExpired as exc:
        rc = 124
        raw = _coerce_text(getattr(exc, "stdout", ""))
        stderr_raw = _coerce_text(getattr(exc, "stderr", "")) or f"timed out after {timeout}s"
    except FileNotFoundError:
        return 127, "", "", "curl binary not found"
    except Exception as exc:
        return 1, "", "", f"{type(exc).__name__}: {exc}"
    body, status = _split_kilo_stdout(raw)
    return rc, status, body, stderr_raw


def _kilo_post(url: str, payload: dict, timeout: int) -> tuple[int, str, str, str]:
    """POST ``payload`` (JSON) via curl; returns (rc, status, body, stderr). Never raises."""
    cmd = [
        "curl", "-sS", "-m", str(int(timeout)),
        "-X", "POST", "-H", "Content-Type: application/json",
        "-d", "@-", "-w", "\n__STATUS__%{http_code}", url,
    ]
    try:
        proc = subprocess.run(
            cmd, input=json.dumps(payload), capture_output=True, text=True,
            timeout=int(timeout),
        )
        rc = int(proc.returncode)
        raw = _coerce_text(proc.stdout)
        stderr_raw = _coerce_text(proc.stderr)
    except subprocess.TimeoutExpired as exc:
        rc = 124
        raw = _coerce_text(getattr(exc, "stdout", ""))
        stderr_raw = _coerce_text(getattr(exc, "stderr", "")) or f"timed out after {timeout}s"
    except FileNotFoundError:
        return 127, "", "", "curl binary not found"
    except Exception as exc:
        return 1, "", "", f"{type(exc).__name__}: {exc}"
    body, status = _split_kilo_stdout(raw)
    return rc, status, body, stderr_raw


def discover_kilo_free_models(
    *,
    timeout: int = 15,
    cache_ttl: int = KILO_FREE_CATALOG_TTL,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Live GET ``/api/gateway/models``; return the current free catalog.

    Result: ``{ok, total, free, free_count, cached, error?, ms}``. Free entries
    are filtered by the gateway's own ``isFree`` marker (with ``kilo-auto/free``
    and ``*:free`` ids accepted as free even if the marker is missing). Fail-closed:
    any transport/parse error yields ``ok=False`` with an empty catalog, never a
    broken caller. 60s in-process cache; call ``reset_kilo_models_cache()`` to force a refetch.
    """
    if use_cache and _KILO_MODELS_CACHE["data"] is not None and (time.time() - _KILO_MODELS_CACHE["at"]) < int(cache_ttl):
        cached = dict(_KILO_MODELS_CACHE["data"])
        cached["cached"] = True
        return cached
    t0 = time.perf_counter()
    rc, status, body, stderr = _kilo_get(KILO_MODELS_URL, timeout)
    if rc == 127:
        return {"ok": False, "error": "curl_missing", "total": 0, "free": [], "free_count": 0, "cached": False, "ms": 0.0}
    if rc != 0 or status != "200":
        return {
            "ok": False,
            "error": f"discovery_failed rc={rc} http={status or 'none'}",
            "stderr": stderr,
            "total": 0,
            "free": [],
            "free_count": 0,
            "cached": False,
            "ms": round((time.perf_counter() - t0) * 1000, 2),
        }
    parsed = _extract_json_object(body)
    models_raw = parsed.get("data") if isinstance(parsed, dict) else None
    if not isinstance(models_raw, list):
        return {
            "ok": False,
            "error": "discovery_bad_shape",
            "total": 0,
            "free": [],
            "free_count": 0,
            "cached": False,
            "ms": round((time.perf_counter() - t0) * 1000, 2),
        }
    free: list[dict[str, Any]] = []
    for m in models_raw:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or "").strip()
        if not mid:
            continue
        is_free = bool(m.get("isFree"))
        if not is_free and (mid == KILO_AUTO_FREE or mid.endswith(":free")):
            is_free = True
        if not is_free:
            continue
        free.append({
            "id": mid,
            "name": str(m.get("name") or mid),
            "context_length": m.get("context_length"),
            "mayTrainOnYourPrompts": bool(m.get("mayTrainOnYourPrompts")),
        })
    result = {
        "ok": True,
        "total": len(models_raw),
        "free": free,
        "free_count": len(free),
        "cached": False,
        "ms": round((time.perf_counter() - t0) * 1000, 2),
    }
    _KILO_MODELS_CACHE["at"] = time.time()
    _KILO_MODELS_CACHE["data"] = dict(result)
    return result


def kilo_gateway_allowed(
    role: str = "code",
    *,
    private: bool = False,
    model: str | None = None,
) -> tuple[bool, str]:
    """Strict privacy kill-switch for Kilo Gateway. Returns ``(allowed, reason)``.

    Private prompts NEVER reach Kilo Gateway: they stay on the protected
    zero-retention lanes — OpenCode DeepSeek V4.1 Flash Free / Z.ai / Groq
    (see ``PROTECTED_PRIVATE_PROVIDERS``). Every live free model may log prompts
    and train on them (``isFree`` + ``mayTrainOnYourPrompts``), so the gate is
    enforced before any bytes leave the device.
    """
    if private or role == "private":
        return False, KILO_PRIVACY_KILL_SWITCH_REASON
    return True, "ok"


def run_kilo_free(
    prompt: str,
    *,
    model: str = KILO_AUTO_FREE,
    timeout: int = 120,
    private: bool = False,
    cwd: str | None = None,
) -> dict[str, Any]:
    """Run one prompt on the Kilo Gateway free tier (``kilo-auto/free`` or any live free model).

    Strict privacy kill-switch: if ``private`` is true the call refuses to touch
    Kilo Gateway entirely — no network call is made — and returns
    ``{ok: False, privacy_kill_switch: True, gate: <reason>}``.
    Public anonymous access: 200 req/hour/IP; kilo-auto/free resolves server-side
    (2026-12-11: ``reflection/beam-contributor``).
    """
    t0 = time.perf_counter()
    allowed, reason = kilo_gateway_allowed(role="code", private=private, model=model)
    if not allowed:
        return {
            "ok": False,
            "model_used": "",
            "role": "kilo",
            "attempts": 0,
            "rc": 1,
            "ms": 0.0,
            "text": "",
            "stdout": "",
            "stderr": reason,
            "privacy_kill_switch": True,
            "gate": reason,
        }
    payload = {
        "model": str(model),
        "messages": [{"role": "user", "content": str(prompt)}],
        "stream": False,
    }
    rc, status, body, stderr = _kilo_post(KILO_CHAT_URL, payload, timeout)
    text = ""
    model_used = str(model)
    if rc == 0 and status == "200":
        parsed = _extract_json_object(body)
        if isinstance(parsed, dict):
            choices = parsed.get("choices")
            if isinstance(choices, list) and choices:
                first = choices[0]
                if isinstance(first, dict):
                    msg_obj = first.get("message")
                    if isinstance(msg_obj, dict):
                        text = _coerce_text(msg_obj.get("content"))
            model_used = str(parsed.get("model") or model)
            if not text:
                stderr = stderr or "kilo gateway: empty content"
    rate_limited = is_rate_limit_error(text, body, stderr)
    if rate_limited:
        ok = False
        stderr = stderr or text or "rate_limit"
        text = ""
    else:
        ok = rc == 0 and status == "200" and bool(text)
    return {
        "ok": ok,
        "model_used": model_used if ok else str(model),
        "role": "kilo",
        "attempts": 1,
        "rc": rc,
        "status": status,
        "ms": round((time.perf_counter() - t0) * 1000, 2),
        "text": text,
        "stdout": body,
        "stderr": stderr,
    }


def _run_kilo_gateway(
    prompt: str,
    *,
    role: str = "code",
    model: str | None = None,
    cwd: str | None = None,
    timeout: int = 120,
    fallback: bool = True,
    private: bool = False,
) -> dict[str, Any]:
    """Kilo Gateway dispatch inside ``run_free(gateway="kilo")``.

    Strict privacy kill-switch: if the prompt is private (``role == "private"``
    or ``private=True``), never touch Kilo Gateway — fall back to the protected
    private lane (OpenCode DeepSeek V4.1 Flash Free / Z.ai / Groq — zero-retention
    or trust-safe lanes) via the opencode ``private`` role chain and return the
    result with ``privacy_kill_switch: True``.
    """
    t0 = time.perf_counter()
    allowed, reason = kilo_gateway_allowed(role=role, private=private, model=model)
    if not allowed:
        res = run_free(
            prompt, role="private", timeout=timeout, cwd=cwd,
            fallback=fallback, gateway="opencode",
        )
        res["gateway"] = "kilo"
        res["privacy_kill_switch"] = True
        res["kill_switch_reason"] = reason
        res["ms"] = round((time.perf_counter() - t0) * 1000, 2)
        return res
    candidates = [model or KILO_AUTO_FREE]
    if fallback:
        # Live failover across the current free catalog (excluding the failed candidate).
        # discover_kilo_free_models never raises (fail-closed, ok=False on error).
        disc = discover_kilo_free_models(timeout=min(int(timeout), 15))
        if disc.get("ok"):
            for m in disc.get("free", []):
                mid = str(m.get("id") or "")
                if mid and mid not in candidates:
                    candidates.append(mid)
                    if len(candidates) >= 4:
                        break
    models_tried: list[str] = []
    last: dict[str, Any] | None = None
    for cand in candidates:
        models_tried.append(cand)
        res = run_kilo_free(prompt, model=cand, timeout=timeout)
        last = res
        if res.get("ok"):
            break
    result = last or {
        "ok": False, "model_used": "", "role": "kilo", "attempts": 0, "rc": 1,
        "ms": 0.0, "text": "", "stdout": "", "stderr": "no candidate models",
    }
    result["attempts"] = len(models_tried)
    result["models_tried"] = models_tried
    result["gateway"] = "kilo"
    result["role"] = role if role and role != "kilo" else "kilo"
    result["ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return result
