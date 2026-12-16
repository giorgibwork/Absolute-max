"""Gemini Decisions API (`models/gemini-decision-1`) client, WAL cache, and research/lead scorer.

Zero output tokens ($0.10/M input, $0/M output), ~150-380ms calibrated probabilities
for up to 1,000 bounded questions (`noul`, `choice`, `score`) in a single prefill pass.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
from typing import Any

from . import OmegaPaths, get_paths

DECISIONS_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/decisions"
DEFAULT_MODEL = "gemini-decision-1"


def _load_gemini_key() -> str:
    k = os.environ.get("GEMINI_API_KEY", "").strip()
    if k:
        return k
    env_p = os.path.expanduser("~/.omega_env")
    if os.path.isfile(env_p):
        try:
            with open(env_p, encoding="utf-8", errors="ignore") as _env_f:
                txt = _env_f.read()
            m = re.search(r"^(?:export\s+)?GEMINI_API_KEY=([^\s#]+)", txt, re.M)
            if m:
                return m.group(1).strip().strip('"').strip(chr(39))
        except OSError:
            pass
    return ""


def _cache_conn(paths: OmegaPaths) -> sqlite3.Connection:
    db_dir = os.path.dirname(paths.audit_log)
    os.makedirs(db_dir, exist_ok=True)
    db_path = os.path.join(db_dir, "decisions_cache.db")
    con = sqlite3.connect(db_path, timeout=5.0)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("CREATE TABLE IF NOT EXISTS dec_cache (k TEXT PRIMARY KEY, v TEXT NOT NULL, exp REAL NOT NULL)")
    return con


def decide(
    input_text: str,
    questions: dict[str, dict[str, Any]],
    *,
    model: str = DEFAULT_MODEL,
    cache_ttl: int = 3600,
    timeout: int = 15,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Call Google Gemini Decisions API (`POST /v1beta/decisions`) with optional SQLite WAL cache."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    if not questions or not isinstance(questions, dict):
        return {"ok": False, "error": "questions must be a non-empty dict"}

    payload = {"model": model, "input": str(input_text), "questions": questions}
    cache_key = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:32]
    now = time.time()

    if cache_ttl > 0:
        con = _cache_conn(p)
        try:
            row = con.execute("SELECT v, exp FROM dec_cache WHERE k = ?", (cache_key,)).fetchone()
            if row and float(row[1]) >= now:
                out = json.loads(row[0])
                out["cached"] = True
                out["ms"] = round((time.perf_counter() - t0) * 1000, 3)
                return out
        finally:
            con.close()

    api_key = _load_gemini_key()
    if not api_key:
        return {"ok": False, "error": "GEMINI_API_KEY not found in env or ~/.omega_env"}

    req = urllib.request.Request(
        DECISIONS_ENDPOINT,
        data=json.dumps(payload).encode("utf-8"),
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=max(2, min(60, int(timeout)))) as r:
            body = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", errors="ignore")[:300]
        return {"ok": False, "status": e.code, "error": err, "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "ms": round((time.perf_counter() - t0) * 1000, 1)}

    out = {
        "ok": True,
        "model": model,
        "cached": False,
        "ms": round((time.perf_counter() - t0) * 1000, 1),
        "answers": body.get("answers") or {},
        "usage": body.get("usage") or {},
    }
    if cache_ttl > 0:
        con = _cache_conn(p)
        try:
            con.execute(
                "INSERT OR REPLACE INTO dec_cache (k, v, exp) VALUES (?, ?, ?)",
                (cache_key, json.dumps(out, ensure_ascii=False), now + max(1, int(cache_ttl))),
            )
            con.commit()
        finally:
            con.close()
    return out


def rerank_passages_with_decisions(
    question: str,
    passages: list[dict[str, Any]],
    *,
    timeout: int = 8,
    paths: OmegaPaths | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Zero-output-token calibrated reranking of up to 96 research passages in a single prefill pass.

    Decision-1 latency stays nearly flat from 1 to 100 questions on a shared
    input (Google Decisions API docs), and the input is billed once — so judge
    wide instead of truncating the candidate set at an arbitrary small cap.
    """
    if len(passages) < 2 or not _load_gemini_key():
        return passages, {"used": False}

    batch = passages[:96]
    lines = [f"QUERY: {question}\n"]
    qs: dict[str, dict[str, Any]] = {}
    for i, item in enumerate(batch):
        snip = str(item.get("passage") or "")[:600].replace("\n", " ")
        lines.append(f"[P{i}] ({item.get('lane','general')}) {item.get('title','')}: {snip}")
        qs[f"p{i}_primary"] = {
            "type": "noul",
            "instructions": f"Does passage [P{i}] directly answer QUERY with concrete technical, primary, or non-consensus evidence rather than generic SEO filler?",
        }

    res = decide("\n".join(lines), qs, cache_ttl=1800, timeout=timeout, paths=paths)
    if not res.get("ok"):
        return passages, {"used": False, "error": res.get("error", "")}

    ans = res.get("answers") or {}
    for i, item in enumerate(batch):
        prob = float((ans.get(f"p{i}_primary") or {}).get("noul", 0.5))
        item["decision_prob"] = round(prob, 4)
        item["score"] = round(float(item.get("score") or 0.0) * (0.5 + prob), 3)

    return passages, {
        "used": True,
        "scored": len(batch),
        "ms": res.get("ms"),
        "cached": res.get("cached"),
        "input_tokens": (res.get("usage") or {}).get("total_input_tokens", 0),
    }
