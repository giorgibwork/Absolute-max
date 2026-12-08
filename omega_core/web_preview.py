"""OMEGA APEX v13.5 — Automated Web Preview, Real Cloud Chromium Visual QA & $0 Gemini Vision UI Critic (`omega preview`).

Never ship a broken, unstyled, or mobile-clipped web app ($0.00):
1. `audit_url_local(url_or_dir)`:
   - Supports live `https://...` URLs OR local web directories/HTML files (spins up ephemeral
     `http.server` on `127.0.0.1:0`, audits it, and tears down cleanly!).
   - Checks HTTP status, TTFB (ms), HTML weight, `<title>`, `<meta name="viewport">`,
     `<meta name="description">`, `<img>` missing `alt`, broken local `<script src>` / `<link href>`
     assets (404/500), and security headers.
2. `dispatch_cloud_visual_qa(url)`:
   - Offloads to `$0` Ubuntu GitHub Actions (`visual-qa` job running REAL Playwright + Chromium!)
     capturing full-res **Desktop (1440x900)** + **Mobile (390x844)** PNG screenshots + real
     browser `console.error`, `pageerror`, and failed network requests!
3. `critique_ui_screenshot(image_paths)`:
   - Feeds real PNG/JPEG screenshot(s) to `$0` `gemini-3-flash-preview` Vision for brutal UI/UX
     critique (`design_score`, `mobile_score`, `visual_bugs`, `top_3_css_fixes`, `ship_verdict`).

Pure DAG leaf: stdlib + __init__ + errors (ZERO circular imports!).
"""
from __future__ import annotations

import base64
import functools
import http.server
import json
import os
import re
import socketserver
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from .errors import swallow as _omega_swallow

_VISION_CHAIN: tuple[str, ...] = (
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite-preview",
    "gemini-flash-latest",
)


def _load_gemini_key() -> str:
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        v = (os.environ.get(var) or "").strip()
        if v:
            return v
    env_file = os.path.expanduser("~/.omega_env")
    if os.path.isfile(env_file):
        try:
            with open(env_file, "r", encoding="utf-8", errors="ignore") as f:
                for ln in f:
                    s = ln.strip()
                    if s.startswith("export "):
                        s = s[7:].strip()
                    if s.startswith(("GEMINI_API_KEY=", "GOOGLE_API_KEY=")):
                        val = s.split("=", 1)[1].split("#", 1)[0].strip().strip("'\"")
                        if val:
                            return val
        except OSError:
            pass
    return ""


def _http_fetch(url: str, timeout_s: int = 12) -> tuple[int, dict[str, str], str, float]:
    t0 = time.perf_counter()
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = resp.read(2_000_000).decode("utf-8", errors="replace")
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), hdrs, body, round((time.perf_counter() - t0) * 1000.0, 1)
    except urllib.error.HTTPError as e:
        code = int(e.code)
        e.close()
        return code, {}, "", round((time.perf_counter() - t0) * 1000.0, 1)


