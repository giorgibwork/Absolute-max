"""OMEGA Unified Harness Local Control-Plane Server (127.0.0.1:4444).

Backs the native Jetpack Compose T3-style Android app (and fallback Web UI):
  - GET  /api/status       -> git branch, worktree, diff +/- summary, providers ready, persistent state
  - GET  /api/providers    -> direct-HTTP + native agy provider readiness
  - GET  /api/threads      -> SQLite WAL thread list
  - GET  /api/threads/<id> -> full thread event history
  - GET  /api/diff         -> live git status + unified diff per changed file
  - POST /api/git/commit   -> stage & commit current changes cleanly
  - POST /api/terminal     -> Android-guarded shell execution inside workspace
  - POST /api/run          -> unified harness turn (PTC tools + 4-gate Auditor + Decision-2)
  - POST /api/think        -> 4-stage ReDNA + WorldEvolver + Minority Sentinel + Decision-2
  - POST /api/persistent   -> persist / toggle persistent-mode state per thread in SQLite
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from omega_core import enforced_think as et
from omega_core import harness as h

_WORKSPACE = (Path.home() / "projects" / "Absolute-max").resolve()
_FORBIDDEN_SHELL_RE = re.compile(r"(?:^|[;&|\s])(?:su|sudo|adb|rish|axsh|pkg|apt|apt-get)\b")


def _ensure_meta_table(db_path: Path = h.DEFAULT_DB_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL, ts REAL NOT NULL)")
        con.commit()
    finally:
        con.close()


def _get_meta(key: str, default: Any = None, db_path: Path = h.DEFAULT_DB_PATH) -> Any:
    _ensure_meta_table(db_path)
    con = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        row = con.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default
    finally:
        con.close()


def _set_meta(key: str, val: Any, db_path: Path = h.DEFAULT_DB_PATH) -> None:
    _ensure_meta_table(db_path)
    con = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        con.execute("INSERT OR REPLACE INTO meta (k, v, ts) VALUES (?, ?, ?)", (key, json.dumps(val, ensure_ascii=False), time.time()))
        con.commit()
    finally:
        con.close()


def _git_cmd(args: list[str], timeout_s: float = 8.0) -> tuple[int, str, str]:
    try:
        p = subprocess.run(["git", *args], cwd=str(_WORKSPACE), capture_output=True, text=True, timeout=timeout_s, stdin=subprocess.DEVNULL)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except Exception as exc:
        return 1, "", str(exc)


def _git_diff_summary() -> dict[str, Any]:
    _, branch, _ = _git_cmd(["rev-parse", "--abbrev-ref", "HEAD"])
    _, wt_list, _ = _git_cmd(["worktree", "list", "--porcelain"])
    wt_count = sum(1 for ln in wt_list.splitlines() if ln.startswith("worktree "))
    _, numstat, _ = _git_cmd(["diff", "--numstat"])
    _, status_raw, _ = _git_cmd(["status", "--short"])
    added = 0
    deleted = 0
    files: list[dict[str, Any]] = []
    for ln in numstat.splitlines():
        parts = ln.split("\t")
        if len(parts) >= 3:
            a = int(parts[0]) if parts[0].isdigit() else 0
            d = int(parts[1]) if parts[1].isdigit() else 0
            added += a
            deleted += d
            files.append({"path": parts[2], "added": a, "deleted": d})
    changed_count = len([ln for ln in status_raw.splitlines() if ln.strip()])
    return {
        "repo": _WORKSPACE.name,
        "branch": branch or "main",
        "worktrees": max(1, wt_count),
        "changed_files": changed_count,
        "added": added,
        "deleted": deleted,
        "files": files[:40],
        "status_short": status_raw[:4000],
    }


def _git_full_diff() -> dict[str, Any]:
    summary = _git_diff_summary()
    _, diff_txt, _ = _git_cmd(["diff", "--no-color", "-U3"])
    summary["diff"] = diff_txt[:32000]
    summary["truncated"] = len(diff_txt) > 32000
    return summary


def _list_threads(db_path: Path = h.DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    con = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        rows = con.execute(
            "SELECT thread_id, COUNT(*), MAX(ts) FROM events GROUP BY thread_id ORDER BY MAX(ts) DESC LIMIT 30"
        ).fetchall()
        return [{"thread_id": r[0], "count": r[1], "last_ts": r[2]} for r in rows]
    finally:
        con.close()


_FALLBACK_HTML = """<!doctype html><html><body style="background:#09090b;color:#fafafa;font-family:system-ui;padding:20px">
<h3>OMEGA Harness Control Plane (127.0.0.1:4444)</h3>
<p>Native Jetpack Compose Android app backend is live. Endpoints: <code>/api/status</code>, <code>/api/providers</code>, <code>/api/threads</code>, <code>/api/diff</code>, <code>/api/run</code>, <code>/api/think</code>, <code>/api/terminal</code>.</p>
</body></html>"""


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any] | None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(min(length, 131072))
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in {"/", "/index.html"}:
            self._send(200, _FALLBACK_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/api/status":
            provs = h.list_providers()
            ready_names = [k for k, v in provs.items() if isinstance(v, dict) and v.get("ready")]
            persistent = _get_meta("persistent_mode", {"enabled": False, "goal": "", "thread_id": ""})
            out = {
                "ok": True,
                "git": _git_diff_summary(),
                "providers_ready": ready_names,
                "providers_total": len(provs),
                "persistent": persistent,
            }
            self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"))
            return
        if path == "/api/providers":
            self._send(200, json.dumps({"ok": True, "providers": h.list_providers()}).encode("utf-8"))
            return
        if path == "/api/threads":
            self._send(200, json.dumps({"ok": True, "threads": _list_threads()}).encode("utf-8"))
            return
        if path.startswith("/api/threads/"):
            tid = path[len("/api/threads/"):].strip()
            events = h.ThreadStore().history(tid, limit=60)
            self._send(200, json.dumps({"ok": True, "thread_id": tid, "events": events}).encode("utf-8"))
            return
        if path == "/api/diff":
            self._send(200, json.dumps({"ok": True, **_git_full_diff()}, ensure_ascii=False).encode("utf-8"))
            return
        self._send(404, b'{"ok":false,"error":"not_found"}')

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        body = self._read_json()
        if body is None:
            self._send(400, b'{"ok":false,"error":"invalid_json"}')
            return

        if path == "/api/run":
            res = h.run_harness(
                str(body.get("goal") or ""),
                model=str(body.get("model") or "gemini-3.5-flash-lite"),
                thread_id=body.get("thread_id") or None,
                tool_calls=body.get("tool_calls") or None,
                permission_mode=str(body.get("permission_mode") or "read"),
                interaction_mode=str(body.get("interaction_mode") or "normal"),
                forbidden_terms=body.get("forbidden_terms") or None,
                enable_decision2_judge=bool(body.get("enable_decision2_judge", True)),
            )
            res["git"] = _git_diff_summary()
            self._send(200, json.dumps(res, ensure_ascii=False).encode("utf-8"))
            return

        if path == "/api/think":
            goal = str(body.get("goal") or "").strip()
            target = str(body.get("target") or goal).strip()
            models = body.get("models") or ["gemini-3.5-flash-lite", "gemini-helium", "local_omega_llm"]
            res = et.run_enforced_think(
                target,
                goal,
                models=list(models),
                forbidden_terms=body.get("forbidden_terms") or ["xhigh", "--fast"],
                timeout_s=float(body.get("timeout_s", 22.0)),
            )
            self._send(200, json.dumps(res, ensure_ascii=False).encode("utf-8"))
            return

        if path == "/api/terminal":
            cmd = str(body.get("cmd") or "").strip()
            if not cmd:
                self._send(400, b'{"ok":false,"error":"empty_cmd"}')
                return
            if _FORBIDDEN_SHELL_RE.search(cmd) or "/tmp/" in cmd:
                self._send(403, b'{"ok":false,"error":"blocked_by_android_shell_guard"}')
                return
            t0 = time.monotonic()
            try:
                p = subprocess.run(cmd, shell=True, cwd=str(_WORKSPACE), capture_output=True, text=True, timeout=30.0, stdin=subprocess.DEVNULL)
                out = {"ok": p.returncode == 0, "rc": p.returncode, "stdout": (p.stdout or "")[:12000], "stderr": (p.stderr or "")[:4000], "ms": round((time.monotonic() - t0) * 1000, 1)}
            except subprocess.TimeoutExpired:
                out = {"ok": False, "rc": 124, "stdout": "", "stderr": "timeout_30s", "ms": round((time.monotonic() - t0) * 1000, 1)}
            self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"))
            return

        if path == "/api/git/commit":
            msg = str(body.get("message") or "").strip()
            if not msg:
                self._send(400, b'{"ok":false,"error":"commit_message_required"}')
                return
            rc1, _, err1 = _git_cmd(["add", "-A"])
            if rc1 != 0:
                self._send(500, json.dumps({"ok": False, "error": err1}).encode("utf-8"))
                return
            rc2, out2, err2 = _git_cmd(["commit", "-m", msg])
            self._send(200, json.dumps({"ok": rc2 == 0, "stdout": out2, "stderr": err2, "git": _git_diff_summary()}, ensure_ascii=False).encode("utf-8"))
            return

        if path == "/api/persistent":
            state = {
                "enabled": bool(body.get("enabled", False)),
                "goal": str(body.get("goal") or ""),
                "thread_id": str(body.get("thread_id") or ""),
            }
            _set_meta("persistent_mode", state)
            self._send(200, json.dumps({"ok": True, "persistent": state}, ensure_ascii=False).encode("utf-8"))
            return

        self._send(404, b'{"ok":false,"error":"not_found"}')


def serve_ui(host: str = "127.0.0.1", port: int = 4444) -> None:
    """Start the localhost-only OMEGA Harness Control Plane server."""
    srv = ThreadingHTTPServer((host, int(port)), _Handler)
    print(f"OMEGA Harness Control Plane listening on http://{host}:{port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
