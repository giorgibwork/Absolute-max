"""$0 Cached Real-Time Multilingual Translator for OMEGA Research & CLI.

Tier 0 (0ms, 0 network): Persistent JSON cache at ~/.antigem/memory/translate_cache.json
Tier 1 (~780ms, $0, 0-key): clients5.google.com/translate_a/t
Tier 2 (~1.6s, $0, 0-key): api.mymemory.translated.net/get (automatic failover)
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import threading
import time
import urllib.parse
import urllib.request
from .llm_pool import warm_urlopen
from typing import Any
from .errors import swallow as _omega_swallow

UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/131.0.0.0 Mobile Safari/537.36"
_LOCK = threading.Lock()
_MEM_CACHE: dict[str, str] = {}
_CACHE_LOADED = False


def _cache_path() -> pathlib.Path:
    base = pathlib.Path(os.environ.get("OMEGA_HOME") or (pathlib.Path.home() / ".antigem"))
    return base / "memory" / "translate_cache.json"


def _load_cache() -> dict[str, str]:
    global _CACHE_LOADED
    if _CACHE_LOADED:
        return _MEM_CACHE
    p = _cache_path()
    try:
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _MEM_CACHE.update({str(k): str(v) for k, v in data.items()})
    except Exception as _exc:
        _omega_swallow("translate_cache_load", _exc, hot=True)
    _CACHE_LOADED = True
    return _MEM_CACHE


def _save_cache() -> None:
    p = _cache_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        # Cap cache at 2000 entries to stay tiny & instant
        items = list(_MEM_CACHE.items())[-2000:]
        tmp.write_text(json.dumps(dict(items), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
    except Exception as _exc:
        _omega_swallow("translate_cache_save", _exc, hot=True)


def _cache_key(text: str, target_lang: str, source_lang: str) -> str:
    h = hashlib.sha1(f"{source_lang}:{target_lang}:{text}".encode()).hexdigest()[:16]
    return f"{target_lang}:{h}"


def _via_clients5(text: str, target_lang: str, source_lang: str, timeout: float) -> str:
    sl = "auto" if source_lang in ("", "auto") else source_lang
    url = (
        "https://clients5.google.com/translate_a/t"
        f"?client=dict-chrome-ex&sl={urllib.parse.quote(sl)}&tl={urllib.parse.quote(target_lang)}"
        f"&q={urllib.parse.quote(text[:500])}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with warm_urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    if isinstance(data, list) and data:
        first = data[0]
        if isinstance(first, list) and first:
            return str(first[0]).strip()
        if isinstance(first, str):
            return first.strip()
    return ""


def _via_mymemory(text: str, target_lang: str, source_lang: str, timeout: float) -> str:
    sl = "en" if source_lang in ("", "auto") else source_lang
    tl = "zh-CN" if target_lang.lower() in ("zh", "zh-cn", "zh_cn") else target_lang
    url = (
        "https://api.mymemory.translated.net/get"
        f"?q={urllib.parse.quote(text[:480])}&langpair={urllib.parse.quote(sl)}|{urllib.parse.quote(tl)}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "OmegaTranslate/1.0"})
    with warm_urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    out = str((data.get("responseData") or {}).get("translatedText") or "").strip()
    if out and "MYMEMORY WARNING" not in out.upper():
        return out
    return ""


def translate_text(
    text: str,
    target_lang: str = "zh-CN",
    *,
    source_lang: str = "auto",
    target: str = "",
    source: str = "",
    timeout: float = 3.0,
) -> dict[str, Any]:
    """Translate text in real time ($0, cached, 2-tier failover)."""
    if target:
        target_lang = target
    if source:
        source_lang = source
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return {"ok": False, "text": "", "provider": "empty", "cached": False, "ms": 0}
    if os.environ.get("OMEGA_OFFLINE") == "1":
        return {"ok": False, "text": clean, "provider": "offline", "cached": False, "ms": 0}

    key = _cache_key(clean, target_lang, source_lang)
    with _LOCK:
        cache = _load_cache()
        if key in cache and cache[key]:
            return {"ok": True, "text": cache[key], "provider": "cache", "cached": True, "ms": 0}

    t0 = time.monotonic()
    for pname, fn in (("clients5", _via_clients5), ("mymemory", _via_mymemory)):
        try:
            out = fn(clean, target_lang, source_lang, timeout)
            if out and out.lower() != clean.lower():
                ms = int((time.monotonic() - t0) * 1000)
                with _LOCK:
                    _load_cache()[key] = out
                    _save_cache()
                return {"ok": True, "text": out, "provider": pname, "cached": False, "ms": ms}
        except Exception:
            continue
    return {"ok": False, "text": clean, "provider": "fallback", "cached": False, "ms": int((time.monotonic() - t0) * 1000)}


def translate_query(query: str, target_lang: str = "zh-CN", *, timeout: float = 2.5) -> str:
    """Compact string helper for research.py query expanders (returns original on failure)."""
    res = translate_text(query, target_lang=target_lang, timeout=timeout)
    return res["text"] if res.get("ok") and res.get("text") else ""