def audit_url_local(url: str, *, timeout_s: int = 12) -> dict[str, Any]:
    """Fast local HTTP + DOM + Mobile Viewport + Asset 404 + Security Header Audit (<1s)."""
    t0 = time.perf_counter()
    try:
        status, hdrs, html, ttfb_ms = _http_fetch(url, timeout_s=timeout_s)
    except Exception as _exc:
        return {"ok": False, "url": url, "error": f"fetch_failed:{type(_exc).__name__}:{_exc}"}

    issues: list[dict[str, str]] = []
    if status >= 400 or status == 0:
        issues.append({"severity": "P0", "code": "HTTP_ERROR", "detail": f"Page returned HTTP {status}"})

    title_m = re.search(r"<title[^>]*>([\s\S]*?)</title>", html, re.IGNORECASE)
    title = " ".join((title_m.group(1) if title_m else "").split())[:120]
    if not title:
        issues.append({"severity": "P1", "code": "MISSING_TITLE", "detail": "Missing <title> tag"})

    has_viewport = bool(re.search(r'<meta[^>]+name=["\']viewport["\']', html, re.IGNORECASE))
    if not has_viewport:
        issues.append({"severity": "P0", "code": "MISSING_VIEWPORT", "detail": "Missing <meta name='viewport'> (breaks mobile layout!)"})

    has_desc = bool(re.search(r'<meta[^>]+name=["\']description["\']', html, re.IGNORECASE))
    imgs = re.findall(r"<img\b[^>]*>", html, re.IGNORECASE)
    missing_alt = sum(1 for im in imgs if not re.search(r'\balt\s*=', im, re.IGNORECASE))
    if missing_alt > 0:
        issues.append({"severity": "P2", "code": "IMG_MISSING_ALT", "detail": f"{missing_alt}/{len(imgs)} <img> tags missing alt attribute"})

    # Probe up to 6 static JS/CSS asset URLs for broken 404/500s
    raw_assets = re.findall(r'(?:src|href)=["\']([^"\']+\.(?:js|mjs|css|png|jpg|svg|webp)(?:\?[^"\']*)?)["\']', html, re.IGNORECASE)
    broken_assets: list[str] = []
    checked_assets = 0
    seen_a: set[str] = set()
    for a in raw_assets:
        if a.startswith("data:") or a in seen_a:
            continue
        seen_a.add(a)
        full_a = urllib.parse.urljoin(url, a)
        checked_assets += 1
        try:
            astat, _, _, _ = _http_fetch(full_a, timeout_s=6)
            if astat >= 400:
                broken_assets.append(f"{a} (HTTP {astat})")
        except Exception as _exc:
            _omega_swallow("preview_asset", _exc, hot=True)
            broken_assets.append(f"{a} (fetch_err)")
        if checked_assets >= 6:
            break
    if broken_assets:
        issues.append({"severity": "P0", "code": "BROKEN_ASSETS", "detail": f"Broken static assets: {broken_assets}"})

    # Security headers check (relevant for live public HTTPS URLs)
    sec_missing: list[str] = []
    if url.startswith("https://"):
        for sh in ("x-content-type-options", "content-security-policy", "x-frame-options"):
            if sh not in hdrs:
                sec_missing.append(sh)

    p0 = sum(1 for x in issues if x["severity"] == "P0")
    return {
        "ok": p0 == 0,
        "verdict": "PASS" if p0 == 0 else "FAIL",
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "url": url,
        "http_status": status,
        "ttfb_ms": ttfb_ms,
        "html_bytes": len(html.encode("utf-8", errors="ignore")),
        "title": title,
        "has_viewport": has_viewport,
        "has_meta_description": has_desc,
        "assets_checked": checked_assets,
        "broken_assets": broken_assets,
        "missing_security_headers": sec_missing,
        "issues": issues,
    }


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


def audit_local_dir(dir_or_html: str) -> dict[str, Any]:
    """Serve a local static web directory/HTML on an ephemeral localhost port, audit it, and tear down cleanly."""
    p = Path(os.path.abspath(os.path.expanduser(dir_or_html)))
    if not p.exists():
        return {"ok": False, "error": f"path_not_found:{p}"}
    if p.is_file():
        serve_dir = str(p.parent)
        rel_path = "/" + p.name
    else:
        serve_dir = str(p)
        rel_path = "/"

    handler = functools.partial(_QuietHandler, directory=serve_dir)
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        res = audit_url_local(f"http://127.0.0.1:{port}{rel_path}", timeout_s=8)
        res["local_source"] = str(p)
        return res
    finally:
        httpd.shutdown()
        httpd.server_close()


