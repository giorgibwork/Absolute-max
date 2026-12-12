"""OMEGA v21 Autonomy, Multimodal & Knowledge Engine:
#13 On-Demand Tool Synthesizer
#14 Self-Healing Scraper Selector Engine
#18 Zero-Tap Voice-Note-to-Mission Queue
#19 Screenshot-to-Bug-Fix Loop (Vision Model Routing via Kilo nemotron-3.5-super-vl:free)
#20 Automated Video-to-Knowledge Extractor
#21 Unified Hybrid Search (Corpus FTS5 + Obsidian Notes + Git Log + Playbooks)
#22 Automated Contradiction & Staleness Detector
"""
from __future__ import annotations

import base64
import json
import py_compile
import re
import contextlib
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import swallow as _swallow
from .v21_brain import _kilo_call, playbook_search

HOME = Path.home()
REPO_ROOT = HOME / "projects" / "Absolute-max"
STATE_DIR = HOME / ".antigem" / "state"
GEN_TOOLS_DIR = HOME / "tools" / "generated"
KILO_CHAT_URL = "https://api.kilo.ai/api/gateway/chat/completions"


# --- Upgrade #13: On-Demand Tool Synthesizer ---
def synthesize_tool(name: str, code: str, smoke_args: list[str] | None = None) -> dict[str, Any]:
    """Write, py_compile-verify, smoke-test, and register a new Python tool under ~/tools/generated/."""
    safe_name = re.sub(r"[^a-zA-Z0-9_]", "_", name.strip().lower()).strip("_")[:48]
    if not safe_name:
        return {"ok": False, "error": "invalid_tool_name"}
    GEN_TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    tool_p = GEN_TOOLS_DIR / f"{safe_name}.py"
    tool_p.write_text(code, encoding="utf-8")
    try:
        py_compile.compile(str(tool_p), doraise=True)
    except Exception as exc:
        tool_p.unlink(missing_ok=True)
        return {"ok": False, "error": f"syntax_error: {exc}"}

    r = subprocess.run([sys.executable, str(tool_p), *(smoke_args or [])], capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        return {"ok": False, "path": str(tool_p), "rc": r.returncode, "stderr": r.stderr[:300]}

    manifest_p = GEN_TOOLS_DIR / "manifest.json"
    manifest = json.loads(manifest_p.read_text(encoding="utf-8")) if manifest_p.exists() else {}
    manifest[safe_name] = {
        "path": str(tool_p),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "verified": True,
    }
    manifest_p.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return {"ok": True, "name": safe_name, "path": str(tool_p), "stdout": r.stdout.strip()[:240]}


# --- Upgrade #14: Self-Healing Scraper Selector Engine ---
def heal_scraper_selector(html: str, regex_or_tag: str, goal: str = "extract titles", use_llm: bool = True) -> dict[str, Any]:
    """Test a regex/selector against HTML; if 0 matches, ask free Kilo model for a repaired regex and verify live."""
    matches = re.findall(regex_or_tag, html, re.S | re.I)
    if matches:
        return {"ok": True, "healed": False, "pattern": regex_or_tag, "count": len(matches), "sample": matches[:3]}
    if not use_llm:
        return {"ok": False, "healed": False, "pattern": regex_or_tag, "count": 0}
    res = _kilo_call(
        f"Goal: {goal}. The regex `{regex_or_tag}` returned 0 matches on this HTML snippet. "
        f"Return ONLY a single valid Python regex (no backticks, no prose) with 1 capture group:\n\n{html[:2500]}",
        model="nvidia/nemotron-3.5-lightning:free",
        max_tokens=120,
        timeout=20,
    )
    cand = res.get("text", "").strip().strip("`").splitlines()[0] if res.get("text") else ""
    if not cand:
        return {"ok": False, "healed": False, "error": "llm_no_pattern"}
    try:
        repaired = re.findall(cand, html, re.S | re.I)
    except re.error as exc:
        return {"ok": False, "healed": False, "error": f"bad_regex: {exc}", "candidate": cand}
    return {"ok": bool(repaired), "healed": bool(repaired), "pattern": cand, "count": len(repaired), "sample": repaired[:3]}


# --- Upgrade #18: Zero-Tap Voice-Note-to-Mission Queue ---
def queue_voice_missions(limit: int = 10) -> dict[str, Any]:
    """Scan cached voice transcripts for actionable tasks and queue ready-to-run mission drafts."""
    vcache = STATE_DIR / "voice_transcripts.json"
    q_path = STATE_DIR / "mission_queue.json"
    if not vcache.exists():
        return {"ok": True, "scanned": 0, "queued": 0, "queue_path": str(q_path)}
    data = json.loads(vcache.read_text(encoding="utf-8", errors="ignore"))
    by_name = data.get("by_name") if isinstance(data, dict) else {}
    if not isinstance(by_name, dict):
        by_name = {}
    action_rx = re.compile(r"\b(fix|build|check|make|wire|setup|upgrade|verify|find|optimize|create)\b", re.I)
    missions = []
    for name, entry in reversed(list(by_name.items())):
        txt = str(entry.get("text") if isinstance(entry, dict) else entry).strip()
        if len(txt) >= 15 and action_rx.search(txt):
            missions.append({"source": name, "goal": txt[:240], "status": "queued"})
            if len(missions) >= limit:
                break
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    q_path.write_text(
        json.dumps({"updated_at": datetime.now(timezone.utc).isoformat(), "count": len(missions), "missions": missions}, indent=2),
        encoding="utf-8",
    )
    return {"ok": True, "scanned": len(by_name), "queued": len(missions), "queue_path": str(q_path)}


# --- Upgrade #19: Screenshot-to-Bug-Fix Loop (Vision Model Routing) ---
def vision_debug_screenshot(image_path: str, question: str = "Extract exact terminal/UI error and minimal fix", dry_run: bool = False) -> dict[str, Any]:
    """Route a phone/app screenshot to Kilo's free 1M-ctx vision model (nvidia/nemotron-3.5-super-vl:free)."""
    p = Path(image_path).expanduser()
    if not p.exists():
        return {"ok": False, "error": f"file_not_found: {p}"}
    raw = p.read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
    model = "nvidia/nemotron-3.5-super-vl:free"
    if dry_run:
        return {"ok": True, "mode": "dry_run", "model": model, "bytes": len(raw), "mime": mime}
    payload = {
        "model": model,
        "max_tokens": 350,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": question},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            }
        ],
    }
    req = urllib.request.Request(
        KILO_CHAT_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "omega-v21-vision/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            d = json.loads(resp.read().decode("utf-8", "ignore"))
        msg = (d.get("choices") or [{}])[0].get("message") or {}
        txt = str(msg.get("content") or msg.get("reasoning") or "").strip()
        return {"ok": bool(txt), "model": str(d.get("model") or model), "analysis": txt[:900]}
    except Exception as exc:
        return {"ok": False, "model": model, "error": f"{type(exc).__name__}: {exc}"}


# --- Upgrade #20: Automated Video-to-Knowledge Extractor ---
def ingest_video_notes(title: str, transcript_text: str, url: str = "") -> dict[str, Any]:
    """Extract commands, code lines, and key claims from a video transcript into searchable SQLite FTS5."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    db_p = STATE_DIR / "video_knowledge.sqlite"
    from .db import open_sqlite
    cmds = re.findall(r"(?:^|\n)\s*(?:[$#]\s*)?((?:omega|python3?|git|curl|bash|uv|rg|fd|duckdb)\s+[^\n]{4,120})", transcript_text)
    ts = datetime.now(timezone.utc).isoformat()
    with open_sqlite(db_p) as conn:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS videos USING fts5(title, url, commands, summary, ingested_at)")
        conn.execute(
            "INSERT INTO videos (title, url, commands, summary, ingested_at) VALUES (?, ?, ?, ?, ?)",
            (title[:160], url[:240], "\n".join(cmds[:20]), transcript_text[:1500], ts),
        )
        conn.commit()
        total = int(conn.execute("SELECT count(*) FROM videos").fetchone()[0])
    return {"ok": True, "title": title[:160], "commands_extracted": len(cmds), "total_videos": total, "db": str(db_p)}


# --- Upgrade #21: Unified Hybrid Search (Corpus + Obsidian + Git + Playbooks) ---
def unified_hybrid_search(query: str, limit: int = 5) -> dict[str, Any]:
    """Search omega_corpus.db + Obsidian notes + recent git commits + playbooks in one <30ms query."""
    t0 = time.perf_counter()
    q_low = query.strip().lower()
    tokens = [w for w in re.findall(r"[a-zA-Z0-9_]{2,}", q_low)][:6]
    hits: dict[str, list[dict[str, Any]]] = {"playbooks": [], "obsidian": [], "git_commits": [], "corpus": []}

    # 1. Playbooks FTS5
    try:
        pb = playbook_search(query, limit=limit)
        hits["playbooks"] = pb.get("matches", [])
    except Exception as exc:
        _swallow("hybrid_playbooks", exc, hot=True)

    # 2. Obsidian vault notes (canonical /sdcard/Documents/OmegaVault with fallback)
    obs_dir = Path("/sdcard/Documents/OmegaVault") if Path("/sdcard/Documents/OmegaVault").exists() else (HOME / "omega_vault" / "obsidian_graph")
    if obs_dir.exists() and tokens:
        for md in sorted(obs_dir.glob("*.md")):
            try:
                txt = md.read_text(encoding="utf-8", errors="ignore")
                low = txt.lower()
                score = sum(low.count(tok) for tok in tokens)
                if score > 0:
                    hits["obsidian"].append({"file": md.name, "score": score, "preview": txt[:140].replace("\n", " ")})
            except OSError as exc:
                _swallow("hybrid_obsidian", exc, hot=True)
        hits["obsidian"].sort(key=lambda x: x["score"], reverse=True)
        hits["obsidian"] = hits["obsidian"][:limit]

    # 3. Git commit messages
    try:
        r = subprocess.run(["git", "-C", str(REPO_ROOT), "log", "-n", "60", "--oneline"], capture_output=True, text=True, timeout=5)
        for ln in r.stdout.splitlines():
            if any(tok in ln.lower() for tok in tokens):
                hits["git_commits"].append({"commit": ln[:140]})
                if len(hits["git_commits"]) >= limit:
                    break
    except Exception as exc:
        _swallow("hybrid_git", exc, hot=True)

    # 4. omega_corpus.db FTS5 (if present)
    for cand_db in [HOME / ".antigem" / "memory" / "omega_corpus.db", STATE_DIR / "omega_corpus.db"]:
        if cand_db.exists() and tokens:
            try:
                with contextlib.closing(sqlite3.connect(str(cand_db))) as conn:
                    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
                    fts_tbl = next((t for t in tables if "fts" in t.lower() or t in ("docs", "pages")), None)
                    if fts_tbl:
                        fts_q = " OR ".join(tokens)
                        rows = conn.execute(f"SELECT * FROM {fts_tbl} WHERE {fts_tbl} MATCH ? LIMIT ?", (fts_q, limit)).fetchall()
                        hits["corpus"] = [{"row": [str(c)[:120] for c in r[:3]]} for r in rows]
                break
            except Exception as exc:
                _swallow("hybrid_corpus", exc, hot=True)

    total = sum(len(v) for v in hits.values())
    return {"ok": True, "query": query, "total_hits": total, "ms": round((time.perf_counter() - t0) * 1000.0, 1), "hits": hits}


# --- Upgrade #22: Automated Contradiction & Staleness Detector ---
def detect_staleness_and_contradictions() -> dict[str, Any]:
    """Scan AGENTS.md, GOALS.md, SKILL.md, and opencode.json for retired models, broken paths, or stale dates."""
    issues: list[dict[str, str]] = []
    targets = [
        REPO_ROOT / "AGENTS.md",
        HOME / "AGENTS.md",
        HOME / ".config" / "opencode" / "AGENTS.md",
        HOME / ".config" / "opencode" / "opencode.json",
        HOME / "projects" / "GOALS.md",
        HOME / "omega_vault" / "skills" / "goal-os" / "SKILL.md",
    ]
    dead_models = ("z-ai/glm-5:free", "minimax/minimax-m2.1:free", "deepseek-v4-pro", "kimi-k3")
    today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    for fp in targets:
        if not fp.exists():
            issues.append({"severity": "warn", "file": str(fp), "issue": "missing_expected_file"})
            continue
        txt = fp.read_text(encoding="utf-8", errors="ignore")
        for dm in dead_models:
            if dm in txt:
                issues.append({"severity": "high", "file": str(fp), "issue": f"retired_model_reference:{dm}"})
        if today_iso > "2026-12-15" and "muse-ember-1.1-free" in txt:
            issues.append({"severity": "high", "file": str(fp), "issue": "expired_muse_ember_reference"})

    # Check key symlinks
    for sk in ("omega-unified-os", "goal-os"):
        sp = HOME / ".gemini" / "config" / "skills" / sk / "SKILL.md"
        if not sp.exists():
            issues.append({"severity": "high", "file": str(sp), "issue": "broken_skill_symlink"})

    return {"ok": len([i for i in issues if i["severity"] == "high"]) == 0, "checked_files": len(targets), "issue_count": len(issues), "issues": issues}
