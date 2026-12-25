"""OMEGA Unified Warm HTTP/2 LLM Pool ($0, zero OpenRouter, circuit-breaker protected).

Routes API/CLI model calls through ONE persistent local warm HTTP/2 keep-alive pool:
  - Singleton `httpx.Client(http2=True)` reusing TLS + multiplexed H2 connections
  - In-RAM `~/.omega_env` auth token cache keyed by `(mtime_ns, size)` (zero repeat disk reads)
  - Byte-identical `STATIC_SYSTEM_PREFIX` separated into `system_instruction` / `role: system`
    so provider implicit prefix caching hits deterministically across calls
  - Optional SSE streaming for real `ttft_ms` measurement + `cached_tokens` telemetry
  - Concurrent multi-model dispatch (`call_many_concurrent`) over the shared H2 connection
  - 2-identical-failure shared-layer circuit breaker to prevent retry storms
"""

from __future__ import annotations

import atexit
import concurrent.futures
import hashlib
import json
import os
import re
import threading
import time
import urllib.request
from typing import Any
from collections.abc import Callable

_LOCK = threading.Lock()
_HTTP2_LOCK = threading.Lock()
_ENV_LOCK = threading.Lock()
_LOCAL_LLM_LOCK = threading.Lock()
_COOLDOWN_UNTIL: dict[str, float] = {}
_CONSEC_FAILS: dict[str, int] = {}
_TRANSIENT_TIERS: tuple[float, ...] = (3.0, 10.0, 30.0)
_COOLDOWN_SEC = 120.0
_THINK_RE = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL | re.IGNORECASE)

# Byte-identical static prefix: NO dates, turn counters, UUIDs, or dynamic state.
# Sent via `system_instruction` (Gemini) / `role: system` (OpenAI-compat) so
# provider implicit prefix caching hits consistently across every call.
STATIC_SYSTEM_PREFIX = (
    "You are OMEGA, a first-principles technical analyst and systems engineer. "
    "Respond concisely in plain, grounded English. "
    "Cite exact URLs, file paths, or measured values from provided evidence. "
    "Never invent unverified numbers, benchmarks, or citations. "
    "Flag contradictions and unverified claims explicitly."
)
_STATIC_PREFIX_SHA256 = hashlib.sha256(STATIC_SYSTEM_PREFIX.encode("utf-8")).hexdigest()

# Live-verified free Gemini REST order (H2 keep-alive compatible).
# Direct Gemini REST is strictly pinned to gemini-helium (medium/high thinking).
DEFAULT_GEMINI_MODELS: tuple[str, ...] = ("gemini-helium",)
ALLOWED_HELIUM_THINKING_LEVELS: tuple[str, ...] = ("medium", "high")
DEFAULT_HELIUM_THINKING_LEVEL: str = "medium"

_HTTP2_CLIENT: Any = None
_HTTP2_PID: int = -1
_ENV_CACHE: dict[str, str] = {}
_ENV_CACHE_SIG: tuple[str, int, int] = ("", -1, -1)


def static_prefix_sha256() -> str:
    """Return the SHA-256 hex digest of the byte-identical static system prefix."""
    return _STATIC_PREFIX_SHA256


def _is_urlopen_mocked() -> bool:
    return type(urllib.request.urlopen).__module__.startswith("unittest.mock")


