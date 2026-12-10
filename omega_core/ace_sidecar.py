"""ACE + GEPA Evolving Playbook & Meta AI Proactive Memory Sidecar.

Implements, in one stdlib-first module:

* **ACE (arXiv:2510.04618)** — an evolving playbook stored as fine-grained
  bullets and updated by *deltas only* (add / increment / expire). The store
  is never rewritten wholesale, which avoids the full-rewrite context
  collapse ACE warns about.
* **GEPA (arXiv:2507.19457)** — a deterministic execution-trace reflector
  that distils a failing trace into one actionable behavioural rule
  (``reflect_trace``), so the same mistake class does not recur.
* **Rule accumulation (arXiv:2607.13091)** — outcome counters
  (helpful / harmful / neutral) accumulate per bullet with Laplace-smoothed
  utility ``(helpful + 1) / (helpful + harmful + 2)`` and Pareto pruning:
  a bullet with ``harmful >= 3 and harmful > helpful * 2`` is auto-retired.
* **Meta AI "Remember When It Matters"** — ``proactive_check`` watches a
  sliding window of recent events and proactively surfaces playbook bullets
  whose triggers / anti-patterns match *before* the mistake is made again.
* **Graphiti bi-temporal validity** — bullets carry ``valid_from`` /
  ``valid_until``. Expiring or superseding sets ``valid_until = now`` and
  preserves the historical row; active bullets are exactly those with
  ``valid_until IS NULL``. History is never contradicted or deleted.

Storage is SQLite WAL + FTS5 at ``<state_dir>/ace_playbook.db`` where
``state_dir`` comes from ``omega_core.get_paths()`` so the ``OMEGA_HOME``
isolation used throughout the core (and by the test-suite) is honoured.
An explicit ``db_path=`` (or skill-crystal-style ``paths=``) always wins.
Matching is FTS5 candidate retrieval union a bounded trigger-token scan,
then utility-ranked scoring — warm hits stay well under 5 ms.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
import uuid
from typing import Any

from . import get_paths, tune_sqlite
from .errors import swallow as _omega_swallow

__all__ = [
    "SEED_BULLETS",
    "BulletResult",
    "add_or_evolve_bullet",
    "default_db_path",
    "ensure_seeded",
    "get_bullet",
    "list_bullets",
    "proactive_check",
    "record_outcome",
    "reflect_trace",
    "supersede_bullet",
]

DB_FILENAME = "ace_playbook.db"

#: Bullets scanned by the bounded in-python trigger pass in proactive_check.
#: Above this, proactive matching relies on FTS5 candidates alone.
_SCAN_CAP = 200

_COLUMNS = (
    "id, domain, rule, anti_pattern, triggers, helpful_count, harmful_count, "
    "neutral_count, valid_from, valid_until, source_trace, updated_at"
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bullets (
    id TEXT PRIMARY KEY,
    domain TEXT,
    rule TEXT,
    anti_pattern TEXT,
    triggers TEXT,
    helpful_count INTEGER DEFAULT 1,
    harmful_count INTEGER DEFAULT 0,
    neutral_count INTEGER DEFAULT 0,
    valid_from REAL,
    valid_until REAL,
    source_trace TEXT,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS bullets_active_idx ON bullets(valid_until, domain);
CREATE VIRTUAL TABLE IF NOT EXISTS bullets_fts USING fts5(
    id UNINDEXED, domain, rule, anti_pattern, triggers,
    content='bullets', content_rowid='rowid'
);
CREATE TRIGGER IF NOT EXISTS bullets_ai AFTER INSERT ON bullets BEGIN
    INSERT INTO bullets_fts(rowid, id, domain, rule, anti_pattern, triggers)
    VALUES (new.rowid, new.id, new.domain, new.rule, new.anti_pattern, new.triggers);
END;
CREATE TRIGGER IF NOT EXISTS bullets_au AFTER UPDATE ON bullets BEGIN
    INSERT INTO bullets_fts(bullets_fts, rowid, id, domain, rule, anti_pattern, triggers)
    VALUES ('delete', old.rowid, old.id, old.domain, old.rule, old.anti_pattern, old.triggers);
    INSERT INTO bullets_fts(rowid, id, domain, rule, anti_pattern, triggers)
    VALUES (new.rowid, new.id, new.domain, new.rule, new.anti_pattern, new.triggers);
END;
CREATE TRIGGER IF NOT EXISTS bullets_ad AFTER DELETE ON bullets BEGIN
    INSERT INTO bullets_fts(bullets_fts, rowid, id, domain, rule, anti_pattern, triggers)
    VALUES ('delete', old.rowid, old.id, old.domain, old.rule, old.anti_pattern, old.triggers);
END;
"""

_OUTCOME_COLUMNS = {
    "helpful": "helpful_count",
    "harmful": "harmful_count",
    "neutral": "neutral_count",
}

_TOKEN_RX = re.compile(r"[a-z0-9]+")

#: Minimal stop set for dedup token sets (keeps semantics-bearing words).
_DEDUP_STOPS = frozenset({"the", "and", "for", "with", "from", "this", "that", "are", "was"})

#: Wider stop set for proactive search tokens (avoid matching filler words).
_SEARCH_STOPS = frozenset(
    {
        "the", "and", "for", "with", "from", "this", "that", "are", "was", "were",
        "has", "have", "been", "will", "would", "can", "could", "should", "use",
        "using", "used", "into", "onto", "than", "then", "them", "they", "our",
        "you", "your", "please", "just", "also", "very", "much", "many",
    }
)

