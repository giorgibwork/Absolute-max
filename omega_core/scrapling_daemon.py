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
from scrapling.fetchers import Fetcher as _SF  # type: ignore

HOST = "127.0.0.1"
PORT = int(os.environ.get("OMEGA_SCRAPLING_PORT", "4445"))
_START_TS = time.time()
_REQ_COUNT = 0

logging.getLogger("scrapling").setLevel(logging.WARNING)
with contextlib.suppress(Exception):
    from scrapling.core.utils import log as _slog  # type: ignore

    _slog.setLevel(logging.WARNING)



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
        if self.path == "/health":
            self._send_json(200, {"ok": True, "port": PORT, "uptime_s": int(time.time() - _START_TS), "requests": _REQ_COUNT})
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
                self._send_json(400, {"status": 0, "text": "", "error": "invalid_url"})
                return
            _REQ_COUNT += 1
            r = _SF.get(url, impersonate="chrome", timeout=t_sec, follow_redirects=True, stealthy_headers=True)
            status = int(getattr(r, "status", 0) or 0)
            b = getattr(r, "body", b"") or b""
            text = b.decode("utf-8", errors="replace") if isinstance(b, (bytes, bytearray)) else str(b)
            self._send_json(200, {"status": status, "text": text[:cap]})
        except Exception as exc:
            self._send_json(200, {"status": 0, "text": "", "error": type(exc).__name__})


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
