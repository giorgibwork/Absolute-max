#!/usr/bin/env python3
"""Always-on resident Scrapling stealth fetch daemon on 127.0.0.1:4445.

Keeps Scrapling 0.5.2 + TLS/SSL libraries warm in RAM across separate CLI runs
so even the very first GET of a new `omega research` or `omni_fetch` call avoids
the ~750ms Android Python + Scrapling cold-start tax.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import shutil
import subprocess
import urllib.error
import urllib.request

try:
    from scrapling.fetchers import Fetcher as _SF  # type: ignore
except ImportError:
    _SF = None

try:
    from curl_cffi import requests as _CURL_CFFI  # type: ignore
except ImportError:
    _CURL_CFFI = None

HOST = "127.0.0.1"
PORT = int(os.environ.get("OMEGA_SCRAPLING_PORT", "4445"))
_START_TS = time.time()
_REQ_COUNT = 0
_CHROME_UA = (
    "Mozilla/5.0 (Linux; Android 15; 23113RKC6C) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)

logging.getLogger("scrapling").setLevel(logging.WARNING)
with contextlib.suppress(Exception):
    from scrapling.core.utils import log as _slog  # type: ignore

    _slog.setLevel(logging.WARNING)


def stealth_http_get(url: str, timeout_s: int = 7, max_bytes: int = 262144) -> tuple[int, str, str]:
    """Multi-tier stealth GET: scrapling -> curl_cffi -> curl HTTP/2 -> urllib."""
    if _SF is not None:
        try:
            r = _SF.get(url, impersonate="chrome", timeout=timeout_s, follow_redirects=True, stealthy_headers=True)
            status = int(getattr(r, "status", 0) or 0)
            b = getattr(r, "body", b"") or b""
            text = b.decode("utf-8", errors="replace") if isinstance(b, (bytes, bytearray)) else str(b)
            if status > 0:
                return status, text[:max_bytes], "scrapling"
        except Exception:
            pass
    if _CURL_CFFI is not None:
        try:
            r = _CURL_CFFI.get(url, impersonate="chrome131", timeout=timeout_s, allow_redirects=True)
            status = int(getattr(r, "status_code", 0) or 0)
            if status > 0:
                return status, (r.text or "")[:max_bytes], "curl_cffi"
        except Exception:
            pass
    curl_bin = shutil.which("curl")
    if curl_bin:
        try:
            marker = "\n__OMEGA_HTTP_STATUS__:"
            proc = subprocess.run(
                [
                    curl_bin,
                    "-sSL",
                    "--compressed",
                    "--max-time",
                    str(timeout_s),
                    "-A",
                    _CHROME_UA,
                    "-H",
                    "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "-H",
                    "Accept-Language: en-US,en;q=0.9",
                    "-w",
                    f"{marker}%{{http_code}}",
                    url,
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout_s + 2,
            )
            raw_out = proc.stdout or b""
            marker_b = marker.encode("ascii")
            idx = raw_out.rfind(marker_b)
            if idx != -1:
                body_b = raw_out[:idx][:max_bytes]
                code_s = raw_out[idx + len(marker_b):].decode("ascii", errors="ignore").strip()
                status = int(code_s) if code_s.isdigit() else 0
                if status > 0:
                    return status, body_b.decode("utf-8", errors="replace"), "curl_cli"
        except Exception:
            pass
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _CHROME_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310
            status = int(getattr(resp, "status", 200) or 200)
            body = resp.read(max_bytes).decode("utf-8", errors="replace")
            return status, body, "urllib_chrome"
    except urllib.error.HTTPError as exc:
        body = ""
        with contextlib.suppress(Exception):
            body = exc.read(max_bytes).decode("utf-8", errors="replace")
        return int(exc.code), body, "urllib_chrome"
    except Exception:
        return 0, "", "failed"


def _classify_content(status: int, body: str) -> dict[str, object]:
    """Distinguish useful HTTP content from 200-OK bot blocks, login walls, and empty JS shells."""
    import re as _re

    text = str(body or "")
    stripped = _re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=_re.I | _re.S)
    stripped = _re.sub(r"<[^>]+>", " ", stripped)
    visible = _re.sub(r"\s+", " ", stripped).strip()
    low = text.lower()
    vis_low = visible.lower()

    if status < 200 or status >= 400:
        return {"useful": False, "block_reason": f"http_{status}", "visible_text_len": len(visible)}
    if any(m in low for m in ("just a moment...", "cf-browser-verification", "cf_chl_opt", "checking your browser")):
        return {"useful": False, "block_reason": "cloudflare_challenge", "visible_text_len": len(visible)}
    if any(m in low for m in ("g-recaptcha", "h-captcha", "cf-turnstile", "verify you are human", "are you a robot")):
        return {"useful": False, "block_reason": "captcha_wall", "visible_text_len": len(visible)}
    if len(visible) < 80:
        return {"useful": False, "block_reason": "empty_or_thin_shell", "visible_text_len": len(visible)}
    if any(m in vis_low for m in ("sign in to continue", "log in to view", "enable javascript to run this app")) and len(visible) < 500:
        return {"useful": False, "block_reason": "login_or_js_wall", "visible_text_len": len(visible)}
    return {"useful": True, "block_reason": "", "visible_text_len": len(visible)}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send_json(self, code: int, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        import urllib.parse as _up

        parsed = _up.urlparse(self.path)
        qs = _up.parse_qs(parsed.query)
        strict = (qs.get("strict") or ["0"])[0] in ("1", "true", "yes")
        has_native = _SF is not None
        mode = "scrapling_native" if has_native else ("curl_cffi_fallback" if _CURL_CFFI is not None else "curl_cli_urllib_fallback")
        if parsed.path == "/health":
            code = 503 if (strict and not has_native) else 200
            self._send_json(
                code,
                {
                    "ok": has_native if strict else True,
                    "port": PORT,
                    "uptime_s": int(time.time() - _START_TS),
                    "requests": _REQ_COUNT,
                    "mode": mode,
                    "degraded": not has_native,
                    "real_backend_available": has_native,
                    "scrapling_native": has_native,
                    "curl_cffi_native": _CURL_CFFI is not None,
                },
            )
            return
        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:
        global _REQ_COUNT
        if self.path != "/fetch":
            self._send_json(404, {"ok": False, "error": "not_found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(min(length, 65536))
            req = json.loads(raw.decode("utf-8", errors="replace"))
            url = str(req.get("url") or "").strip()
            t_sec = max(2, min(int(req.get("timeout", 7) or 7), 30))
            cap = max(1024, min(int(req.get("max_bytes", 262144) or 262144), 2097152))
            if not url.startswith(("http://", "https://")):
                self._send_json(400, {"status": 0, "text": "", "useful": False, "block_reason": "invalid_url", "error": "invalid_url"})
                return
            _REQ_COUNT += 1
            status, text, engine = stealth_http_get(url, timeout_s=t_sec, max_bytes=cap)
            quality = _classify_content(status, text)
            self._send_json(
                200,
                {
                    "status": status,
                    "text": text[:cap],
                    "engine": engine,
                    "useful": quality["useful"],
                    "block_reason": quality["block_reason"],
                    "visible_text_len": quality["visible_text_len"],
                },
            )
        except Exception as exc:
            self._send_json(200, {"status": 0, "text": "", "useful": False, "block_reason": type(exc).__name__, "error": type(exc).__name__})


def main() -> None:
    srv = ThreadingHTTPServer((HOST, PORT), _Handler)
    srv.daemon_threads = True
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