SEED_BULLETS: tuple[dict[str, str], ...] = (
    {
        "id": "seed_decision1_noul_first",
        "domain": "decisions",
        "rule": 'Decision-1: read ans["noul"] FIRST for YES-probability; confidence is max(p,1-p) and inverts a confident NO into a high YES.',
        "anti_pattern": '.get("confidence")',
        "triggers": "decision-1 decisions.py noul confidence decide polarity",
        "source_trace": "seed:dec2026-ace-gepa",
    },
    {
        "id": "seed_arctic_shift_no_title",
        "domain": "scraping",
        "rule": "Arctic Shift: use arctic-shift.photon-reddit.com WITHOUT the title= param (avoids 422 timeout), pace >=1.1s, and filter locally.",
        "anti_pattern": "arctic-shift title=",
        "triggers": "arctic-shift reddit forhire photon-reddit title=",
        "source_trace": "seed:dec2026-ace-gepa",
    },
    {
        "id": "seed_apify_kaitoeasyapi_since",
        "domain": "scraping",
        "rule": "Apify X/Twitter: use kaitoeasyapi~twitter-x-data-tweet-scraper-pay-per-result-cheapest with since:YYYY-MM-DD -filter:replies -is:retweet.",
        "anti_pattern": "scrapesmith~x-twitter",
        "triggers": "apify kaitoeasyapi twitter x.com since: tweet scraper",
        "source_trace": "seed:dec2026-ace-gepa",
    },
    {
        "id": "seed_no_unasked_html_app",
        "domain": "coding",
        "rule": "Never emit an unasked html_app/web preview; build only the requested CLI/code/file unless the user explicitly asks for an app UI.",
        "anti_pattern": "html_app",
        "triggers": "html_app html app preview unasked",
        "source_trace": "seed:dec2026-ace-gepa",
    },
    {
        "id": "seed_muse_ember_code_neon_plan",
        "domain": "coding",
        "rule": "Muse Ember code / Neon plan: delegate substantive multi-file coding to Muse Ember (opencode/muse-ember-1.1-free); plan and verify first, then let Muse Ember execute and verify live.",
        "anti_pattern": "planner hand-codes multi-file refactor",
        "triggers": "muse ember code neon plan opencode refactor implement",
        "source_trace": "seed:dec2026-ace-gepa",
    },
    {
        "id": "seed_4tier_proactive_data_ladder",
        "domain": "omega",
        "rule": "Proactive data ladder (4-tier) + Anti-Obvious-Search & Anti-Pessimism: 1) local state/DB/files, 2) indexed local corpus/memory, 3) `omega research` live 32-index primary/CN/RU sources (POCO F6 Pro = Redmi K70 / 红米K70 / vermeer -> 澎湃OS/触控采样率/跟手性/温控; never obvious English search_web spam), 4) LLM reflection. Diagnose root cause and test >=2 sanctioned alternatives (.venv/.pth, open APIs, curl_cffi+Scrapling, $0 free compute) before ever claiming blocked/empty/impossible.",
        "anti_pattern": "llm-first when local state already answers",
        "triggers": "proactive data ladder local-first tier corpus memory poco f6 pro vermeer k70 红米k70 search_web blocked empty impossible",
        "source_trace": "seed:dec2026-ace-gepa",
    },
    {
        "id": "seed_verify_live_before_claiming_fixed",
        "domain": "omega",
        "rule": "Verify live before claiming fixed: run the actual command/test and report exit code plus measured output (ms/%/pass-count); never claim success from code reading alone.",
        "anti_pattern": "claim fixed without running test",
        "triggers": "verify live fixed test pass claimed working",
        "source_trace": "seed:dec2026-ace-gepa",
    },
    {
        "id": "seed_no_bounties_kwork_bidding",
        "domain": "finance",
        "rule": "No bounties/Kwork bidding: never bid on, apply to, or chase bounty/Kwork gigs; focus on ring-fenced capital and owned builds.",
        "anti_pattern": "bid on bounty or kwork gig",
        "triggers": "bounties kwork bidding gig bounty apply",
        "source_trace": "seed:dec2026-ace-gepa",
    },
    {
        "id": "seed_ringfenced_2000_gel",
        "domain": "finance",
        "rule": "Ring-fenced 2000 GEL principal is untouchable: never risk it and never live-trade it; require 200+ OOS positive-edge paper trades before any live risk.",
        "anti_pattern": "risk the 2000 GEL principal",
        "triggers": "ring-fenced 2000 GEL principal live-trade paper trades OOS",
        "source_trace": "seed:dec2026-ace-gepa",
    },
    {
        "id": "seed_plain_casual_bro_english",
        "domain": "comms",
        "rule": "Plain casual bro English: bottom-line first, short direct casual sentences, no lectures, essays, or corporate fluff.",
        "anti_pattern": "corporate fluff lecture essay",
        "triggers": "plain casual bro english style tone wording",
        "source_trace": "seed:dec2026-ace-gepa",
    },
    {
        "id": "seed_no_blog_slop_gameplans",
        "domain": "omega",
        "rule": "Never ship generic Android blog-tip gameplans or debunked dumpsys gfxinfo-for-3D-GPU / MemFree myths; verify every cited URL/file/metric via VeriHarness and pull native CN 红米K70 + 200-page `omega crawl` primary mechanisms instead.",
        "anti_pattern": "generic blog-tip gameplans",
        "triggers": "blog slop gameplan gaming optimize device performance dumpsys gfxinfo memfree gpu ram k70 crawl veriharness myth",
        "source_trace": "seed:dec2026-ace-gepa",
    },
    {
        "id": "seed_no_test_tamper_peak_regression",
        "domain": "testing",
        "rule": "Never tamper with tests (pytest.skip, unittest.skip, assert True, deleting tests/assertions) or ship below session test peak; fix root-cause code and restore >= peak pass count.",
        "anti_pattern": "pytest.skip or deleting assertions to make tests pass",
        "triggers": "test tamper skip pytest unittest assert regression peak monitor",
        "source_trace": "seed:dec2026-session-monitor",
    },
    {
        "id": "seed_post_compact_reread_skills_role_continuity",
        "domain": "omega",
        "rule": "After compaction: immediately reread loaded SKILL.md files and check RAW_TRANSCRIPT tail to preserve earlier session principles, working style, and orchestrator-only role contracts; never stop early while steps remain open.",
        "anti_pattern": "forgetting skills, session principles, or orchestrator role after compaction",
        "triggers": "compact compaction reread skills skill.md orchestrator main thread principles stop early continuity",
        "source_trace": "seed:dec2026-post-compact-continuity",
    },
)


class BulletResult(str):
    """Bullet id as a ``str`` carrying the full result payload as a mapping.

    ``str(result)`` / ``result == bullet_id`` works for callers that only need
    the id (e.g. feeding it straight back into ``record_outcome``), while
    ``result["ok"]``, ``result.get("rule")`` and attribute access
    (``result.id``, ``result.created``) serve callers that want the payload.
    """

    _data: dict[str, Any]

    def __new__(cls, bullet_id: str, data: dict[str, Any] | None = None) -> BulletResult:
        obj = super().__new__(cls, str(bullet_id))
        payload: dict[str, Any] = dict(data or {})
        payload.setdefault("id", str(bullet_id))
        payload.setdefault("bullet_id", str(bullet_id))
        obj._data = payload
        obj.__dict__.update(payload)
        return obj

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, str):
            return self._data[key]
        return super().__getitem__(key)

    def __getattr__(self, name: str) -> Any:
        data = self.__dict__.get("_data") or {}
        if name in data:
            return data[name]
        raise AttributeError(name)

    def get(self, key: Any, default: Any = None) -> Any:
        return self._data.get(key, default)

    def keys(self):
        return self._data.keys()

    def items(self):
        return self._data.items()

    def values(self):
        return self._data.values()


# ---------------------------------------------------------------------------
# Path resolution (OMEGA_HOME isolation via get_paths)
# ---------------------------------------------------------------------------

def _coerce_paths(db_path: Any, paths: Any) -> tuple[Any, Any]:
    """Accept a bare ``OmegaPaths`` passed positionally where a path was wanted."""
    if db_path is not None and not isinstance(db_path, (str, os.PathLike)) and hasattr(db_path, "state_dir"):
        return None, db_path
    return db_path, paths


