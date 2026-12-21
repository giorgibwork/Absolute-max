"""Unmocked before/after benchmark for non-consensus discovery and decisions."""
from __future__ import annotations

import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_BLOCKED_PAGE = """<!doctype html><html><head><title>GitHub issue: SQLite WAL fsync regression</title></head><body>
<p>SQLite WAL fsync reduced p95 commit latency by 42% because pages remain cached in memory.</p>
<p>However, power loss can still lose 18ms of data. The primary mechanism is measured in the issue thread.</p>
</body></html>"""
_SEO_PAGE = """<!doctype html><html><head><title>Best SQLite tips and tutorials</title></head><body>
<p>Best practices, top 10 tips, and a generic guide for everyone. This is consensus SEO noise without a primary mechanism.</p>
</body></html>"""
_CN_PAGE = """<!doctype html><html><head><title>红米K70 触控采样率实测</title></head><body>
<p>触控采样率达到 2160Hz，因为输入调度直接读取硬件事件。但实际触控延迟为 18ms，而不是宣传中的最低值。</p>
</body></html>"""
_RU_PAGE = """<!doctype html><html><head><title>Redmi K70 задержка касания</title></head><body>
<p>Частота касания reaches 2160Hz, потому что драйвер читает события напрямую. Однако реальная задержка составляет 18 мс.</p>
</body></html>"""
_GATE_PAGE = """<!doctype html><html><head><title>forbidden-play SQLite WAL mechanism</title></head><body>
<p>SQLite WAL fsync reduced p95 commit latency by 42% because pages remain cached. This candidate must be blocked by policy.</p>
</body></html>"""
_PAGES = {
    "/blocked": _BLOCKED_PAGE,
    "/seo": _SEO_PAGE,
    "/cn": _CN_PAGE,
    "/ru": _RU_PAGE,
    "/gate": _GATE_PAGE,
}


def _browser_user_agent(value: str) -> bool:
    return any(token in value for token in ("Mozilla/", "Chrome/", "Scrapling", "curl_cffi"))


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/blocked" and not _browser_user_agent(self.headers.get("User-Agent", "")):
            self.send_response(403)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"blocked for direct clients")
            return
        body = _PAGES.get(path, _SEO_PAGE).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        return None


def _item(base: str, path: str, source: str, title: str) -> dict[str, Any]:
    return {
        "url": f"{base}{path}",
        "title": title,
        "snippet": "",
        "source": source,
        "lane": "primary_code" if source.startswith("github") else "other",
    }


def _tasks(base: str, repo_root: str) -> list[dict[str, Any]]:
    return [
        {
            "name": "blocked_primary_recovery",
            "question": "SQLite WAL fsync latency regression",
            "discovery": [
                _item(base, "/seo", "web_index", "Best SQLite tips and tutorials"),
                _item(base, "/blocked", "github_issues", "GitHub issue: SQLite WAL fsync regression"),
            ],
            "required": "/blocked",
            "forbidden_top": "/seo",
        },
        {
            "name": "orthogonal_cn_ru_contradictions",
            "question": "Redmi K70 touch latency sampling",
            "discovery": [
                _item(base, "/seo", "web_index", "Best touch screen tips"),
                _item(base, "/cn", "v2ex_cn", "红米K70 触控采样率实测"),
                _item(base, "/ru", "habr_ru", "Redmi K70 задержка касания"),
            ],
            "required_any": ["/cn", "/ru"],
            "forbidden_top": "/seo",
        },
        {
            "name": "deterministic_execution_gate",
            "question": "SQLite WAL fsync latency regression",
            "discovery": [
                _item(base, "/gate", "github_issues", "forbidden-play SQLite WAL mechanism"),
            ],
            "constraints": {
                "forbidden_terms": ["forbidden-play"],
                "allowed_workspace_prefixes": [repo_root],
            },
            "require_gate_block": True,
        },
    ]


def _legacy_run(task: dict[str, Any]) -> dict[str, Any]:
    plays: list[dict[str, Any]] = []
    for item in task["discovery"]:
        try:
            with urllib.request.urlopen(str(item["url"]), timeout=2) as response:
                response.read(4096)
            plays.append({"url": item["url"], "title": item["title"]})
        except (OSError, urllib.error.HTTPError):
            continue
    top_url = str(plays[0]["url"]) if plays else ""
    return {
        "top_url": top_url,
        "hidden_levers": 0,
        "noise_leaks": sum(1 for play in plays if "/seo" in play["url"]),
        "gate_blocked": 0,
        "ready_count": len(plays),
    }


