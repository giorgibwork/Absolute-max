"""MemoHarness Dual-Layer Episodic Experience Bank (<3ms FTS5, WAL-safe DAG leaf)."""
from __future__ import annotations

import re
import sqlite3
import time
import uuid
from typing import Any

from . import OmegaPaths, get_paths


def semantic_rerank(query: str, docs: list[dict[str, Any]], text_key: str = "body", top_k: int = 6) -> list[dict[str, Any]]:
    """Hybrid char-trigram cosine similarity reranker (catches synonyms/typos/cross-script matches BM25 misses)."""
    if not docs or not query.strip():
        return docs[:top_k]

    def _trigrams(txt: str) -> dict[str, int]:
        s = re.sub(r"\s+", " ", txt.lower()).strip()
        if len(s) < 3:
            return {s: 1} if s else {}
        g: dict[str, int] = {}
        for i in range(len(s) - 2):
            tri = s[i : i + 3]
            g[tri] = g.get(tri, 0) + 1
        return g

    qv = _trigrams(query)
    qnorm = sum(v * v for v in qv.values()) ** 0.5 or 1.0
    scored: list[tuple[float, dict[str, Any]]] = []
    for d in docs:
        dv = _trigrams(
            str(d.get(text_key) or "")[:1500]
            + " "
            + str(d.get("title") or "")
            + " "
            + str(d.get("goal") or "")
            + " "
            + str(d.get("lesson") or "")
        )
        dnorm = sum(v * v for v in dv.values()) ** 0.5 or 1.0
        dot = sum(qv[k] * dv[k] for k in qv if k in dv)
        sim = dot / (qnorm * dnorm)
        d_copy = dict(d)
        d_copy["semantic_sim"] = round(sim, 3)
        scored.append((sim, d_copy))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [d for _, d in scored[:top_k]]


def _connect_episodes(paths: OmegaPaths | None = None) -> sqlite3.Connection:
    p = paths or get_paths()
    con = sqlite3.connect(p.evolution_db, timeout=10.0)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=10000")
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS episodic_bank (
            ep_id TEXT PRIMARY KEY,
            ts INTEGER NOT NULL,
            domain TEXT NOT NULL,
            goal TEXT NOT NULL,
            strategy TEXT NOT NULL,
            tools_used TEXT NOT NULL DEFAULT '',
            outcome TEXT NOT NULL,
            leverage_metric TEXT NOT NULL DEFAULT '',
            lesson TEXT NOT NULL DEFAULT ''
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS episodic_fts USING fts5(
            ep_id, domain, goal, strategy, lesson, tokenize='unicode61'
        );
        """
    )
    # Legacy-DB migration: CREATE IF NOT EXISTS never adds columns to an old
    # table, so pre-domain databases broke every downstream SELECT (palantir).
    have = {r[1] for r in con.execute("PRAGMA table_info(episodic_bank)")}
    for _col in ("domain", "goal", "strategy", "tools_used", "outcome", "leverage_metric", "lesson"):
        if _col not in have:
            con.execute(f"ALTER TABLE episodic_bank ADD COLUMN {_col} TEXT NOT NULL DEFAULT ''")
    con.commit()
    return con


def episode_add(
    domain: str,
    goal: str,
    strategy: str,
    *,
    outcome: str = "win",
    tools_used: str = "",
    leverage_metric: str = "",
    lesson: str = "",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    eid = f"EP-{uuid.uuid4().hex[:8]}"
    con = _connect_episodes(paths)
    try:
        con.execute(
            "INSERT INTO episodic_bank(ep_id, ts, domain, goal, strategy, tools_used, outcome, leverage_metric, lesson) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (eid, int(time.time()), domain[:60], goal[:240], strategy[:500], tools_used[:240], outcome[:40], leverage_metric[:160], lesson[:500]),
        )
        con.execute(
            "INSERT INTO episodic_fts(ep_id, domain, goal, strategy, lesson) VALUES (?, ?, ?, ?, ?)",
            (eid, domain[:60], goal[:240], strategy[:500], lesson[:500]),
        )
        con.commit()
    finally:
        con.close()
    return {"ok": True, "ep_id": eid, "domain": domain, "outcome": outcome}


def episode_recall(query: str, *, limit: int = 5, paths: OmegaPaths | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    toks = [t for t in re.findall(r"[\w\u4e00-\u9fff\u0400-\u04ff]+", query) if len(t) >= 2]
    con = _connect_episodes(paths)
    try:
        if toks:
            fts_q = " OR ".join(f'"{t}"' for t in toks[:12])
            rows = con.execute(
                "SELECT b.* FROM episodic_bank b JOIN episodic_fts f ON b.ep_id = f.ep_id "
                "WHERE episodic_fts MATCH ? ORDER BY bm25(episodic_fts) LIMIT ?",
                (fts_q, max(1, int(limit))),
            ).fetchall()
        else:
            rows = con.execute("SELECT * FROM episodic_bank ORDER BY ts DESC LIMIT ?", (max(1, int(limit)),)).fetchall()
        hits = [dict(r) for r in rows]
        if not hits and query.strip():
            all_rows = [dict(r) for r in con.execute("SELECT * FROM episodic_bank ORDER BY ts DESC LIMIT 80").fetchall()]
            hits = semantic_rerank(query, all_rows, text_key="strategy", top_k=max(1, int(limit)))
        elif hits and query.strip():
            hits = semantic_rerank(query, hits, text_key="strategy", top_k=max(1, int(limit)))
    finally:
        con.close()
    return {"ok": True, "ms": round((time.perf_counter() - t0) * 1000.0, 2), "count": len(hits), "episodes": hits}