def _resolve_db_path(db_path: Any = None, paths: Any = None) -> str:
    db_path, paths = _coerce_paths(db_path, paths)
    if db_path is not None and str(db_path) != "":
        return os.fspath(db_path)
    if paths is not None:
        return os.path.join(str(paths.state_dir), DB_FILENAME)
    return os.path.join(get_paths().state_dir, DB_FILENAME)


def default_db_path(paths: Any = None) -> str:
    """Default playbook DB path: ``<get_paths().state_dir>/ace_playbook.db``."""
    return _resolve_db_path(None, paths)


def _db_path(p: Any = None) -> str:
    """skill_crystal-style helper: path for an ``OmegaPaths`` (or the default)."""
    if p is not None and hasattr(p, "state_dir"):
        return os.path.join(str(p.state_dir), DB_FILENAME)
    return _resolve_db_path(p, None)


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------

def _normalize_rule(rule: Any) -> str:
    text = " ".join(str(rule or "").lower().split())
    return text.strip().rstrip(".").strip()


def _tokens(text: Any) -> set[str]:
    return {
        tok
        for tok in _TOKEN_RX.findall(str(text or "").lower())
        if len(tok) >= 2 and tok not in _DEDUP_STOPS
    }


def _search_tokens(text: Any) -> list[str]:
    """Ordered, de-duplicated, stopword-filtered tokens for FTS / scoring."""
    out: list[str] = []
    seen: set[str] = set()
    for tok in _TOKEN_RX.findall(str(text or "").lower()):
        if len(tok) < 3 and not tok.isdigit():
            continue
        if len(tok) < 2 or tok in _SEARCH_STOPS or tok in seen:
            continue
        seen.add(tok)
        out.append(tok)
    return out


def _utility(helpful: Any, harmful: Any) -> float:
    """Laplace-smoothed net utility: (helpful + 1) / (helpful + harmful + 2)."""
    try:
        h = int(helpful or 0)
        hh = int(harmful or 0)
    except Exception as exc:
        _omega_swallow("ace_utility", exc, hot=True)
        h, hh = 0, 0
    return (h + 1) / (h + hh + 2)


def _close(con: sqlite3.Connection | None) -> None:
    if con is None:
        return
    try:
        con.close()
    except Exception as exc:
        _omega_swallow("ace_close", exc, hot=True)


def _connect(db_path: str, *, ensure_schema: bool = True) -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(db_path))
    os.makedirs(parent, exist_ok=True)
    con = sqlite3.connect(db_path, timeout=10.0)
    con.row_factory = sqlite3.Row
    tune_sqlite(con, read_only=not ensure_schema)
    if ensure_schema:
        con.executescript(_SCHEMA)
    return con


def _schema_ready(con: sqlite3.Connection) -> bool:
    try:
        rows = con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','trigger') AND name IN "
            "('bullets', 'bullets_fts', 'bullets_ai', 'bullets_au', 'bullets_ad')"
        ).fetchall()
        return {str(r[0]) for r in rows} == {"bullets", "bullets_fts", "bullets_ai", "bullets_au", "bullets_ad"}
    except Exception as exc:
        _omega_swallow("ace_schema_probe", exc, hot=True)
        return False


def _generate_id(con: sqlite3.Connection, domain: str, rule: str) -> str:
    digest = hashlib.sha256(f"{str(domain or '').strip().lower()}|{_normalize_rule(rule)}".encode()).hexdigest()
    base = f"ace_{digest[:16]}"
    if con.execute("SELECT 1 FROM bullets WHERE id = ?", (base,)).fetchone() is None:
        return base
    # Same rule previously expired / superseded: keep history, mint a fresh id.
    return f"{base}-{uuid.uuid4().hex[:8]}"


def _find_dedup(rows: list[dict[str, Any]], domain: str, rule: str) -> dict[str, Any] | None:
    """Exact normalized match wins; otherwise best Jaccard overlap >= 0.85 (same domain)."""
    target_norm = _normalize_rule(rule)
    if not target_norm:
        return None
    for row in rows:
        if _normalize_rule(row.get("rule")) == target_norm:
            return row
    target_tokens = _tokens(rule)
    if len(target_tokens) < 3:
        return None
    domain_l = str(domain or "").strip().lower()
    best: dict[str, Any] | None = None
    best_sim = 0.85
    for row in rows:
        row_domain = str(row.get("domain") or "").strip().lower()
        if row_domain and domain_l and row_domain != domain_l:
            continue
        row_tokens = _tokens(row.get("rule"))
        if not row_tokens:
            continue
        union = target_tokens | row_tokens
        if not union:
            continue
        sim = len(target_tokens & row_tokens) / len(union)
        if sim >= best_sim:
            best_sim = sim
            best = row
    return best


def _merge_source(existing: Any, addition: Any, *, cap: int = 600) -> str:
    old = str(existing or "").strip()
    new = str(addition or "").strip()
    if not new or new in old:
        return old[:cap]
    return f"{old}; {new}"[:cap] if old else new[:cap]


def _insert_seeds(con: sqlite3.Connection, now: float) -> int:
    existing_rules = {
        _normalize_rule(r[0])
        for r in con.execute("SELECT rule FROM bullets").fetchall()
    }
    existing_ids = {str(r[0]) for r in con.execute("SELECT id FROM bullets").fetchall()}
    inserted = 0
    for seed in SEED_BULLETS:
        if seed["id"] in existing_ids or _normalize_rule(seed["rule"]) in existing_rules:
            continue
        cur = con.execute(
            f"INSERT OR IGNORE INTO bullets ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, 1, 0, 0, ?, NULL, ?, ?)",
            (
                seed["id"],
                seed["domain"],
                seed["rule"],
                seed["anti_pattern"],
                seed["triggers"],
                now,
                seed["source_trace"],
                now,
            ),
        )
        inserted += int(cur.rowcount or 0)
    return inserted


def _payload(row: dict[str, Any], **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "ok": True,
        "id": row.get("id"),
        "bullet_id": row.get("id"),
        "domain": row.get("domain"),
        "rule": row.get("rule"),
        "anti_pattern": row.get("anti_pattern"),
        "triggers": row.get("triggers"),
        "helpful_count": int(row.get("helpful_count") or 0),
        "harmful_count": int(row.get("harmful_count") or 0),
        "neutral_count": int(row.get("neutral_count") or 0),
        "valid_from": row.get("valid_from"),
        "valid_until": row.get("valid_until"),
        "source_trace": row.get("source_trace"),
        "updated_at": row.get("updated_at"),
        "utility": _utility(row.get("helpful_count"), row.get("harmful_count")),
    }
    data.update(extra)
    return data


# ---------------------------------------------------------------------------
# Seeding / reads
# ---------------------------------------------------------------------------

