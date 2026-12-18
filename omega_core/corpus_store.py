"""Leaf local SQLite FTS5 corpus store & BM25 reader (DAG leaf — zero imports from omni/research/stealth)."""
from __future__ import annotations

import os
import re
import sqlite3
import time
import urllib.parse
from typing import Any

from . import (
    SCHEMA_BIT_CORPUS,
    mark_schema_bit,
    safe_fts_query,
    schema_has_bit,
    tokenize_multilingual,
    tune_sqlite,
)

_CORPUS_STOP = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "what", "how", "why",
    "are", "was", "were", "can", "you", "your", "about", "into", "over", "best",
})


def _corpus_anchor_terms(question: str, max_terms: int = 5) -> str:
    tokens = tokenize_multilingual(question, min_latin=2, min_cjk=2, max_tokens=24)
    anchors = [t for t in tokens if t.lower() not in _CORPUS_STOP]
    dedup = list(dict.fromkeys(anchors))
    if len(dedup) <= max_terms:
        return " ".join(dedup) if dedup else question.strip()[:60]
    picked = [dedup[0]]
    rest = [t for t in dedup[1:] if not re.fullmatch(r"\d+(?:\.\d+)+", t)]
    rest.sort(key=lambda t: (bool(re.search(r"[A-Z][a-z]+[A-Z]|^[A-Z][A-Z0-9]{2,}$", t)), len(t)), reverse=True)
    for t in rest:
        if len(picked) >= max_terms:
            break
        picked.append(t)
    return " ".join(picked)


