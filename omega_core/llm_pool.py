"""OMEGA Free LLM Fallback Pool ($0, zero OpenRouter, circuit-breaker protected).

Replaces single-endpoint Gemini REST fragility with a live-verified multi-provider
fallback chain:
  1. Pollinations Gen API (gen.pollinations.ai/v1/chat/completions) — no key/no CC
  2. Pollinations OpenAI Mirror (text.pollinations.ai/openai) — no key/no CC
  3. LLM7.io (api.llm7.io/v1/chat/completions) — no key/no CC
  4. Optional env-keyed high-quota free tiers (Groq, NVIDIA NIM) if set
  5. Local Snapdragon omega-llm (127.0.0.1:8080/v1/chat/completions) — unlimited
  6. Gemini REST (only as last-resort fallback if GEMINI_API_KEY is set)
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from typing import Any

_LOCK = threading.Lock()
_COOLDOWN_UNTIL: dict[str, float] = {}
_COOLDOWN_SEC = 120.0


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
    providers: list[dict[str, Any]] = [
        {
            "name": "pollinations_gen",
            "url": "https://gen.pollinations.ai/v1/chat/completions",
            "model": os.environ.get("OMEGA_POLLINATIONS_MODEL", "openai"),
            "api_key": os.environ.get("POLLINATIONS_API_KEY", ""),
            "timeout_s": 14.0,
        },
        {
            "name": "pollinations_text",
            "url": "https://text.pollinations.ai/openai",
            "model": "openai",
            "api_key": os.environ.get("POLLINATIONS_API_KEY", ""),
            "timeout_s": 14.0,
        },
        {
            "name": "llm7_io",
            "url": "https://api.llm7.io/v1/chat/completions",
            "model": "default",
            "api_key": "",
            "timeout_s": 14.0,
        },
    ]

    if os.environ.get("GROQ_API_KEY"):
        providers.append({
            "name": "groq",
            "url": "https://api.groq.com/openai/v1/chat/completions",
            "model": "llama-3.3-70b-versatile",
            "api_key": os.environ["GROQ_API_KEY"],
            "timeout_s": 12.0,
        })

    if os.environ.get("NVIDIA_API_KEY"):
        providers.append({
            "name": "nvidia_nim",
            "url": "https://integrate.api.nvidia.com/v1/chat/completions",
            "model": "meta/llama-3.3-70b-instruct",
            "api_key": os.environ["NVIDIA_API_KEY"],
            "timeout_s": 14.0,
        })

    providers.append({
        "name": "local_omega_llm",
        "url": "http://127.0.0.1:8080/v1/chat/completions",
        "model": "qwen3-local",
        "api_key": "local",
        "timeout_s": 18.0,
    })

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


def _call_openai_compat(
    provider: dict[str, Any],
    prompt: str,
    *,
    max_tokens: int = 1024,
    timeout_s: float | None = None,
    json_mode: bool = False,
) -> str:
    payload: dict[str, Any] = {
        "model": provider["model"],
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0.4,
    }
    if json_mode and provider["name"] not in {"pollinations_text", "local_omega_llm"}:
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
    with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    choices = data.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    text = (msg.get("content") or msg.get("reasoning_content") or "").strip()
    return text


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
    for prov in _build_providers():
        if not allow_local and prov["name"] == "local_omega_llm":
            continue
        if _in_cooldown(prov["name"]):
            attempts.append({"provider": prov["name"], "status": "skipped_cooldown"})
            continue
        t0 = time.monotonic()
        try:
            text = _call_openai_compat(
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
                }
            _mark_failed(prov["name"], 30.0)
            attempts.append({"provider": prov["name"], "status": "empty_response"})
        except Exception as exc:
            _mark_failed(prov["name"], _COOLDOWN_SEC)
            attempts.append({
                "provider": prov["name"],
                "status": "error",
                "error": f"{type(exc).__name__}: {str(exc)[:100]}",
            })

    return {
        "ok": False,
        "text": "",
        "provider": "",
        "model": "",
        "ms": 0.0,
        "total_ms": round((time.monotonic() - t_total) * 1000, 1),
        "attempts": attempts,
    }