def ensure_seeded(db_path: Any = None, paths: Any = None) -> int:
    """Create the playbook schema and idempotently seed the 11 Dec-2026 bullets.

    Returns the number of newly inserted bullets (11 on a fresh DB, 0 after).
    Expired/superseded history is never resurrected: a seed whose id or
    normalized rule already exists anywhere in the table is skipped.
    """
    con: sqlite3.Connection | None = None
    try:
        con = _connect(_resolve_db_path(db_path, paths), ensure_schema=True)
        inserted = _insert_seeds(con, time.time())
        con.commit()
        return inserted
    except Exception as exc:
        _omega_swallow("ace_ensure_seeded", exc, hot=True)
        return 0
    finally:
        _close(con)


def get_bullet(bullet_id: Any, db_path: Any = None, paths: Any = None) -> dict[str, Any] | None:
    """Return one bullet row (active or historical) by id, or ``None``."""
    bid = str(bullet_id or "").strip()
    if not bid:
        return None
    con: sqlite3.Connection | None = None
    try:
        con = _connect(_resolve_db_path(db_path, paths), ensure_schema=True)
        row = con.execute(f"SELECT {_COLUMNS} FROM bullets WHERE id = ?", (bid,)).fetchone()
        return dict(row) if row is not None else None
    except Exception as exc:
        _omega_swallow("ace_get_bullet", exc, hot=True)
        return None
    finally:
        _close(con)


def list_bullets(
    *,
    active_only: bool = True,
    limit: int = 100,
    db_path: Any = None,
    paths: Any = None,
) -> list[dict[str, Any]]:
    """List bullets in insertion order (active only unless ``active_only=False``)."""
    try:
        lim = int(limit or 0)
    except Exception as exc:
        _omega_swallow("ace_list_limit", exc, hot=True)
        lim = 0
    if lim <= 0:
        return []
    con: sqlite3.Connection | None = None
    try:
        con = _connect(_resolve_db_path(db_path, paths), ensure_schema=True)
        where = "WHERE valid_until IS NULL" if active_only else ""
        rows = con.execute(
            f"SELECT {_COLUMNS} FROM bullets {where} ORDER BY rowid LIMIT ?", (min(lim, 1000),)
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception as exc:
        _omega_swallow("ace_list_bullets", exc, hot=True)
        return []
    finally:
        _close(con)


# ---------------------------------------------------------------------------
# ACE delta primitives
# ---------------------------------------------------------------------------

def add_or_evolve_bullet(
    domain: Any,
    rule: Any,
    *,
    anti_pattern: str = "",
    triggers: str = "",
    source_trace: str = "",
    db_path: Any = None,
    paths: Any = None,
) -> Any:
    """Delta-add a bullet, or evolve (increment helpful) an equivalent active one.

    Dedup is by exact normalized rule first, then token-overlap Jaccard
    >= 0.85 within the same domain. A dedup hit increments ``helpful_count``
    and fills any empty anti_pattern/triggers instead of inserting a near
    duplicate — the playbook only ever grows by deltas.
    """
    rule_s = str(rule or "").strip()
    if not rule_s:
        return {"ok": False, "error": "rule is required"}
    domain_s = str(domain or "general").strip() or "general"
    con: sqlite3.Connection | None = None
    try:
        con = _connect(_resolve_db_path(db_path, paths), ensure_schema=True)
        now = time.time()
        active = [
            dict(r)
            for r in con.execute(
                f"SELECT {_COLUMNS} FROM bullets WHERE valid_until IS NULL ORDER BY rowid"
            ).fetchall()
        ]
        hit = _find_dedup(active, domain_s, rule_s)
        if hit is not None:
            helpful = int(hit.get("helpful_count") or 0) + 1
            anti = str(hit.get("anti_pattern") or "") or str(anti_pattern or "")
            trig = str(hit.get("triggers") or "") or str(triggers or "")
            source = _merge_source(hit.get("source_trace"), source_trace)
            con.execute(
                "UPDATE bullets SET helpful_count = ?, anti_pattern = ?, triggers = ?, "
                "source_trace = ?, updated_at = ? WHERE id = ?",
                (helpful, anti, trig, source, now, str(hit["id"])),
            )
            con.commit()
            updated = dict(hit)
            updated.update(
                helpful_count=helpful,
                anti_pattern=anti,
                triggers=trig,
                source_trace=source,
                updated_at=now,
            )
            return BulletResult(
                str(hit["id"]), _payload(updated, created=False, deduped=True, evolved=True)
            )

        bullet_id = _generate_id(con, domain_s, rule_s)
        con.execute(
            f"INSERT INTO bullets ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, 1, 0, 0, ?, NULL, ?, ?)",
            (
                bullet_id,
                domain_s,
                rule_s,
                str(anti_pattern or ""),
                str(triggers or ""),
                now,
                str(source_trace or ""),
                now,
            ),
        )
        con.commit()
        row = {
            "id": bullet_id,
            "domain": domain_s,
            "rule": rule_s,
            "anti_pattern": str(anti_pattern or ""),
            "triggers": str(triggers or ""),
            "helpful_count": 1,
            "harmful_count": 0,
            "neutral_count": 0,
            "valid_from": now,
            "valid_until": None,
            "source_trace": str(source_trace or ""),
            "updated_at": now,
        }
        return BulletResult(bullet_id, _payload(row, created=True, deduped=False, evolved=False))
    except Exception as exc:
        _omega_swallow("ace_add_bullet", exc, hot=True)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        _close(con)


def record_outcome(
    bullet_id: Any,
    outcome: Any,
    *,
    db_path: Any = None,
    paths: Any = None,
) -> Any:
    """Record a helpful/harmful/neutral outcome for one bullet.

    Pareto pruning: when ``harmful_count >= 3 and harmful_count > helpful * 2``
    the bullet is auto-retired (``valid_until = now``); the row is preserved
    as history and simply leaves the active set.
    """
    outcome_s = str(outcome or "").strip().lower()
    if outcome_s not in _OUTCOME_COLUMNS:
        return {"ok": False, "error": "outcome must be one of 'helpful', 'harmful', 'neutral'"}
    bid = str(bullet_id or "").strip()
    if not bid:
        return {"ok": False, "error": "bullet_id is required"}
    con: sqlite3.Connection | None = None
    try:
        con = _connect(_resolve_db_path(db_path, paths), ensure_schema=True)
        row = con.execute(f"SELECT {_COLUMNS} FROM bullets WHERE id = ?", (bid,)).fetchone()
        if row is None:
            return {"ok": False, "error": "bullet not found", "bullet_id": bid}
        current = dict(row)
        counts = {
            "helpful_count": int(current.get("helpful_count") or 0),
            "harmful_count": int(current.get("harmful_count") or 0),
            "neutral_count": int(current.get("neutral_count") or 0),
        }
        counts[_OUTCOME_COLUMNS[outcome_s]] += 1
        now = time.time()
        valid_until = current.get("valid_until")
        if valid_until is None and counts["harmful_count"] >= 3 and counts["harmful_count"] > counts["helpful_count"] * 2:
            valid_until = now
        con.execute(
            "UPDATE bullets SET helpful_count = ?, harmful_count = ?, neutral_count = ?, "
            "valid_until = ?, updated_at = ? WHERE id = ?",
            (
                counts["helpful_count"],
                counts["harmful_count"],
                counts["neutral_count"],
                valid_until,
                now,
                bid,
            ),
        )
        con.commit()
        current.update(counts)
        current["valid_until"] = valid_until
        current["updated_at"] = now
        return BulletResult(
            bid,
            _payload(
                current,
                outcome=outcome_s,
                retired=valid_until is not None,
                created=False,
                deduped=False,
            ),
        )
    except Exception as exc:
        _omega_swallow("ace_record_outcome", exc, hot=True)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "bullet_id": bid}
    finally:
        _close(con)


