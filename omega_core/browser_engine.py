"""OMEGA APEX v10.5 — Hybrid Stealth Browser & Action Engine (`omega_core/browser_engine.py`).

Built specifically to beat 400MB Playwright/Chromium on Android/Termux aarch64:
- Tier 1 (`curl_cffi` Chrome-131 TLS/JA3/HTTP2 stealth + Sandboxed Node.js `happy-dom` V8 DOM/JS runtime):
  Persistent named cookie/URL sessions, form fill & POST submission, DOM clicking, SPA hydration extraction
  (`__NEXT_DATA__`, LD+JSON), and optional V8 JS eval inside a stripped-env sandbox (ZERO API keys exposed!).
- Tier 2 (Pure-Python `websockets` Chrome DevTools Protocol bridge):
  Connect directly to any live CDP endpoint (`--cdp ws://...`) for GPU screenshots, real DOM clicks, and JS eval.
- Tier 3 (Scrapling Adaptive Stealth):
  Self-healing CSS selector extraction that survives site layout changes.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from omega_core import atomic_json_write
from omega_core.errors import swallow as _omega_swallow

REPO_ROOT = Path(__file__).resolve().parent.parent
DRIVER_MJS = REPO_ROOT / "browser_runtime" / "driver.mjs"


def _session_path(name: str) -> Path:
    base = Path(os.environ.get("OMEGA_HOME") or (Path.home() / ".antigem")) / "state" / "browser_sessions"
    safe = re.sub(r"[^a-zA-Z0-9_-]", "_", name or "default")[:40] or "default"
    return base / f"{safe}.json"


def _load_session(name: str) -> dict[str, Any]:
    p = _session_path(name)
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception as _exc:
            _omega_swallow("browser_session_load", _exc)
    return {"name": name, "url": "", "cookies": {}, "html": "", "updated_at": 0}


def _save_session(name: str, state: dict[str, Any]) -> None:
    state["updated_at"] = int(time.time())
    # Cap stored HTML at 300KB to keep session files lean
    if len(state.get("html") or "") > 300_000:
        state["html"] = state["html"][:300_000]
    atomic_json_write(str(_session_path(name)), state)


def _stealth_request(
    url: str,
    *,
    method: str = "GET",
    cookies: dict[str, str] | None = None,
    data: dict[str, Any] | None = None,
    timeout_s: int = 15,
) -> dict[str, Any]:
    """Perform Chrome-131 TLS-impersonated HTTP request with cookie capture."""
    from curl_cffi import requests as cf_req

    sess = cf_req.Session(impersonate="chrome131")
    for k, v in (cookies or {}).items():
        sess.cookies.set(k, v)
    if method.upper() == "POST":
        r = sess.post(url, data=data or {}, timeout=timeout_s, allow_redirects=True)
    else:
        r = sess.get(url, params=data if data else None, timeout=timeout_s, allow_redirects=True)
    new_cookies = dict(cookies or {})
    for k, v in sess.cookies.items():
        new_cookies[str(k)] = str(v)
    return {
        "status": r.status_code,
        "url": str(r.url),
        "content_type": r.headers.get("content-type", ""),
        "html": r.text,
        "cookies": new_cookies,
    }


def _run_happydom(payload: dict[str, Any], *, timeout_s: int = 12) -> dict[str, Any]:
    """Execute Happy-DOM V8 driver in a stripped-env sandboxed Node.js child."""
    node = shutil.which("node")
    if not node:
        return {"ok": False, "error": "node_not_installed"}
    if not DRIVER_MJS.is_file():
        return {"ok": False, "error": f"driver_missing:{DRIVER_MJS}"}

    # Strip ALL environment secrets (no GEMINI_API_KEY, no GH_TOKEN, no HOME credentials!)
    clean_env = {
        "PATH": os.environ.get("PATH", ""),
        "TMPDIR": os.environ.get("TMPDIR", "/data/user/0/ai.antigem/files/usr/tmp"),
        "NODE_PATH": str(REPO_ROOT / "browser_runtime" / "node_modules"),
    }
    cmd = [node]
    if not payload.get("enable_js"):
        cmd.extend(["--disallow-code-generation-from-strings", "--frozen-intrinsics"])
    cmd.append(str(DRIVER_MJS))

    r = subprocess.run(
        cmd,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=clean_env["TMPDIR"],
        env=clean_env,
        timeout=timeout_s,
    )
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or r.stdout or f"rc={r.returncode}").strip()[:300]}
    return json.loads(r.stdout)


_YT_RX = re.compile(r"(?:youtube\.com/(?:watch|shorts|live|embed)|youtu\.be/)", re.IGNORECASE)
_WAYBACK_STATUSES = (404, 410, 500, 502, 503, 504)


def _is_pdf_url(url: str) -> bool:
    from urllib.parse import urlsplit

    try:
        return urlsplit(url).path.lower().endswith(".pdf")
    except Exception:
        return False


def _omni_browse_result(url: str, res: Any, source: str, t0: float) -> dict[str, Any] | None:
    """Normalize an omni_fetch result into a browse()-compatible dict ({ok,url,status:200,title,text,source})."""
    if isinstance(res, str):
        res = {"text": res}
    if not isinstance(res, dict):
        return None
    text = res.get("text") or res.get("transcript") or res.get("content") or res.get("body") or res.get("html") or ""
    if not res.get("ok", bool(text)) and not text:
        return None
    out: dict[str, Any] = {
        "ok": True,
        "url": str(res.get("url") or url),
        "status": 200,
        "http_status": 200,
        "title": str(res.get("title") or ""),
        "text": str(text),
        "source": str(res.get("source") or source),
        "engine": f"omni_fetch:{source}",
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
    for k, v in res.items():
        out.setdefault(str(k), v)
    out["ok"] = True
    out["status"] = 200
    out["http_status"] = 200
    return out


def _try_omni_extract(url: str, kind: str, t0: float) -> dict[str, Any] | None:
    """Lazy-delegate YouTube/PDF URLs to omega_core.omni_fetch; None on any miss (caller falls through)."""
    try:
        from omega_core import omni_fetch

        fn = getattr(omni_fetch, "extract_youtube" if kind == "youtube" else "extract_pdf", None)
        if not callable(fn):
            return None
        return _omni_browse_result(url, fn(url), kind, t0)
    except Exception as _exc:
        _omega_swallow("browser_omni_extract", _exc)
        return None


def _try_wayback(url: str, t0: float) -> dict[str, Any] | None:
    """Lazy omega_core.omni_fetch.wayback_fallback(url); None on any miss (caller keeps original outcome)."""
    try:
        from omega_core import omni_fetch

        fn = getattr(omni_fetch, "wayback_fallback", None)
        if not callable(fn):
            return None
        return _omni_browse_result(url, fn(url), "wayback", t0)
    except Exception as _exc:
        _omega_swallow("browser_wayback", _exc)
        return None


def browse(
    url: str = "",
    *,
    session: str = "default",
    fills: list[str] | None = None,
    click: str = "",
    submit: str = "",
    extract: str = "",
    eval_js: str = "",
    enable_js: bool = False,
    list_forms: bool = False,
    list_links: bool = False,
    raw_html: str = "",
    timeout_s: int = 15,
) -> dict[str, Any]:
    """Execute a stealth browser navigation/interaction/extraction step with persistent session state."""
    t0 = time.perf_counter()
    # omni_fetch delegation: YouTube/PDF are extraction-only — never Happy-DOM them.
    if url and not raw_html:
        _kind = "youtube" if _YT_RX.search(url) else ("pdf" if _is_pdf_url(url) else "")
        if _kind:
            _omni = _try_omni_extract(url, _kind, t0)
            if _omni is not None:
                return _omni
    st = _load_session(session)

    http_status = 200
    if raw_html:
        st["html"] = raw_html
        st["url"] = url or st.get("url") or "https://local.test/"
    elif url:
        try:
            resp = _stealth_request(url, method="GET", cookies=st.get("cookies"), timeout_s=timeout_s)
            http_status = resp["status"]
            st["url"] = resp["url"]
            st["html"] = resp["html"]
            st["cookies"] = resp["cookies"]
        except Exception as e:
            _wb = _try_wayback(url, t0)
            if _wb is not None:
                return _wb
            return {"ok": False, "error": f"http_fetch_failed:{type(e).__name__}:{e}", "ms": round((time.perf_counter() - t0) * 1000.0, 1)}
        if http_status in _WAYBACK_STATUSES:
            _wb = _try_wayback(url, t0)
            if _wb is not None:
                return _wb
    elif not st.get("html"):
        return {"ok": False, "error": "no_url_or_active_session"}

    fill_objs = []
    for item in fills or []:
        if "::" in item:
            sel, val = item.split("::", 1)
            fill_objs.append({"selector": sel.strip(), "value": val})
        elif "=" in item:
            sel, val = item.rsplit("=", 1)
            fill_objs.append({"selector": sel.strip(), "value": val})

    dom_res = _run_happydom(
        {
            "url": st["url"],
            "html": st["html"],
            "fills": fill_objs,
            "click": click,
            "submit": submit,
            "extract": extract,
            "eval_js": eval_js,
            "enable_js": bool(enable_js or eval_js),
            "list_forms": list_forms,
            "list_links": list_links,
        },
        timeout_s=min(timeout_s, 15),
    )
    if not dom_res.get("ok"):
        return {**dom_res, "http_status": http_status, "ms": round((time.perf_counter() - t0) * 1000.0, 1)}

    # If a form submit or link click generated a follow-up HTTP request, execute it automatically via curl_cffi!
    nav = dom_res.get("nav_request")
    if isinstance(nav, dict) and nav.get("url") and not raw_html:
        try:
            resp2 = _stealth_request(
                nav["url"],
                method=str(nav.get("method") or "GET"),
                cookies=st.get("cookies"),
                data=nav.get("data"),
                timeout_s=timeout_s,
            )
            http_status = resp2["status"]
            st["url"] = resp2["url"]
            st["html"] = resp2["html"]
            st["cookies"] = resp2["cookies"]
            dom_res = _run_happydom(
                {
                    "url": st["url"],
                    "html": st["html"],
                    "extract": extract,
                    "list_forms": list_forms,
                    "list_links": list_links,
                    "enable_js": bool(enable_js),
                },
                timeout_s=min(timeout_s, 15),
            )
            dom_res["followed_nav"] = nav["url"]
        except Exception as _exc:
            _omega_swallow("browser_follow_nav", _exc)
            dom_res["nav_error"] = str(_exc)

    _save_session(session, st)
    return {
        "ok": True,
        "engine": "curl_cffi_chrome131+happydom_v8",
        "session": session,
        "http_status": http_status,
        "cookie_count": len(st.get("cookies") or {}),
        **{k: v for k, v in dom_res.items() if k != "ok"},
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def cdp_action(
    ws_url: str,
    *,
    navigate_url: str = "",
    eval_js: str = "",
    screenshot_path: str = "",
    timeout_s: int = 15,
) -> dict[str, Any]:
    """Tier-2 Pure-Python WebSocket Chrome DevTools Protocol (CDP) action client (0 Playwright bloat)."""
    t0 = time.perf_counter()

    async def _run() -> dict[str, Any]:
        import websockets
        async with websockets.connect(ws_url, open_timeout=timeout_s) as ws:
            mid = 0

            async def _send(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
                nonlocal mid
                mid += 1
                await ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
                while True:
                    raw = await asyncio.wait_for(ws.recv(), timeout=timeout_s)
                    msg = json.loads(raw)
                    if msg.get("id") == mid:
                        return msg

            res: dict[str, Any] = {"ok": True, "engine": "cdp_websocket", "ws_url": ws_url}
            await _send("Page.enable")
            if navigate_url:
                res["navigate"] = await _send("Page.navigate", {"url": navigate_url})
                await asyncio.sleep(1.0)
            if eval_js:
                ev = await _send("Runtime.evaluate", {"expression": eval_js, "returnByValue": True})
                res["eval_result"] = ((ev.get("result") or {}).get("result") or {}).get("value")
            if screenshot_path:
                sc = await _send("Page.captureScreenshot", {"format": "png"})
                b64 = ((sc.get("result") or {}).get("data") or "")
                if b64:
                    outp = Path(os.path.expanduser(screenshot_path))
                    outp.parent.mkdir(parents=True, exist_ok=True)
                    outp.write_bytes(base64.b64decode(b64))
                    res["screenshot"] = str(outp)
            return res

    try:
        out = asyncio.run(_run())
        out["ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        return out
    except Exception as e:
        return {"ok": False, "engine": "cdp_websocket", "error": f"{type(e).__name__}:{e}", "ms": round((time.perf_counter() - t0) * 1000.0, 1)}