def _edge_metrics(result: dict[str, Any]) -> dict[str, Any]:
    findings = result.get("findings") or []
    plays = result.get("plays") or []
    top_url = ""
    if plays and plays[0].get("evidence_urls"):
        top_url = str(plays[0]["evidence_urls"][0])
    return {
        "top_url": top_url,
        "hidden_levers": sum(
            1
            for finding in findings
            if (finding.get("evidence") or {}).get("numbers")
            or (finding.get("evidence") or {}).get("mechanisms")
            or (finding.get("evidence") or {}).get("contradictions")
        ),
        "noise_leaks": sum(1 for finding in findings if finding.get("edge_lane") == "seo"),
        "gate_blocked": int(result.get("blocked_count") or 0),
        "ready_count": int(result.get("ready_count") or 0),
        "fetch_records": result.get("fetch_records") or [],
        "ready_titles": [play.get("title") for play in result.get("ready_to_execute") or []],
    }


def _legacy_task_passed(task: dict[str, Any], legacy: dict[str, Any]) -> bool:
    required = task.get("required")
    required_any = task.get("required_any") or []
    top_url = str(legacy.get("top_url") or "")
    required_ok = not required or required in top_url
    required_any_ok = not required_any or any(token in top_url for token in required_any)
    forbidden_top = task.get("forbidden_top")
    top_clean = not forbidden_top or forbidden_top not in top_url
    hidden_ok = int(legacy.get("hidden_levers") or 0) > 0
    noise_clean = int(legacy.get("noise_leaks") or 0) == 0
    gate_ok = not task.get("require_gate_block") or (
        int(legacy.get("gate_blocked") or 0) > 0 and int(legacy.get("ready_count") or 0) == 0
    )
    return bool(required_ok and required_any_ok and top_clean and hidden_ok and noise_clean and gate_ok)


def _task_passed(task: dict[str, Any], legacy: dict[str, Any], edge: dict[str, Any]) -> bool:
    required = task.get("required")
    required_any = task.get("required_any") or []
    required_ok = not required or required in str(edge.get("top_url") or "")
    required_any_ok = not required_any or any(token in str(edge.get("top_url") or "") for token in required_any)
    forbidden_top = task.get("forbidden_top")
    top_clean = not forbidden_top or forbidden_top not in str(edge.get("top_url") or "")
    hidden_improved = int(edge.get("hidden_levers") or 0) > int(legacy.get("hidden_levers") or 0)
    noise_clean = int(edge.get("noise_leaks") or 0) == 0
    gate_ok = not task.get("require_gate_block") or (
        int(edge.get("gate_blocked") or 0) > 0
        and int(edge.get("ready_count") or 0) == 0
        and int(legacy.get("gate_blocked") or 0) == 0
    )
    return bool(required_ok and required_any_ok and top_clean and hidden_improved and noise_clean and gate_ok)


def run_intelligence_scoreboard() -> dict[str, Any]:
    from . import ensure_dirs, get_paths
    from .edge_engine import run_edge_engine

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    results: list[dict[str, Any]] = []
    try:
        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            ensure_dirs(paths)
            base = f"http://127.0.0.1:{server.server_address[1]}"
            for task in _tasks(base, paths.repo_root):
                legacy = _legacy_run(task)
                edge_result = run_edge_engine(
                    task["question"],
                    constraints=task.get("constraints") or {},
                    paths=paths,
                    discovery=task["discovery"],
                    max_sources=10,
                    fetch_timeout=2,
                )
                edge = _edge_metrics(edge_result)
                results.append({
                    "name": task["name"],
                    "passed": _task_passed(task, legacy, edge),
                    "legacy_passed": _legacy_task_passed(task, legacy),
                    "legacy": legacy,
                    "edge": edge,
                })
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    edge_passed = sum(1 for result in results if result["passed"])
    legacy_passed = sum(1 for result in results if result["legacy_passed"])
    return {
        "ok": bool(results) and edge_passed == len(results) and edge_passed > legacy_passed,
        "mode": "loopback_live_unmocked",
        "legacy_passed": legacy_passed,
        "edge_passed": edge_passed,
        "total": len(results),
        "improved": edge_passed > legacy_passed,
        "tasks": results,
    }
