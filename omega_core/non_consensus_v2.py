"""OMEGA APEX v15.0 — Extreme Non-Consensus & Move-37 Discovery Engine (`omega nc`).

Replaces broken keyword-chopping RSS lookups with a 4-stage ruthless Move-37 pipeline:
1. Obvious-Answer Assassination: explicitly names & BANS the 3 mainstream/ChatGPT answers.
2. 4-Axis Semantic Orthogonal Decomposition (`$0` Gemini 3 Flash + instant offline fallback):
   splits any goal across orthogonal Move-37 axes (Contract Dissolution, Control Inversion,
   Substrate/Incentive Subsidy, Geographic/Info Asymmetry) + authentic native CN/RU queries.
3. Live Primary Discovery + Real Body Inspection (`ThreadPoolExecutor`):
   queries live primary APIs & technical indexes (fresh GitHub repos/issues,
   Arctic Shift urgent buyer demand, HN Algolia, arXiv, Habr/Juejin),
   filters out stale >3yr noise, fake API credits, and <30-star honeypots.
4. Adversarial Kill Log + Fresh-Context `$0` "Average-ChatGPT Killer" Prosecutor:
   kills mathematically weak or mainstream options (auto-logging true walls to IMPOSSIBLE.md)
   and promotes only verified Move-37 survivors with cheapest 48h falsification tests.

Also provides:
- `prosecute_consensus_slop(user_req, draft)`: fast (<6s) fresh-context `$0` Move-37 Stop
  Prosecutor that vetoes mainstream ChatGPT slop BEFORE the user ever sees it.
- `record_negative_constraint` / `match_negative_constraints`: auto-compiles every user
  pushback ("none of this works", "consensus", "never suggest X") into permanent cross-chat
  hard vetoes so OMEGA never repeats a weak pattern twice.
"""
from __future__ import annotations

import datetime
import html
import json
import os
import re
import shlex
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from .errors import swallow as _omega_swallow

try:
    from .decisions import decide as _decide_impl
except Exception:  # pragma: no cover - decisions is a stdlib-only leaf module
    _decide_impl = None  # type: ignore[assignment]

# Patchable alias: tests may patch ``omega_core.non_consensus_v2.decide``
# or ``omega_core.decisions.decide``; ``_run_decide`` honours both targets.
decide = _decide_impl
_ORIG_DECIDE = _decide_impl

# Patchable alias: tests may patch ``omega_core.non_consensus_v2.run_free``
# or ``omega_core.free_compute.run_free``; ``_call_free_gemini`` honours
# both, lazily importing the latter only on total Gemini failure.
run_free = None

# Patchable feral seams (Alien Space v3): when set to a callable/module by
# tests, the feral swarm honours them; otherwise the real engines are loaded.
best_of_n_tournament = None
ArtifactSandbox = None
verify_math_claims = None
ergodic_ruin_check = None
research_pro = None