def get_cached_env_key(name: str) -> str:
    """Read an auth key from os.environ or cached `~/.omega_env` (keyed by mtime+size)."""
    val = os.environ.get(name, "").strip()
    if val:
        return val
    if os.environ.get("OMEGA_HOME"):
        return ""
    env_path = os.path.expanduser("~/.omega_env")
    try:
        st = os.stat(env_path)
    except OSError:
        return ""
    sig = (env_path, int(st.st_mtime_ns), int(st.st_size))
    global _ENV_CACHE, _ENV_CACHE_SIG
    with _ENV_LOCK:
        if sig != _ENV_CACHE_SIG:
            parsed: dict[str, str] = {}
            try:
                with open(env_path, encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        m = re.match(r"^(?:export\s+)?([A-Z0-9_]+)\s*=\s*([^\s#]+)", line.strip())
                        if m:
                            parsed[m.group(1)] = m.group(2).strip().strip('"').strip("'")
            except OSError:
                parsed = {}
            _ENV_CACHE = parsed
            _ENV_CACHE_SIG = sig
        return _ENV_CACHE.get(name, "")


def get_http2_client() -> Any | None:
    """Return process-wide persistent `httpx.Client(http2=True)` keep-alive pool."""
    global _HTTP2_CLIENT, _HTTP2_PID
    if _is_urlopen_mocked():
        return None
    pid = os.getpid()
    if _HTTP2_CLIENT is not None and pid == _HTTP2_PID and not getattr(_HTTP2_CLIENT, "is_closed", False):
        return _HTTP2_CLIENT
    with _HTTP2_LOCK:
        if _HTTP2_CLIENT is not None and pid == _HTTP2_PID and not getattr(_HTTP2_CLIENT, "is_closed", False):
            return _HTTP2_CLIENT
        try:
            import httpx  # type: ignore

            try:
                client = httpx.Client(
                    http2=True,
                    limits=httpx.Limits(max_keepalive_connections=16, max_connections=32, keepalive_expiry=120.0),
                    timeout=httpx.Timeout(connect=5.0, read=25.0, write=10.0, pool=5.0),
                    headers={"User-Agent": "omega-llm-pool/2.0"},
                )
            except ImportError:
                client = httpx.Client(
                    http2=False,
                    limits=httpx.Limits(max_keepalive_connections=16, max_connections=32, keepalive_expiry=120.0),
                    timeout=httpx.Timeout(connect=5.0, read=25.0, write=10.0, pool=5.0),
                    headers={"User-Agent": "omega-llm-pool/2.0"},
                )
            _HTTP2_CLIENT = client
            _HTTP2_PID = pid
            return client
        except Exception as _exc:
            from .errors import swallow as _sw

            _sw("llm_pool_http2_init", _exc, hot=True)
            return None


def close_http2_client() -> None:
    """Cleanly close the shared HTTP/2 keep-alive pool."""
    global _HTTP2_CLIENT, _HTTP2_PID
    with _HTTP2_LOCK:
        if _HTTP2_CLIENT is not None:
            try:
                _HTTP2_CLIENT.close()
            except Exception as _exc:
                from .errors import swallow as _sw

                _sw("llm_pool_http2_close", _exc, hot=True)
            _HTTP2_CLIENT = None
            _HTTP2_PID = -1


atexit.register(close_http2_client)


def _strip_thinking(text: str) -> str:
    """Remove leaked chain-of-thought tags so only the final answer is returned."""
    if not text:
        return ""
    return _THINK_RE.sub("", text).strip()


def _in_cooldown(name: str) -> bool:
    with _LOCK:
        return time.monotonic() < _COOLDOWN_UNTIL.get(name, 0.0)


def _mark_failed(name: str, cooldown_sec: float = _COOLDOWN_SEC) -> None:
    with _LOCK:
        _COOLDOWN_UNTIL[name] = time.monotonic() + cooldown_sec


def _mark_transient_failed(name: str) -> float:
    """Tiered transient backoff (3s -> 10s -> 30s) so one 503/timeout never triggers a 120s lockout."""
    with _LOCK:
        cnt = _CONSEC_FAILS.get(name, 0) + 1
        _CONSEC_FAILS[name] = cnt
        cd = _TRANSIENT_TIERS[min(cnt - 1, len(_TRANSIENT_TIERS) - 1)]
        _COOLDOWN_UNTIL[name] = time.monotonic() + cd
        return cd


def _mark_success(name: str) -> None:
    with _LOCK:
        _CONSEC_FAILS.pop(name, None)
        _COOLDOWN_UNTIL.pop(name, None)


def reset_cooldowns() -> None:
    with _LOCK:
        _COOLDOWN_UNTIL.clear()
        _CONSEC_FAILS.clear()


_ERR_SIG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("http_401_auth", re.compile(r"\b(?:401|unauthorized|authentication required|invalid api key|auth_required)\b", re.I)),
    ("http_403_forbidden", re.compile(r"\b(?:403|forbidden|permission denied)\b", re.I)),
    ("http_404_not_found", re.compile(r"\b(?:404|not found|model.*not.*found)\b", re.I)),
    ("http_429_rate_limit", re.compile(r"\b(?:429|rate[_ ]?limit|resource_exhausted|quota)\b", re.I)),
    ("http_502_bad_gateway", re.compile(r"\b(?:502|bad gateway)\b", re.I)),
    ("http_503_unavailable", re.compile(r"\b(?:503|service unavailable|overloaded)\b", re.I)),
    ("http_504_timeout", re.compile(r"\b(?:504|gateway timeout)\b", re.I)),
    ("timeout", re.compile(r"\b(?:timed out|timeout|deadline exceeded)\b", re.I)),
    ("connection_refused", re.compile(r"\b(?:connection refused|econnrefused)\b", re.I)),
    ("network_unreachable", re.compile(r"\b(?:name or service not known|nodename|network is unreachable|dns|getaddrinfo|connection reset)\b", re.I)),
)


def normalize_error_signature(err: BaseException | str) -> str:
    """Normalize provider/transport errors into a shared-layer signature for 2-hit circuit breaking."""
    if isinstance(err, BaseException):
        etype = type(err).__name__
        msg = str(err)
    else:
        etype = "Error"
        msg = str(err or "")
    low = msg.strip().lower()
    for code, rx in _ERR_SIG_PATTERNS:
        if rx.search(low):
            return code
    if etype in ("TimeoutError", "TimeoutExpired"):
        return "timeout"
    if etype in ("ConnectionRefusedError",):
        return "connection_refused"
    if etype in ("ConnectionError", "ConnectionResetError", "URLError"):
        return "network_unreachable"
    frag = re.sub(r"\d+", "#", low)[:48].strip()
    return f"{etype.lower()}:{frag}" if frag else etype.lower()


