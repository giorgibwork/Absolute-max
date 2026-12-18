"""OMEGA Unified Harness Mobile-First Web UI (stdlib ThreadingHTTPServer, 127.0.0.1 only).

Gives a clean browser/phone interface over omega_core.harness:
  - Resumable SQLite threads + instant mid-thread model switching
  - Live provider readiness badges
  - Permission (read/full) & Decision-2 Judge toggles
  - 1-tap PTC tool attachments (read file / bash / omega-doctor)
  - Visual 4-gate Auditor PASS/VETO + Gemini Decision 2 score cards
"""

from __future__ import annotations

import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from omega_core import harness as h

_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1"/>
<title>OMEGA Harness</title>
<style>
:root{--bg:#0b0d12;--card:#131722;--border:#232a3b;--fg:#e8edf7;--muted:#8c98b3;--accent:#4f8cff;--ok:#22c55e;--bad:#ef4444;--warn:#f59e0b}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font-family:system-ui,-apple-system,sans-serif;display:flex;flex-direction:column;height:100dvh}
header{padding:10px 12px;border-bottom:1px solid var(--border);background:var(--card);display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between}
.brand{font-weight:700;font-size:15px;letter-spacing:.4px}
.row{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
select,button,input,textarea{background:#0f131d;color:var(--fg);border:1px solid var(--border);border-radius:10px;padding:8px 10px;font-size:13px}
button{cursor:pointer;font-weight:600}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
button.chip{padding:5px 9px;font-size:12px;background:#171d2c}
button.chip.on{border-color:var(--accent);color:#9ec0ff}
#providers{padding:6px 12px;border-bottom:1px solid var(--border);display:flex;gap:6px;overflow-x:auto;font-size:11px}
.pill{padding:3px 8px;border-radius:999px;border:1px solid var(--border);white-space:nowrap}
.pill.ok{border-color:#1e4d30;color:#86efac;background:#0d2316}
.pill.no{border-color:#4d2323;color:#fca5a5;background:#231010}
#feed{flex:1;overflow-y:auto;padding:12px;display:flex;flex-direction:column;gap:10px}
.msg{background:var(--card);border:1px solid var(--border);border-radius:14px;padding:10px 12px;max-width:100%}
.msg.user{border-color:#2c4370;background:#111a2c}
.meta{display:flex;flex-wrap:wrap;gap:6px;font-size:11px;color:var(--muted);margin-bottom:6px}
.badge{padding:2px 7px;border-radius:6px;font-weight:600}
.badge.ok{background:#0f2e1b;color:var(--ok)}
.badge.bad{background:#2f1215;color:var(--bad)}
.badge.info{background:#182238;color:#9ec0ff}
.body{white-space:pre-wrap;word-break:break-word;font-size:14px;line-height:1.45}
.sub{margin-top:6px;padding-top:6px;border-top:1px dashed var(--border);font-size:12px;color:var(--muted)}
footer{padding:10px 12px;border-top:1px solid var(--border);background:var(--card);display:flex;flex-direction:column;gap:8px}
#goal{width:100%;min-height:48px;max-height:140px;resize:vertical}
</style>
</head>
<body>
<header>
  <div class="brand">OMEGA Harness</div>
  <div class="row">
    <select id="threadSel" title="Thread"></select>
    <button id="newThrBtn" class="chip">+ New</button>
    <select id="modelSel" title="Model">
      <option value="gemini-3.5-flash-lite">gemini-3.5-flash-lite</option>
      <option value="gemini-helium">gemini-helium</option>
      <option value="local_omega_llm">local_omega_llm (:8080)</option>
      <option value="agy">agy (native)</option>
      <option value="agy/gemini-4-neon">agy/gemini-4-neon</option>
      <option value="kilo/openrouter/free">kilo/openrouter/free</option>
      <option value="openrouter/openrouter/free">openrouter/free</option>
      <option value="nvidia/meta/llama-3.3-70b-instruct">nvidia/llama-3.3-70b</option>
    </select>
  </div>
</header>
<div id="providers"></div>
<div id="feed"></div>
<footer>
  <div class="row">
    <select id="permSel"><option value="read">perm: read</option><option value="plan">perm: plan</option><option value="full">perm: full</option></select>
    <button id="judgeBtn" class="chip on">D2 Judge: ON</button>
    <button id="docChip" class="chip">+ omega-doctor</button>
    <button id="readChip" class="chip">+ Read file</button>
    <input id="fileInp" placeholder="rel path e.g. omega_core/harness.py" style="display:none;flex:1;min-width:150px"/>
  </div>
  <div class="row">
    <textarea id="goal" placeholder="Ask anything or give a task... (switch models anytime mid-thread)"></textarea>
    <button id="sendBtn" class="primary" style="height:48px;min-width:74px">Send</button>
  </div>
</footer>
<script>
let currentThread = "";
let judgeOn = true;
let attachDoctor = false;
let attachRead = false;

async function api(path, opts) {
  const r = await fetch(path, opts);
  return await r.json();
}

function addCard(role, metaBadges, text, subText) {
  const feed = document.getElementById("feed");
  const d = document.createElement("div");
  d.className = "msg " + role;
  const m = document.createElement("div");
  m.className = "meta";
  for (const [cls, label] of metaBadges) {
    const s = document.createElement("span");
    s.className = "badge " + cls;
    s.textContent = label;
    m.appendChild(s);
  }
  const b = document.createElement("div");
  b.className = "body";
  b.textContent = text;
  d.appendChild(m);
  d.appendChild(b);
  if (subText) {
    const sb = document.createElement("div");
    sb.className = "sub";
    sb.textContent = subText;
    d.appendChild(sb);
  }
  feed.appendChild(d);
  feed.scrollTop = feed.scrollHeight;
}

async function loadProviders() {
  const res = await api("/api/providers");
  const bar = document.getElementById("providers");
  bar.innerHTML = "";
  for (const [k, v] of Object.entries(res.providers || {})) {
    const p = document.createElement("span");
    p.className = "pill " + (v.ready ? "ok" : "no");
    p.textContent = (v.ready ? "● " : "○ ") + k;
    bar.appendChild(p);
  }
}

async function loadThreads(selectId) {
  const res = await api("/api/threads");
  const sel = document.getElementById("threadSel");
  sel.innerHTML = "";
  const opt0 = document.createElement("option");
  opt0.value = "";
  opt0.textContent = "(new thread)";
  sel.appendChild(opt0);
  for (const t of (res.threads || [])) {
    const o = document.createElement("option");
    o.value = t.thread_id;
    o.textContent = `${t.thread_id} (${t.count})`;
    sel.appendChild(o);
  }
  if (selectId) {
    sel.value = selectId;
    currentThread = selectId;
  }
}

async function openThread(tid) {
  currentThread = tid;
  document.getElementById("feed").innerHTML = "";
  if (!tid) return;
  const res = await api("/api/threads/" + encodeURIComponent(tid));
  for (const ev of (res.events || [])) {
    if (ev.role === "user") addCard("user", [["info", ev.model]], ev.payload, "");
    else if (ev.role === "assistant") addCard("assistant", [["info", ev.model]], ev.payload, "");
    else if (ev.role === "audit") addCard("assistant", [["info", "audit"]], ev.payload, "");
  }
}

async function send() {
  const ta = document.getElementById("goal");
  const goal = ta.value.trim();
  if (!goal) return;
  const model = document.getElementById("modelSel").value;
  const perm = document.getElementById("permSel").value;
  const tools = [];
  if (attachDoctor) tools.push({tool: "bash", args: {cmd: "omega-doctor"}});
  if (attachRead) {
    const fp = document.getElementById("fileInp").value.trim();
    if (fp) tools.push({tool: "read", args: {path: fp, max_bytes: 8000}});
  }
  addCard("user", [["info", model], ["info", perm]], goal, tools.length ? `PTC tools: ${tools.map(t=>t.tool).join(", ")}` : "");
  ta.value = "";
  const btn = document.getElementById("sendBtn");
  btn.disabled = true; btn.textContent = "...";
  try {
    const res = await api("/api/run", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        goal, model, thread_id: currentThread || null, permission_mode: perm,
        enable_decision2_judge: judgeOn, tool_calls: tools
      })
    });
    currentThread = res.thread_id || currentThread;
    const badges = [["info", `${res.model} · ${res.wall_ms}ms`]];
    const aud = res.auditor || {};
    badges.push(aud.passed ? ["ok", "4-Gate PASS"] : ["bad", "VETO: " + (aud.veto_reasons || []).join(",")]);
    const d2 = res.decision2_judge || {};
    if (!d2.skipped) badges.push(["info", `D2 ${d2.passed_count}/${d2.total_axes}`]);
    const body = res.error ? `ERROR: ${res.error}` : `${res.answer}\n\n${res.rationale}`;
    const sub = res.falsification_test ? `Falsifier: ${res.falsification_test}` : "";
    addCard("assistant", badges, body, sub);
    await loadThreads(currentThread);
  } catch (e) {
    addCard("assistant", [["bad", "ERR"]], String(e), "");
  } finally {
    btn.disabled = false; btn.textContent = "Send";
  }
}

document.getElementById("sendBtn").onclick = send;
document.getElementById("newThrBtn").onclick = () => { currentThread = ""; document.getElementById("threadSel").value = ""; document.getElementById("feed").innerHTML = ""; };
document.getElementById("threadSel").onchange = (e) => openThread(e.target.value);
document.getElementById("judgeBtn").onclick = (e) => { judgeOn = !judgeOn; e.target.classList.toggle("on", judgeOn); e.target.textContent = "D2 Judge: " + (judgeOn ? "ON" : "OFF"); };
document.getElementById("docChip").onclick = (e) => { attachDoctor = !attachDoctor; e.target.classList.toggle("on", attachDoctor); };
document.getElementById("readChip").onclick = (e) => { attachRead = !attachRead; e.target.classList.toggle("on", attachRead); document.getElementById("fileInp").style.display = attachRead ? "inline-block" : "none"; };
document.getElementById("goal").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send(); });

loadProviders();
loadThreads();
</script>
</body>
</html>
"""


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


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in {"/", "/index.html"}:
            self._send(200, _HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if parsed.path == "/api/providers":
            self._send(200, json.dumps({"ok": True, "providers": h.list_providers()}).encode("utf-8"))
            return
        if parsed.path == "/api/threads":
            self._send(200, json.dumps({"ok": True, "threads": _list_threads()}).encode("utf-8"))
            return
        if parsed.path.startswith("/api/threads/"):
            tid = parsed.path[len("/api/threads/"):].strip()
            events = h.ThreadStore().history(tid, limit=50)
            self._send(200, json.dumps({"ok": True, "thread_id": tid, "events": events}).encode("utf-8"))
            return
        self._send(404, b'{"ok":false,"error":"not_found"}')

    def do_POST(self) -> None:
        if urlparse(self.path).path != "/api/run":
            self._send(404, b'{"ok":false,"error":"not_found"}')
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(min(length, 131072))
        try:
            body = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            self._send(400, b'{"ok":false,"error":"invalid_json"}')
            return
        res = h.run_harness(
            str(body.get("goal") or ""),
            model=str(body.get("model") or "gemini-3.5-flash-lite"),
            thread_id=body.get("thread_id") or None,
            tool_calls=body.get("tool_calls") or None,
            permission_mode=str(body.get("permission_mode") or "read"),
            interaction_mode=str(body.get("interaction_mode") or "normal"),
            enable_decision2_judge=bool(body.get("enable_decision2_judge", True)),
        )
        self._send(200, json.dumps(res, ensure_ascii=False).encode("utf-8"))


def serve_ui(host: str = "127.0.0.1", port: int = 4444) -> None:
    """Start the localhost-only OMEGA Harness Web UI."""
    srv = ThreadingHTTPServer((host, int(port)), _Handler)
    print(f"OMEGA Harness UI listening on http://{host}:{port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
