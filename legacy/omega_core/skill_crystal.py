"""Executable Procedural Skill Crystallization (AutoHarness arXiv:2603.03329 + Voyager).

Stores battle-tested procedural rules as executable crystals: a trigger regex
(surface the rule), an anti-pattern regex (lint code/commands against the
known trap), and the rule text. SQLite WAL + FTS5 at
``<state_dir>/skill_crystals.db``; matching is regex over a cached,
pre-compiled crystal set so warm hits stay well under 2 ms.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from typing import Any

from . import OmegaPaths, ensure_dirs, get_paths
from .errors import swallow as _swallow

SEED_CRYSTALS: tuple[dict[str, str], ...] = (
    {
        "key": "decision1_noul_polarity",
        "domain": "gemini",
        "trigger_rx": r"decision-1|decisions\.py|noul|decide\(",
        "anti_pattern_rx": r"""\.get\(["']confidence["']\)""",
        "rule": 'Read ans["noul"] FIRST for YES-probability; confidence is max(p,1-p) and inverts NO into 0.99 YES.',
        "evidence": "",
    },
    {
        "key": "arctic_shift_reddit_no_title",
        "domain": "scraping",
        "trigger_rx": r"reddit|arctic-shift|forhire|slavelabour",
        "anti_pattern_rx": r"arctic-shift.*title=",
        "rule": "Use arctic-shift.photon-reddit.com WITHOUT title= param (avoids 422 timeout) with >=1.1s pacing and filter locally.",
        "evidence": "",
    },
    {
        "key": "apify_x_fresh_since",
        "domain": "scraping",
        "trigger_rx": r"twitter|x\.com|tweet|kaitoeasyapi",
        "anti_pattern_rx": r"scrapesmith~x-twitter",
        "rule": "Use kaitoeasyapi~twitter-x-data-tweet-scraper-pay-per-result-cheapest with since:YYYY-MM-DD -filter:replies -is:retweet.",
        "evidence": "",
    },
    {
        "key": "apify_publish_pricing_schema",
        "domain": "apify",
        "trigger_rx": r"apify|pricingInfos|output_schema",
        "anti_pattern_rx": r"urls.*editor.*requestListSources",
        "rule": "Apify Store publish requires .actor/output_schema.json, description <240 chars, stringList for string arrays, and preserving existing pricingInfos createdAt.",
        "evidence": "",
    },
    {
        "key": "gemini_35_flash_lite_no_thinking",
        "domain": "gemini",
        "trigger_rx": r"gemini-3\.5-flash-lite|gemini-3-flash-preview",
        "anti_pattern_rx": r"gemini-3\.1-flash-lite",
        "rule": "Use gemini-3.5-flash-lite WITHOUT thinkingConfig (920ms 200 OK) -> gemini-4-hydrogen (maxOutputTokens>=2048); avoid 429 gemini-3-flash-preview.",
        "evidence": "",
    },
    {
        "key": "android_termux_paths",
        "domain": "android",
        "trigger_rx": r"termux|android|tmp|subprocess",
        "anti_pattern_rx": r'["/](?:tmp|usr|etc)/',
        "rule": "Never use /tmp, /usr, /etc, or /bin/sh on Android Termux; always use /data/user/0/ai.antigem/files/usr/tmp, /data/user/0/ai.antigem/files/home, /sdcard, and bash.",
        "evidence": "",
    },
    {
        "key": "codemode_stub_budget",
        "domain": "omega",
        "trigger_rx": r"codemode|CODEMODE_TOOLS_SPEC|render_codemode_stubs",
        "anti_pattern_rx": "",
        "rule": "Keep render_codemode_stubs() strictly under 2800 chars so omega suite case AF passes.",
        "evidence": "",
    },
    {
        "key": "muse_ember_delegation",
        "domain": "coding",
        "trigger_rx": r"refactor|implement|build|patch|opencode",
        "anti_pattern_rx": "",
        "rule": "Plan & verify with Gemini 4; delegate substantive multi-file coding to opencode/muse-ember-1.1-free (h.muse / free_compute).",
        "evidence": "",
    },
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS crystals (
    key TEXT PRIMARY KEY,
    domain TEXT,
    trigger_rx TEXT,
    anti_pattern_rx TEXT,
    rule TEXT,
    evidence TEXT,
    hits INT DEFAULT 0,
    updated_at REAL
);
CREATE VIRTUAL TABLE IF NOT EXISTS crystals_fts USING fts5(
    key, domain, trigger_rx, rule, evidence,
    content='crystals', content_rowid='rowid'
);
CREATE TRIGGER IF NOT EXISTS crystals_ai AFTER INSERT ON crystals BEGIN
    INSERT INTO crystals_fts(rowid, key, domain, trigger_rx, rule, evidence)
    VALUES (new.rowid, new.key, new.domain, new.trigger_rx, new.rule, new.evidence);
END;
CREATE TRIGGER IF NOT EXISTS crystals_au AFTER UPDATE ON crystals BEGIN
    INSERT INTO crystals_fts(crystals_fts, rowid, key, domain, trigger_rx, rule, evidence)
    VALUES ('delete', old.rowid, old.key, old.domain, old.trigger_rx, old.rule, old.evidence);
    INSERT INTO crystals_fts(rowid, key, domain, trigger_rx, rule, evidence)
    VALUES (new.rowid, new.key, new.domain, new.trigger_rx, new.rule, new.evidence);
END;
CREATE TRIGGER IF NOT EXISTS crystals_ad AFTER DELETE ON crystals BEGIN
    INSERT INTO crystals_fts(crystals_fts, rowid, key, domain, trigger_rx, rule, evidence)
    VALUES ('delete', old.rowid, old.key, old.domain, old.trigger_rx, old.rule, old.evidence);
END;
"""

_COLUMNS = "key, domain, trigger_rx, anti_pattern_rx, rule, evidence, hits, updated_at"
_ZERO_SIG: tuple[int, int, int, int] = (0, 0, 0, 0)

# Warm cache: db_path -> (sig, [(row_dict, trigger_rx|None, anti_rx|None), ...])
_CACHE: dict[str, tuple[tuple[int, int, int, int], list[tuple[dict[str, Any], Any, Any]]]] = {}
_CACHE_LOCK = threading.Lock()


def _db_path(p: OmegaPaths) -> str:
    return os.path.join(p.state_dir, "skill_crystals.db")


def _resolve_paths(paths: OmegaPaths | None, p: OmegaPaths | None) -> OmegaPaths:
    return paths or p or get_paths()


def _db_sig(db_path: str) -> tuple[int, int, int, int]:
    sig: list[int] = []
    for cand in (db_path, db_path + "-wal"):
        try:
            st = os.stat(cand)
            sig.extend((int(st.st_mtime_ns), int(st.st_size)))
        except OSError:
            sig.extend((0, 0))
    return (sig[0], sig[1], sig[2], sig[3])


def _safe_compile(pattern: Any, *, anti: bool = False) -> re.Pattern[str] | None:
    pat = str(pattern or "")
    if not pat:
        return None
    try:
        return re.compile(pat, re.IGNORECASE | (re.DOTALL if anti else 0))
    except re.error as exc:
        _swallow("skill_crystal_rx", exc, hot=True)
        return None


def _compile_rows(rows: list[dict[str, Any]]) -> list[tuple[dict[str, Any], Any, Any]]:
    return [
        (dict(r), _safe_compile(r.get("trigger_rx")), _safe_compile(r.get("anti_pattern_rx"), anti=True))
        for r in rows
    ]


def _store_cache(db_path: str, rows: list[dict[str, Any]]) -> list[tuple[dict[str, Any], Any, Any]]:
    compiled = _compile_rows(rows)
    with _CACHE_LOCK:
        _CACHE[db_path] = (_db_sig(db_path), compiled)
    return compiled


def _cached_crystals(db_path: str) -> list[tuple[dict[str, Any], Any, Any]] | None:
    sig = _db_sig(db_path)
    if sig == _ZERO_SIG:
        return None
    with _CACHE_LOCK:
        hit = _CACHE.get(db_path)
    if hit is not None and hit[0] == sig:
        return hit[1]
    return None


def _invalidate_cache(db_path: str) -> None:
    with _CACHE_LOCK:
        _CACHE.pop(db_path, None)


def _connect(p: OmegaPaths) -> sqlite3.Connection:
    ensure_dirs(p)
    os.makedirs(p.state_dir, exist_ok=True)
    con = sqlite3.connect(_db_path(p), timeout=10.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=10000")
    con.executescript(_SCHEMA)
    return con


def _select_all(con: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = con.execute(f"SELECT {_COLUMNS} FROM crystals ORDER BY rowid").fetchall()
    return [dict(r) for r in rows]


def ensure_seeded(paths: OmegaPaths | None = None, *, p: OmegaPaths | None = None) -> int:
    """Create schema and INSERT OR IGNORE the 8 seed crystals. Returns # newly inserted."""
    pp = _resolve_paths(paths, p)
    db_path = _db_path(pp)
    inserted = 0
    con: sqlite3.Connection | None = None
    try:
        con = _connect(pp)
        now = time.time()
        for s in SEED_CRYSTALS:
            cur = con.execute(
                f"INSERT OR IGNORE INTO crystals ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (s["key"], s["domain"], s["trigger_rx"], s["anti_pattern_rx"], s["rule"], s.get("evidence", ""), now),
            )
            inserted += int(cur.rowcount or 0)
        rows = _select_all(con)
        con.commit()
    except Exception as exc:
        _swallow("skill_crystal_ensure_seeded", exc, hot=True)
        return 0
    finally:
        if con is not None:
            con.close()
    try:
        _store_cache(db_path, rows)
    except Exception as exc:
        _swallow("skill_crystal_cache", exc, hot=True)
    return inserted


def _load_crystals(pp: OmegaPaths) -> list[tuple[dict[str, Any], Any, Any]]:
    db_path = _db_path(pp)
    cached = _cached_crystals(db_path)
    if cached is not None:
        return cached
    ensure_seeded(pp)
    cached = _cached_crystals(db_path)
    if cached is not None:
        return cached
    # DB unavailable: fall back to in-memory seeds so matching never crashes the router.
    return _compile_rows([dict(s, hits=0, updated_at=0.0) for s in SEED_CRYSTALS])


def crystallize(
    key: str,
    domain: str,
    trigger_rx: str,
    rule: str,
    *,
    anti_pattern_rx: str = "",
    evidence: str = "",
    paths: OmegaPaths | None = None,
    p: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Upsert one executable crystal (preserving hits) and return the stored row."""
    if not str(key or "").strip() or not str(trigger_rx or "").strip() or not str(rule or "").strip():
        return {"ok": False, "error": "key, trigger_rx and rule are required"}
    pp = _resolve_paths(paths, p)
    db_path = _db_path(pp)
    con: sqlite3.Connection | None = None
    try:
        ensure_seeded(pp)
        con = _connect(pp)
        now = time.time()
        con.execute(
            "INSERT INTO crystals (key, domain, trigger_rx, anti_pattern_rx, rule, evidence, hits, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 0, ?) "
            "ON CONFLICT(key) DO UPDATE SET domain=excluded.domain, trigger_rx=excluded.trigger_rx, "
            "anti_pattern_rx=excluded.anti_pattern_rx, rule=excluded.rule, evidence=excluded.evidence, "
            "updated_at=excluded.updated_at",
            (str(key), str(domain or ""), str(trigger_rx), str(anti_pattern_rx or ""), str(rule), str(evidence or ""), now),
        )
        rows = _select_all(con)
        con.commit()
    except Exception as exc:
        _swallow("skill_crystal_crystallize", exc, hot=True)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        if con is not None:
            con.close()
    try:
        _store_cache(db_path, rows)
    except Exception as exc:
        _swallow("skill_crystal_cache", exc, hot=True)
        _invalidate_cache(db_path)
    for r in rows:
        if r["key"] == str(key):
            return {"ok": True, **r}
    return {"ok": False, "error": "crystal not found after upsert"}


def match_crystals(
    text: str,
    *,
    limit: int = 3,
    paths: OmegaPaths | None = None,
    exclude_keys: Any = None,
    p: OmegaPaths | None = None,
) -> list[dict[str, Any]]:
    """Return crystals whose trigger_rx matches `text` (warn-cache hit: well under 2 ms)."""
    if not text or not str(text).strip() or int(limit or 0) <= 0:
        return []
    pp = _resolve_paths(paths, p)
    excluded = {str(k) for k in (exclude_keys or ())}
    out: list[dict[str, Any]] = []
    try:
        for row, trig_rx, _anti in _load_crystals(pp):
            if trig_rx is None or str(row.get("key")) in excluded:
                continue
            if trig_rx.search(str(text)):
                try:
                    row["hits"] = int(row.get("hits") or 0) + 1
                except Exception as exc:
                    _swallow("skill_crystal_hits", exc, hot=True)
                out.append(dict(row))
                if len(out) >= int(limit):
                    break
    except Exception as exc:
        _swallow("skill_crystal_match", exc, hot=True)
        return []
    return out


def check_antipatterns(
    code_or_cmd: str,
    *,
    paths: OmegaPaths | None = None,
    p: OmegaPaths | None = None,
) -> list[dict[str, Any]]:
    """Lint code/commands against every crystal anti_pattern_rx; return flagged crystals."""
    if not code_or_cmd or not str(code_or_cmd).strip():
        return []
    pp = _resolve_paths(paths, p)
    out: list[dict[str, Any]] = []
    try:
        for row, _trig, anti_rx in _load_crystals(pp):
            if anti_rx is None:
                continue
            m = anti_rx.search(str(code_or_cmd))
            if m:
                hit = dict(row)
                hit["match"] = " ".join(m.group(0).split())[:120]
                hit["matched_text"] = hit["match"]
                out.append(hit)
    except Exception as exc:
        _swallow("skill_crystal_antipatterns", exc, hot=True)
        return []
    return out


def render_crystal_injection(
    text: str,
    *,
    limit: int = 3,
    paths: OmegaPaths | None = None,
    exclude_keys: Any = None,
    p: OmegaPaths | None = None,
) -> str:
    """Render matched crystals as a compact <crystals> block ('' when nothing matches)."""
    hits = match_crystals(text, limit=limit, paths=paths, exclude_keys=exclude_keys, p=p)
    if not hits:
        return ""
    lines = ["<crystals>"]
    for c in hits:
        rule = " ".join(str(c.get("rule") or "").split())
        lines.append(f"- [{c.get('key')}|{c.get('domain')}] {rule}")
    lines.append("</crystals>")
    return "\n".join(lines)