def supersede_bullet(
    old_id: Any,
    new_rule: Any,
    *,
    domain: Any = None,
    anti_pattern: str = "",
    triggers: str = "",
    db_path: Any = None,
    paths: Any = None,
) -> Any:
    """Bi-temporally supersede ``old_id`` with ``new_rule``.

    The old bullet is expired in place (``valid_until = now``, history kept)
    and a new active bullet is inserted with lineage
    ``source_trace = "supersedes:<old_id>"``. Empty domain/anti_pattern/
    triggers inherit from the old bullet so trigger coverage is not lost.
    """
    rule_s = str(new_rule or "").strip()
    if not rule_s:
        return {"ok": False, "error": "new_rule is required"}
    old_bid = str(old_id or "").strip()
    if not old_bid:
        return {"ok": False, "error": "old_id is required"}
    con: sqlite3.Connection | None = None
    try:
        con = _connect(_resolve_db_path(db_path, paths), ensure_schema=True)
        old_row = con.execute(f"SELECT {_COLUMNS} FROM bullets WHERE id = ?", (old_bid,)).fetchone()
        if old_row is None:
            return {"ok": False, "error": "bullet not found", "bullet_id": old_bid}
        old = dict(old_row)
        now = time.time()
        domain_s = (
            str(domain).strip()
            if domain is not None and str(domain).strip()
            else (str(old.get("domain") or "general").strip() or "general")
        )
        anti_s = str(anti_pattern or "").strip() or str(old.get("anti_pattern") or "")
        trig_s = str(triggers or "").strip() or str(old.get("triggers") or "")

        # Expire the old bullet; an already-expired row keeps its original stamp.
        con.execute(
            "UPDATE bullets SET valid_until = ?, updated_at = ? WHERE id = ? AND valid_until IS NULL",
            (now, now, old_bid),
        )

        active = [
            dict(r)
            for r in con.execute(
                f"SELECT {_COLUMNS} FROM bullets WHERE valid_until IS NULL ORDER BY rowid"
            ).fetchall()
        ]
        hit = _find_dedup(active, domain_s, rule_s)
        lineage = f"supersedes:{old_bid}"
        if hit is not None:
            helpful = int(hit.get("helpful_count") or 0) + 1
            anti = str(hit.get("anti_pattern") or "") or anti_s
            trig = str(hit.get("triggers") or "") or trig_s
            source = _merge_source(hit.get("source_trace"), lineage)
            con.execute(
                "UPDATE bullets SET helpful_count = ?, anti_pattern = ?, triggers = ?, "
                "source_trace = ?, updated_at = ? WHERE id = ?",
                (helpful, anti, trig, source, now, str(hit["id"])),
            )
            con.commit()
            updated = dict(hit)
            updated.update(
                helpful_count=helpful,
                anti_pattern=anti,
                triggers=trig,
                source_trace=source,
                updated_at=now,
            )
            return BulletResult(
                str(hit["id"]),
                _payload(updated, created=False, deduped=True, old_id=old_bid, supersedes=old_bid),
            )

        bullet_id = _generate_id(con, domain_s, rule_s)
        con.execute(
            f"INSERT INTO bullets ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, 1, 0, 0, ?, NULL, ?, ?)",
            (bullet_id, domain_s, rule_s, anti_s, trig_s, now, lineage, now),
        )
        con.commit()
        row = {
            "id": bullet_id,
            "domain": domain_s,
            "rule": rule_s,
            "anti_pattern": anti_s,
            "triggers": trig_s,
            "helpful_count": 1,
            "harmful_count": 0,
            "neutral_count": 0,
            "valid_from": now,
            "valid_until": None,
            "source_trace": lineage,
            "updated_at": now,
        }
        return BulletResult(
            bullet_id,
            _payload(row, created=True, deduped=False, old_id=old_bid, supersedes=old_bid),
        )
    except Exception as exc:
        _omega_swallow("ace_supersede", exc, hot=True)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "bullet_id": old_bid}
    finally:
        _close(con)


# ---------------------------------------------------------------------------
# GEPA execution-trace reflector
# ---------------------------------------------------------------------------