def _corpus_conn(db_path: str, *, read_only: bool = False) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10.0)
    if schema_has_bit(conn, SCHEMA_BIT_CORPUS):
        tune_sqlite(conn, read_only=read_only)
        return conn
    tune_sqlite(conn, read_only=False)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS docs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT UNIQUE NOT NULL,
            source TEXT NOT NULL,
            title TEXT NOT NULL,
            published TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL,
            fetched_at INTEGER NOT NULL,
            lane TEXT NOT NULL DEFAULT 'general'
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
            title, text, url, source, content='docs', content_rowid='id'
        );
        CREATE TRIGGER IF NOT EXISTS docs_ai AFTER INSERT ON docs BEGIN
            INSERT INTO docs_fts(rowid, title, text, url, source)
            VALUES (new.id, new.title, new.text, new.url, new.source);
        END;
        CREATE TRIGGER IF NOT EXISTS docs_ad AFTER DELETE ON docs BEGIN
            INSERT INTO docs_fts(docs_fts, rowid, title, text, url, source)
            VALUES ('delete', old.id, old.title, old.text, old.url, old.source);
        END;
        CREATE TRIGGER IF NOT EXISTS docs_au AFTER UPDATE ON docs BEGIN
            INSERT INTO docs_fts(docs_fts, rowid, title, text, url, source)
            VALUES ('delete', old.id, old.title, old.text, old.url, old.source);
            INSERT INTO docs_fts(rowid, title, text, url, source)
            VALUES (new.id, new.title, new.text, new.url, new.source);
        END;
        """
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(docs)").fetchall()}
    if "lane" not in cols:
        conn.execute("ALTER TABLE docs ADD COLUMN lane TEXT NOT NULL DEFAULT 'general'")
    mark_schema_bit(conn, SCHEMA_BIT_CORPUS)
    conn.commit()
    return conn


corpus_connect = _corpus_conn


TIER1_DOMAINS = (
    "arxiv.org", "github.com", "aclanthology.org", "openreview.net", "neurips.cc",
    "icml.cc", "iclr.cc", "sqlite.org", "docs.python.org", "developer.android.com",
    "antigravity.google", "aistudio.google.com", "research.google", "blog.google",
    "proceedings.mlr.press", "europepmc.org", "pubmed.ncbi.nlm.nih.gov", "gov.uk",
)
TIER2_DOMAINS = (
    "news.ycombinator.com", "lobste.rs", "news.smol.ai", "simonwillison.net",
    "openalex.org", "huggingface.co", "qiita.com", "habr.com", "ietf.org", "rfc-editor.org",
    "news.hada.io", "gitee.com",
)
LOW_SIGNAL_DOMAINS = ("medium.com", "dev.to", "geeksforgeeks.org", "w3schools.com",
    "blogspot.com",
    "wordpress.com", "quora.com")


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def score_source_authority(url: str, source: str = "") -> float:
    """Doctrine Part V §19 strict-host source quality hierarchy (immune to URL query-param spoofing)."""
    host = _url_domain(url)
    s = (source or "").lower()
    if (host and any(_host_matches(host, d) for d in TIER1_DOMAINS)) or s.startswith(("arxiv", "github_repo", "github_issue", "europe_pmc")):
        return 1.0
    if (host and any(_host_matches(host, d) for d in TIER2_DOMAINS)) or s.startswith(("hn_", "openalex", "lobsters", "smol_ai", "hf_daily", "qiita", "habr", "geeknews", "gitee")):
        return 0.88
    if (host and (_host_matches(host, "wikipedia.org") or _host_matches(host, "stackoverflow.com"))) or s.startswith("wikipedia"):
        return 0.70
    if host and any(_host_matches(host, d) for d in LOW_SIGNAL_DOMAINS):
        return 0.35
    return 0.60


def _url_domain(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).netloc or "").lower().removeprefix("www.")
    except Exception:
        return ""


def _infer_lane(source: str, lane: str = "") -> str:
    if lane and lane != "general":
        return lane
    s = (source or "").lower()
    if "hostile" in s or "issue" in s or "lobsters" in s or "hn_comment" in s:
        return "hostile"
    if any(k in s for k in ("cn_", "gitee", "v2ex", "qiita", "habr", "geeknews", "ddg_zh")):
        return "multilingual"
    if any(k in s for k in ("smol_ai", "hf_daily", "simonwillison", "google_ai_blog")):
        return "ai_pulse"
    if any(k in s for k in ("arxiv", "openalex", "pubmed")):
        return "academic"
    return "general"


def _bm25_top_hits(conn: sqlite3.Connection, anchor: str, top_k: int) -> list[tuple]:
    """Multilingual AND-first BM25 FTS5 retrieval with §19 authority, per-domain cap (<=2), and lane diversity."""
    top_k = max(1, min(1000, int(top_k)))
    tokens = tokenize_multilingual(anchor, min_latin=2, min_cjk=2, max_tokens=8)
    if not tokens:
        return conn.execute(
            "SELECT url, source, title, published, substr(text, 1, 180), lane FROM docs ORDER BY fetched_at DESC LIMIT ?",
            (top_k,),
        ).fetchall()

    seen: set[str] = set()
    raw_hits: list[tuple[float, tuple]] = []
    queries: list[tuple[str, float]] = []
    if len(tokens) >= 2:
        q_and = safe_fts_query(" ".join(tokens[:3]), mode="AND", max_terms=3)
        if q_and:
            queries.append((q_and, 1.35))
    q_or = safe_fts_query(" ".join(tokens[:6]), mode="OR", max_terms=6)
    if q_or:
        queries.append((q_or, 1.0))

    for q, boost in queries:
        try:
            batch = conn.execute(
                """
                SELECT d.url, d.source, d.title, d.published, substr(d.text, 1, 180), d.lane
                FROM docs_fts f JOIN docs d ON d.id = f.rowid
                WHERE docs_fts MATCH ?
                ORDER BY bm25(docs_fts) LIMIT ?
                """,
                (q, max(top_k * 5, 30)),
            ).fetchall()
            for rank, r in enumerate(batch, 1):
                if r[0] not in seen:
                    seen.add(r[0])
                    auth = score_source_authority(r[0], r[1])
                    score = (boost / (10.0 + rank)) * auth
                    raw_hits.append((score, r))
        except sqlite3.OperationalError:
            continue

    # CJK / substring fallback when SQLite unicode61 misses unspaced CJK phrases
    has_non_ascii = any(ord(ch) > 127 for ch in anchor)
    if len(raw_hits) < top_k and (has_non_ascii or not raw_hits):
        for tok in tokens[:4]:
            like = f"%{tok}%"
            sub_rows = conn.execute(
                """
                SELECT url, source, title, published, substr(text, 1, 180), lane
                FROM docs
                WHERE title LIKE ? OR text LIKE ?
                ORDER BY fetched_at DESC LIMIT ?
                """,
                (like, like, top_k * 3),
            ).fetchall()
            for rank, r in enumerate(sub_rows, 1):
                if r[0] not in seen:
                    seen.add(r[0])
                    auth = score_source_authority(r[0], r[1])
                    raw_hits.append(((0.85 / (10.0 + rank)) * auth, r))

    if not raw_hits:
        # NEVER poison novel domain queries with unrelated recent AI docs! Return empty so caller knows corpus is cold.
        return []

    raw_hits.sort(key=lambda x: x[0], reverse=True)

    # Anti-consensus selection: cap any single domain at 2 hits and guarantee hostile/multilingual slots when available
    picked: list[tuple] = []
    picked_urls: set[str] = set()
    domain_counts: dict[str, int] = {}

    def _try_add(r: tuple) -> bool:
        u = r[0]
        if u in picked_urls:
            return False
        dom = _url_domain(u)
        if dom and domain_counts.get(dom, 0) >= 2:
            return False
        picked.append(r)
        picked_urls.add(u)
        if dom:
            domain_counts[dom] = domain_counts.get(dom, 0) + 1
        return True

    # 1. Guarantee top hostile/contrarian + top multilingual hit when top_k >= 4
    if top_k >= 4:
        for _, r in raw_hits:
            if _infer_lane(r[1], r[5]) == "hostile" and _try_add(r):
                break
        for _, r in raw_hits:
            if _infer_lane(r[1], r[5]) == "multilingual" and _try_add(r):
                break

    # 2. Fill remaining slots by authority-weighted BM25 respecting domain cap <= 2
    for _, r in raw_hits:
        if len(picked) >= top_k:
            break
        _try_add(r)

    # 3. Backfill if domain cap left fewer than top_k
    if len(picked) < top_k:
        for _, r in raw_hits:
            if len(picked) >= top_k:
                break
            if r[0] not in picked_urls:
                picked.append(r)
                picked_urls.add(r[0])

    return picked[:top_k]


def query_local_corpus(topic: str, *, db_path: str | None = None, top_k: int = 8) -> dict[str, Any]:
    """<5ms multilingual local SQLite FTS5 BM25 query against already-crawled bulk pages (0 network, 0 LLM tokens)."""
    t0 = time.monotonic()
    db = db_path or os.path.expanduser("~/.antigem/memory/omega_corpus.db")
    if not os.path.isfile(db):
        return {"topic": topic, "db_path": db, "total_docs_in_db": 0, "elapsed_ms": 0.0, "top_hits": []}
    anchor = _corpus_anchor_terms(topic, max_terms=5)
    conn = _corpus_conn(db, read_only=True)
    try:
        total = conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
        rows = _bm25_top_hits(conn, anchor, top_k)
    finally:
        conn.close()
    return {
        "topic": topic,
        "db_path": db,
        "total_docs_in_db": total,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
        "llm_tokens_used": 0,
        "top_hits": [
            {
                "url": r[0],
                "source": r[1],
                "lane": _infer_lane(r[1], r[5]),
                "title": r[2][:120],
                "published": r[3],
                "snippet": r[4],
            }
            for r in rows
        ],
    }