def _run_decide(input_text: str, questions: dict[str, dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
    """Resolve ``decide()`` honouring patches on either this module or ``omega_core.decisions``."""
    patched = globals().get("decide")
    if patched is not None and patched is not _ORIG_DECIDE and callable(patched):
        return patched(input_text, questions, **kwargs)
    try:
        from .decisions import decide as _impl
    except Exception as _exc:
        _omega_swallow("nc_decide_import", _exc)
        return {"ok": False, "error": "decisions_unavailable"}
    if _impl is None or not callable(_impl):
        return {"ok": False, "error": "decisions_unavailable"}
    return _impl(input_text, questions, **kwargs)


def _decision_confidence(ans: Any) -> float:
    """Read a noul answer's YES-probability in [0, 1].

    For ``type='noul'`` (models/gemini-decision-1), ``ans['noul']`` is the
    YES-probability, whereas ``ans['confidence']`` is certainty in EITHER
    answer -- ``max(p, 1-p)`` (0.989 for an obvious NO at p=0.011). Reading
    ``confidence`` first therefore inverted every NO into a YES. Check the
    YES-probability keys in this exact order and only fall back to
    ``confidence`` when no YES-probability is present.
    """
    if isinstance(ans, (int, float)) and not isinstance(ans, bool):
        return max(0.0, min(1.0, float(ans)))
    if not isinstance(ans, dict):
        return 0.0
    value: Any = None
    if ans.get('noul') is not None:
        value = ans['noul']
    elif isinstance(ans.get('probabilities'), dict) and ans['probabilities'].get('yes') is not None:
        value = ans['probabilities']['yes']
    elif ans.get('score') is not None:
        value = ans['score']
    elif ans.get('probability') is not None:
        value = ans['probability']
    elif ans.get('prob') is not None:
        value = ans['prob']
    elif ans.get('confidence') is not None:
        value = ans['confidence']
    else:
        value = 0.0
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


_NC_MODEL_CASCADE: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-helium",
)
_OPENCODE_MOVE37_CHAIN: tuple[str, ...] = (
    "opencode/deepseek-v4.1-flash-free",
    "opencode/mimo-v2.6-flash-free",
    "opencode/muse-ember-1.1-free",
    "opencode/subq-savant-1.4-free",
)
_CANONICAL_AXES: tuple[str, ...] = (
    "contract_dissolution",
    "control_inversion",
    "substrate_subsidy",
    "asymmetry_arbitrage",
)
_RATE_LIMIT_RX = re.compile(
    r"(?:free\s+usage\s+limit\s+reached|connect\s+a\s+provider\s+or\s+subscribe|"
    r"subscribe\s+to\s+opencode|rate[\s_-]*limit(?:ed|ing)?|too\s+many\s+requests|"
    r"quota[\s_-]*exceeded|usage\s+limit\s+(?:reached|exceeded)|"
    r"(?:http|status|code|error|returned)[^\n]{0,36}\b429\b|\b429\b[^\n]{0,36}(?:too\s+many|rate|limit|quota|error))",
    re.IGNORECASE,
)


def _is_mocked(obj: Any) -> bool:
    return type(obj).__module__.startswith("unittest.mock")


def _is_rate_limit_banner(*texts: Any) -> bool:
    try:
        from .free_compute import is_rate_limit_error

        if is_rate_limit_error(*texts):
            return True
    except (ImportError, AttributeError, TypeError) as _exc:
        from .errors import swallow

        swallow("non_consensus_v2.rate_limit_import", _exc, hot=True)
    for raw in texts:
        txt = str(raw or "").strip()
        if txt and _RATE_LIMIT_RX.search(txt):
            return True
    return False


_HTML_RX = re.compile(r"<[^>]+>")
_JSON_FENCE_RX = re.compile(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", re.IGNORECASE)
_YEAR_RX = re.compile(r"\b(201\d|202[0-3])\b")
_PUSHBACK_RX = re.compile(
    r"\b(?:none\s+of\s+this|not\s+going\s+to\s+work|this\s+is\s+(?:shit|trash|garbage|useless)|"
    r"was\s+shit|too\s+obvious|too\s+generic|consensus\s+(?:slop|advice|shit)|stop\s+(?:suggesting|doing|using)|"
    r"never\s+(?:suggest|enable|use|do))\b",
    re.IGNORECASE,
)


def _strip_html(s: str, max_len: int = 600) -> str:
    return re.sub(r"\s+", " ", html.unescape(_HTML_RX.sub(" ", s or ""))).strip()[:max_len]


def _http_json(url: str, timeout_s: int = 10) -> Any:
    hdrs = {
        "User-Agent": "OMEGA-NonConsensus/15.0 (+https://github.com/giorgibwork/Absolute-max)",
        "Accept": "application/json",
    }
    if url.startswith("https://api.github.com"):
        hdrs["Accept"] = "application/vnd.github+json"
        gh_tok = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
        if gh_tok:
            hdrs["Authorization"] = f"Bearer {gh_tok}"
    urlopen_patched = type(urllib.request.urlopen).__module__.startswith("unittest.mock")
    if not urlopen_patched and "Authorization" not in hdrs:
        try:
            from .research import _scrapling_get as _sg
            _sc, _st = _sg(url, timeout=int(timeout_s), max_bytes=262144)
            if _sc == 200 and _st:
                return json.loads(_st[:262144])
        except Exception as _exc:
            _omega_swallow("nc_scrapling_json", _exc, hot=True)
    if not urlopen_patched:
        try:
            from .http_pool import get_session as _get_sess
            _sess = _get_sess()
            if _sess is None:
                raise RuntimeError("curl_cffi session unavailable")
            r = _sess.get(url, timeout=timeout_s, headers=hdrs)
            if r.status_code == 200:
                return r.json()
        except Exception as _exc:
            _omega_swallow("nc_cffi_json", _exc, hot=True)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _extract_json_obj(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    m = _JSON_FENCE_RX.search(text)
    cand = m.group(1) if m else text.strip()
    dec = json.JSONDecoder()
    pos = cand.find("{")
    while pos >= 0:
        try:
            obj, _ = dec.raw_decode(cand, pos)
            if isinstance(obj, dict):
                return obj
        except Exception as _exc:
            next_pos = cand.find("{", pos + 1)
            if next_pos < 0:
                _omega_swallow("nc_json_parse", _exc)
            pos = next_pos
            continue
        pos = cand.find("{", pos + 1)
    return None


_GEMINI_REST_LOCK = threading.Lock()
_GEMINI_REST_COOLDOWN_UNTIL: float = 0.0


def _log_failover(tag: str, exc: BaseException) -> None:
    """Record expected upstream 429/5xx/timeout failovers separately from hard errors."""
    try:
        fo_path = Path.home() / ".antigem" / "state" / "failovers.jsonl"
        fo_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": int(time.time()),
            "tag": tag,
            "type": type(exc).__name__,
            "msg": str(exc)[:160],
        }
        with fo_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError:
        return


def _call_free_gemini(
    prompt: str,
    *,
    max_tokens: int = 1024,
    timeout_s: int = 14,
    thinking_budget: int = 256,
    json_mode: bool = True,
) -> str:
    """Call $0 Gemini REST directly via stdlib with bounded thinkingBudget (~0.8-2.0s!).

    Live model fallback cascade: ``OMEGA_NC_MODEL`` env override first, then
    gemini-3.5-flash-lite -> gemini-helium. When ``GEMINI_API_KEY`` is
    missing or all Gemini REST attempts fail/429/timeout within the shared
    monotonic deadline, falls through directly to OpenCode ``$0`` failover
    (DeepSeek-V4.1-Flash -> MiMo-V2.6-Flash -> Muse-Ember -> SubQ-Savant).
    The API key travels in the ``x-goog-api-key`` header, never the URL.
    """
    deadline = time.monotonic() + max(1.0, float(timeout_s))
    _last_rest_exc: Exception | None = None
    _patched_rf = globals().get("run_free")

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        env_p = Path.home() / ".omega_env"
        if env_p.is_file():
            for ln in env_p.read_text(encoding="utf-8", errors="ignore").splitlines():
                if "GEMINI_API_KEY=" in ln and not ln.lstrip().startswith("#"):
                    api_key = ln.split("=", 1)[1].strip().strip('"').strip("'")
                    break

    global _GEMINI_REST_COOLDOWN_UNTIL
    with _GEMINI_REST_LOCK:
        _rest_ready = time.monotonic() >= _GEMINI_REST_COOLDOWN_UNTIL
    # Primary: direct Gemini REST with bounded per-call timeout; on HTTP 429/5xx
    # or timeout, break immediately (and cool down 60s) to fail over directly to $0 llm_pool.
    if api_key and _rest_ready:
        models: list[str] = []
        env_model = (os.environ.get("OMEGA_NC_MODEL") or "").strip()
        if env_model:
            models.append(env_model)
        for _m in _NC_MODEL_CASCADE:
            if _m not in models:
                models.append(_m)
        _rest_failover = False
        for model in models:
            for _attempt in range(2):
                rem = deadline - time.monotonic()
                if rem <= 0.5:
                    _rest_failover = True
                    break
                _max_out = max(max_tokens, thinking_budget + 384)
                if model == "gemini-helium":
                    # Thinking tokens count against the output budget and can
                    # truncate JSON below 2048 -- floor it.
                    _max_out = max(_max_out, 2048)
                gen_cfg: dict[str, Any] = {
                    "temperature": 0.2,
                    "maxOutputTokens": _max_out,
                }
                # gemini-3.5-flash-lite returns HTTP 200 JSON without
                # thinkingConfig; never send it for that model.
                if _attempt == 0 and model not in {"gemini-3.5-flash-lite", "gemini-helium"}:
                    gen_cfg["thinkingConfig"] = {"thinkingBudget": int(thinking_budget)}
                if json_mode:
                    gen_cfg["responseMimeType"] = "application/json"
                body = json.dumps({
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": gen_cfg,
                }).encode("utf-8")
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                req = urllib.request.Request(
                    url,
                    data=body,
                    headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=max(1.0, min(2.5, float(timeout_s), rem))) as resp:
                        data = json.loads(resp.read().decode("utf-8", errors="replace"))
                except urllib.error.HTTPError as _exc:
                    _last_rest_exc = _exc
                    if _exc.code == 400 and _attempt == 0 and model not in {"gemini-3.5-flash-lite", "gemini-helium"}:
                        continue  # retry this model once without thinkingConfig
                    # 429 / 5xx (503, 502, 500, 504): cool down 60s and fail over directly to $0 llm_pool
                    if _exc.code == 429 or _exc.code >= 500:
                        with _GEMINI_REST_LOCK:
                            _GEMINI_REST_COOLDOWN_UNTIL = time.monotonic() + 60.0
                        _rest_failover = True
                    break
                except Exception as _exc:  # timeout / URLError / decode failure: fail over directly
                    _last_rest_exc = _exc
                    with _GEMINI_REST_LOCK:
                        _GEMINI_REST_COOLDOWN_UNTIL = time.monotonic() + 60.0
                    _rest_failover = True
                    break
                if not isinstance(data, dict):
                    break  # malformed 200 body (list/str/null): advance to next model, never throw
                cands = data.get("candidates") or []
                first_cand = cands[0] if (isinstance(cands, list) and cands and isinstance(cands[0], dict)) else {}
                parts = ((first_cand.get("content") or {}).get("parts") or []) if first_cand else []
                text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
                if text:
                    return text
                # 200 OK with empty text (e.g. thinking tokens exhausted the
                # budget): advance to the next model instead of returning "".
                break
            if _rest_failover or deadline - time.monotonic() <= 0.5:
                break

    # Direct failover: $0 multi-provider llm_pool (local Snapdragon omega-llm ->
    # Groq/NIM -> Pollinations -> LLM7) unless run_free is explicitly mocked.
    if not callable(_patched_rf) and deadline - time.monotonic() > 1.0:
        rem_pool = max(1.5, min(14.0, deadline - time.monotonic()))
        try:
            from omega_core.llm_pool import call_free_llm

            pool_res = call_free_llm(
                prompt,
                max_tokens=max_tokens,
                timeout_s=rem_pool,
                json_mode=json_mode,
            )
            if pool_res.get("ok") and pool_res.get("text"):
                if _last_rest_exc is not None:
                    _log_failover("nc_gemini_rest_to_pool", _last_rest_exc)
                return str(pool_res["text"])
        except Exception as _pool_exc:
            _omega_swallow("nc_llm_pool", _pool_exc)
    if _last_rest_exc is not None and not callable(_patched_rf):
        _is_transient = (
            isinstance(_last_rest_exc, (TimeoutError, urllib.error.URLError))
            or (isinstance(_last_rest_exc, urllib.error.HTTPError) and (_last_rest_exc.code == 429 or _last_rest_exc.code >= 500))
        )
        if _is_transient:
            _log_failover("nc_gemini_rest", _last_rest_exc)
        else:
            _omega_swallow("nc_gemini_rest", _last_rest_exc)

    # Final fallback: missing GEMINI_API_KEY or every Gemini REST model failed.
    # Always allow when not in an unmocked OMEGA_HOME sandbox or when run_free /
    # subprocess.run is mocked.
    if os.environ.get("OMEGA_NO_MUSE_FALLBACK"):
        return ""
    if not callable(_patched_rf) and deadline - time.monotonic() <= 1.5:
        return ""
    try:
        _patched_run_free = globals().get("run_free")
        if callable(_patched_run_free):
            _rf = _patched_run_free
            _allow_opencode = True
        else:
            from . import free_compute as _fc

            _rf = _fc.run_free
            _allow_opencode = (
                not os.environ.get("OMEGA_HOME")
                or _is_mocked(_rf)
                or _is_mocked(getattr(_fc.subprocess, "run", None))
            )
        if not _allow_opencode or not callable(_rf):
            return ""
        demoted: set[str] = set()
        try:
            from .drift_state import active_demotions

            demoted = set(active_demotions())
        except Exception:
            demoted = set()
        chain = [m for m in _OPENCODE_MOVE37_CHAIN if m not in demoted]
        if not chain:
            chain = list(_OPENCODE_MOVE37_CHAIN[:2])
        for cand in chain:
            rem = deadline - time.monotonic()
            if rem <= 0.15:
                break
            _res = _rf(prompt, role="fast", model=cand, timeout=max(1, int(min(rem, 20))), fallback=False)
            if isinstance(_res, dict):
                if _res.get("ok") is False or ("rc" in _res and int(_res.get("rc") or 0) != 0):
                    if _is_rate_limit_banner(_res.get("text"), _res.get("stdout"), _res.get("stderr")):
                        try:
                            from .drift_state import demote_model

                            demote_model(cand, "rate_limit", hard_fail=True, ttl=7200)
                        except Exception as _exc:
                            from .errors import swallow

                            swallow("non_consensus_v2.demote_model", _exc, hot=True)
                    continue
                _text = str(_res.get("text") or _res.get("stdout") or "")
            elif isinstance(_res, str):
                _text = _res
            else:
                _text = str(getattr(_res, "text", "") or "")
            if not _text:
                continue
            try:
                from .free_compute import _clean_opencode_output

                _cleaned = _clean_opencode_output(_text)
                if _cleaned:
                    _text = _cleaned
            except Exception as _exc:
                _omega_swallow("nc_muse_fallback_clean", _exc)
            if _is_rate_limit_banner(_text):
                try:
                    from .drift_state import demote_model

                    demote_model(cand, "rate_limit", hard_fail=True, ttl=7200)
                except Exception as _exc:
                    from .errors import swallow

                    swallow("non_consensus_v2.demote_model", _exc, hot=True)
                continue
            _obj = _extract_json_obj(_text)
            if isinstance(_obj, dict) and "error" in _obj and len(_obj) <= 3:
                continue
            if _text.strip():
                return _text.strip()
    except Exception as _exc:
        _omega_swallow("nc_muse_fallback", _exc)
    return ""


# ---------------------------------------------------------------------------
# 1. Permanent Negative-Constraint Compiler (auto-learns from every pushback!)
# ---------------------------------------------------------------------------
def _neg_constraints_path(paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(os.path.dirname(p.evolution_db), "negative_constraints.json")


def list_negative_constraints(*, paths: OmegaPaths | None = None) -> list[dict[str, Any]]:
    fp = _neg_constraints_path(paths)
    if not os.path.isfile(fp):
        return []
    try:
        raw = json.loads(Path(fp).read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception as _exc:
        _omega_swallow("nc_neg_list", _exc)
        return []


def record_negative_constraint(
    domain: str,
    banned_pattern: str,
    reason: str,
    *,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Persist a permanent negative constraint so OMEGA never repeats a rejected move."""
    items = list_negative_constraints(paths=paths)
    entry = {
        "date": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d"),
        "domain": (domain or "general").strip().lower()[:48],
        "banned": (banned_pattern or "").strip()[:200],
        "reason": (reason or "").strip()[:300],
        "ts": int(time.time()),
    }
    items = [x for x in items if not (x.get("domain") == entry["domain"] and x.get("banned") == entry["banned"])]
    items.append(entry)
    atomic_json_write(_neg_constraints_path(paths), items[-80:])
    return {"ok": True, "entry": entry, "total": len(items)}


def auto_capture_pushback(user_input: str, *, prev_topic: str = "", paths: OmegaPaths | None = None) -> dict[str, Any] | None:
    """Detect user rejection/pushback in <0.5ms and persist as a typed negative constraint."""
    txt = (user_input or "").strip()
    if len(txt) < 12 or not _PUSHBACK_RX.search(txt):
        return None
    low = txt.lower()
    domain = "general"
    if any(k in low for k in ("money", "gel", "lari", "uk", "bounty", "grant", "upwork", "freelance", "cash", "trading")):
        domain = "cashflow"
    elif any(k in low for k in ("poco", "phone", "hyperos", "fps", "touch", "roblox", "tsb", "speed_mode")):
        domain = "vermeer"
    elif any(k in low for k in ("non-consensus", "non consensus", "research", "skill", "os", "hook")):
        domain = "os_research"
    elif prev_topic:
        domain = prev_topic[:32]
    return record_negative_constraint(
        domain=domain,
        banned_pattern=txt[:160],
        reason="Auto-captured live user pushback — banned from future consensus replies.",
        paths=paths,
    )


_NEG_STOPWORDS: frozenset[str] = frozenset({
    "the", "and", "for", "with", "into", "from", "that", "this", "not", "are",
    "was", "were", "your", "you", "my", "our", "all", "can", "will", "just",
    "how", "what", "when", "why", "about", "plan", "goal", "build", "make",
    "turn", "use", "using", "none", "going", "work", "auto", "captured",
    "live", "user", "pushback", "banned", "future", "consensus", "replies",
    "vetoed", "toggle", "advice", "without", "days", "best", "optimize",
})
_AUTO_PUSHBACK_BOILERPLATE = "auto-captured live user pushback — banned from future consensus replies."


def _extract_meaningful_tokens(text: str) -> set[str]:
    raw = re.findall(r"[a-z0-9_\u4e00-\u9fff\u0400-\u04ff]{2,}", (text or "").lower())
    out: set[str] = set()
    for tok in raw:
        if tok in _NEG_STOPWORDS:
            continue
        if tok.isascii() and len(tok) < 3:
            continue
        out.add(tok)
    return out


def match_negative_constraints(user_input: str, *, limit: int = 3, paths: OmegaPaths | None = None) -> list[dict[str, Any]]:
    """Return top matching permanent negative constraints for PreInvocation <hard_vetoes>."""
    items = list_negative_constraints(paths=paths)
    if not items:
        return []
    words = {w for w in _extract_meaningful_tokens(user_input) if not w.isdigit()}
    if not words:
        return []
    os_research_query = bool(words & {"research", "non_consensus", "hook", "skill", "omega", "slop"})
    scored: list[tuple[int, dict[str, Any]]] = []
    for it in items:
        dom = str(it.get("domain") or "").lower()
        banned = str(it.get("banned") or "").lower()
        reason = str(it.get("reason") or "").lower()
        if reason == _AUTO_PUSHBACK_BOILERPLATE:
            reason = ""
        blob = f"{dom} {banned} {reason}"
        it_words = {w for w in _extract_meaningful_tokens(blob) if not w.isdigit()}
        dom_words = {w for w in _extract_meaningful_tokens(f"{dom} {banned}") if not w.isdigit()}
        ov = len(words & it_words)
        dom_ov = len(words & dom_words)
        if dom == "os_research" and not os_research_query and ov < 2:
            continue
        if dom == "general" and ov < 2:
            continue
        if dom_ov >= 1 or ov >= 2:
            scored.append((ov + dom_ov, it))
    scored.sort(key=lambda x: (x[0], int(x[1].get("ts") or 0)), reverse=True)
    return [x[1] for x in scored[:limit]]


def _goal_anchor(goal: str, max_words: int = 5) -> str:
    """Extract clean whole-word anchor tokens without mid-word truncation."""
    tokens = [
        t for t in re.findall(r"[A-Za-z0-9_\u4e00-\u9fff\u0400-\u04ff-]+", (goal or "").strip())
        if t.lower() not in _NEG_STOPWORDS and (not t.isascii() or len(t) >= 2)
    ]
    if not tokens:
        tokens = re.findall(r"\S+", (goal or "").strip())
    return " ".join(tokens[:max_words]) or "target system"


def _classify_goal_domain(goal: str) -> str:
    low = (goal or "").lower()
    if any(k in low for k in (
        "visa", "spouse", "immigration", "passport", "savings compliance",
        "fee waiver", "legal", "solicitor", "ukvi", "appendix fm", "tax",
    )):
        if any(k in low for k in ("gel", "10000", "10k", "income", "freelance", "bounty")) and "visa" not in low:
            return "cashflow"
        return "legal_admin"
    if any(k in low for k in (
        "armwrestling", "tendon", "hypertrophy", "pronation", "cupping",
        "weightlifting", "squat", "deadlift", "strength", "muscle", "forearm",
        "elbow", "isometric", "eccentric", "gym", "workout",
    )):
        return "physical_training"
    if any(k in low for k in (
        "gel", "money", "usd", "income", "10000", "10k", "cash",
        "revenue", "freelance", "bounty", "earn", "client", "business",
    )):
        return "cashflow"
    if any(k in low for k in (
        "kernel", "android", "poco", "vermeer", "hyperos", "ai", "llm",
        "agent", "python", "code", "benchmark", "api", "scraper", "compiler",
        "cache", "github", "fps", "touch", "software", "cli",
    )):
        return "software_systems"
    return "general"


# ---------------------------------------------------------------------------
# 2. Semantic 4-Axis Move-37 Decomposition (replaces broken keyword chopping!)
# ---------------------------------------------------------------------------
def decompose_move37_axes(goal: str, *, use_llm: bool = True, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Ban 3 obvious consensus answers and synthesize 4 orthogonal Move-37 search axes + authentic CN/RU."""
    g = (goal or "").strip()
    neg = match_negative_constraints(g, limit=4, paths=paths)
    neg_banned = [str(n.get("banned") or "") for n in neg if n.get("banned")]
    can_llm = bool(use_llm) and (not os.environ.get("OMEGA_HOME") or _is_mocked(_call_free_gemini))
    if can_llm:
        neg_block = f"\nPERMANENT USER VETOES (MUST REMAIN BANNED): {json.dumps(neg_banned)}\n" if neg_banned else ""
        prompt = (
            "You are a ruthless Move-37 & Non-Consensus Research Strategist.\n"
            f"GOAL: {g}\n"
            f"{neg_block}\n"
            "Return ONLY valid JSON with these exact keys:\n"
            '{\n'
            '  "banned_consensus": ["obvious mainstream answer 1", "obvious 2", "obvious 3"],\n'
            '  "hidden_defaults": ["unquestioned assumption 1", "assumption 2"],\n'
            '  "axes": [\n'
            '    {"axis": "contract_dissolution", "angle": "...", "query_en": "3-6 sharp primary search terms"},\n'
            '    {"axis": "control_inversion", "angle": "...", "query_en": "..."},\n'
            '    {"axis": "substrate_subsidy", "angle": "...", "query_en": "..."},\n'
            '    {"axis": "asymmetry_arbitrage", "angle": "...", "query_en": "..."}\n'
            '  ],\n'
            '  "native_zh": "authentic Chinese technical/practitioner query (NOT chopped English)",\n'
            '  "native_ru": "authentic Russian practitioner/engineering query (NOT chopped English)"\n'
            '}\n'
            "No clichés. Every query must target primary sources, live APIs, real code, or measured benchmarks."
        )
        try:
            raw = _call_free_gemini(prompt, max_tokens=700, timeout_s=8)
        except Exception as _exc:  # API/503/429/patch failure must never throw: deterministic fallback below
            _omega_swallow("nc_decompose_llm", _exc)
            raw = ""
        parsed = _extract_json_obj(raw)
        if parsed and isinstance(parsed.get("axes"), list):
            dict_axes = [a for a in parsed["axes"] if isinstance(a, dict)]
            if len(dict_axes) >= 2:
                parsed = dict(parsed)
                parsed["axes"] = dict_axes
                bc = list(parsed.get("banned_consensus") or [])
                for nb in neg_banned:
                    if nb not in bc:
                        bc.append(nb)
                parsed["banned_consensus"] = bc
                parsed["source"] = "gemini_semantic_move37"
                return parsed

    # Deterministic high-leverage fallback (zero LLM / offline), domain-routed on canonical 4 axes
    domain = _classify_goal_domain(g)
    anchor = _goal_anchor(g, max_words=5)
    if domain == "cashflow":
        banned = [
            "Apply for generic freelance jobs on Upwork/Fiverr/HN",
            "Gamble small principal on negative-EV meme coins or high-frequency bots",
            "Chase 12% APY passive yield on <$1k capital",
        ]
        for nb in neg_banned:
            if nb not in banned:
                banned.append(nb)
        return {
            "source": "deterministic_move37",
            "domain": domain,
            "banned_consensus": banned,
            "hidden_defaults": [
                "Assuming starting capital must compound passively instead of tapping direct buyer cashflow",
                "Assuming earning $3k requires an employer interview rather than shipping a funded prototype",
            ],
            "axes": [
                {"axis": "contract_dissolution", "angle": "Ship a paid automation prototype directly to urgent buyers (no job-board interview)", "query_en": "automation scraper urgent buyer github issues help wanted"},
                {"axis": "asymmetry_arbitrage", "angle": "Fresh GitHub automation/scraper/AI-agent repos with unmet issue demand", "query_en": "ai agent automation scraper created recent github"},
                {"axis": "substrate_subsidy", "angle": "Arctic Shift r/forhire urgent paid demand matching owned Python/arm64 skills", "query_en": "forhire python scraper automation paid urgent"},
                {"axis": "control_inversion", "angle": "Buyer-initiated demands first: mine live forhire posts, then invert into a fixed-scope proof", "query_en": "freelance automation python script buyer demand"},
            ],
            "native_zh": "自动化 爬虫 AI智能体 订单 需求 实测 2026",
            "native_ru": "автоматизация парсинг AI агент заказ оплата 2026",
        }
    if domain == "physical_training":
        banned = [
            f"Copy generic 3x10 bodybuilding split for {anchor}",
            "Chase daily max-effort singles that outpace connective-tissue collagen synthesis",
            "Add junk volume instead of measuring joint-angle torque and tendon recovery",
        ]
        for nb in neg_banned:
            if nb not in banned:
                banned.append(nb)
        return {
            "source": "deterministic_move37",
            "domain": domain,
            "banned_consensus": banned,
            "hidden_defaults": [
                "Assuming muscle belly fatigue equals tendon remodeling stimulus",
                "Treating full-ROM dynamic reps as superior to joint-angle-specific heavy isometrics",
            ],
            "axes": [
                {"axis": "contract_dissolution", "angle": "Strip redundant accessory fluff; concentrate load on specific joint-angle vectors and collagen timing", "query_en": f"{anchor} isometric tendon collagen remodeling load"},
                {"axis": "control_inversion", "angle": "Autoregulate volume by morning grip/pain readiness and 48h soreness telemetry instead of rigid templates", "query_en": f"{anchor} eccentric heavy slow resistance biomechanics"},
                {"axis": "substrate_subsidy", "angle": "Exploit high-frequency low-fatigue micro-dosing (6h collagen synthesis window) using existing strap/body-weight geometry", "query_en": f"{anchor} collagen synthesis frequency loading protocol"},
                {"axis": "asymmetry_arbitrage", "angle": "Import elite strength-sport & tendon-rehab lever geometry missed by mainstream fitness blogs", "query_en": f"{anchor} lever torque moment arm training study"},
            ],
            "native_zh": "腕力 肌腱 肥大 胶原合成 等长收缩 生物力学 2026",
            "native_ru": "армрестлинг сухожилия гипертрофия изометрия биомеханика нагрузка 2026",
        }
    if domain == "legal_admin":
        banned = [
            f"Rely on forum anecdotes instead of primary statutory guidance for {anchor}",
            "Submit unindexed raw documents without pre-auditing continuity and discrepancy gaps",
            "Assume verbal/informal assurances satisfy strict documentary evidential rules",
        ]
        for nb in neg_banned:
            if nb not in banned:
                banned.append(nb)
        return {
            "source": "deterministic_move37",
            "domain": domain,
            "banned_consensus": banned,
            "hidden_defaults": [
                "Assuming partial or summarized records substitute for continuous primary evidence",
                "Waiting until application submission day to audit eligibility threshold math",
            ],
            "axes": [
                {"axis": "contract_dissolution", "angle": "Audit every mandatory documentary criterion upfront to eliminate preventable refusal triggers", "query_en": f"{anchor} primary guidance documentary requirements"},
                {"axis": "control_inversion", "angle": "Pre-verify bank/income continuity against caseworker refusal checklists before paying fees", "query_en": f"{anchor} refusal reasons administrative review"},
                {"axis": "substrate_subsidy", "angle": "Verify exact statutory fee-waiver, cash-savings, or timeline exemptions from official rules", "query_en": f"{anchor} official rules exemption calculation"},
                {"axis": "asymmetry_arbitrage", "angle": "Mine published tribunal/appeal decisions for edge-case compliance traps missed by checklists", "query_en": f"{anchor} tribunal decision compliance trap"},
            ],
            "native_zh": "配偶签证 存款合规 银行流水 官方条例 拒签风险 实测 2026",
            "native_ru": "семейная виза сбережения выписки комплаенс официальные правила 2026",
        }

    # Software / systems or general domain
    try:
        from .research import native_chinese_query as _nc_zh, native_russian_query as _nc_ru

        _det_zh = _nc_zh(g)
        _det_ru = _nc_ru(g)
    except Exception as _exc:
        _omega_swallow("nc_native_q", _exc, hot=True)
        _det_zh = ""
        _det_ru = ""
    if not _det_zh or re.search(r"[a-zA-Z]{4,}", _det_zh):
        _det_zh = (
            "内核 底层 架构 性能 基准测试 踩坑 2026"
            if domain == "software_systems"
            else "第一性原理 机制 实测 基准 对比 2026"
        )
    if not _det_ru or re.search(r"[a-zA-Z]{4,}", _det_ru):
        _det_ru = (
            "архитектура ядро оптимизация бенчмарк разбор 2026"
            if domain == "software_systems"
            else "механизм практика измерение разбор 2026"
        )
    banned = [
        f"Top-3 SEO blog advice for {anchor}",
        "Incremental 10% tuning without attacking the #1 bottleneck",
        "Unverified generic wrapper without primary benchmark",
    ]
    for nb in neg_banned:
        if nb not in banned:
            banned.append(nb)
    if domain == "software_systems":
        axes = [
            {"axis": "substrate_subsidy", "angle": "Native/hardware/kernel-level elimination of overhead", "query_en": f"{anchor} kernel native benchmark"},
            {"axis": "control_inversion", "angle": "Invert who initiates/verifies work (event/API-driven)", "query_en": f"{anchor} architecture issue failure"},
            {"axis": "contract_dissolution", "angle": "Delete the bottleneck step completely (radical subtraction)", "query_en": f"{anchor} root cause postmortem"},
            {"axis": "asymmetry_arbitrage", "angle": "Import battle-tested mechanism from adjacent engineering field", "query_en": f"{anchor} benchmark comparative study"},
        ]
    else:
        axes = [
            {"axis": "contract_dissolution", "angle": "Delete the bottleneck step completely (radical subtraction)", "query_en": f"{anchor} root cause elimination"},
            {"axis": "control_inversion", "angle": "Invert who initiates and verifies the outcome", "query_en": f"{anchor} verification workflow inversion"},
            {"axis": "substrate_subsidy", "angle": "Shift substrate or timing to capture free structural leverage", "query_en": f"{anchor} structural leverage measurement"},
            {"axis": "asymmetry_arbitrage", "angle": "Import battle-tested mechanism from an adjacent discipline", "query_en": f"{anchor} comparative empirical mechanism"},
        ]
    return {
        "source": "deterministic_move37",
        "domain": domain,
        "banned_consensus": banned,
        "hidden_defaults": [
            "Optimizing inside inherited constraints instead of changing substrate/binding time",
            "Accepting advertised counts instead of inspecting primary body/telemetry",
        ],
        "axes": axes,
        "native_zh": _det_zh,
        "native_ru": _det_ru,
    }


# ---------------------------------------------------------------------------
# 3. Live Primary Discovery + Body Verification (Zero 2023 RSS Garbage!)
# ---------------------------------------------------------------------------
def _probe_hn_live(query: str, limit: int = 5) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        u = "https://hn.algolia.com/api/v1/search?query=" + urllib.parse.quote(query) + f"&tags=(story,comment)&hitsPerPage={limit}"
        for h in (_http_json(u, timeout_s=8).get("hits") or [])[:limit]:
            title = str(h.get("title") or h.get("story_title") or "")[:120]
            body = _strip_html(str(h.get("comment_text") or h.get("story_text") or title), 360)
            url = str(h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID','')}")
            created = str(h.get("created_at") or "")[:10]
            if created and created < "2024-01-01":
                continue
            out.append({"source": "hn_live", "title": title or body[:90], "url": url, "date": created, "snippet": body})
    except Exception as _exc:
        _omega_swallow("nc_hn", _exc)
    return out


def _probe_github_primary(query: str, limit: int = 5) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        u = "https://api.github.com/search/repositories?q=" + urllib.parse.quote(query) + f"&sort=stars&order=desc&per_page={limit}"
        for r in (_http_json(u, timeout_s=8).get("items") or [])[:limit]:
            stars = int(r.get("stargazers_count") or 0)
            if stars < 30:
                continue
            out.append({
                "source": "github_primary",
                "title": f"{r.get('full_name')} (★{stars})",
                "url": str(r.get("html_url") or ""),
                "date": str(r.get("pushed_at") or "")[:10],
                "snippet": str(r.get("description") or "")[:280],
            })
    except Exception as _exc:
        _omega_swallow("nc_gh", _exc)
    return out


def _probe_arxiv_recent(query: str, limit: int = 4) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        u = "https://export.arxiv.org/api/query?search_query=all:" + urllib.parse.quote(query) + f"&sortBy=submittedDate&sortOrder=descending&max_results={limit}"
        req = urllib.request.Request(u, headers={"User-Agent": "OMEGA-NonConsensus/15.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            xml = resp.read().decode("utf-8", errors="replace")
        for entry in re.findall(r"<entry>([\s\S]*?)</entry>", xml)[:limit]:
            tm = re.search(r"<title>([\s\S]*?)</title>", entry)
            sm = re.search(r"<summary>([\s\S]*?)</summary>", entry)
            lm = re.search(r"<id>([\s\S]*?)</id>", entry)
            pm = re.search(r"<published>(\d{4}-\d{2}-\d{2})", entry)
            title = re.sub(r"\s+", " ", (tm.group(1) if tm else "")).strip()
            snip = re.sub(r"\s+", " ", (sm.group(1) if sm else "")).strip()[:320]
            date = pm.group(1) if pm else ""
            if date and date < "2024-06-01":
                continue
            if title and lm:
                out.append({"source": "arxiv_recent", "title": title[:130], "url": lm.group(1).strip(), "date": date, "snippet": snip})
    except (TimeoutError, OSError) as _exc:
        _omega_swallow("nc_arxiv", _exc, hot=True)
    except Exception as _exc:
        _omega_swallow("nc_arxiv", _exc)
    return out


def _probe_juejin_cn(query: str, limit: int = 3) -> list[dict[str, Any]]:
    """Live Juejin (CN) technical search via POST; swallow-guarded, timeout=6s."""
    q = (query or "").strip()
    if not q:
        return []
    out: list[dict[str, Any]] = []
    try:
        body = json.dumps({
            "keyword": q,
            "query": q,
            "limit": max(1, int(limit)),
            "search_type": 0,
            "cursor": "0",
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://api.juejin.cn/search_api/v1/search",
            data=body,
            headers={
                "User-Agent": "OMEGA-NonConsensus/15.0",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        payload = json.loads(raw)
        rows: list[Any] = []
        if isinstance(payload, dict):
            data = payload.get("data")
            if isinstance(data, list):
                rows = data
            elif isinstance(data, dict):
                for key in ("result", "items", "rows"):
                    if isinstance(data.get(key), list):
                        rows = data[key]
                        break
            if not rows and isinstance(payload.get("result"), list):
                rows = payload["result"]
        elif isinstance(payload, list):
            rows = payload
        for item in rows[: max(1, int(limit))]:
            if not isinstance(item, dict):
                continue
            title = _strip_html(str(item.get("title") or item.get("content_title") or ""), 200)
            url = str(item.get("url") or item.get("link") or item.get("original_url") or "")
            snippet = _strip_html(str(item.get("snippet") or item.get("content") or item.get("description") or title), 320)
            if title or url:
                out.append({
                    "source": "juejin_cn",
                    "title": title or snippet[:120],
                    "url": url,
                    "date": str(item.get("date") or item.get("created_at") or "")[:10],
                    "snippet": snippet,
                })
    except Exception as _exc:
        _omega_swallow("nc_juejin_cn", _exc)
    return out


def _probe_habr_ru(query: str, limit: int = 3) -> list[dict[str, Any]]:
    """Live Habr (RU) RSS search; swallow-guarded, timeout=6s."""
    q = (query or "").strip()
    if not q:
        return []
    out: list[dict[str, Any]] = []
    try:
        url = "https://habr.com/ru/rss/search/?q=" + urllib.parse.quote(q) + "&order_by=relevance&target_type=posts"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "OMEGA-NonConsensus/15.0", "Accept": "application/rss+xml, application/xml"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            xml = resp.read().decode("utf-8", errors="replace")
        for entry in re.findall(r"<item>([\s\S]*?)</item>", xml)[: max(1, int(limit))]:
            tm = re.search(r"<title>([\s\S]*?)</title>", entry)
            lm = re.search(r"<link>([\s\S]*?)</link>", entry)
            dm = re.search(r"<description>([\s\S]*?)</description>", entry)
            pm = re.search(r"<pubDate>([\s\S]*?)</pubDate>", entry)
            title = _strip_html(html.unescape(tm.group(1) if tm else ""), 200)
            link = html.unescape(lm.group(1).strip()) if lm else ""
            snippet = _strip_html(html.unescape(dm.group(1) if dm else ""), 320)
            date = ""
            if pm:
                mdate = re.search(r"(\d{4}-\d{2}-\d{2})", pm.group(1))
                date = mdate.group(1) if mdate else ""
                if not date:
                    try:
                        from email.utils import parsedate_to_datetime

                        _dt = parsedate_to_datetime(pm.group(1).strip())
                        date = _dt.strftime("%Y-%m-%d") if _dt else ""
                    except Exception:
                        date = ""
            if title or link:
                out.append({
                    "source": "habr_ru",
                    "title": title or snippet[:120],
                    "url": link,
                    "date": date,
                    "snippet": snippet or title,
                })
    except Exception as _exc:
        _omega_swallow("nc_habr_ru", _exc)
    return out


def _probe_live_grant_and_hackathon_apis(goal: str) -> list[dict[str, Any]]:
    """Money/business goals: query real controllable live signals (legacy name kept).

    Lottery/grant/hackathon polling is banned. Instead: fresh GitHub
    automation/scraper/AI-agent repos + recent issues (timeout=6s) and live
    Arctic Shift urgent buyer demand on r/forhire (timeout=6s).
    """
    low = (goal or "").lower()
    if not any(k in low for k in (
        "money", "gel", "usd", "income", "business", "revenue", "cash", "earn",
        "freelance", "client", "buyer", "paid", "grant", "bounty", "10k", "10000",
    )):
        return []
    out: list[dict[str, Any]] = []
    # 1a. Fresh GitHub automation/scraper/AI-agent repositories.
    try:
        gh_terms = "automation scraper ai-agent"
        u = (
            "https://api.github.com/search/repositories?q="
            + urllib.parse.quote(gh_terms)
            + "&sort=updated&order=desc&per_page=5"
        )
        payload = _http_json(u, timeout_s=6)
        items = payload.get("items") if isinstance(payload, dict) else []
        for r in (items or [])[:5]:
            if not isinstance(r, dict):
                continue
            out.append({
                "source": "github_fresh_repos",
                "title": f"{r.get('full_name')} automation/scraper signal",
                "url": str(r.get("html_url") or ""),
                "date": str(r.get("pushed_at") or r.get("updated_at") or "")[:10],
                "snippet": str(r.get("description") or "")[:280],
            })
    except Exception as _exc:
        _omega_swallow("nc_github_fresh_repos", _exc)
    # 1b. Fresh GitHub issues seeking help on automation/scraper/agent work.
    try:
        since = (datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=30)).strftime("%Y-%m-%d")
        issue_q = f"automation scraper ai agent created:>={since}"
        u = (
            "https://api.github.com/search/issues?q="
            + urllib.parse.quote(issue_q)
            + "&sort=created&order=desc&per_page=5"
        )
        payload = _http_json(u, timeout_s=6)
        items = payload.get("items") if isinstance(payload, dict) else []
        for r in (items or [])[:5]:
            if not isinstance(r, dict):
                continue
            out.append({
                "source": "github_fresh_issues",
                "title": str(r.get("title") or "fresh github issue")[:160],
                "url": str(r.get("html_url") or ""),
                "date": str(r.get("created_at") or "")[:10],
                "snippet": _strip_html(str(r.get("body") or r.get("title") or ""), 280),
            })
    except Exception as _exc:
        _omega_swallow("nc_github_fresh_issues", _exc)
    # 2. Live Arctic Shift urgent buyer demand (r/forhire).
    try:
        after_ts = int(time.time() - 7 * 24 * 3600)
        u = (
            "https://arctic-shift.photon-reddit.com/api/posts/search"
            f"?subreddit=forhire&after={after_ts}&limit=10&sort=desc"
        )
        payload = _http_json(u, timeout_s=6)
        rows = payload if isinstance(payload, list) else []
        if isinstance(payload, dict):
            rows = payload.get("data") or payload.get("posts") or []
        for row in (rows or [])[:10]:
            if not isinstance(row, dict):
                continue
            title = str(row.get("title") or "")
            raw_selftext = str(row.get("selftext") or row.get("body") or "").strip()
            if title.strip().lower().startswith("[for hire]") or raw_selftext.lower() in {"[removed]", "[deleted]"}:
                continue
            body = raw_selftext or title
            permalink = str(row.get("permalink") or row.get("url") or "")
            if permalink and not permalink.startswith("http"):
                permalink = "https://www.reddit.com/" + permalink.lstrip("/")
            created = row.get("created_utc") or row.get("created_ts") or row.get("created")
            date = ""
            try:
                date = datetime.datetime.fromtimestamp(float(created), tz=datetime.UTC).strftime("%Y-%m-%d") if created else ""
            except (TypeError, ValueError, OSError, OverflowError):
                date = str(created or "")[:10]
            blob = f"{title} {body}".lower()
            if any(k in blob for k in ("python", "scrap", "automation", "api", "script", "bot", "ai", "data", "pay")):
                out.append({
                    "source": "arctic_forhire",
                    "title": title[:160] or body[:120],
                    "url": permalink,
                    "date": date,
                    "snippet": _strip_html(body, 280),
                })
    except Exception as _exc:
        _omega_swallow("nc_arctic_forhire", _exc)
    return out


def _matches_neg_constraint(text: str, neg: list[dict[str, Any]]) -> str | None:
    """Return matching banned pattern if ``text`` violates any active negative constraint."""
    if not text or not neg:
        return None
    low = text.lower()
    txt_tokens = _extract_meaningful_tokens(low)
    for item in neg:
        banned = str(item.get("banned") or "").strip()
        if not banned:
            continue
        b_low = banned.lower()
        if len(b_low) >= 6 and b_low in low:
            return banned
        b_tokens = _extract_meaningful_tokens(b_low)
        if b_tokens and len(txt_tokens & b_tokens) >= min(2, len(b_tokens)):
            return banned
    return None


def _default_48h_test_for_domain(domain: str, axis_name: str) -> str:
    if domain == "physical_training":
        return f"Log 48h morning grip/tendon-pain telemetry & angle-specific torque after 1 controlled {axis_name} session."
    if domain == "legal_admin":
        return f"Audit 6 months of primary documents against statutory rules ({axis_name}) within 48h."
    if domain == "cashflow":
        return f"Verify live buyer/issue demand count and ship a 48h fixed-scope PoC via {axis_name}."
    return f"Run smallest primary measurement / benchmark on {axis_name} within 48h."


_DISCOVERY_TASK_LANES = {
    "hn": "hn_live",
    "gh": "github_primary",
    "live_apis": "live_apis",
    "arxiv": "arxiv_recent",
    "juejin_cn": "juejin_cn",
    "habr_ru": "habr_ru",
    "hyperresearch_scholar": "hyperresearch_scholar",
}
_DISCOVERY_SOURCE_LANES = {
    "hn_live": "hn_live",
    "github_primary": "github_primary",
    "github_fresh_repos": "github_primary",
    "github_fresh_issues": "github_primary",
    "arxiv_recent": "arxiv_recent",
    "juejin_cn": "juejin_cn",
    "habr_ru": "habr_ru",
    "arctic_forhire": "live_apis",
}


def _discovery_task_lane(name: str) -> str:
    return _DISCOVERY_TASK_LANES.get(str(name or "").split(":", 1)[0], "live_apis")


def _discovery_source_lane(source: str) -> str:
    return _DISCOVERY_SOURCE_LANES.get(str(source or ""), "hyperresearch_scholar")


def _rank_discovery_tasks(tasks: list[tuple[str, Any]], lane_priors: dict[str, dict[str, Any]]) -> list[tuple[str, Any]]:
    return sorted(
        tasks,
        key=lambda item: float((lane_priors.get(_discovery_task_lane(item[0])) or {}).get("utility") or 0.5),
        reverse=True,
    )


def _rank_discovery_evidence(evidence: list[dict[str, Any]], lane_priors: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        evidence,
        key=lambda item: float((lane_priors.get(_discovery_source_lane(str(item.get("source") or ""))) or {}).get("utility") or 0.5),
        reverse=True,
    )


def run_non_consensus_v2(
    goal: str,
    *,
    use_llm: bool = True,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Run the full 4-stage Extreme Non-Consensus / Move-37 pipeline (<15s, $0.00)."""
    t0 = time.perf_counter()
    neg = match_negative_constraints(goal, limit=4, paths=paths)
    decomp = decompose_move37_axes(goal, use_llm=use_llm, paths=paths)
    axes = decomp.get("axes") or []
    domain = str(decomp.get("domain") or _classify_goal_domain(goal))

    # Stage 3: Parallel live primary discovery across orthogonal axes.
    # Respect OMEGA_HOME unless a probe/urlopen is explicitly mocked in tests.
    probes_mocked = any(
        _is_mocked(fn)
        for fn in (
            _probe_hn_live,
            _probe_github_primary,
            _probe_arxiv_recent,
            _probe_juejin_cn,
            _probe_habr_ru,
            _probe_live_grant_and_hackathon_apis,
            urllib.request.urlopen,
        )
    )
    run_probes = (not os.environ.get("OMEGA_HOME")) or probes_mocked
    lane_names = sorted(set(_DISCOVERY_TASK_LANES.values()) | set(_DISCOVERY_SOURCE_LANES.values()))
    try:
        from .organism import priors_for, record_subsystem_outcomes

        lane_priors = priors_for("discovery_lane", lane_names, scope=domain, paths=paths) if run_probes else {}
    except Exception:
        lane_priors = {}
        priors_for = None
        record_subsystem_outcomes = None
    discovery_outcomes: list[dict[str, Any]] = []
    source_outcomes: list[dict[str, Any]] = []

    evidence: list[dict[str, Any]] = []
    if run_probes:
        has_gh_tok = bool((os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip())
        gh_cap = 4 if (has_gh_tok or _is_mocked(_probe_github_primary)) else 2
        gh_added = 0
        tasks: list[tuple[str, Any]] = [("live_apis", lambda: _probe_live_grant_and_hackathon_apis(goal))]
        for ax in axes[:4]:
            if not isinstance(ax, dict):
                continue  # malformed LLM axis entry: skip it, never throw
            q = str(ax.get("query_en") or _goal_anchor(goal))
            aname = str(ax.get("axis") or "axis")
            tasks.append((f"hn:{aname}", lambda q=q: _probe_hn_live(q, 3)))
            if gh_added < gh_cap:
                tasks.append((f"gh:{aname}", lambda q=q: _probe_github_primary(q, 3)))
                gh_added += 1
        _arxiv_keywords = (
            "ai", "llm", "agent", "kernel", "android", "algorithm", "quant", "biomech",
            "training", "compiler", "cache", "paper", "benchmark", "tendon",
        )
        if axes and any(k in goal.lower() for k in _arxiv_keywords):
            _first_ax = axes[0] if isinstance(axes[0], dict) else {}
            _arxiv_q = str(_first_ax.get("query_en") or _goal_anchor(goal))
            tasks.append(("arxiv", lambda _q=_arxiv_q: _probe_arxiv_recent(_q, 3)))

        _axis_keys = {str(k) for a in axes if isinstance(a, dict) for k in a}
        _axis_cn_q = ""
        _axis_ru_q = ""
        for _a in axes:
            if isinstance(_a, dict):
                _axis_cn_q = _axis_cn_q or str(_a.get("query_cn") or "")
                _axis_ru_q = _axis_ru_q or str(_a.get("query_ru") or "")
        _tech_goal = any(k in goal.lower() for k in (
            "ai", "llm", "agent", "kernel", "android", "device", "algorithm", "technical",
            "compiler", "benchmark", "api", "scraper", "automation", "python", "code", "model",
        ))
        if "query_cn" in _axis_keys or _axis_cn_q or _tech_goal:
            _cn_q = _axis_cn_q or str(decomp.get("native_zh") or _goal_anchor(goal))
            tasks.append(("juejin_cn", lambda _q=_cn_q: _probe_juejin_cn(_q, 3)))
        if "query_ru" in _axis_keys or _axis_ru_q or _tech_goal:
            _ru_q = _axis_ru_q or str(decomp.get("native_ru") or _goal_anchor(goal))
            tasks.append(("habr_ru", lambda _q=_ru_q: _probe_habr_ru(_q, 3)))
        if not probes_mocked:
            _hr_q = _goal_anchor(goal) or goal
            def _probe_hr(_q: str = _hr_q) -> list[dict[str, Any]]:
                from .research_pro import hyperresearch_scholar_search
                return hyperresearch_scholar_search(_q, limit=8, timeout_s=8.0)
            tasks.append(("hyperresearch_scholar", _probe_hr))

        if lane_priors:
            tasks = _rank_discovery_tasks(tasks, lane_priors)
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = {ex.submit(fn): name for name, fn in tasks}
            for fut in as_completed(futs):
                task_name = str(futs[fut])
                lane = _discovery_task_lane(task_name)
                try:
                    rows = fut.result(timeout=12) or []
                    evidence.extend(rows)
                    discovery_outcomes.append({"key": lane, "outcome": "win" if rows else "failure", "metric": len(rows)})
                    source_lanes = sorted({_discovery_source_lane(str(row.get("source") or "")) for row in rows if isinstance(row, dict)})
                    for source_lane in source_lanes:
                        discovery_outcomes.append({"key": source_lane, "outcome": "win", "metric": 1})
                    for row in rows:
                        if isinstance(row, dict) and row.get("url"):
                            source_outcomes.append({"key": str(row["url"]), "outcome": "win", "metric": 1})
                except Exception as _exc:
                    discovery_outcomes.append({"key": lane, "outcome": "failure", "metric": 1})
                    _omega_swallow(f"nc_probe_{task_name}", _exc)
        if evidence:
            try:
                from .research_pro import cluster_syndicated_sources
                evidence, _ = cluster_syndicated_sources(evidence)
            except Exception as _exc:
                _omega_swallow("nc_syndication_cluster", _exc)

    if discovery_outcomes and record_subsystem_outcomes is not None:
        try:
            record_subsystem_outcomes(
                "discovery_lane", discovery_outcomes, scope=domain, paths=paths, synthetic=probes_mocked,
            )
            if source_outcomes:
                record_subsystem_outcomes("source", source_outcomes, paths=paths, synthetic=probes_mocked)
        except Exception as _exc:
            _omega_swallow("nc_organism_outcomes", _exc, hot=True)

    # Deduplicate by URL, drop stale >3yr noise, enforce topical relevance & negative-constraint filter
    anchor_words = _extract_meaningful_tokens(
        goal + " " + " ".join(str(a.get("query_en", "")) if isinstance(a, dict) else "" for a in axes)
    )
    seen: set[str] = set()
    clean_ev: list[dict[str, Any]] = []
    neg_kills: list[dict[str, str]] = []
    for e in evidence:
        u = str(e.get("url") or "")
        if not u or u in seen:
            continue
        src = str(e.get("source") or "")
        item_date = str(e.get("date") or "")[:10]
        if item_date and item_date < "2024-01-01":
            continue
        if not item_date and _YEAR_RX.search(str(e.get("title") or "")) and "arxiv" not in src:
            continue
        blob_text = f"{e.get('title', '')} {e.get('snippet', '')}"
        hit_ban = _matches_neg_constraint(blob_text, neg)
        if hit_ban:
            neg_kills.append({
                "option": str(e.get("title") or u)[:120],
                "why_killed": f"Violates active negative constraint: {hit_ban[:100]}",
            })
            continue
        if src not in ("arctic_forhire", "juejin_cn", "habr_ru"):
            blob_words = _extract_meaningful_tokens(blob_text)
            min_ov = 1 if src in ("github_fresh_repos", "github_fresh_issues") else 2
            if anchor_words and len(anchor_words & blob_words) < min_ov:
                continue
        seen.add(u)
        clean_ev.append(e)

    if lane_priors:
        clean_ev = _rank_discovery_evidence(clean_ev, lane_priors)

    # Stage 4: Adversarial Kill Log & Survivor Ranking ($0 Gemini/OpenCode or deterministic)
    verdict_obj: dict[str, Any] = {"kill_log": list(neg_kills), "survivors": [], "prosecutor_mode": "deterministic"}
    can_llm = bool(use_llm) and (not os.environ.get("OMEGA_HOME") or _is_mocked(_call_free_gemini))
    if can_llm and clean_ev:
        ev_summary = "\n".join(
            f"- [{e['source']}] {e['title']} | {e['url']} | {e['snippet'][:180]}"
            for e in clean_ev[:14]
        )
        neg_list = [str(n.get("banned") or "") for n in neg if n.get("banned")]
        p_prompt = (
            "You are an Adversarial Move-37 Prosecutor. Kill mainstream clichés, fake credits, honeypots, and weak math.\n"
            f"GOAL: {goal}\n"
            f"BANNED CONSENSUS: {json.dumps(decomp.get('banned_consensus', []))}\n"
            f"ACTIVE NEGATIVE CONSTRAINTS (MUST KILL IF MATCHED): {json.dumps(neg_list)}\n"
            f"LIVE PRIMARY EVIDENCE:\n{ev_summary}\n\n"
            "Return ONLY valid JSON:\n"
            '{"kill_log": [{"option": "...", "why_killed": "exact math/evidence"}], '
            '"survivors": [{"move": "...", "axis": "...", "prior_p": 0.12, "mechanism": "WHY/HOW it works", "url": "...", "first_48h_test": "..."}]}'
        )
        raw = _call_free_gemini(p_prompt, max_tokens=850, timeout_s=8)
        parsed = _extract_json_obj(raw)
        if parsed and isinstance(parsed.get("survivors"), list):
            kept_survivors: list[dict[str, Any]] = []
            extra_kills = list(neg_kills) + list(parsed.get("kill_log") or [])
            for idx_s, s in enumerate(parsed.get("survivors") or []):
                if not isinstance(s, dict):
                    continue
                s_blob = f"{s.get('move', '')} {s.get('mechanism', '')} {s.get('axis', '')}"
                hit_ban = _matches_neg_constraint(s_blob, neg)
                if hit_ban:
                    extra_kills.append({
                        "option": str(s.get("move") or "candidate")[:120],
                        "why_killed": f"Violates active negative constraint: {hit_ban[:100]}",
                    })
                    continue
                s_copy = dict(s)
                if "prior_p" not in s_copy:
                    s_copy["prior_p"] = round(max(0.04, 0.14 - 0.02 * idx_s), 4)
                kept_survivors.append(s_copy)
            verdict_obj = {
                "kill_log": extra_kills,
                "survivors": kept_survivors,
                "prosecutor_mode": "gemini_3_flash_free",
            }

    if not verdict_obj["kill_log"]:
        verdict_obj["kill_log"] = [
            {"option": str(b)[:140], "why_killed": "Mainstream consensus / zero structural edge"}
            for b in (decomp.get("banned_consensus") or [])[:3]
        ]

    if not verdict_obj["survivors"]:
        if clean_ev:
            verdict_obj["survivors"] = [
                {
                    "move": e["title"],
                    "axis": _CANONICAL_AXES[i % len(_CANONICAL_AXES)],
                    "source": e["source"],
                    "prior_p": round(max(0.05, 0.14 - 0.02 * i), 4),
                    "mechanism": e["snippet"][:200],
                    "url": e["url"],
                    "first_48h_test": _default_48h_test_for_domain(domain, _CANONICAL_AXES[i % len(_CANONICAL_AXES)]),
                }
                for i, e in enumerate(clean_ev[:5])
            ]
        else:
            synth: list[dict[str, Any]] = []
            for i, ax in enumerate(axes[:4]):
                if not isinstance(ax, dict):
                    continue
                aname = str(ax.get("axis") or _CANONICAL_AXES[i % len(_CANONICAL_AXES)])
                angle = str(ax.get("angle") or "")
                if _matches_neg_constraint(f"{aname} {angle}", neg):
                    continue
                synth.append({
                    "move": f"{aname}: {angle[:90]}",
                    "axis": aname,
                    "prior_p": round(max(0.05, 0.14 - 0.02 * i), 4),
                    "mechanism": angle[:200],
                    "url": "",
                    "first_48h_test": _default_48h_test_for_domain(domain, aname),
                })
            verdict_obj["survivors"] = synth

    return {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "goal": goal,
        "domain": domain,
        "banned_consensus": decomp.get("banned_consensus") or [],
        "hidden_defaults": decomp.get("hidden_defaults") or [],
        "axes": axes,
        "native_queries": {"zh": decomp.get("native_zh", ""), "ru": decomp.get("native_ru", "")},
        "active_negative_constraints": neg,
        "primary_evidence_count": len(clean_ev),
        "discovery_lane_order": [_discovery_task_lane(name) for name, _ in tasks] if run_probes else [],
        "discovery_lane_priors": lane_priors,
        "kill_log": verdict_obj["kill_log"],
        "survivors": verdict_obj["survivors"],
        "prosecutor_mode": verdict_obj["prosecutor_mode"],
    }


# ---------------------------------------------------------------------------
# 4. Synchronous $0 "Average-ChatGPT Killer" Prosecutor (Stop-Hook Gate!)
# ---------------------------------------------------------------------------
def prosecute_consensus_slop(
    user_request: str,
    draft_response: str,
    *,
    timeout_s: int = 6,
) -> dict[str, Any]:
    """Zero-output-token Decision-1 prosecutor (legacy $0 Gemini fallback).

    PRIMARY path: one ``omega_core.decisions.decide()`` prefill pass
    (``models/gemini-decision-1``, ``cache_ttl=1800``) scoring 4 noul questions.
    Falls back to ``_call_free_gemini()`` only when ``decide()`` returns ok=False.
    """
    req = (user_request or "").strip()
    draft = (draft_response or "").strip()
    if len(draft) < 120 or os.environ.get("OMEGA_HOME"):
        return {"ok": True, "verdict": "PASS", "mode": "skipped_short_or_test", "reason": ""}

    _dec_input = f"USER REQUEST:\n{req[:600]}\n\nASSISTANT DRAFT:\n{draft[:2600]}\n"
    _dec_questions: dict[str, dict[str, Any]] = {
        "q_slop": {
            "type": "noul",
            "instructions": "Is the draft mainstream/generic ChatGPT advice (e.g. 'best practices', 'build a portfolio', 'it depends', generic checklists) OR pessimistic surrender ('blocked/empty/impossible/can't do it' without testing >=2 sanctioned alternatives) lacking genuine non-consensus/orthogonal levers?",
        },
        "q_unverified": {
            "type": "noul",
            "instructions": "Does the draft make unverified victory claims or mathematically impossible promises for the stated constraints?",
        },
        "q_evasive": {
            "type": "noul",
            "instructions": "Does the draft dodge the user's real request or dump filler?",
        },
        "q_alien": {
            "type": "noul",
            "instructions": "Does the draft contain a concrete, falsifiable non-consensus / Move-37 insight?",
        },
    }
    _dec_res: dict[str, Any] = {}
    try:
        _dec_res = _run_decide(
            _dec_input,
            _dec_questions,
            model="gemini-decision-1",
            cache_ttl=1800,
            timeout=max(2, int(timeout_s)),
        ) or {}
    except Exception as _exc:
        _omega_swallow("nc_prosecute_decide", _exc)
        _dec_res = {"ok": False}
    if _dec_res.get("ok"):
        _answers = _dec_res.get("answers") or {}
        q_slop = _decision_confidence(_answers.get("q_slop"))
        q_unverified = _decision_confidence(_answers.get("q_unverified"))
        q_evasive = _decision_confidence(_answers.get("q_evasive"))
        q_alien = _decision_confidence(_answers.get("q_alien"))
        scores = {
            "q_slop": round(q_slop, 4),
            "q_unverified": round(q_unverified, 4),
            "q_evasive": round(q_evasive, 4),
            "q_alien": round(q_alien, 4),
        }
        if q_slop >= 0.72 and q_alien < 0.55:
            return {
                "ok": True,
                "verdict": "VETO",
                "code": "AVERAGE_CHATGPT_SLOP",
                "mode": "gemini_decision_1",
                "output_tokens": 0,
                "scores": scores,
                "reason": f"Decision-1: mainstream ChatGPT slop (q_slop={q_slop:.2f}) with no concrete falsifiable Move-37 insight (q_alien={q_alien:.2f}).",
            }
        if q_unverified >= 0.78:
            return {
                "ok": True,
                "verdict": "VETO",
                "code": "BROKEN_MATH",
                "mode": "gemini_decision_1",
                "output_tokens": 0,
                "scores": scores,
                "reason": f"Decision-1: unverified victory claims or mathematically impossible promises (q_unverified={q_unverified:.2f}).",
            }
        if q_evasive >= 0.78:
            return {
                "ok": True,
                "verdict": "VETO",
                "code": "EVASIVE_OR_BLOAT",
                "mode": "gemini_decision_1",
                "output_tokens": 0,
                "scores": scores,
                "reason": f"Decision-1: draft dodges the user's real request or dumps filler (q_evasive={q_evasive:.2f}).",
            }
        # Deterministic Anti-Pessimism backstop: veto pessimistic slop ("blocked/empty/impossible/can't do it"
        # without >=2 sanctioned alternatives) even if Decision-1 scored q_slop below threshold.
        try:
            from .cognitive_kernel import audit_non_pessimism as _audit_np
            _np = _audit_np(draft)
            if _np.get("verdict") == "REVISE":
                _hits = ", ".join(_np.get("pessimistic_hits") or ["premature surrender"])
                return {
                    "ok": True,
                    "verdict": "VETO",
                    "code": "PESSIMISTIC_SLOP",
                    "mode": "deterministic_non_pessimism",
                    "output_tokens": 0,
                    "scores": scores,
                    "reason": f"Pessimistic surrender ({_hits}) without diagnosing root cause and testing >=2 sanctioned alternatives.",
                }
        except Exception as _exc:
            _omega_swallow("nc_prosecute_np", _exc, hot=True)
        return {
            "ok": True,
            "verdict": "PASS",
            "code": "OK",
            "mode": "gemini_decision_1",
            "output_tokens": 0,
            "scores": scores,
            "reason": "",
        }

    prompt = (
        "You are a HOSTILE clean-slate Move-37 Prosecutor. Be brutally honest.\n"
        f"USER GOAL: {req[:600]}\n\n"
        f"ASSISTANT DRAFT:\n{draft[:2600]}\n\n"
        "Score the draft on 3 strict checks:\n"
        "1. AVERAGE_CHATGPT_SLOP: Does this draft just give mainstream/obvious advice an out-of-the-box chatbot would give (e.g. 'apply on Upwork', 'build a portfolio', generic checklists) instead of genuine non-consensus/orthogonal levers?\n"
        "2. BROKEN_MATH_OR_UNVERIFIED: Are the numbers mathematically impossible for the stated constraint, or are claims unverified?\n"
        "3. EVASIVE_OR_BLOAT: Did it dodge the user's real request?\n\n"
        'Return ONLY valid JSON: {"verdict": "PASS" or "VETO", "code": "OK" or "AVERAGE_CHATGPT_SLOP" or "BROKEN_MATH", "reason": "1 sharp sentence"}'
    )
    raw = _call_free_gemini(prompt, max_tokens=512, timeout_s=max(timeout_s, 8), thinking_budget=192, json_mode=True)
    obj = _extract_json_obj(raw)
    if not obj or "error" in obj:
        return {"ok": False, "verdict": "VETO", "mode": "fail_closed_offline", "reason": "prosecutor unavailable; draft blocked"}
    verdict = str(obj.get("verdict") or "").strip().upper()
    if verdict not in ("PASS", "VETO"):
        return {"ok": False, "verdict": "VETO", "mode": "fail_closed_offline", "reason": "prosecutor unavailable; draft blocked"}
    if verdict != "VETO":
        return {"ok": True, "verdict": "PASS", "mode": "gemini_prosecutor_free", "reason": str(obj.get("reason") or "")}
    return {
        "ok": True,
        "verdict": "VETO",
        "code": str(obj.get("code") or "AVERAGE_CHATGPT_SLOP"),
        "mode": "gemini_prosecutor_free",
        "reason": str(obj.get("reason") or "Mainstream consensus slop detected by fresh-context Move-37 prosecutor."),
    }


# ---------------------------------------------------------------------------
# 5. ICML Verbalized Sampling (full distribution -> Alien Space tail winner!)
# ---------------------------------------------------------------------------
def _pick_alien_space_winner(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Pick the highest-EV tail candidate (prior_p <= 0.15 preferred, <=0.30 fallback)."""
    if not candidates:
        return {}
    tail = [c for c in candidates if float(c.get("prior_p") or 1.0) <= 0.15]
    if not tail:
        tail = [c for c in candidates if float(c.get("prior_p") or 1.0) <= 0.30]
    pool = tail or candidates
    return max(pool, key=lambda c: (float(c.get("ev") or 0.0), -float(c.get("prior_p") or 0.0)))


def _offline_verbalized_candidates(goal: str, k: int, *, paths: OmegaPaths | None = None) -> list[dict[str, Any]]:
    """Deterministic zero-LLM Verbalized Sampling fallback (p=0.55 -> p<0.15 tail), goal-conditioned."""
    g = (goal or "").strip() or "the stated goal"
    domain = _classify_goal_domain(g)
    anchor = _goal_anchor(g, max_words=5)
    neg = match_negative_constraints(g, limit=4, paths=paths)

    domain_tail: dict[str, list[tuple[str, str, str, str, float, float]]] = {
        "cashflow": [
            (
                "Contract dissolution",
                "contract_dissolution",
                f"Skip job-board interviews for {anchor}: ship a working 48h automation proof straight to urgent r/forhire buyers",
                "0 urgent buyer replies after 10 targeted working proofs in 48h.",
                0.92, 0.90,
            ),
            (
                "Control inversion",
                "control_inversion",
                f"Mine live GitHub automation issues with unmet demand for {anchor} and invert into a fixed-scope paid patch",
                "Maintainers/buyers reject fixed-scope patches across top 5 active repos.",
                0.86, 0.88,
            ),
            (
                "Substrate subsidy",
                "substrate_subsidy",
                f"Leverage $0 open-source/local arm64 tooling for {anchor} to deliver under-48h turnarounds with 100% margin",
                "Local $0 stack fails latency or accuracy spec on first real payload.",
                0.84, 0.86,
            ),
            (
                "Asymmetry arbitrage",
                "asymmetry_arbitrage",
                f"Exploit underserved non-English/technical scraping niches for {anchor} with <5 active builders",
                "Live primary issue/post counts show >10 competing replies within 1 hour.",
                0.88, 0.85,
            ),
        ],
        "physical_training": [
            (
                "Contract dissolution",
                "contract_dissolution",
                f"Drop redundant junk volume for {anchor}; concentrate on joint-angle-specific heavy isometrics and tendon loading",
                "Morning grip/tendon pain score worsens or torque stalls after 48h-72h microcycle.",
                0.91, 0.88,
            ),
            (
                "Control inversion",
                "control_inversion",
                f"Autoregulate {anchor} volume by morning tendon readiness and isometric force telemetry instead of fixed sets",
                "Autoregulated telemetry diverges >15% from actual match/lift force output.",
                0.86, 0.85,
            ),
            (
                "Substrate subsidy",
                "substrate_subsidy",
                f"Exploit the 6h collagen synthesis refractory window via brief low-fatigue micro-sessions for {anchor}",
                "Collagen-window micro-dosing produces higher soreness than standard 48h spacing.",
                0.94, 0.89,
            ),
            (
                "Asymmetry arbitrage",
                "asymmetry_arbitrage",
                f"Shift strap/lever moment-arm geometry for {anchor} to overload target connective tissue at lower systemic fatigue",
                "Lever shift reduces target torque or causes joint impingement on first test.",
                0.88, 0.86,
            ),
        ],
        "legal_admin": [
            (
                "Contract dissolution",
                "contract_dissolution",
                f"Audit every mandatory documentary criterion upfront for {anchor} to eliminate preventable refusal triggers",
                "Primary statutory rule check uncovers an unaddressed documentary gap within 48h.",
                0.93, 0.90,
            ),
            (
                "Control inversion",
                "control_inversion",
                f"Pre-verify bank continuity and statutory thresholds against caseworker refusal checklists for {anchor}",
                "Checklist audit shows <100% continuity across the full statutory window.",
                0.89, 0.88,
            ),
            (
                "Substrate subsidy",
                "substrate_subsidy",
                f"Verify exact statutory exemptions and cash-savings rules in primary guidance for {anchor}",
                "Official primary guidance rules out the exemption on exact date/balance math.",
                0.85, 0.84,
            ),
            (
                "Asymmetry arbitrage",
                "asymmetry_arbitrage",
                f"Inspect published tribunal appeal decisions for {anchor} to catch edge-case traps missed by checklists",
                "Primary tribunal corpus shows zero relevant edge-case precedents.",
                0.87, 0.85,
            ),
        ],
        "software_systems": [
            (
                "Contract dissolution",
                "contract_dissolution",
                f"Delete the serialized bottleneck layer completely for {anchor} via zero-copy / precomputed state",
                "Removing the layer breaks correctness invariants in the 48h smoke test.",
                0.90, 0.90,
            ),
            (
                "Control inversion",
                "control_inversion",
                f"Invert polling/validation in {anchor} into event-driven pre-checks with deterministic circuit breakers",
                "Event-driven path adds >5% tail latency vs baseline in local microbenchmark.",
                0.87, 0.88,
            ),
            (
                "Substrate subsidy",
                "substrate_subsidy",
                f"Move hot path of {anchor} onto native C/mmap/zero-output-token prefill substrate",
                "Native substrate fails to beat baseline p95 latency by >=2x in 48h.",
                0.93, 0.89,
            ),
            (
                "Asymmetry arbitrage",
                "asymmetry_arbitrage",
                f"Mine CN/RU kernel & systems postmortems for {anchor} to import undocumented bypasses",
                "Imported parameter yields <5% measured gain in A/B benchmark.",
                0.86, 0.84,
            ),
        ],
    }

    tail_plays = domain_tail.get(domain) or [
        (
            "Contract dissolution",
            "contract_dissolution",
            f"Delete the #1 bottleneck step completely for {anchor} instead of tuning around it",
            "Removing the step breaks a verified hard dependency within 48h.",
            0.90, 0.86,
        ),
        (
            "Control inversion",
            "control_inversion",
            f"Invert who initiates and verifies the outcome for {anchor}",
            "Inverted verification yields zero measurable improvement in 48h.",
            0.85, 0.85,
        ),
        (
            "Substrate subsidy",
            "substrate_subsidy",
            f"Switch substrate or timing window for {anchor} to gain free structural leverage",
            "New substrate fails primary eligibility/measurement check in 48h.",
            0.92, 0.88,
        ),
        (
            "Asymmetry arbitrage",
            "asymmetry_arbitrage",
            f"Mine CN/RU/primary practitioner evidence others overlook for {anchor}",
            "Primary-source audit reveals no actionable edge over baseline.",
            0.87, 0.84,
        ),
    ]

    archetypes: list[tuple[str, str, str, str, float, float]] = [
        (
            "Consensus playbook",
            "consensus",
            f"Apply mainstream best-practice checklist for {anchor}",
            "Baseline route fails to move the target metric within 48h.",
            0.25, 0.65,
        ),
        (
            "Incremental 10% tuning",
            "incremental",
            f"Squeeze 10% harder inside inherited constraints for {anchor}",
            "10% tuning cannot close the target gap within 48h.",
            0.32, 0.70,
        ),
        *tail_plays,
        (
            "48h falsification sprint",
            "asymmetry_arbitrage",
            f"Ship the smallest killable 48h probe for {anchor} before committing resources",
            "Probe cannot produce a binary pass/fail telemetry signal within 48h.",
            0.84, 0.87,
        ),
        (
            "Cross-domain import",
            "substrate_subsidy",
            f"Import a battle-tested mechanism from an adjacent high-reliability field for {anchor}",
            "Adjacent mechanism fails its first primary benchmark in 48h.",
            0.82, 0.82,
        ),
    ]

    out: list[dict[str, Any]] = []
    for i in range(max(1, int(k))):
        label, axis_name, mechanism, falsifier, lev, fals = archetypes[i % len(archetypes)]
        prior_p = round(max(0.03, 0.55 * (0.6 ** i)), 4)
        if _matches_neg_constraint(f"{label} {mechanism}", neg):
            lev = 0.05
        ev = round(lev * fals * (1.0 - prior_p), 4)
        out.append({
            "id": i + 1,
            "label": label,
            "axis": axis_name,
            "prior_p": prior_p,
            "leverage": lev,
            "falsifiability": fals,
            "mechanism": mechanism,
            "falsifier": falsifier,
            "ev": ev,
        })
    return out


def _normalize_verbalized_candidates(raw_list: Any, k: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw_list, list):
        return out
    for idx, item in enumerate(raw_list[:k]):
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or item.get("move") or item.get("name") or f"Candidate {idx + 1}").strip()[:160]
        mechanism = str(item.get("mechanism") or item.get("how") or item.get("angle") or "").strip()[:400]
        falsifier = str(item.get("falsifier") or item.get("first_48h_test") or item.get("test") or "").strip()[:300]
        try:
            prior_p = float(item.get("prior_p"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            prior_p = 0.55 * (0.6 ** idx)
        prior_p = round(max(0.01, min(1.0, prior_p)), 4)
        out.append({
            "id": item.get("id", idx + 1),
            "label": label,
            "prior_p": prior_p,
            "mechanism": mechanism,
            "falsifier": falsifier,
        })
    return out


def verbalized_sample_candidates(goal: str, *, k: int = 5, use_llm: bool = True) -> dict[str, Any]:
    """ICML Verbalized Sampling: full distribution (p=0.55 consensus -> p<0.15 alien tail).

    Live path (``use_llm`` and not in an isolated ``OMEGA_HOME`` test sandbox):
    ``_call_free_gemini()`` generates ``k`` candidates, then ONE zero-output-token
    ``omega_core.decisions.decide()`` pass scores each on non-consensus leverage +
    falsifiability and picks the highest-EV tail candidate. Always falls back to a
    clean deterministic offline distribution when offline or when the API fails.
    """
    g = (goal or "").strip()
    try:
        kk = max(1, min(int(k or 5), 10))
    except (TypeError, ValueError):
        kk = 5

    neg = match_negative_constraints(g, limit=4)
    can_llm = bool(use_llm) and (not os.environ.get("OMEGA_HOME") or _is_mocked(_call_free_gemini))
    if can_llm:
        neg_hint = ""
        if neg:
            neg_hint = " BANNED PATTERNS (never propose): " + "; ".join(str(n.get("banned") or "")[:80] for n in neg) + "."
        prompt = (
            f"GOAL: {g[:300]}{neg_hint}\n"
            f"Return ONLY compact JSON with {kk} candidates (prior_p descending 0.55 to 0.06): "
            '{"candidates":[{"id":"c1","label":"<=6 words","axis":"contract_dissolution|control_inversion|substrate_subsidy|asymmetry_arbitrage","prior_p":0.55,"mechanism":"<=45 words concrete mechanism","falsifier":"<=12 words"}]}'
        )
        raw = ""
        try:
            raw = _call_free_gemini(prompt, max_tokens=1024, timeout_s=10) or ""
        except Exception as _exc:
            _omega_swallow("nc_verbalized_llm", _exc)
            raw = ""
        parsed = _extract_json_obj(raw) if raw else None
        live_cands: list[dict[str, Any]] = []
        if isinstance(parsed, dict):
            live_cands = _normalize_verbalized_candidates(parsed.get("candidates") or parsed.get("approaches") or [], kk)
        if live_cands:
            lines = [f"GOAL: {g[:600]}", ""]
            questions: dict[str, dict[str, Any]] = {}
            for i, c in enumerate(live_cands):
                lines.append(
                    f"[C{i}] (prior_p={c['prior_p']}) {c['label']}: {c['mechanism']} | Falsifier: {c['falsifier']}"
                )
                questions[f"c{i}_leverage"] = {
                    "type": "noul",
                    "instructions": f"Does candidate [C{i}] offer genuine non-consensus/orthogonal leverage for GOAL rather than mainstream consensus advice?",
                }
                questions[f"c{i}_falsifiable"] = {
                    "type": "noul",
                    "instructions": f"Is candidate [C{i}] concrete, cheaply falsifiable within 48h, and free of unverified victory claims?",
                }
            dec_res: dict[str, Any] = {}
            try:
                dec_res = _run_decide(
                    "\n".join(lines),
                    questions,
                    model="models/gemini-decision-2",
                    cache_ttl=1800,
                    timeout=10,
                ) or {}
            except Exception as _exc:
                _omega_swallow("nc_verbalized_decide", _exc)
                dec_res = {"ok": False}
            if dec_res.get("ok"):
                answers = dec_res.get("answers") or {}
                for i, c in enumerate(live_cands):
                    leverage = _decision_confidence(answers.get(f"c{i}_leverage"))
                    falsifiable = _decision_confidence(answers.get(f"c{i}_falsifiable"))
                    if _matches_neg_constraint(f"{c.get('label', '')} {c.get('mechanism', '')}", neg):
                        leverage = min(leverage, 0.05)
                    c["leverage"] = round(leverage, 4)
                    c["falsifiability"] = round(falsifiable, 4)
                    c["ev"] = round(leverage * falsifiable * (1.0 - float(c["prior_p"])), 4)
            else:
                for c in live_cands:
                    c.setdefault("leverage", 0.0)
                    c.setdefault("falsifiability", 0.0)
                    base_ev = 1.0 - float(c["prior_p"])
                    if _matches_neg_constraint(f"{c.get('label', '')} {c.get('mechanism', '')}", neg):
                        base_ev *= 0.05
                    c.setdefault("ev", round(base_ev, 4))
            return {
                "ok": True,
                "source": "live_verbalized_sampling",
                "goal": g,
                "candidates": live_cands,
                "alien_space_winner": _pick_alien_space_winner(live_cands),
                "decision_output_tokens": 0,
            }

    offline_cands = _offline_verbalized_candidates(g, kk)
    return {
        "ok": True,
        "source": "offline_deterministic_fallback",
        "goal": g,
        "candidates": offline_cands,
        "alien_space_winner": _pick_alien_space_winner(offline_cands),
        "decision_output_tokens": 0,
    }


# ---------------------------------------------------------------------------
# Alien Space v3 — Feral Recombinator (Room 1) + Cold Guillotine (Room 2)
# ---------------------------------------------------------------------------

_FERAL_GENERATORS: tuple[str, ...] = (
    "substrate_physics",
    "mind_hybridizer",
    "middleman_dissolver",
    "unasked_100x_wildcard",
)
_FERAL_DEFAULT_PRIOR: dict[str, float] = {
    "substrate_physics": 0.08,
    "mind_hybridizer": 0.10,
    "middleman_dissolver": 0.09,
    "unasked_100x_wildcard": 0.07,
}
_FERAL_DECISION_MODEL = "models/gemini-decision-2"
_FERAL_UNASKED_TAG = "[UNASKED 100x LEAP — SURVIVED GUILLOTINE]"
_FERAL_MIND_MODEL_PATH = "/sdcard/Documents/OmegaVault/omega_shared/mind/MIND_MODEL.md"
_FERAL_FINANCIAL_RE = re.compile(
    r"\b(?:gel|usd|eur|dollars?|money|stake|bet|wager|gamble|gambling|all[\s\-]?in|"
    r"leverag\w*|margin|borrow\w*|principal|ruin|liquidat\w*|bankroll|capital|invest\w*|trading|perps?)\b",
    re.IGNORECASE,
)
_FERAL_RUINOUS_RE = re.compile(
    r"\b(?:all[\s\-]?in|bet\s+(?:all|everything|the\s+whole)|wager\s+(?:all|everything)|"
    r"gamble|gambling|whole\s+principal|entire\s+principal|leveraged?\s+(?:bet|wager|trade|position)|"
    r"\d+(?:\.\d+)?\s*x\s+leverage|risk\s+(?:the\s+)?(?:whole|entire|all))\b",
    re.IGNORECASE,
)
_FERAL_AMOUNT_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:gel|usd|eur|\$)", re.IGNORECASE)
_FERAL_URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+")
_FERAL_PY_FENCE_RE = re.compile(r"```(?:python|py)?\s*([\s\S]*?)```", re.IGNORECASE)
_FERAL_SANDBOX_CLS: Any = None


def _feral_fn_mocked(fn: Any) -> bool:
    try:
        return bool(fn is not None and _is_mocked(fn))
    except Exception:
        return False


def _feral_critic_fn() -> Any:
    try:
        from . import critic as _critic

        return getattr(_critic, "call_gemini_rest", None)
    except Exception as _exc:
        _omega_swallow("feral_critic_import", _exc)
        return None


def _feral_run_free_fn() -> Any:
    patched = globals().get("run_free")
    if callable(patched):
        return patched
    try:
        from .free_compute import run_free as _rf

        return _rf
    except Exception as _exc:
        _omega_swallow("feral_run_free_import", _exc)
        return None


def _feral_llm_seams_mocked() -> bool:
    seams: list[Any] = [globals().get("_call_free_gemini"), _feral_critic_fn(), _feral_run_free_fn()]
    return any(_feral_fn_mocked(fn) for fn in seams)


def _feral_tournament_fn() -> Any:
    patched = globals().get("best_of_n_tournament")
    if callable(patched):
        return patched
    try:
        from . import decisions as _dec

        return getattr(_dec, "best_of_n_tournament", None)
    except Exception as _exc:
        _omega_swallow("feral_tournament_import", _exc)
        return None


def _feral_tournament_mocked() -> bool:
    if _feral_fn_mocked(globals().get("best_of_n_tournament")):
        return True
    fn = _feral_tournament_fn()
    if _feral_fn_mocked(fn):
        return True
    # A mocked decide() underneath the real tournament also counts as online.
    try:
        from . import decisions as _dec

        return _feral_fn_mocked(getattr(_dec, "decide", None))
    except Exception:
        return False


def _feral_mind_hybrids(goal: str, paths: Any = None) -> list[str]:
    """Live spotted tools/repos from MIND_MODEL.md, else recent episodes."""
    hybrids: list[str] = []
    try:
        p = Path(_FERAL_MIND_MODEL_PATH)
        if p.is_file():
            text = p.read_text(encoding="utf-8", errors="ignore")
            for line in text.splitlines():
                s = line.strip()
                if s.startswith("- ") and len(s) > 3:
                    cand = s[2:].strip()
                    if cand and cand.lower() not in {h.lower() for h in hybrids}:
                        hybrids.append(cand[:80])
                if len(hybrids) >= 5:
                    break
            if not hybrids:
                for m in re.findall(r"\*\*([^*]{2,60})\*\*", text):
                    hybrids.append(m.strip()[:80])
                    if len(hybrids) >= 5:
                        break
    except Exception as _exc:
        _omega_swallow("feral_mind_model", _exc)
    if hybrids:
        return hybrids[:5]
    try:
        from . import episodes as _ep

        recall = getattr(_ep, "episode_recall", None)
        if callable(recall):
            res = recall(goal or "", limit=3, paths=paths)
            if isinstance(res, dict):
                for ep in res.get("episodes") or []:
                    if isinstance(ep, dict):
                        label = str(ep.get("strategy") or ep.get("lesson") or ep.get("goal") or "").strip()
                        ep_id = str(ep.get("ep_id") or "").strip()
                        entry = f"{ep_id}: {label}".strip(": ")[:90] if ep_id else label[:90]
                        if entry:
                            hybrids.append(entry)
    except Exception as _exc:
        _omega_swallow("feral_episode_recall", _exc)
    return hybrids[:5]


def _feral_candidate(
    generator: str,
    label: str,
    mechanism: str,
    prior_p: float,
    falsifier: str = "",
    probe_py: str | None = None,
    url: str = "",
) -> dict[str, Any]:
    mech = re.sub(r"\s+", " ", str(mechanism or "")).strip()[:600]
    lab = re.sub(r"\s+", " ", str(label or generator)).strip()[:160] or generator
    probe = str(probe_py).strip()[:1200] if probe_py else None
    text = f"[{generator}] {lab}: {mech}"
    if probe:
        text += f" probe_py: {probe}"
    return {
        "id": f"{generator}-1",
        "generator": generator,
        "label": lab,
        "mechanism": mech,
        "text": text,
        "prior_p": round(max(0.0, min(1.0, float(prior_p))), 4),
        "falsifier": str(falsifier or "").strip()[:300],
        "probe_py": probe,
        "url": str(url or "").strip()[:500],
    }


def _offline_feral_candidates(goal: str, mind_hybrids: list[str]) -> list[dict[str, Any]]:
    g = (goal or "").strip() or "the stated goal"
    anchor = _goal_anchor(g, max_words=5)
    hybrid = (mind_hybrids[0] if mind_hybrids else "a battle-tested spotted tool").strip()
    return [
        _feral_candidate(
            "substrate_physics",
            "Raw substrate bypass",
            f"Drop {anchor} onto the raw C/mmap/kernel fast path on the K70: pin the hot loop to a preallocated ring buffer and cut interpreter/HTTP overhead per call (CN 红米K70 physics inversion).",
            _FERAL_DEFAULT_PRIOR["substrate_physics"],
            "Microbenchmark shows <2x p95 gain over baseline on K70 within 48h.",
        ),
        _feral_candidate(
            "mind_hybridizer",
            "Mind hybrid transplant",
            f"Hybridize {anchor} with the live spotted tool '{hybrid}': graft its core mechanism directly onto the goal and benchmark the transplant side-by-side within 48h.",
            _FERAL_DEFAULT_PRIOR["mind_hybridizer"],
            "Transplant underperforms the unhybridized baseline in the 48h A/B benchmark.",
        ),
        _feral_candidate(
            "middleman_dissolver",
            "Delete the middleman",
            f"Delete the platform/interview/serialization middleman for {anchor} entirely: producer talks straight to consumer with zero intermediate parsing, scheduling, or permission layer.",
            _FERAL_DEFAULT_PRIOR["middleman_dissolver"],
            "Removing the middleman breaks a verified hard dependency within 48h.",
        ),
        _feral_candidate(
            "unasked_100x_wildcard",
            "Unasked 100x leap",
            f"Unasked 100x leap for {anchor} (xQc law): invert the assumed constraint itself so value compounds 100x by changing who pays/waits instead of optimizing inside the old frame.",
            _FERAL_DEFAULT_PRIOR["unasked_100x_wildcard"],
            "The inverted frame shows no measurable 100x-scale wedge in the 48h probe.",
        ),
    ]


def _feral_prompts(goal: str, mind_hybrids: list[str]) -> dict[str, str]:
    g = (goal or "").strip()[:600]
    hybrids = "; ".join(mind_hybrids[:5]) if mind_hybrids else "(none spotted; invent one from first principles)"
    suffix = (
        'Return ONLY compact JSON: {"label":"<=8 words","mechanism":"<=45 words concrete mechanism",'
        '"prior_p":0.08,"falsifier":"<=12 words","probe_py":"optional python one-liner proof or null",'
        f'"url":"optional primary url or empty"}}\nGOAL: {g}'
    )
    return {
        "substrate_physics": (
            "GENERATOR substrate_physics:\n"
            "You are a substrate-physics feral generator. Invent the rawest C/mmap/HTTP/kernel-level "
            "inversion for the goal (CN 红米K70 physics: syscalls, ring buffers, zero-copy, direct "
            f"memory paths). No politeness, no hedging.\n{suffix}"
        ),
        "mind_hybridizer": (
            "GENERATOR mind_hybridizer:\n"
            "You are a mind-hybridizer feral generator. Hybridize the goal with these live spotted "
            f"tools/repos/episodes: {hybrids}. Graft their core mechanism onto the goal.\n{suffix}"
        ),
        "middleman_dissolver": (
            "GENERATOR middleman_dissolver:\n"
            "You are a middleman-dissolver feral generator. Delete a platform/interview/serialization "
            "bottleneck completely: producer to consumer with no intermediate layer.\n"
            f"{suffix}"
        ),
        "unasked_100x_wildcard": (
            "GENERATOR unasked_100x_wildcard:\n"
            "You are an unasked-100x-wildcard feral generator. xQc law: explicitly invent a "
            "high-upside unasked 100x leap for the goal, inverting its assumed constraint itself. "
            "Set prior_p <= 0.12.\n"
            f"{suffix}"
        ),
    }


def _feral_extract_text(res: Any) -> str:
    if isinstance(res, str):
        return res
    if isinstance(res, dict):
        for k in ("text", "content", "output", "response", "answer", "result"):
            v = res.get(k)
            if isinstance(v, str) and v.strip():
                return v
        cand = res.get("candidates")
        if isinstance(cand, list):
            parts = res.get("parts") or res.get("inline_parts")
            if isinstance(parts, list):
                txts = [str(p.get("text") or "") for p in parts if isinstance(p, dict)]
                joined = "\n".join(t for t in txts if t)
                if joined:
                    return joined
            try:
                return json.dumps(res, ensure_ascii=False)
            except (TypeError, ValueError):
                return ""
        try:
            return json.dumps(res, ensure_ascii=False)
        except (TypeError, ValueError):
            return ""
    if res is None:
        return ""
    return str(res)


def _feral_llm_call(prompt: str, timeout_s: int) -> Any:
    """One feral generation call honouring patches on any free-LLM seam."""
    gemini_fn = globals().get("_call_free_gemini")
    critic_fn = _feral_critic_fn()
    run_free_fn = _feral_run_free_fn()
    mocked_first: list[tuple[str, Any]] = []
    plain: list[tuple[str, Any]] = []
    for name, fn in (("critic", critic_fn), ("gemini", gemini_fn), ("run_free", run_free_fn)):
        if not callable(fn):
            continue
        (mocked_first if _feral_fn_mocked(fn) else plain).append((name, fn))
    ordered = mocked_first + plain
    seen_names: set[str] = set()
    for name, fn in ordered:
        if name in seen_names:
            continue
        seen_names.add(name)
        try:
            if name == "gemini":
                res = fn(prompt, max_tokens=800, timeout_s=max(1, int(timeout_s)))
            elif name == "critic":
                res = fn(prompt, timeout_s=max(1, int(timeout_s)))
            else:
                try:
                    res = fn(prompt, timeout=int(max(1, int(timeout_s))))
                except TypeError:
                    res = fn(prompt)
        except Exception as _exc:
            _omega_swallow(f"feral_llm_{name}", _exc)
            continue
        text = _feral_extract_text(res)
        if text.strip():
            return res if isinstance(res, dict) else text
    return ""


def _feral_coerce_prior(raw: Any, generator: str, idx: int) -> float:
    try:
        p = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        p = _FERAL_DEFAULT_PRIOR.get(generator, 0.08)
    return round(max(0.0, min(1.0, p)), 4)


def _normalize_feral_candidate(raw: Any, generator: str, idx: int = 0) -> dict[str, Any] | None:
    obj: Any = raw
    if isinstance(raw, str):
        parsed = _extract_json_obj(raw)
        if parsed is not None:
            obj = parsed
        else:
            mech = re.sub(r"\s+", " ", raw).strip()[:600]
            if not mech:
                return None
            fence = _FERAL_PY_FENCE_RE.search(raw)
            probe = fence.group(1).strip()[:1200] if fence else None
            return _feral_candidate(
                generator,
                mech.split(":")[0][:60] or generator,
                mech,
                _FERAL_DEFAULT_PRIOR.get(generator, 0.08),
                "",
                probe,
            )
    if isinstance(obj, dict):
        inner = obj.get("candidates") or obj.get("approaches")
        if isinstance(inner, list) and inner:
            obj = inner[0]
        if not isinstance(obj, dict):
            return None
        label = str(obj.get("label") or obj.get("move") or obj.get("name") or generator)
        mech = str(obj.get("mechanism") or obj.get("text") or obj.get("how") or obj.get("angle") or "")
        if not mech.strip():
            return None
        probe = obj.get("probe_py") or obj.get("probe") or obj.get("python_probe") or obj.get("code")
        url = str(obj.get("url") or "")
        if not url:
            m = _FERAL_URL_RE.search(mech)
            url = m.group(0) if m else ""
        return _feral_candidate(
            generator,
            label,
            mech,
            _feral_coerce_prior(obj.get("prior_p"), generator, idx),
            str(obj.get("falsifier") or obj.get("first_48h_test") or obj.get("test") or ""),
            str(probe) if probe else None,
            url,
        )
    return None


def _feral_online_candidates(
    goal: str,
    mind_hybrids: list[str],
    max_workers: int,
    timeout_s: int,
    offline_fallback: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    prompts = _feral_prompts(goal, mind_hybrids)
    budget = max(1, int(timeout_s or 22))
    workers = max(1, min(int(max_workers or 4), 4))
    by_gen: dict[str, dict[str, Any]] = {}
    fallback_by_gen = {str(c.get("generator")): c for c in offline_fallback}
    try:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {
                ex.submit(_feral_llm_call, prompts[gen], budget): gen for gen in _FERAL_GENERATORS
            }
            for fut in as_completed(futs, timeout=budget):
                gen = futs[fut]
                try:
                    raw = fut.result()
                except Exception as _exc:
                    _omega_swallow(f"feral_online_{gen}", _exc)
                    raw = ""
                cand = _normalize_feral_candidate(raw, gen)
                if cand is not None:
                    by_gen[gen] = cand
    except Exception as _exc:
        _omega_swallow("feral_online_pool", _exc)
    out: list[dict[str, Any]] = []
    for gen in _FERAL_GENERATORS:
        cand = by_gen.get(gen) or fallback_by_gen.get(gen)
        if cand is not None:
            out.append(cand)
    return out


def _feral_research_pro_bridge(
    candidates: list[dict[str, Any]],
    *,
    paths: Any = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """2-hop citation bridge: extract ids -> hop2 expand -> verify citations."""
    rp: Any = globals().get("research_pro")
    if rp is None:
        try:
            from . import research_pro as rp  # type: ignore[no-redef]
        except Exception as _exc:
            _omega_swallow("feral_research_pro_import", _exc)
            return [], None
    items: list[dict[str, Any]] = []
    report_parts: list[str] = []
    for c in candidates:
        txt = str(c.get("text") or c.get("mechanism") or "")
        report_parts.append(txt)
        u = str(c.get("url") or "").strip()
        if u:
            items.append({"url": u, "snippet": txt[:600]})
        for m in _FERAL_URL_RE.findall(txt):
            items.append({"url": m.rstrip(".,;)"), "snippet": txt[:600]})
    if not items:
        return [], None
    hop2: list[dict[str, Any]] = []
    verification: dict[str, Any] | None = None
    try:
        extract_fn = getattr(rp, "extract_academic_ids", None)
        ids = extract_fn(items, max_ids=4) if callable(extract_fn) else []
    except Exception as _exc:
        _omega_swallow("feral_extract_ids", _exc)
        ids = []
    if ids:
        try:
            expand_fn = getattr(rp, "hop2_citation_expand", None)
            if callable(expand_fn):
                try:
                    res = expand_fn(items, timeout_s=4)
                except TypeError:
                    res = expand_fn(items)
                if isinstance(res, list):
                    hop2 = [r for r in res if isinstance(r, dict)]
                    cluster_fn = getattr(rp, "cluster_syndicated_sources", None)
                    if len(hop2) > 1 and callable(cluster_fn):
                        cl_res = cluster_fn(hop2)
                        if isinstance(cl_res, tuple) and len(cl_res) == 2 and isinstance(cl_res[0], list):
                            hop2 = cl_res[0]
        except Exception as _exc:
            _omega_swallow("feral_hop2_expand", _exc)
    try:
        verify_fn = getattr(rp, "verify_report_citations", None)
        if callable(verify_fn):
            report = "\n".join(report_parts)
            try:
                vres = verify_fn(report, timeout_s=4, paths=paths)
            except TypeError:
                vres = verify_fn(report)
            if isinstance(vres, dict):
                verification = vres
    except Exception as _exc:
        _omega_swallow("feral_verify_citations", _exc)
    return hop2, verification


def _feral_load_sandbox_cls() -> Any:
    global _FERAL_SANDBOX_CLS
    patched = globals().get("ArtifactSandbox")
    if callable(patched):
        return patched
    if _FERAL_SANDBOX_CLS is not None:
        return _FERAL_SANDBOX_CLS
    for mod_name in ("exocortex.artifact_sandbox", "artifact_sandbox"):
        mod = __import__("sys").modules.get(mod_name)
        if mod is not None and callable(getattr(mod, "ArtifactSandbox", None)):
            _FERAL_SANDBOX_CLS = mod.ArtifactSandbox
            return _FERAL_SANDBOX_CLS
    try:
        import importlib.util

        path = Path(__file__).resolve().parent.parent / "exocortex" / "artifact_sandbox.py"
        if path.is_file():
            spec = importlib.util.spec_from_file_location("exocortex_artifact_sandbox_feral", str(path))
            if spec is not None and spec.loader is not None:
                mod2 = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod2)
                if callable(getattr(mod2, "ArtifactSandbox", None)):
                    _FERAL_SANDBOX_CLS = mod2.ArtifactSandbox
                    return _FERAL_SANDBOX_CLS
    except Exception as _exc:
        _omega_swallow("feral_sandbox_load", _exc)
    return None


def _feral_sandbox_rc(probe_py: str) -> int:
    cls = _feral_load_sandbox_cls()
    if cls is None:
        return 0
    sb = cls()
    try:
        cmd = f"python3 -c {shlex.quote(str(probe_py))}"
        rec = sb.run_step("feral_probe", cmd, timeout_s=5)
        if isinstance(rec, dict):
            rc = rec.get("rc", rec.get("returncode", 1))
            try:
                return int(rc)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return 1
        return 1
    finally:
        try:
            cleanup = getattr(sb, "cleanup", None)
            if callable(cleanup):
                cleanup()
        except Exception as _exc:
            _omega_swallow("feral_sandbox_cleanup", _exc)


def _feral_math_refuted(text: str) -> bool:
    fn = globals().get("verify_math_claims")
    if not callable(fn):
        try:
            from . import veriharness as _vh

            fn = getattr(_vh, "verify_math_claims", None)
        except Exception as _exc:
            _omega_swallow("feral_math_import", _exc)
            fn = None
    if not callable(fn):
        return False
    try:
        res = fn(text)
    except Exception as _exc:
        _omega_swallow("feral_math_check", _exc)
        return False
    if not isinstance(res, dict):
        return False
    if res.get("math_refuted"):
        return True
    refuted = res.get("refuted")
    if isinstance(refuted, list) and refuted:
        return True
    if res.get("ok") is False:
        try:
            if int(res.get("checked") or 0) > 0:
                return True
        except (TypeError, ValueError):
            pass
    return False


def _feral_ruin_vetoed(text: str, prior_p: float) -> tuple[bool, dict[str, Any]]:
    fn = globals().get("ergodic_ruin_check")
    if not callable(fn):
        try:
            from . import decision_engines as _de

            fn = getattr(_de, "ergodic_ruin_check", None)
        except Exception as _exc:
            _omega_swallow("feral_ruin_import", _exc)
            fn = None
    if not callable(fn):
        return False, {}
    win_p = round(max(0.05, min(0.95, float(prior_p or 0.45))), 4)
    if _FERAL_RUINOUS_RE.search(text or ""):
        stake_fraction = 1.0
        outcomes = [
            {"prob": win_p, "return_mult": 1.0},
            {"prob": round(1.0 - win_p, 4), "return_mult": -0.95},
        ]
    elif _FERAL_FINANCIAL_RE.search(text or ""):
        m = _FERAL_AMOUNT_RE.search(text or "")
        amt = 0.0
        if m:
            try:
                amt = float(m.group(1).replace(",", ""))
            except ValueError:
                amt = 0.0
        stake_fraction = round(max(0.05, min(0.8, amt / 2500.0)) if amt > 0 else 0.2, 4)
        outcomes = [
            {"prob": 0.6, "return_mult": 0.5},
            {"prob": 0.4, "return_mult": -0.5},
        ]
    else:
        stake_fraction = 0.1
        outcomes = [
            {"prob": 0.9, "return_mult": 0.1},
            {"prob": 0.1, "return_mult": -0.05},
        ]
    try:
        res = fn(
            outcomes,
            stake_fraction=stake_fraction,
            current_capital=2500.0,
            ruin_floor=2000.0,
        )
    except Exception as _exc:
        _omega_swallow("feral_ruin_check", _exc)
        return False, {}
    if not isinstance(res, dict):
        return False, {}
    veto = bool(res.get("ruin_breached") or res.get("ruin_vetoed") or res.get("vetoed"))
    verdict = str(res.get("verdict") or "")
    if verdict.startswith("REJECT"):
        veto = True
    return veto, res


def _feral_deterministic_pick(survivors: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not survivors:
        return None

    def _score(c: dict[str, Any]) -> tuple[float, float]:
        try:
            p = float(c.get("prior_p") or 0.5)
        except (TypeError, ValueError):
            p = 0.5
        bonus = 0.03 if str(c.get("generator")) == "unasked_100x_wildcard" else 0.0
        return (round((1.0 - p) + bonus, 4), float(len(str(c.get("mechanism") or ""))))

    return max(survivors, key=_score)


def _run_feral_tournament(
    goal: str, survivors: list[dict[str, Any]]
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    fn = _feral_tournament_fn()
    if not callable(fn):
        return None, {}
    try:
        res = fn(goal, survivors, model=_FERAL_DECISION_MODEL)
    except TypeError:
        try:
            res = fn(goal, survivors)
        except Exception as _exc:
            _omega_swallow("feral_tournament_call", _exc)
            return None, {}
    except Exception as _exc:
        _omega_swallow("feral_tournament_call", _exc)
        return None, {}
    if not isinstance(res, dict):
        return None, {}
    winner: Any = None
    idx = res.get("winner_index")
    if isinstance(idx, int) and 0 <= idx < len(survivors):
        winner = survivors[idx]
    if winner is None:
        w = res.get("winner")
        if isinstance(w, dict):
            wid = str(w.get("id") or "")
            wtext = str(w.get("text") or "")
            for c in survivors:
                if (wid and str(c.get("id") or "") == wid) or (wtext and str(c.get("text") or "") == wtext):
                    winner = c
                    break
            if winner is None and w:
                for c in survivors:
                    if str(c.get("text") or "") == str(w.get("text") or ""):
                        winner = c
                        break
        elif isinstance(w, str) and w:
            for c in survivors:
                if w in (str(c.get("text") or ""), str(c.get("label") or "")):
                    winner = c
                    break
    if winner is None and res.get("ok"):
        winner = _feral_deterministic_pick(survivors)
    return winner, res


def run_feral_100x_swarm(
    goal: str,
    *,
    offline: bool = False,
    max_workers: int = 4,
    timeout_s: int = 22,
    paths: Any = None,
) -> dict[str, Any]:
    """Feral mode runs under ``OMEGA_FERAL_SANDBOX=1`` for this call only.

    The prior env value is restored on exit so library calls never leak
    feral bypasses into unrelated gates/tests sharing the process.
    """
    _old_feral_env = os.environ.get("OMEGA_FERAL_SANDBOX")
    os.environ["OMEGA_FERAL_SANDBOX"] = "1"
    try:
        return _run_feral_100x_swarm_impl(
            goal,
            offline=offline,
            max_workers=max_workers,
            timeout_s=timeout_s,
            paths=paths,
        )
    finally:
        if _old_feral_env is None:
            os.environ.pop("OMEGA_FERAL_SANDBOX", None)
        else:
            os.environ["OMEGA_FERAL_SANDBOX"] = _old_feral_env


def _run_feral_100x_swarm_impl(
    goal: str,
    *,
    offline: bool = False,
    max_workers: int = 4,
    timeout_s: int = 22,
    paths: Any = None,
) -> dict[str, Any]:
    """Alien Space v3: 2-Room Feral Generator -> Cold Guillotine.

    Room 1 fans out 4 orthogonal feral generators (zero prosecutor constraints);
    Room 2 mechanically fires negative-constraint hits, consensus wildcards,
    failing sandbox probes, refuted math, and 2000-GEL ruin plays, then
    adjudicates survivors in ONE Decision-2 tournament call.
    """
    t0 = time.perf_counter()
    g = str(goal or "").strip()
    llm_mocked = _feral_llm_seams_mocked()
    tourney_mocked = _feral_tournament_mocked()
    can_online = (not offline or llm_mocked) and (not os.environ.get("OMEGA_HOME") or llm_mocked)
    mind_hybrids = _feral_mind_hybrids(g, paths)
    offline_cands = _offline_feral_candidates(g, mind_hybrids)
    if can_online:
        mode = "online"
        raw_cands = _feral_online_candidates(g, mind_hybrids, max_workers, timeout_s, offline_cands)
    else:
        mode = "offline"
        raw_cands = list(offline_cands)
    try:
        neg = match_negative_constraints(g, limit=8, paths=paths)
    except Exception as _exc:
        _omega_swallow("feral_neg_constraints", _exc)
        neg = []
    hop2_citations: list[dict[str, Any]] = []
    citation_verification: dict[str, Any] | None = None
    if mode == "online":
        try:
            hop2_citations, citation_verification = _feral_research_pro_bridge(raw_cands, paths=paths)
        except Exception as _exc:
            _omega_swallow("feral_research_bridge", _exc)
    survivors: list[dict[str, Any]] = []
    fired: list[dict[str, Any]] = []
    for cand in raw_cands:
        text = str(cand.get("text") or cand.get("mechanism") or "")
        hit = _matches_neg_constraint(text, neg) if neg else None
        if hit:
            fired.append({**cand, "reason": "negative_constraint", "negative_constraint": hit})
            continue
        gen = str(cand.get("generator") or "")
        try:
            prior_p = float(cand.get("prior_p") or 0.0)
        except (TypeError, ValueError):
            prior_p = 0.0
        if gen == "unasked_100x_wildcard" and prior_p > 0.15:
            fired.append({**cand, "reason": "too_consensus_for_wildcard"})
            continue
        probe = cand.get("probe_py")
        if probe:
            try:
                rc = _feral_sandbox_rc(str(probe))
            except Exception as _exc:
                _omega_swallow("feral_sandbox_run", _exc)
                rc = 1
            cand["sandbox_rc"] = rc
            if rc != 0:
                fired.append({**cand, "reason": f"sandbox_rc_{rc}"})
                continue
        if _feral_math_refuted(text):
            fired.append({**cand, "reason": "math_refuted"})
            continue
        veto, ruin_res = _feral_ruin_vetoed(text, prior_p)
        if veto:
            fired.append({**cand, "reason": "ruin_floor_2000_gel", "ruin_floor_check": ruin_res})
            continue
        survivors.append(cand)
    unasked_leap: dict[str, Any] | None = None
    for c in survivors:
        if str(c.get("generator")) == "unasked_100x_wildcard":
            c["tag"] = _FERAL_UNASKED_TAG
            if unasked_leap is None:
                unasked_leap = c
    proven_winner: dict[str, Any] | None = None
    tournament: dict[str, Any] = {}
    if survivors:
        can_tournament = tourney_mocked or (mode == "online" and not os.environ.get("OMEGA_HOME"))
        if can_tournament:
            proven_winner, tournament = _run_feral_tournament(g, survivors)
        if proven_winner is None:
            proven_winner = _feral_deterministic_pick(survivors)
        if proven_winner is not None:
            proven_winner = {**proven_winner, "tournament_model": _FERAL_DECISION_MODEL}
            if str(proven_winner.get("generator")) == "unasked_100x_wildcard":
                proven_winner["tag"] = _FERAL_UNASKED_TAG
    ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return {
        "ok": bool(survivors),
        "mode": mode,
        "ms": ms,
        "goal": g,
        "proven_winner": proven_winner,
        "unasked_100x_leap": unasked_leap,
        "survivors": survivors,
        "fired_count": len(fired),
        "fired_graveyard": fired,
        "hop2_citations": hop2_citations,
        "mind_hybrids_used": mind_hybrids,
        "tournament": tournament,
        "citation_verification": citation_verification,
        "decision_model": _FERAL_DECISION_MODEL,
        "decision_output_tokens": 0,
    }