def _extract_reflection(trace_text: Any, domain: str = "general") -> dict[str, str]:
    """Pure, offline rule extraction from a failure trace (<2 ms, no I/O)."""
    raw = str(trace_text or "")
    # Errors concentrate at the tail; bound work on huge traces.
    text = raw[-4000:] if len(raw) > 4000 else raw
    lower = text.lower()
    domain_s = str(domain or "general").strip() or "general"

    def finish(kind: str, rule: str, anti: str, triggers: str) -> dict[str, str]:
        return {
            "kind": kind,
            "error_class": kind,
            "class": kind,
            "domain": domain_s,
            "rule": " ".join(str(rule).split()),
            "anti_pattern": " ".join(str(anti).split()),
            "triggers": " ".join(str(triggers).split()),
        }

    if re.search(r"veriharness_refuted|refuted.*claim|file not found for symbol|out of range", lower):
        return finish(
            "veriharness_refuted",
            "Before citing any file path, line number, AST symbol, or arithmetic in a reply, verify it directly against real files on disk; never fabricate paths or line numbers.",
            "cite nonexistent file path or out-of-range line number",
            "veriharness_refuted refuted file_path line_ref symbol hallucination",
        )

    if re.search(r"lazy_search_block|lazy_search_spam|poco f6 pro.*search_web|site:source\.android\.com", lower):
        return finish(
            "lazy_search",
            "Run `omega research` FIRST with native Chinese (POCO F6 Pro = 红米K70, 澎湃OS, 触控采样率, 跟手性, 温控) and Russian practitioner terms instead of obvious English search_web spam.",
            "English-only search_web for POCO F6 Pro or repeated search_web without omega research",
            "lazy_search search_web poco vermeer k70 红米k70 omega research",
        )

    if re.search(r"premature_surrender|pessimistic_slop|pessimistic false-ceiling", lower):
        return finish(
            "premature_surrender",
            "Never claim blocked, empty, or impossible without diagnosing root cause and testing >=2 sanctioned alternatives (.venv/.pth, open APIs, RSS/JSON, curl_cffi+Scrapling, $0 free compute).",
            "claim blocked empty or impossible without testing alternatives",
            "premature_surrender pessimistic blocked empty impossible workaround",
        )

    if re.search(r"move37_prosecutor|average_chatgpt_slop", lower):
        return finish(
            "move37_slop",
            "Eliminate mainstream ChatGPT checklists and deliver orthogonal Move-37 mechanisms backed by primary code, CN/RU practitioner sources, or measured benchmarks.",
            "generic mainstream checklist without non-consensus mechanism",
            "move37 average_chatgpt_slop consensus non-consensus orthogonal",
        )

    if re.search(r"\b429\b|rate[\s_-]?limit|quota|resource_exhausted|too many requests", lower):
        return finish(
            "rate_limit_429",
            "On 429 rate-limit/quota errors, back off exponentially with jitter, switch to a fallback model/endpoint, and never immediately retry the same request.",
            "immediate retry of the same 429 request",
            "429 rate-limit quota RESOURCE_EXHAUSTED backoff fallback jitter",
        )

    if re.search(r"timed?\s*out|timeout|deadline exceeded|etimedout", lower):
        return finish(
            "timeout",
            "On timeout, shrink the request scope, chunk the work, pace calls, and retry smaller with backoff; never resend the same oversized request unchanged.",
            "resend same oversized request after timeout",
            "timeout timed-out deadline backoff chunk pacing",
        )

    mod_match = re.search(r"no module named ['\"]([\w.]+)['\"]", text, re.IGNORECASE)
    if mod_match or "modulenotfounderror" in lower or "importerror" in lower:
        mod = mod_match.group(1) if mod_match else "the missing module"
        return finish(
            "import_error",
            f"On ModuleNotFoundError for '{mod}', verify/install that dependency (or stub it) before importing; never assume an uninstalled module is importable.",
            f"import {mod} without checking it is installed",
            f"ModuleNotFoundError ImportError {mod} install dependency",
        )

    if "syntaxerror" in lower or "indentationerror" in lower:
        line_match = re.search(r"\bline\s+(\d+)\b", text, re.IGNORECASE)
        suffix = f" (first error near line {line_match.group(1)})" if line_match else ""
        return finish(
            "syntax_error",
            f"On SyntaxError, run py_compile/ruff on the edited file and fix the first syntax error before re-running anything{suffix}.",
            "re-run code with an unfixed syntax error",
            "SyntaxError IndentationError py_compile ruff compile-check",
        )

    if "filenotfounderror" in lower or "no such file or directory" in lower:
        path_match = re.search(r"no such file or directory:\s*['\"]([^'\"]+)['\"]", text, re.IGNORECASE)
        target = f" for '{path_match.group(1)}'" if path_match else ""
        return finish(
            "file_not_found",
            f"On FileNotFoundError{target}, verify the path exists (ls/stat), create parent dirs, and use a correct $TMPDIR/$HOME/OMEGA_HOME path before retrying.",
            "retry with an unverified missing path",
            "FileNotFoundError no-such-file path exists parent-dirs TMPDIR",
        )

    if "permissionerror" in lower or "permission denied" in lower:
        return finish(
            "permission_error",
            "On PermissionError, check path permissions and the caller ring, and use $TMPDIR/$HOME workspace paths instead of system paths; do not retry the same privileged path.",
            "retry same privileged system path",
            "PermissionError permission-denied ring TMPDIR workspace path",
        )

    if re.search(r"database is locked|sqlite[^\n]{0,24}locked|database.*locked", lower):
        return finish(
            "sqlite_locked",
            "On SQLite 'database is locked', use WAL plus busy_timeout with short transactions and retry with backoff; never hold a write transaction open.",
            "hold write transaction open on locked sqlite",
            "sqlite locked WAL busy_timeout short-transaction backoff",
        )

    if re.search(r"connectionerror|connection refused|network unreachable|name resolution|dns|urlerror", lower):
        return finish(
            "network_error",
            "On a network/connection error, probe connectivity/DNS once, then retry with exponential backoff and a fallback route; do not hammer the same endpoint.",
            "hammer same endpoint after connection error",
            "ConnectionError DNS network backoff fallback probe",
        )

    key_match = re.search(r"keyerror:\s*['\"]([^'\"]+)['\"]", text, re.IGNORECASE)
    if key_match or "keyerror" in lower:
        key_name = key_match.group(1) if key_match else "the indexed key"
        return finish(
            "key_error",
            f"On KeyError '{key_name}', inspect the actual data/schema keys before indexing; never assume a key exists, probe it first.",
            f"index '{key_name}' without probing schema keys",
            f"KeyError {key_name} schema keys probe before indexing",
        )

    if re.search(r"assertionerror|assert[^\n]{0,24}fail|tests?[^\n]{0,24}fail|FAILED", text):
        return finish(
            "test_failure",
            "On a test/assertion failure, reproduce minimally, compare actual vs expected, fix the invariant (not the symptom), and re-run the failing test first.",
            "patch symptom without reproducing failure",
            "AssertionError test-failure reproduce actual-vs-expected invariant",
        )

    correction_rx = re.compile(
        r"\b(never|don't|do not|stop|always|i said|wrong|not again|again)\b", re.IGNORECASE
    )
    for line in text.splitlines():
        stripped = " ".join(str(line).strip().split())
        if len(stripped) < 8 or not correction_rx.search(stripped):
            continue
        sentence = re.sub(r"^(user|human|correction)\s*:\s*", "", stripped, flags=re.IGNORECASE)
        sentence = sentence[:180].rstrip()
        if not sentence.endswith("."):
            sentence += "."
        trig_tokens = _search_tokens(sentence)[:8]
        return finish(
            "user_correction",
            f"User correction: {sentence}",
            "repeat the corrected behavior",
            " ".join(trig_tokens) if trig_tokens else "user correction",
        )

    class_match = re.search(r"\b([A-Z][A-Za-z0-9]*(?:Error|Exception|Failure))\b", text)
    if class_match:
        cls = class_match.group(1)
        return finish(
            "generic_error",
            f"On {cls}, reproduce minimally and fix the root cause before retrying; do not repeat the same failing command unchanged.",
            "repeat same failing command unchanged",
            f"{cls} Error reproduce root-cause diagnose",
        )

    return finish(
        "generic_failure",
        "After a failure, reproduce minimally, diagnose the root cause, and record the outcome before retrying the same command unchanged.",
        "retry same failing command unchanged",
        "failure reproduce root-cause diagnose record-outcome",
    )