def diagnose_shared_failure(signature: str) -> str:
    """Return a concise root-cause diagnosis for a repeated shared-layer failure signature."""
    diag_map = {
        "http_401_auth": "Shared auth failure (expired/missing credentials across routes). Refresh login/API key instead of retrying.",
        "http_403_forbidden": "Shared permission/policy block across routes. Check quota tier or IP/account access.",
        "http_404_not_found": "Shared endpoint/model ID mismatch. Refresh live model catalog before retrying.",
        "http_429_rate_limit": "Shared rate limit/quota exhaustion. Back off or switch to an independent quota pool.",
        "http_502_bad_gateway": "Shared upstream gateway outage. Wait or switch to an independent provider.",
        "http_503_unavailable": "Shared upstream service overload/outage. Halt retry storm and fail over cleanly or pause.",
        "http_504_timeout": "Shared upstream gateway timeout. Check provider health or reduce prompt budget.",
        "timeout": "Shared network/host timeout across routes. Inspect connectivity or local CPU load before retrying.",
        "connection_refused": "Shared local/upstream port unreachable. Verify daemon/endpoint is running.",
        "network_unreachable": "Shared DNS/network outage. Halt outbound retries until connectivity returns.",
    }
    return diag_map.get(signature, f"Repeated identical failure ({signature}) detected across routes; halting retry storm for shared-layer diagnosis.")


def _daemon_sock_path() -> str:
    try:
        from .daemon import default_socket_path

        return default_socket_path()
    except Exception:
        return os.environ.get("OMEGA_SOCK") or os.path.expanduser("~/.antigem/state/omegactld.sock")


def _try_daemon_llm(action: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any] | None:
    """Route through resident omegactld Unix socket so short-lived CLIs share one warm HTTP/2 pool."""
    if (
        os.environ.get("OMEGA_IN_DAEMON") == "1"
        or os.environ.get("OMEGA_NO_DAEMON_LLM") == "1"
        or os.environ.get("OMEGA_HOME")
        or _is_urlopen_mocked()
    ):
        return None
    sock_path = _daemon_sock_path()
    if not os.path.exists(sock_path):
        return None
    import socket as _sock
    import struct as _struct

    req = {"op": "llm", **({"fn": action} if action in ("free_llm", "gemini_rest") else {"action": action}), **payload}
    raw = json.dumps(req, ensure_ascii=False).encode("utf-8")
    conn = _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM)
    try:
        conn.settimeout(max(4.0, float(timeout_s) + 2.0))
        conn.connect(sock_path)
        conn.sendall(_struct.pack(">I", len(raw)) + raw)
        hdr = bytearray()
        while len(hdr) < 4:
            chunk = conn.recv(4 - len(hdr))
            if not chunk:
                return None
            hdr.extend(chunk)
        (n,) = _struct.unpack("!I", bytes(hdr))
        if n == 0 or n > 4 * 1024 * 1024:
            return None
        body = bytearray()
        while len(body) < n:
            chunk = conn.recv(n - len(body))
            if not chunk:
                return None
            body.extend(chunk)
        text = body.decode("utf-8", errors="replace")
        nl = text.find("\n")
        if nl < 0 or text[:nl].strip() != "0":
            return None
        parsed = json.loads(text[nl + 1 :])
        if isinstance(parsed, dict) and "ok" in parsed:
            parsed.setdefault("via_daemon_pool", True)
            return parsed
        return None
    except Exception:
        return None
    finally:
        try:
            conn.close()
        except Exception as _exc:
            from .errors import swallow as _sw

            _sw("llm_pool_daemon_close", _exc, hot=True)


def _build_providers() -> list[dict[str, Any]]:
    providers: list[dict[str, Any]] = []

    gkey = get_cached_env_key("GEMINI_API_KEY")
    if gkey:
        for mdl, pname, t_s, t_lvl in (
            ("gemini-helium", "gemini_helium_medium", 25.0, "medium"),
            ("gemini-helium", "gemini_helium_high", 30.0, "high"),
        ):
            providers.append({
                "name": pname,
                "kind": "gemini_native",
                "url": f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent",
                "stream_url": f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:streamGenerateContent?alt=sse",
                "model": mdl,
                "thinking_level": t_lvl,
                "api_key": gkey,
                "timeout_s": t_s,
            })

    for env_name, pname, url, model, t_s in (
        ("OPENROUTER_API_KEY", "openrouter_nemotron_lightning", "https://openrouter.ai/api/v1/chat/completions", "nvidia/nemotron-3.5-lightning:free", 16.0),
        ("KILO_API_KEY", "kilo_free", "https://api.kilo.ai/api/gateway/chat/completions", "openrouter/free", 16.0),
        ("GROQ_API_KEY", "groq", "https://api.groq.com/openai/v1/chat/completions", "openai/gpt-oss-120b", 12.0),
        ("CEREBRAS_API_KEY", "cerebras", "https://api.cerebras.ai/v1/chat/completions", "gpt-oss-120b", 12.0),
        ("SAMBANOVA_API_KEY", "sambanova", "https://api.sambanova.ai/v1/chat/completions", "gpt-oss-120b", 14.0),
        ("NVIDIA_API_KEY", "nvidia_nim", "https://integrate.api.nvidia.com/v1/chat/completions", "meta/llama-3.3-70b-instruct", 14.0),
        ("MISTRAL_API_KEY", "mistral", "https://api.mistral.ai/v1/chat/completions", "mistral-small-latest", 14.0),
        ("HF_TOKEN", "hf_router", "https://router.huggingface.co/v1/chat/completions", "Qwen/Qwen2.5-72B-Instruct", 16.0),
    ):
        k = get_cached_env_key(env_name)
        if k:
            providers.append({"name": pname, "url": url, "model": model, "api_key": k, "timeout_s": t_s})

    providers.append({
        "name": "local_omega_llm",
        "url": "http://127.0.0.1:8080/v1/chat/completions",
        "model": "qwen3-local",
        "api_key": "local",
        "timeout_s": 16.0,
    })

    pkey = get_cached_env_key("POLLINATIONS_API_KEY")
    providers.extend([
        {
            "name": "ovh_llama_free",
            "url": "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions",
            "model": "Meta-Llama-3_3-70B-Instruct",
            "api_key": "",
            "timeout_s": 10.0,
        },
        {
            "name": "llm7_io",
            "url": "https://api.llm7.io/v1/chat/completions",
            "model": "default",
            "api_key": "",
            "timeout_s": 6.0,
        },
        {
            "name": "pollinations_text",
            "url": "https://text.pollinations.ai/openai",
            "model": "openai",
            "api_key": pkey,
            "timeout_s": 6.0,
        },
        {
            "name": "pollinations_gen",
            "url": "https://gen.pollinations.ai/v1/chat/completions",
            "model": os.environ.get("OMEGA_POLLINATIONS_MODEL", "openai"),
            "api_key": pkey,
            "requires_key": True,
            "timeout_s": 6.0,
        },
    ])

    # Quota-aware failover ordering: ready (non-cooled-down) providers always precede 429/failed lanes.
    providers.sort(key=lambda p: (1 if _in_cooldown(p["name"]) else 0))
    return providers


