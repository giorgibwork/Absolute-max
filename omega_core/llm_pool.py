"""OMEGA Free LLM Fallback Pool ($0, zero OpenRouter, circuit-breaker protected).

Replaces single-endpoint Gemini REST fragility with a live-verified multi-provider
fallback chain:
  1. Optional env-keyed high-quota free tiers (Groq, NVIDIA NIM) if set
  2. Local Snapdragon omega-llm (127.0.0.1:8080/v1/chat/completions) — unlimited, fast, /no_think
  3. Pollinations Gen API (gen.pollinations.ai/v1/chat/completions) — no key/no CC
  4. Pollinations OpenAI Mirror (text.pollinations.ai/openai) — no key/no CC
  5. LLM7.io (api.llm7.io/v1/chat/completions) — no key/no CC
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request
from typing import Any

_LOCK = threading.Lock()
_LOCAL_LLM_LOCK = threading.Lock()
_COOLDOWN_UNTIL: dict[str, float] = {}
_COOLDOWN_SEC = 120.0
_THINK_RE = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL | re.IGNORECASE)


def _strip_thinking(text: str) -> str:
    """Remove leaked chain-of-thought tags so only the final answer is returned."""
    if not text:
        return ""
    cleaned = _THINK_RE.sub("", text).strip()
    return cleaned


def _in_cooldown(name: str) -> bool:
    with _LOCK:
        return time.monotonic() < _COOLDOWN_UNTIL.get(name, 0.0)


def _mark_failed(name: str, cooldown_sec: float = _COOLDOWN_SEC) -> None:
    with _LOCK:
        _COOLDOWN_UNTIL[name] = time.monotonic() + cooldown_sec


def reset_cooldowns() -> None:
    with _LOCK:
        _COOLDOWN_UNTIL.clear()


def _build_providers() -> list[dict[str, Any]]:
    providers: list[dict[str, Any]] = []

    gkey = os.environ.get("GEMINI_API_KEY", "").strip()
    if not gkey and not os.environ.get("OMEGA_HOME"):
        _ep = os.path.expanduser("~/.omega_env")
        if os.path.isfile(_ep):
            try:
                _m = re.search(r"^(?:export\s+)?GEMINI_API_KEY=([^\s#]+)", open(_ep, encoding="utf-8", errors="ignore").read(), re.M)
                if _m:
                    gkey = _m.group(1).strip().strip('"').strip("'")
            except OSError:
                gkey = ""
    if gkey:
        providers.append({
            "name": "gemini_flash",
            "kind": "gemini_native",
            "url": "https://generativelanguage.googleapis.com/v1beta/models/gemini-3-flash-preview:generateContent",
            "model": "gemini-3-flash-preview",
            "api_key": gkey,
            "timeout_s": 25.0,
        })
        providers.append({
            "name": "gemini_flash_lite",
            "kind": "gemini_native",
            "url": "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent",
            "model": "gemini-3.1-flash-lite",
            "api_key": gkey,
            "timeout_s": 20.0,
        })
        providers.append({
            "name": "gemini_helium",
            "kind": "gemini_native",
            "url": "https://generativelanguage.googleapis.com/v1beta/models/gemini-helium:generateContent",
            "model": "gemini-helium",
            "api_key": gkey,
            "timeout_s": 30.0,
        })

    if os.environ.get("GROQ_API_KEY"):
        providers.append({
            "name": "groq",
            "url": "https://api.groq.com/openai/v1/chat/completions",
            "model": "llama-3.3-70b-versatile",
            "api_key": os.environ["GROQ_API_KEY"],
            "timeout_s": 12.0,
        })

    if os.environ.get("CEREBRAS_API_KEY"):
        providers.append({
            "name": "cerebras",
            "url": "https://api.cerebras.ai/v1/chat/completions",
            "model": "llama-3.3-70b",
            "api_key": os.environ["CEREBRAS_API_KEY"],
            "timeout_s": 12.0,
        })

    if os.environ.get("SAMBANOVA_API_KEY"):
        providers.append({
            "name": "sambanova",
            "url": "https://api.sambanova.ai/v1/chat/completions",
            "model": "Meta-Llama-3.3-70B-Instruct",
            "api_key": os.environ["SAMBANOVA_API_KEY"],
            "timeout_s": 14.0,
        })

    if os.environ.get("NVIDIA_API_KEY"):
        providers.append({
            "name": "nvidia_nim",
            "url": "https://integrate.api.nvidia.com/v1/chat/completions",
            "model": "meta/llama-3.3-70b-instruct",
            "api_key": os.environ["NVIDIA_API_KEY"],
            "timeout_s": 14.0,
        })

    if os.environ.get("MISTRAL_API_KEY"):
        providers.append({
            "name": "mistral",
            "url": "https://api.mistral.ai/v1/chat/completions",
            "model": "mistral-small-latest",
            "api_key": os.environ["MISTRAL_API_KEY"],
            "timeout_s": 14.0,
        })

    if os.environ.get("HF_TOKEN"):
        providers.append({
            "name": "hf_router",
            "url": "https://router.huggingface.co/v1/chat/completions",
            "model": "Qwen/Qwen2.5-72B-Instruct",
            "api_key": os.environ["HF_TOKEN"],
            "timeout_s": 16.0,
        })

    providers.append({
        "name": "local_omega_llm",
        "url": "http://127.0.0.1:8080/v1/chat/completions",
        "model": "qwen3-local",
        "api_key": "local",
        "timeout_s": 16.0,
    })

    providers.extend([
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
            "api_key": os.environ.get("POLLINATIONS_API_KEY", ""),
            "timeout_s": 6.0,
        },
        {
            "name": "pollinations_gen",
            "url": "https://gen.pollinations.ai/v1/chat/completions",
            "model": os.environ.get("OMEGA_POLLINATIONS_MODEL", "openai"),
            "api_key": os.environ.get("POLLINATIONS_API_KEY", ""),
            "requires_key": True,
            "timeout_s": 6.0,
        },
    ])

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
        })
    return out


def _call_gemini_native(
    provider: dict[str, Any],
    prompt: str,
    *,
    max_tokens: int = 1024,
    timeout_s: float | None = None,
    json_mode: bool = False,
) -> str:
    gen_cfg: dict[str, Any] = {"maxOutputTokens": max(max_tokens, 2048), "temperature": 0.3}
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"
        gen_cfg["maxOutputTokens"] = max(max_tokens, 4096)
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": gen_cfg,
    }
    req = urllib.request.Request(
        provider["url"],
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": provider["api_key"], "User-Agent": "omega-llm-pool/1.0"},
        method="POST",
    )
    eff_timeout = min(timeout_s or provider["timeout_s"], provider["timeout_s"])
    with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    cands = data.get("candidates") or []
    if not cands:
        return ""
    parts = (cands[0].get("content") or {}).get("parts") or []
    raw_content = "".join(str(part.get("text") or "") for part in parts)
    return _strip_thinking(raw_content)


def _call_openai_compat(
    provider: dict[str, Any],
    prompt: str,
    *,
    max_tokens: int = 1024,
    timeout_s: float | None = None,
    json_mode: bool = False,
) -> str:
    user_prompt = prompt
    payload: dict[str, Any] = {
        "model": provider["model"],
        "messages": [{"role": "user", "content": user_prompt}],
        "max_tokens": max_tokens,
    }
    if provider["name"] != "pollinations_text":
        payload["temperature"] = 0.4
    if provider["name"] == "local_omega_llm":
        # Suppress Qwen3 thinking monologue so max_tokens is spent on the actual answer.
        payload["chat_template_kwargs"] = {"enable_thinking": False}
        if not user_prompt.lstrip().startswith("/no_think"):
            payload["messages"][0]["content"] = f"/no_think\n{user_prompt}"
    if json_mode and provider["name"] not in {"pollinations_text", "pollinations_gen", "local_omega_llm"}:
        payload["response_format"] = {"type": "json_object"}

    headers = {
        "Content-Type": "application/json",
        "User-Agent": "omega-llm-pool/1.0",
    }
    if provider.get("api_key"):
        headers["Authorization"] = f"Bearer {provider['api_key']}"

    req = urllib.request.Request(
        provider["url"],
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    eff_timeout = min(timeout_s or provider["timeout_s"], provider["timeout_s"])
    data = None
    if not type(urllib.request.urlopen).__module__.startswith("unittest.mock"):
        try:
            from .http_pool import get_session as _get_sess
            _sess = _get_sess()
            if _sess is not None:
                _r = _sess.post(req.full_url, data=json.dumps(payload).encode("utf-8"), headers=headers, timeout=eff_timeout)
                if int(getattr(_r, "status_code", 0) or 0) == 200 and _r.text:
                    data = json.loads(_r.text)
        except Exception as _exc:
            from .errors import swallow as _sw
            _sw("llm_pool_keepalive", _exc, hot=True)
    if data is None:
        with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    choices = data.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    # Never fall back to raw reasoning_content (internal CoT leak).
    raw_content = msg.get("content") or ""
    return _strip_thinking(str(raw_content))


def call_free_llm(
    prompt: str,
    *,
    max_tokens: int = 1024,
    timeout_s: float = 14.0,
    json_mode: bool = False,
    allow_local: bool = True,
) -> dict[str, Any]:
    """Call the first healthy $0 provider in the fallback pool with circuit breaking."""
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
        t0 = time.monotonic()
        is_local = prov["name"] == "local_omega_llm"
        local_acquired = False
        if is_local:
            local_acquired = _LOCAL_LLM_LOCK.acquire(blocking=False)
            if not local_acquired:
                attempts.append({"provider": prov["name"], "status": "skipped_busy"})
                continue
        try:
            caller = _call_gemini_native if prov.get("kind") == "gemini_native" else _call_openai_compat
            text = caller(
                prov,
                prompt,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
                json_mode=json_mode,
            )
            if text:
                return {
                    "ok": True,
                    "text": text,
                    "provider": prov["name"],
                    "model": prov["model"],
                    "ms": round((time.monotonic() - t0) * 1000, 1),
                    "total_ms": round((time.monotonic() - t_total) * 1000, 1),
                    "attempts": attempts,
                    "capability_drop_disclosed": primary_seen,
                    "shared_failure_detected": False,
                    "shared_error_signature": "",
                }
            _mark_failed(prov["name"], 30.0)
            attempts.append({"provider": prov["name"], "status": "empty_response"})
        except Exception as exc:
            if prov["name"] == "local_omega_llm":
                cd = 15.0 if isinstance(exc, TimeoutError) else 10.0
            elif prov["name"] == "pollinations_text" and "402" in str(exc):
                cd = 45.0
            else:
                cd = _COOLDOWN_SEC
            _mark_failed(prov["name"], cd)
            primary_seen = True
            sig = f"{type(exc).__name__}:{str(exc)[:60].strip().lower()}"
            err_sig_counts[sig] = err_sig_counts.get(sig, 0) + 1
            attempts.append({
                "provider": prov["name"],
                "status": "error",
                "error": f"{type(exc).__name__}: {str(exc)[:100]}",
                "signature": sig,
            })
            # Stop retry storms: 2 identical failures across providers -> diagnose shared layer.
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
        "ms": 0.0,
        "total_ms": round((time.monotonic() - t_total) * 1000, 1),
        "attempts": attempts,
        "capability_drop_disclosed": bool(attempts),
        "shared_failure_detected": bool(shared_failure_sig),
        "shared_error_signature": shared_failure_sig,
    }