def critique_ui_screenshot(
    image_paths: list[str],
    *,
    url: str = "",
    context: str = "",
    timeout_s: int = 30,
) -> dict[str, Any]:
    """Run $0 Gemini 3 Flash Vision UI/UX critique on real desktop/mobile PNG/JPEG screenshots."""
    t0 = time.perf_counter()
    api_key = _load_gemini_key()
    if not api_key:
        return {"ok": False, "error": "no_gemini_api_key"}

    parts: list[dict[str, Any]] = []
    loaded_imgs: list[str] = []
    for ip in image_paths[:4]:
        ap = os.path.abspath(os.path.expanduser(ip))
        if not os.path.isfile(ap):
            continue
        raw = Path(ap).read_bytes()
        if len(raw) < 200 or len(raw) > 8_000_000:
            continue
        mime = "image/png" if ap.lower().endswith(".png") else "image/jpeg"
        parts.append({"text": f"SCREENSHOT: {os.path.basename(ap)}"})
        parts.append({"inlineData": {"mimeType": mime, "data": base64.b64encode(raw).decode("ascii")}})
        loaded_imgs.append(ap)
    if not loaded_imgs:
        return {"ok": False, "error": "no_valid_screenshots"}

    prompt = (
        f"You are a brutally honest principal UI/UX & frontend engineer critiquing screenshots of {url or 'this web app'}.\n"
        f"{('CONTEXT: ' + context) if context else ''}\n"
        "Hunt for layout clipping, mobile overflow, poor contrast, visual clutter, weak typography/hierarchy, "
        "broken alignment, or generic template look. Return STRICT JSON ONLY:\n"
        '{"design_score": 1-10, "mobile_score": 1-10, "ship_verdict": "SHIP"|"POLISH"|"BLOCK", '
        '"visual_bugs": [str], "top_3_css_fixes": [str], "summary": str}'
    )
    parts.append({"text": prompt})
    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
    }
    raw_body = json.dumps(payload).encode("utf-8")
    errors: list[str] = []
    for model in _VISION_CHAIN:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        req = urllib.request.Request(
            endpoint, data=raw_body, headers={"Content-Type": "application/json", "x-goog-api-key": api_key}, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
            cands = body.get("candidates") or []
            cparts = (((cands[0] if cands else {}).get("content") or {}).get("parts") or [])
            txt = "".join(str(p.get("text") or "") for p in cparts if isinstance(p, dict) and not p.get("thought")).strip()
            m = re.search(r"\{[\s\S]*\}", txt)
            if m:
                parsed = json.loads(m.group(0))
                return {
                    "ok": True,
                    "model": model,
                    "ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "screenshots": loaded_imgs,
                    **parsed,
                }
            errors.append(f"{model}:no_json")
        except urllib.error.HTTPError as e:
            errors.append(f"{model}:http_{e.code}")
            if e.code in (401, 403):
                break
        except Exception as e:
            errors.append(f"{model}:{type(e).__name__}")
    return {"ok": False, "error": ";".join(errors) or "vision_ui_critic_failed"}


def dispatch_cloud_visual_qa(url: str, *, repo: str = "giorgibwork/Absolute-max") -> dict[str, Any]:
    """Dispatch $0 Ubuntu Playwright Chromium Visual QA (1440x900 desktop + 390x844 mobile PNGs + console errors)."""
    t0 = time.perf_counter()
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "cloud_visual_qa_requires_http_url"}
    r = subprocess.run(
        [
            "gh", "workflow", "run", "omega_cloud_army.yml", "-R", repo,
            "-f", "job=visual-qa",
            "-f", f"preview_url={url}",
        ],
        capture_output=True, text=True, timeout=25,
    )
    return {
        "ok": r.returncode == 0,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "url": url,
        "run_url": r.stdout.strip(),
        "stderr": r.stderr.strip()[:200],
        "next_step": "Run `omega cloud sync` in ~30s to pull desktop+mobile PNGs & auto-run Gemini Vision UI critique.",
    }


def preview_target(
    target: str = "",
    *,
    cloud_visual: bool = False,
    screenshot: str = "",
    vision_critic: bool = True,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Unified `omega preview` entrypoint: local URL/dir DOM audit + optional cloud Chromium screenshots + Vision UI critique."""
    p = paths or get_paths()
    ensure_dirs(p)
    out: dict[str, Any] = {"ok": True, "target": target}

    if screenshot:
        imgs = [s.strip() for s in screenshot.split(",") if s.strip()]
        out["vision_critique"] = critique_ui_screenshot(imgs, url=target)
        out["ok"] = bool(out["vision_critique"].get("ok"))
        return out

    if not target:
        return {"ok": False, "error": "missing_target: pass URL, local web dir/html, or --screenshot <png>"}

    if target.startswith(("http://", "https://")):
        out["local_audit"] = audit_url_local(target)
        if cloud_visual:
            out["cloud_visual_qa"] = dispatch_cloud_visual_qa(target)
    else:
        out["local_audit"] = audit_local_dir(target)

    out["ok"] = bool(out.get("local_audit", {}).get("ok", False))
    try:
        atomic_json_write(os.path.join(os.path.dirname(p.evolution_db), "preview_latest.json"), out)
    except Exception as _exc:
        _omega_swallow("preview_save", _exc)
    return out