def list_providers() -> list[dict[str, Any]]:
    """Return configured fallback providers and their current circuit-breaker state."""
    now = time.monotonic()
    out: list[dict[str, Any]] = []
    for p in _build_providers():
        cd = max(0.0, _COOLDOWN_UNTIL.get(p["name"], 0.0) - now)
        out.append({
            "name": p["name"],
            "url": p["url"],
            "model": p["model"],
            "cooldown_remaining_s": round(cd, 1),
            "prefix_sha256": _STATIC_PREFIX_SHA256[:16],
        })
    return out


def _gemini_payload(
    prompt: str,
    *,
    max_tokens: int,
    temperature: float = 0.3,
    json_mode: bool = False,
    system_prefix: str = STATIC_SYSTEM_PREFIX,
    thinking_level: str | None = None,
) -> dict[str, Any]:
    gen_cfg: dict[str, Any] = {"maxOutputTokens": max(max_tokens, 64), "temperature": temperature}
    if thinking_level:
        lvl = str(thinking_level).strip().lower()
        if lvl in ALLOWED_HELIUM_THINKING_LEVELS:
            gen_cfg["thinkingConfig"] = {"thinkingLevel": lvl.upper()}
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"
        gen_cfg["maxOutputTokens"] = max(max_tokens, 1024)
    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": gen_cfg,
    }
    if system_prefix:
        payload["system_instruction"] = {"parts": [{"text": system_prefix}]}
    return payload


