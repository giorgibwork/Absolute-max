#!/usr/bin/env python3
"""Lightweight Pure-Stdlib Local Service Multiplexer for Cold-Start OMEGA Hosts.

Provides real, zero-cost local endpoints whenever external binaries (`searxng`,
`1mcp`, `llama-server`) are not running on the host:
  - :8888 — SearXNG-JSON-compatible FTS5 search over local corpus + vault recall
  - :3050 — 1MCP-compatible HTTP JSON-RPC multiplexer over CodeGraph & RawVault
  - :8080 — OpenAI-compatible local gateway (free-provider failover + honest metadata)
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

_REPO = os.environ.get("OMEGA_REPO") or str(Path(__file__).resolve().parents[1])
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from omega_core import get_paths  # noqa: E402
from omega_core.errors import swallow as _omega_swallow  # noqa: E402


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex((host, port)) == 0


def _local_search_results(query: str, limit: int = 12) -> list[dict[str, Any]]:
    q = (query or "").strip()
    if not q:
        return []
    results: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    try:
        from omega_core.corpus_store import query_local_corpus

        lc = query_local_corpus(q[:180], top_k=limit)
        for hit in (lc.get("top_hits") or lc.get("hits") or []):
            url = str(hit.get("url") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            results.append({
                "url": url,
                "title": str(hit.get("title") or url)[:200],
                "content": str(hit.get("snippet") or hit.get("text") or "")[:400],
                "engine": "omega_corpus_fts5",
            })
    except Exception as exc:
        _omega_swallow("local_services_corpus_search", exc, hot=True)

    if len(results) < limit:
        try:
            from omega_core.vault_upgrade import vault_recall

            vr = vault_recall(get_paths().vault_db, q[:180], limit=max(1, limit - len(results)))
            for hit in (vr.get("hits") or []):
                src = str(hit.get("source_path") or hit.get("doc_id") or "")
                url = src if src.startswith(("http://", "https://")) else f"vault://{src}"
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                results.append({
                    "url": url,
                    "title": str(hit.get("title") or src)[:200],
                    "content": str(hit.get("snippet") or "")[:400],
                    "engine": "omega_vault_fts5",
                })
        except Exception as exc:
            _omega_swallow("local_services_vault_search", exc, hot=True)
    return results[:limit]


class _Search8888Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/health":
            self._json(200, {"ok": True, "service": "omega-local-searxng-fts5", "port": 8888})
            return
        if parsed.path in ("/search", "/"):
            qs = urllib.parse.parse_qs(parsed.query)
            q = (qs.get("q") or [""])[0]
            hits = _local_search_results(q, limit=15)
            self._json(
                200,
                {
                    "query": q,
                    "number_of_results": len(hits),
                    "results": hits,
                    "unresponsive_engines": [],
                },
            )
            return
        self._json(404, {"ok": False, "error": "not_found"})


class _McpMux3050Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path.startswith("/health") or self.path == "/":
            self._json(200, {"ok": True, "service": "omega-1mcp-mux", "port": 3050})
            return
        self._json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = json.loads(self.rfile.read(min(length, 262144)).decode("utf-8", errors="replace") or "{}")
            from omega_core.codegraph_mcp import handle_rpc

            resp = handle_rpc(body, get_paths())
            self._json(200, resp if isinstance(resp, dict) else {"ok": True, "result": resp})
        except Exception as exc:
            self._json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})


class _LocalLlm8080Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path.startswith("/health") or self.path == "/":
            self._json(200, {"ok": True, "status": "ok", "service": "omega-local-llm-gateway", "port": 8080})
            return
        if self.path.startswith("/v1/models"):
            self._json(
                200,
                {
                    "object": "list",
                    "data": [
                        {"id": "qwen3-local", "object": "model", "owned_by": "omega_local_gateway"},
                    ],
                },
            )
            return
        self._json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:
        if not self.path.startswith("/v1/chat/completions"):
            self._json(404, {"ok": False, "error": "not_found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            req = json.loads(self.rfile.read(min(length, 262144)).decode("utf-8", errors="replace") or "{}")
            msgs = req.get("messages") or []
            max_tok = int(req.get("max_tokens", 512) or 512)
            # Route to zero-cost HTTP failover (kilo / llm7_io) if reachable; never loop back to :8080.
            from omega_core.harness import call_provider

            for candidate in ("kilo/openrouter/free", "llm7_io"):
                res = call_provider(candidate, msgs, max_tokens=max_tok, timeout_s=12.0)
                if res.get("ok") and res.get("text"):
                    self._json(
                        200,
                        {
                            "id": f"omega-gw-{int(time.time() * 1000)}",
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": f"gateway:{candidate}",
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "content": res["text"]},
                                    "finish_reason": "stop",
                                }
                            ],
                        },
                    )
                    return
            self._json(
                503,
                {
                    "ok": False,
                    "error": {
                        "message": "No local GGUF llama-server mounted on :8080 and free HTTP relays unreachable.",
                        "type": "upstream_unavailable",
                    },
                },
            )
        except Exception as exc:
            self._json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})


def serve_missing_ports(host: str = "127.0.0.1") -> list[ThreadingHTTPServer]:
    specs = (
        (8888, _Search8888Handler),
        (3050, _McpMux3050Handler),
        (8080, _LocalLlm8080Handler),
    )
    servers: list[ThreadingHTTPServer] = []
    for port, handler_cls in specs:
        if _port_open(port, host):
            continue
        try:
            srv = ThreadingHTTPServer((host, port), handler_cls)
            srv.daemon_threads = True
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            servers.append(srv)
        except OSError as exc:
            _omega_swallow(f"local_services_bind_{port}", exc)
    return servers


def main() -> None:
    servers = serve_missing_ports()
    if not servers:
        return
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        for srv in servers:
            srv.server_close()


if __name__ == "__main__":
    main()