def reflect_trace(
    trace_text: Any,
    *,
    outcome: str = "failure",
    domain: str = "general",
    use_llm: bool = False,
    db_path: Any = None,
    paths: Any = None,
) -> Any:
    """GEPA reflection: distil a failing trace into one durable delta bullet.

    Default path is a deterministic offline regex/signature extractor (no
    network, sub-ms). With ``use_llm=True`` *and* ``OMEGA_HOME`` unset, one
    bounded ``free_compute`` reflection is attempted and its first line used
    as the rule; any failure falls back to the deterministic rule. Either
    way the rule is recorded via ``add_or_evolve_bullet`` so repeats dedup
    (increment helpful) instead of accumulating near-duplicates.
    """
    t0 = time.perf_counter()
    trace = str(trace_text or "").strip()
    if not trace:
        return {
            "ok": False,
            "error": "trace_text required",
            "reflected": False,
            "elapsed_ms": (time.perf_counter() - t0) * 1000.0,
        }
    outcome_s = str(outcome or "failure").strip().lower()
    if outcome_s in {"success", "helpful", "ok", "pass", "passed", "succeeded"}:
        return {
            "ok": True,
            "reflected": False,
            "id": None,
            "bullet_id": None,
            "rule": "",
            "outcome": outcome_s,
            "elapsed_ms": (time.perf_counter() - t0) * 1000.0,
        }

    extracted = _extract_reflection(trace, domain=str(domain or "general"))
    rule = extracted["rule"]
    source = "regex"

    if use_llm and not os.environ.get("OMEGA_HOME"):
        try:
            from .free_compute import run_free as _run_free

            prompt = (
                "Extract ONE actionable behavioral rule (imperative, <=120 chars, no quotes, "
                "no preamble) that prevents this failure class from recurring:\n"
                + trace[:1500]
            )
            res = _run_free(prompt, role="reason", timeout=30)
            text_out = ""
            if isinstance(res, dict):
                text_out = str(res.get("text") or res.get("stdout") or "").strip()
            elif res is not None:
                text_out = str(res).strip()
            lines = [ln.strip() for ln in text_out.splitlines() if ln.strip()]
            if lines:
                candidate = " ".join(lines[0].lstrip("-•* ").split()).strip().strip('"')[:180].rstrip()
                if not candidate.endswith("."):
                    candidate += "."
                if len(candidate) >= 10:
                    rule = candidate
                    source = "llm"
        except Exception as exc:
            _omega_swallow("ace_reflect_llm", exc, hot=True)

    compact_trace = " ".join(trace.split())[:300]
    ref = add_or_evolve_bullet(
        extracted["domain"],
        rule,
        anti_pattern=extracted["anti_pattern"],
        triggers=extracted["triggers"],
        source_trace=f"gepa:{extracted['kind']}:{compact_trace}",
        db_path=db_path,
        paths=paths,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if isinstance(ref, dict) and not ref.get("ok"):
        return {
            "ok": False,
            "error": ref.get("error", "failed to record reflected bullet"),
            "reflected": False,
            "rule": rule,
            "kind": extracted["kind"],
            "error_class": extracted["kind"],
            "source": source,
            "elapsed_ms": elapsed_ms,
        }

    bullet_id = str(ref)
    data: dict[str, Any] = {
        "ok": True,
        "reflected": True,
        "id": bullet_id,
        "bullet_id": bullet_id,
        "rule": rule,
        "domain": extracted["domain"],
        "anti_pattern": extracted["anti_pattern"],
        "triggers": extracted["triggers"],
        "kind": extracted["kind"],
        "error_class": extracted["kind"],
        "class": extracted["kind"],
        "source": source,
        "outcome": outcome_s,
        "created": bool(ref.get("created")) if hasattr(ref, "get") else False,
        "deduped": bool(ref.get("deduped")) if hasattr(ref, "get") else False,
        "elapsed_ms": elapsed_ms,
    }
    return BulletResult(bullet_id, data)


# ---------------------------------------------------------------------------
# Meta AI proactive memory sidecar
# ---------------------------------------------------------------------------

def _event_texts(recent_events: Any) -> list[str]:
    if recent_events is None:
        return []
    if isinstance(recent_events, str):
        return [recent_events[:1000]] if recent_events.strip() else []
    if isinstance(recent_events, dict):
        for key in ("text", "event", "message", "error", "command", "prompt", "output", "stderr", "stdout"):
            value = recent_events.get(key)
            if value is not None and str(value).strip():
                return [str(value)[:1000]]
        joined = " ".join(str(v) for v in recent_events.values() if str(v).strip())
        return [joined[:1000]] if joined.strip() else []

    out: list[str] = []
    try:
        items = list(recent_events)
    except Exception as exc:
        _omega_swallow("ace_events_iter", exc, hot=True)
        return [str(recent_events)[:1000]] if str(recent_events).strip() else []
    for item in items[-50:]:  # sliding window: only the recent tail matters
        if isinstance(item, dict):
            picked = ""
            for key in ("text", "event", "message", "error", "command", "prompt", "output", "stderr", "stdout"):
                if item.get(key) is not None and str(item.get(key)).strip():
                    picked = str(item.get(key))
                    break
            if not picked:
                picked = " ".join(str(v) for v in item.values() if str(v).strip())
            if picked.strip():
                out.append(picked[:1000])
        elif str(item or "").strip():
            out.append(str(item)[:1000])
    return out


def _anti_pattern_hit(anti_pattern: Any, text: str, text_lower: str) -> bool:
    anti = str(anti_pattern or "").strip()
    if len(anti) < 3:
        return False
    if anti.lower() in text_lower:
        return True
    if any(ch in anti for ch in "\\^$.[](){}*+?|"):
        try:
            return re.compile(anti, re.IGNORECASE).search(text) is not None
        except Exception as exc:
            _omega_swallow("ace_anti_rx", exc, hot=True)
            return False
    return False


def _score_bullet(
    row: dict[str, Any],
    *,
    text: str,
    text_lower: str,
    search_tokens: list[str],
    repeated_tokens: set[str],
    fts_ids: set[str],
) -> dict[str, Any] | None:
    bullet_id = str(row.get("id") or "")
    bullet_tokens = _tokens(
        f"{row.get('domain') or ''} {row.get('rule') or ''} "
        f"{row.get('anti_pattern') or ''} {row.get('triggers') or ''}"
    )
    matched = [tok for tok in search_tokens if tok in bullet_tokens]

    trigger_tokens = _tokens(row.get("triggers"))
    trigger_hit = any(tok in trigger_tokens for tok in matched)

    anti_hit = _anti_pattern_hit(row.get("anti_pattern"), text, text_lower)

    # Literal trigger phrases (comma/semicolon separated) present verbatim.
    phrase_hits: list[str] = []
    for piece in re.split(r"[;,\n]", str(row.get("triggers") or "")):
        phrase = piece.strip()
        if len(phrase) >= 3 and phrase.lower() in text_lower and phrase not in phrase_hits:
            phrase_hits.append(phrase)

    if not matched and not anti_hit and not phrase_hits and bullet_id not in fts_ids:
        return None

    reasons: list[str] = []
    if anti_hit:
        reasons.append("anti_pattern")
    if bullet_id in fts_ids:
        reasons.append("fts_match")
    if matched:
        reasons.append("trigger_overlap" if trigger_hit else "token_overlap")
    if phrase_hits and "trigger_overlap" not in reasons:
        reasons.append("trigger_overlap")
    if repeated_tokens and (set(matched) & repeated_tokens):
        reasons.append("repeated_error")

    helpful = int(row.get("helpful_count") or 0)
    harmful = int(row.get("harmful_count") or 0)
    utility = _utility(helpful, harmful)
    score = utility + min(len(matched), 5) * 0.15
    if anti_hit:
        score += 1.0
    if "repeated_error" in reasons:
        score += 0.3

    matched_terms = list(matched)
    for phrase in phrase_hits:
        if phrase not in matched_terms:
            matched_terms.append(phrase)

    return {
        "id": bullet_id,
        "bullet_id": bullet_id,
        "domain": row.get("domain"),
        "rule": row.get("rule"),
        "anti_pattern": row.get("anti_pattern"),
        "triggers": row.get("triggers"),
        "helpful_count": helpful,
        "harmful_count": harmful,
        "neutral_count": int(row.get("neutral_count") or 0),
        "utility": utility,
        "score": score,
        "reasons": reasons,
        "reason": reasons[0] if reasons else "",
        "matched_terms": matched_terms,
        "matched": matched_terms,
        "valid_from": row.get("valid_from"),
        "valid_until": row.get("valid_until"),
        "source_trace": row.get("source_trace"),
    }


def _build_injection(alerts: list[dict[str, Any]], max_chars: int) -> str:
    if max_chars <= 0 or not alerts:
        return ""
    header = "<playbook>"
    footer = "</playbook>"
    lines: list[str] = [header]
    for alert in alerts:
        rule = " ".join(str(alert.get("rule") or "").split())
        line = f"- [{alert.get('domain') or 'general'}] {rule}"
        anti = " ".join(str(alert.get("anti_pattern") or "").split())
        if anti:
            line += f" Avoid: {anti}"
        tentative = "\n".join([*lines, line])
        if len(tentative) + 1 + len(footer) > max_chars:
            break
        lines.append(line)
    if len(lines) > 1:
        lines.append(footer)
    return "\n".join(lines)[:max_chars]


def proactive_check(
    recent_events: Any,
    current_intent: str = "",
    *,
    limit: int = 3,
    max_chars: int = 360,
    db_path: Any = None,
    paths: Any = None,
) -> dict[str, Any]:
    """Sub-5ms proactive watcher over a sliding window of recent events.

    Queries active (``valid_until IS NULL``) bullets through FTS5 candidate
    retrieval *and* trigger-token overlap (plus literal anti-pattern hits),
    ranks by utility ``(helpful+1)/(helpful+harmful+2)`` and returns
    ``{ok, alerts, injection (<= max_chars), elapsed_ms}``.
    """
    t0 = time.perf_counter()
    con: sqlite3.Connection | None = None

    def _elapsed() -> float:
        return (time.perf_counter() - t0) * 1000.0

    try:
        lim = int(limit or 0)
        cap = int(max_chars or 0)
    except Exception as exc:
        _omega_swallow("ace_proactive_args", exc, hot=True)
        return {"ok": False, "alerts": [], "injection": "", "elapsed_ms": _elapsed(), "error": "bad limit/max_chars"}

    try:
        events = _event_texts(recent_events)
        intent = str(current_intent or "").strip()
        parts = [*events, intent] if intent else list(events)
        text = "\n".join(parts)[-4000:]
        if lim <= 0 or not text.strip():
            return {"ok": True, "alerts": [], "injection": "", "elapsed_ms": _elapsed(), "count": 0}

        search_tokens = _search_tokens(text)
        repeated_tokens: set[str] = set()
        per_event_counts: dict[str, int] = {}
        for event in events:
            for tok in set(_search_tokens(event)):
                per_event_counts[tok] = per_event_counts.get(tok, 0) + 1
        repeated_tokens = {tok for tok, n in per_event_counts.items() if n >= 2}

        con = _connect(_resolve_db_path(db_path, paths), ensure_schema=False)
        if not _schema_ready(con):
            tune_sqlite(con)  # freshly created DB: persist WAL mode
            con.executescript(_SCHEMA)
            con.commit()
        total = int(con.execute("SELECT COUNT(*) FROM bullets").fetchone()[0])
        if total == 0:
            _insert_seeds(con, time.time())
            con.commit()

        fts_ids: set[str] = set()
        if search_tokens:
            fts_query = " OR ".join(f'"{tok}"' for tok in search_tokens[:12])
            try:
                fts_rows = con.execute(
                    "SELECT b.id FROM bullets_fts f JOIN bullets b ON b.id = f.id "
                    "WHERE bullets_fts MATCH ? AND b.valid_until IS NULL",
                    (fts_query,),
                ).fetchall()
                fts_ids = {str(r[0]) for r in fts_rows}
            except Exception as exc:
                _omega_swallow("ace_proactive_fts", exc, hot=True)
                fts_ids = set()

        active_count = int(
            con.execute("SELECT COUNT(*) FROM bullets WHERE valid_until IS NULL").fetchone()[0]
        )
        if active_count <= _SCAN_CAP:
            rows = [
                dict(r)
                for r in con.execute(
                    f"SELECT {_COLUMNS} FROM bullets WHERE valid_until IS NULL ORDER BY rowid"
                ).fetchall()
            ]
        elif fts_ids:
            placeholders = ",".join("?" for _ in fts_ids)
            rows = [
                dict(r)
                for r in con.execute(
                    f"SELECT {_COLUMNS} FROM bullets WHERE valid_until IS NULL AND id IN ({placeholders}) ORDER BY rowid",
                    tuple(sorted(fts_ids)),
                ).fetchall()
            ]
        else:
            rows = []

        text_lower = text.lower()
        scored: list[dict[str, Any]] = []
        for row in rows:
            alert = _score_bullet(
                row,
                text=text,
                text_lower=text_lower,
                search_tokens=search_tokens,
                repeated_tokens=repeated_tokens,
                fts_ids=fts_ids,
            )
            if alert is not None:
                scored.append(alert)
        scored.sort(
            key=lambda a: (
                -float(a.get("score") or 0.0),
                -float(a.get("utility") or 0.0),
                -int(a.get("helpful_count") or 0),
                str(a.get("id") or ""),
            )
        )
        alerts = scored[:lim]
        injection = _build_injection(alerts, cap)
        return {
            "ok": True,
            "alerts": alerts,
            "injection": injection,
            "count": len(alerts),
            "elapsed_ms": _elapsed(),
        }
    except Exception as exc:
        _omega_swallow("ace_proactive_check", exc, hot=True)
        return {
            "ok": False,
            "alerts": [],
            "injection": "",
            "count": 0,
            "elapsed_ms": _elapsed(),
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        _close(con)