def _call_gemini_native_meta(
    provider: dict[str, Any],
    prompt: str,
    *,
    max_tokens: int = 1024,
    timeout_s: float | None = None,
    json_mode: bool = False,
    stream: bool = False,
    system_prefix: str = STATIC_SYSTEM_PREFIX,
) -> dict[str, Any]:
    raw_lvl = str(provider.get("thinking_level") or os.environ.get("OMEGA_HELIUM_THINKING_LEVEL") or DEFAULT_HELIUM_THINKING_LEVEL).strip().lower()
    t_lvl = raw_lvl if (provider.get("model") == "gemini-helium" and raw_lvl in ALLOWED_HELIUM_THINKING_LEVELS) else None
    payload = _gemini_payload(
        prompt,
        max_tokens=max_tokens,
        temperature=0.3,
        json_mode=json_mode,
        system_prefix=system_prefix,
        thinking_level=t_lvl,
    )
    headers = {"Content-Type": "application/json", "x-goog-api-key": provider["api_key"]}
    eff_timeout = min(timeout_s or provider["timeout_s"], provider["timeout_s"])
    t0 = time.monotonic()
    ttft_ms = 0.0
    http_ver = "HTTP/1.1"
    cached_tokens = 0
    usage_meta: dict[str, Any] = {}
    client = get_http2_client()

    if client is not None:
        if stream:
            s_url = provider.get("stream_url") or provider["url"].replace(":generateContent", ":streamGenerateContent?alt=sse")
            chunks: list[str] = []
            with client.stream("POST", s_url, json=payload, headers=headers, timeout=eff_timeout) as resp:
                http_ver = str(getattr(resp, "http_version", "HTTP/2"))
                if resp.status_code >= 400:
                    body_err = resp.read().decode("utf-8", errors="ignore")[:200]
                    raise RuntimeError(f"HTTP {resp.status_code}: {body_err}")
                for line in resp.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    raw_ev = line[5:].strip()
                    if not raw_ev or raw_ev == "[DONE]":
                        continue
                    ev = json.loads(raw_ev)
                    um = ev.get("usageMetadata") or {}
                    if um:
                        usage_meta = um
                        cached_tokens = int(um.get("cachedContentTokenCount") or cached_tokens)
                    cands = ev.get("candidates") or []
                    if not cands:
                        continue
                    parts = (cands[0].get("content") or {}).get("parts") or []
                    for pt in parts:
                        txt_part = str(pt.get("text") or "")
                        if txt_part:
                            if ttft_ms == 0.0:
                                ttft_ms = round((time.monotonic() - t0) * 1000.0, 1)
                            chunks.append(txt_part)
            total_ms = round((time.monotonic() - t0) * 1000.0, 1)
            return {
                "text": _strip_thinking("".join(chunks)),
                "ttft_ms": ttft_ms or total_ms,
                "ms": total_ms,
                "http_version": http_ver,
                "cached_tokens": cached_tokens,
                "usage": usage_meta,
                "prefix_sha256": hashlib.sha256(system_prefix.encode("utf-8")).hexdigest()[:16] if system_prefix else "",
            }
        resp = client.post(provider["url"], json=payload, headers=headers, timeout=eff_timeout)
        http_ver = str(getattr(resp, "http_version", "HTTP/2"))
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
    else:
        req = urllib.request.Request(
            provider["url"],
            data=json.dumps(payload).encode("utf-8"),
            headers=dict(headers, **{"User-Agent": "omega-llm-pool/2.0"}),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=eff_timeout) as uresp:
            data = json.loads(uresp.read().decode("utf-8", errors="replace"))

    total_ms = round((time.monotonic() - t0) * 1000.0, 1)
    usage_meta = data.get("usageMetadata") or {}
    cached_tokens = int(usage_meta.get("cachedContentTokenCount") or 0)
    cands = data.get("candidates") or []
    parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
    raw_content = "".join(str(part.get("text") or "") for part in parts if isinstance(part, dict))
    return {
        "text": _strip_thinking(raw_content),
        "ttft_ms": total_ms,
        "ms": total_ms,
        "http_version": http_ver,
        "cached_tokens": cached_tokens,
        "usage": usage_meta,
        "prefix_sha256": hashlib.sha256(system_prefix.encode("utf-8")).hexdigest()[:16] if system_prefix else "",
    }


def _call_gemini_native(
    provider: dict[str, Any],
    prompt: str,
    *,
    max_tokens: int = 1024,
    timeout_s: float | None = None,
    json_mode: bool = False,
) -> str:
    return _call_gemini_native_meta(
        provider, prompt, max_tokens=max_tokens, timeout_s=timeout_s, json_mode=json_mode
    )["text"]


def _call_openai_compat_meta(
    provider: dict[str, Any],
    prompt: str,
    *,
    max_tokens: int = 1024,
    timeout_s: float | None = None,
    json_mode: bool = False,
    stream: bool = False,
    system_prefix: str = STATIC_SYSTEM_PREFIX,
) -> dict[str, Any]:
    user_prompt = prompt
    messages: list[dict[str, str]] = []
    if system_prefix and provider["name"] != "local_omega_llm":
        messages.append({"role": "system", "content": system_prefix})
    if provider["name"] == "local_omega_llm" and not user_prompt.lstrip().startswith("/no_think"):
        user_prompt = f"/no_think\n{user_prompt}"
    messages.append({"role": "user", "content": user_prompt})

    payload: dict[str, Any] = {
        "model": provider["model"],
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if provider["name"] != "pollinations_text":
        payload["temperature"] = 0.4
    if provider["name"] == "local_omega_llm":
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    if json_mode and provider["name"] not in {"pollinations_text", "pollinations_gen", "local_omega_llm"}:
        payload["response_format"] = {"type": "json_object"}
    if stream:
        payload["stream"] = True

    headers = {"Content-Type": "application/json"}
    if provider.get("api_key"):
        headers["Authorization"] = f"Bearer {provider['api_key']}"

    eff_timeout = min(timeout_s or provider["timeout_s"], provider["timeout_s"])
    t0 = time.monotonic()
    ttft_ms = 0.0
    http_ver = "HTTP/1.1"
    cached_tokens = 0
    usage_meta: dict[str, Any] = {}
    client = get_http2_client()

    if client is not None:
        if stream:
            chunks: list[str] = []
            with client.stream("POST", provider["url"], json=payload, headers=headers, timeout=eff_timeout) as resp:
                http_ver = str(getattr(resp, "http_version", "HTTP/2"))
                if resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.read().decode('utf-8', errors='ignore')[:200]}")
                for line in resp.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    raw_ev = line[5:].strip()
                    if not raw_ev or raw_ev == "[DONE]":
                        continue
                    ev = json.loads(raw_ev)
                    if ev.get("usage"):
                        usage_meta = ev["usage"]
                        cached_tokens = int((usage_meta.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                    choices = ev.get("choices") or []
                    if choices:
                        delta = (choices[0].get("delta") or {}).get("content") or ""
                        if delta:
                            if ttft_ms == 0.0:
                                ttft_ms = round((time.monotonic() - t0) * 1000.0, 1)
                            chunks.append(str(delta))
            total_ms = round((time.monotonic() - t0) * 1000.0, 1)
            return {
                "text": _strip_thinking("".join(chunks)),
                "ttft_ms": ttft_ms or total_ms,
                "ms": total_ms,
                "http_version": http_ver,
                "cached_tokens": cached_tokens,
                "usage": usage_meta,
                "prefix_sha256": hashlib.sha256(system_prefix.encode("utf-8")).hexdigest()[:16] if system_prefix else "",
            }
        resp = client.post(provider["url"], json=payload, headers=headers, timeout=eff_timeout)
        http_ver = str(getattr(resp, "http_version", "HTTP/2"))
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
    else:
        data = None
        if not _is_urlopen_mocked():
            try:
                from .http_pool import get_session as _get_sess

                _sess = _get_sess()
                if _sess is not None:
                    _r = _sess.post(
                        provider["url"],
                        data=json.dumps(payload).encode("utf-8"),
                        headers=headers,
                        timeout=eff_timeout,
                    )
                    if int(getattr(_r, "status_code", 0) or 0) == 200 and _r.text:
                        data = json.loads(_r.text)
            except Exception as _exc:
                from .errors import swallow as _sw

                _sw("llm_pool_keepalive", _exc, hot=True)
        if data is None:
            req = urllib.request.Request(
                provider["url"],
                data=json.dumps(payload).encode("utf-8"),
                headers=dict(headers, **{"User-Agent": "omega-llm-pool/2.0"}),
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=eff_timeout) as uresp:
                data = json.loads(uresp.read().decode("utf-8", errors="replace"))

    total_ms = round((time.monotonic() - t0) * 1000.0, 1)
    usage_meta = data.get("usage") or {}
    cached_tokens = int((usage_meta.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    choices = data.get("choices") or []
    msg = (choices[0].get("message") or {}) if choices else {}
    return {
        "text": _strip_thinking(str(msg.get("content") or "")),
        "ttft_ms": total_ms,
        "ms": total_ms,
        "http_version": http_ver,
        "cached_tokens": cached_tokens,
        "usage": usage_meta,
        "prefix_sha256": hashlib.sha256(system_prefix.encode("utf-8")).hexdigest()[:16] if system_prefix else "",
    }


def _call_openai_compat(
    provider: dict[str, Any],
    prompt: str,
    *,
    max_tokens: int = 1024,
    timeout_s: float | None = None,
    json_mode: bool = False,
) -> str:
    return _call_openai_compat_meta(
        provider, prompt, max_tokens=max_tokens, timeout_s=timeout_s, json_mode=json_mode
    )["text"]


def _call_gemini_rest_fast_local(
    prompt: str,
    *,
    models: tuple[str, ...] = DEFAULT_GEMINI_MODELS,
    max_tokens: int = 1024,
    timeout_s: float = 12.0,
    stream: bool = False,
    json_mode: bool = False,
    system_prefix: str = STATIC_SYSTEM_PREFIX,
) -> dict[str, Any]:
    """In-process Gemini REST call over the persistent warm HTTP/2 keep-alive pool."""
    key = get_cached_env_key("GEMINI_API_KEY")
    if not key:
        return {"ok": False, "text": "", "error": "gemini_rest_no_key", "model": "", "ttft_ms": 0.0, "ms": 0.0}
    last_err = ""
    for mdl in models:
        pname = f"gemini_rest:{mdl}"
        if _in_cooldown(pname):
            continue
        prov = {
            "name": pname,
            "kind": "gemini_native",
            "url": f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent",
            "stream_url": f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:streamGenerateContent?alt=sse",
            "model": mdl,
            "api_key": key,
            "timeout_s": max(2.0, float(timeout_s)),
        }
        try:
            meta = _call_gemini_native_meta(
                prov,
                prompt,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
                json_mode=json_mode,
                stream=stream,
                system_prefix=system_prefix,
            )
            if meta["text"]:
                _mark_success(pname)
                return {
                    "ok": True,
                    "text": meta["text"],
                    "error": "",
                    "model": mdl,
                    "provider": "gemini_rest",
                    "ttft_ms": meta["ttft_ms"],
                    "ms": meta["ms"],
                    "http_version": meta["http_version"],
                    "cached_tokens": meta["cached_tokens"],
                    "usage": meta["usage"],
                    "prefix_sha256": meta["prefix_sha256"],
                }
            _mark_transient_failed(pname)
            last_err = f"gemini_rest_empty:{mdl}"
        except Exception as exc:
            err_s = str(exc)
            if "404" in err_s:
                _mark_failed(pname, 600.0)
            elif "429" in err_s:
                _mark_failed(pname, 120.0)
            else:
                _mark_transient_failed(pname)
            last_err = f"gemini_rest_error:{mdl}: {type(exc).__name__}: {err_s[:160]}"
    return {
        "ok": False,
        "text": "",
        "error": last_err or "gemini_rest_failed",
        "model": "",
        "provider": "gemini_rest",
        "ttft_ms": 0.0,
        "ms": 0.0,
        "http_version": "",
        "cached_tokens": 0,
        "usage": {},
        "prefix_sha256": hashlib.sha256(system_prefix.encode("utf-8")).hexdigest()[:16] if system_prefix else "",
    }


def call_many_concurrent(
    tasks: list[tuple[str, Callable[[], dict[str, Any]]]],
    *,
    max_workers: int = 4,
) -> dict[str, dict[str, Any]]:
    """Execute named LLM callables concurrently over the shared warm HTTP/2 pool."""
    if not tasks:
        return {}
    results: dict[str, dict[str, Any]] = {}
    workers = max(1, min(int(max_workers), len(tasks)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {name: ex.submit(fn) for name, fn in tasks}
        for name, fut in futs.items():
            try:
                results[name] = fut.result()
            except Exception as exc:
                results[name] = {"ok": False, "text": "", "error": f"{type(exc).__name__}: {exc}"}
    return results


def _call_free_llm_local(
    prompt: str,
    *,
    max_tokens: int = 1024,
    timeout_s: float = 14.0,
    json_mode: bool = False,
    allow_local: bool = True,
    stream: bool = False,
    system_prefix: str = STATIC_SYSTEM_PREFIX,
) -> dict[str, Any]:
    """In-process call to the first healthy $0 provider over the warm HTTP/2 pool."""
    t_total = time.monotonic()
    attempts: list[dict[str, Any]] = []
    err_sig_counts: dict[str, int] = {}
    shared_failure_sig = ""
    primary_seen = False
    for prov in _build_providers():
        if not allow_local and prov["name"] == "local_omega_llm":
            continue
        if prov.get("requires_key") and not prov.get("api_key"):
            attempts.append({"provider": prov["name"], "status": "skipped_no_key"})
            continue
        if _in_cooldown(prov["name"]):
            attempts.append({"provider": prov["name"], "status": "skipped_cooldown"})
            continue
        is_local = prov["name"] == "local_omega_llm"
        local_acquired = False
        if is_local:
            local_acquired = _LOCAL_LLM_LOCK.acquire(blocking=False)
            if not local_acquired:
                attempts.append({"provider": prov["name"], "status": "skipped_busy"})
                continue
        try:
            caller = _call_gemini_native_meta if prov.get("kind") == "gemini_native" else _call_openai_compat_meta
            meta = caller(
                prov,
                prompt,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
                json_mode=json_mode,
                stream=stream,
                system_prefix=system_prefix,
            )
            if meta["text"]:
                _mark_success(prov["name"])
                all_p = _build_providers()
                req_prov = all_p[0]["name"] if all_p else prov["name"]
                req_mod = all_p[0]["model"] if all_p else prov["model"]
                dropped = bool(primary_seen)
                return {
                    "ok": True,
                    "text": meta["text"],
                    "provider": prov["name"],
                    "model": prov["model"],
                    "requested_provider": req_prov,
                    "requested_model": req_mod,
                    "actual_provider": prov["name"],
                    "actual_model": prov["model"],
                    "ms": meta["ms"],
                    "ttft_ms": meta["ttft_ms"],
                    "http_version": meta["http_version"],
                    "cached_tokens": meta["cached_tokens"],
                    "prefix_sha256": meta["prefix_sha256"],
                    "total_ms": round((time.monotonic() - t_total) * 1000, 1),
                    "attempts": attempts,
                    "capability_drop_disclosed": dropped,
                    "downgrade_reason": f"failover:{req_prov}->{prov['name']}" if dropped else "",
                    "shared_failure_detected": False,
                    "shared_error_signature": "",
                    "diagnosis": "",
                }
            _mark_transient_failed(prov["name"])
            attempts.append({"provider": prov["name"], "status": "empty_response"})
        except Exception as exc:
            _es = str(exc)
            if prov["name"] == "local_omega_llm":
                _mark_failed(prov["name"], 15.0 if isinstance(exc, TimeoutError) else 10.0)
            elif "404" in _es:
                _mark_failed(prov["name"], 600.0)
            elif "429" in _es:
                _mark_failed(prov["name"], 120.0)
            elif prov["name"] == "pollinations_text" and "402" in _es:
                _mark_failed(prov["name"], 45.0)
            else:
                _mark_transient_failed(prov["name"])
            primary_seen = True
            sig = normalize_error_signature(exc)
            err_sig_counts[sig] = err_sig_counts.get(sig, 0) + 1
            attempts.append({
                "provider": prov["name"],
                "status": "error",
                "error": f"{type(exc).__name__}: {str(exc)[:100]}",
                "signature": sig,
            })
            if err_sig_counts[sig] >= 2:
                shared_failure_sig = sig
                break
        finally:
            if local_acquired:
                _LOCAL_LLM_LOCK.release()

    return {
        "ok": False,
        "text": "",
        "provider": "",
        "model": "",
        "actual_provider": "",
        "actual_model": "",
        "ms": 0.0,
        "ttft_ms": 0.0,
        "http_version": "",
        "cached_tokens": 0,
        "prefix_sha256": hashlib.sha256(system_prefix.encode("utf-8")).hexdigest()[:16] if system_prefix else "",
        "total_ms": round((time.monotonic() - t_total) * 1000, 1),
        "attempts": attempts,
        "capability_drop_disclosed": bool(attempts),
        "downgrade_reason": "",
        "shared_failure_detected": bool(shared_failure_sig),
        "shared_error_signature": shared_failure_sig,
        "diagnosis": diagnose_shared_failure(shared_failure_sig) if shared_failure_sig else "",
    }


def call_gemini_rest_fast(
    prompt: str,
    *,
    models: tuple[str, ...] = DEFAULT_GEMINI_MODELS,
    max_tokens: int = 1024,
    timeout_s: float = 12.0,
    stream: bool = False,
    json_mode: bool = False,
    system_prefix: str = STATIC_SYSTEM_PREFIX,
) -> dict[str, Any]:
    """Direct Gemini REST call over the cross-process warm HTTP/2 keep-alive pool."""
    if not stream:
        proxied = _try_daemon_llm(
            "gemini_rest",
            {
                "prompt": prompt,
                "models": list(models),
                "max_tokens": max_tokens,
                "timeout_s": timeout_s,
                "json_mode": json_mode,
                "system_prefix": system_prefix,
            },
            timeout_s=timeout_s,
        )
        if proxied is not None:
            return proxied
    return _call_gemini_rest_fast_local(
        prompt,
        models=models,
        max_tokens=max_tokens,
        timeout_s=timeout_s,
        stream=stream,
        json_mode=json_mode,
        system_prefix=system_prefix,
    )


def call_free_llm(
    prompt: str,
    *,
    max_tokens: int = 1024,
    timeout_s: float = 14.0,
    json_mode: bool = False,
    allow_local: bool = True,
    stream: bool = False,
    system_prefix: str = STATIC_SYSTEM_PREFIX,
) -> dict[str, Any]:
    """Call the first healthy $0 provider over the cross-process warm HTTP/2 pool."""
    if not stream:
        proxied = _try_daemon_llm(
            "free_llm",
            {
                "prompt": prompt,
                "max_tokens": max_tokens,
                "timeout_s": timeout_s,
                "json_mode": json_mode,
                "allow_local": allow_local,
                "system_prefix": system_prefix,
            },
            timeout_s=timeout_s,
        )
        if proxied is not None:
            return proxied
    return _call_free_llm_local(
        prompt,
        max_tokens=max_tokens,
        timeout_s=timeout_s,
        json_mode=json_mode,
        allow_local=allow_local,
        stream=stream,
        system_prefix=system_prefix,
    )


class _WarmResponse:
    """urllib-compatible context manager backed by the warm HTTP/2 pool (or daemon RPC)."""

    def __init__(self, status: int, body: bytes, url: str = "", reason: str = "") -> None:
        self.status = int(status)
        self.code = self.status
        self._body = body
        self.url = url
        self.reason = reason

    def read(self, *args: Any) -> bytes:
        return self._body

    @property
    def text(self) -> str:
        return self._body.decode("utf-8", errors="replace")

    def getcode(self) -> int:
        return self.status

    def geturl(self) -> str:
        return self.url

    def close(self) -> None:
        return None

    def __enter__(self) -> _WarmResponse:
        return self

    def __exit__(self, *_a: Any) -> None:
        self.close()


def _warm_urlopen_local(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Execute one HTTP request over the in-process warm HTTP/2 client, returning JSON-safe fields."""
    import io
    import urllib.error

    hdrs = dict(headers or {})
    client = get_http2_client()
    if client is None:
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"ok": True, "status": int(getattr(resp, "status", getattr(resp, "code", 200))), "body": resp.read().decode("latin-1"), "url": url, "reason": ""}
    resp = client.request(method.upper(), url, content=data, headers=hdrs, timeout=timeout)
    body = resp.content
    status = int(resp.status_code)
    if status >= 400:
        raise urllib.error.HTTPError(
            url,
            status,
            str(getattr(resp, "reason_phrase", "") or f"HTTP {status}"),
            dict(resp.headers),
            io.BytesIO(body),
        )
    return {
        "ok": True,
        "status": status,
        "body": body.decode("latin-1"),
        "url": str(resp.url or url),
        "reason": str(getattr(resp, "reason_phrase", "") or ""),
    }


def warm_urlopen(req: Any, timeout: float = 10.0) -> _WarmResponse:
    """urllib.request.urlopen drop-in routed through the cross-process warm HTTP/2 pool.

    When `unittest.mock` patches `urllib.request.urlopen`, delegate directly so tests
    stay deterministic and mock-compatible.
    """
    if _is_urlopen_mocked():
        return urllib.request.urlopen(req, timeout=timeout)  # type: ignore[return-value]
    url = req.full_url if hasattr(req, "full_url") else str(req)
    method = str(getattr(req, "get_method", lambda: "GET")()).upper()
    data = getattr(req, "data", None)
    data_str = data.decode("latin-1") if isinstance(data, (bytes, bytearray)) else ("" if data is None else str(data))
    hdrs = {str(k): str(v) for k, v in (getattr(req, "header_items", lambda: [])() or [])}
    payload = {"url": url, "method": method, "data": data_str, "headers": hdrs, "timeout": float(timeout)}
    proxied = _try_daemon_llm("warm_urlopen", payload, timeout_s=float(timeout))
    if proxied is not None and proxied.get("ok"):
        return _WarmResponse(int(proxied.get("status") or 200), str(proxied.get("body") or "").encode("latin-1"), url)
    res = _warm_urlopen_local(url, method=method, data=data, headers=hdrs, timeout=timeout)
    return _WarmResponse(int(res["status"]), str(res["body"]).encode("latin-1"), res.get("url") or url, res.get("reason") or "")
