"""OMEGA APEX v12.0 — Personal Palantir (Unified Causal Graph + Contradiction & Blind-Spot Engine).

Links ALL 5 local knowledge silos into one fast hybrid FTS5 + char-trigram semantic causal graph:
  1. omega_vault.db (memories + past_fixes + chats_fts)
  2. evolution.db (MemoHarness episodic_bank traps & wins)
  3. self_model.db (known failure patterns)
  4. /sdcard/Documents/OmegaVault/ (Obsidian notes)
  5. Hard-won device/system KNOWN_WALLS (never re-probe proven dead ends!)

Capabilities:
- `sync_palantir()`: incrementally builds/updates ~/.antigem/memory/palantir.db (<500ms).
- `palantir_check(proposal)`: active contradiction & trap radar (<15ms) — surfaces:
  (a) CONTRADICTIONS / PAST TRAPS / VETOES that conflict with your proposal
  (b) SUPPORTING EVIDENCE & PAST FIXES already verified on this machine
  (c) BLIND SPOTS (missing falsifier, unverified assumption, or known OS wall).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import OmegaPaths, ensure_dirs, get_paths, safe_fts_query
from .episodes import semantic_rerank
from .errors import swallow as _omega_swallow

KNOWN_HARD_WALLS: tuple[dict[str, str], ...] = (
    {
        "key": "wall/miui_perf_mode_veto",
        "kind": "veto",
        "title": "MIUI Performance Mode / Blue Battery Pill Vetoed",
        "body": "User explicitly vetoed speed_mode / POWER_PERFORMANCE_MODE_OPEN (consensus blue pill). Prefer surgical per-game paths (PerfShielder / PowerKeeper mPrivGames).",
        "source": "memory://bootguard-snapshot-before-tweaks",
    },
    {
        "key": "wall/perfd_shell_reject",
        "kind": "trap",
        "title": "libqti-perfd perf_lock_acq rejects shell uid 2000",
        "body": "Direct perf_lock_acq via libqti-perfd-client.so dlopens in shell but returns -1 on all variants due to SELinux HAL rejection.",
        "source": "memory://known-walls",
    },
    {
        "key": "wall/uid2000_bootloop_vectors",
        "kind": "veto",
        "title": "Bootloop vectors: pm uninstall/disable & blind device_config writes",
        "body": "Never run pm uninstall/disable or arbitrary device_config writes; always snapshot persist props, settings, and disabled packages to OmegaVault/bootguard first.",
        "source": "memory://no-risky-uid2000-tweaks",
    },
    {
        "key": "wall/gemini_cli_oauth_retired",
        "kind": "trap",
        "title": "Gemini CLI OAuth unsupported for individual Google accounts",
        "body": "Individual Google OAuth on Gemini CLI is deprecated by Google; use direct GEMINI_API_KEY REST in omega_core/critic.py or agy.",
        "source": "code://omega_core/critic.py",
    },
    {
        "key": "wall/uv_android_resolv",
        "kind": "trap",
        "title": "Static musl uv hardcodes /etc/resolv.conf on Android Termux",
        "body": "uv fails DNS on Android without system certs/resolv; use .venv/bin/python3 -m pip --only-binary :all: for network package installs.",
        "source": "memory://anti-laziness",
    },
    {
        "key": "wall/android_paths",
        "kind": "veto",
        "title": "Android Termux path & shell invariants",
        "body": "Never use /tmp, /usr, /etc, or /bin/sh on Android Termux; always use $TMPDIR, $HOME, /sdcard, and bash.",
        "source": "rules://GEMINI.md",
    },
)


def _db_path(paths: OmegaPaths) -> str:
    ensure_dirs(paths)
    return os.path.join(os.path.dirname(paths.vault_db), "palantir.db")


def _connect(paths: OmegaPaths) -> sqlite3.Connection:
    con = sqlite3.connect(_db_path(paths), timeout=10.0)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=10000")
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS nodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            source TEXT NOT NULL,
            content_sha TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
            key, kind, title, body, content='nodes', content_rowid='id', tokenize='unicode61'
        );
        CREATE TRIGGER IF NOT EXISTS nodes_ai AFTER INSERT ON nodes BEGIN
            INSERT INTO nodes_fts(rowid, key, kind, title, body) VALUES (new.id, new.key, new.kind, new.title, new.body);
        END;
        CREATE TRIGGER IF NOT EXISTS nodes_ad AFTER DELETE ON nodes BEGIN
            INSERT INTO nodes_fts(nodes_fts, rowid, key, kind, title, body) VALUES ('delete', old.id, old.key, old.kind, old.title, old.body);
        END;
        CREATE TRIGGER IF NOT EXISTS nodes_au AFTER UPDATE ON nodes BEGIN
            INSERT INTO nodes_fts(nodes_fts, rowid, key, kind, title, body) VALUES ('delete', old.id, old.key, old.kind, old.title, old.body);
            INSERT INTO nodes_fts(rowid, key, kind, title, body) VALUES (new.id, new.key, new.kind, new.title, new.body);
        END;
        CREATE TABLE IF NOT EXISTS edges (
            src_key TEXT NOT NULL,
            rel TEXT NOT NULL,
            dst_key TEXT NOT NULL,
            weight REAL NOT NULL DEFAULT 1.0,
            PRIMARY KEY (src_key, rel, dst_key)
        );
        """
    )
    return con


def _upsert(con: sqlite3.Connection, key: str, kind: str, title: str, body: str, source: str, now: int) -> bool:
    sha = hashlib.sha256(f"{kind}|{title}|{body}".encode("utf-8", errors="ignore")).hexdigest()[:24]
    row = con.execute("SELECT content_sha FROM nodes WHERE key = ?", (key,)).fetchone()
    if row and row["content_sha"] == sha:
        return False
    con.execute(
        """
        INSERT INTO nodes (key, kind, title, body, source, content_sha, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            kind=excluded.kind, title=excluded.title, body=excluded.body,
            source=excluded.source, content_sha=excluded.content_sha, updated_at=excluded.updated_at
        """,
        (key, kind, title[:220], body[:2000], source[:200], sha, now),
    )
    return True


def sync_palantir(*, include_obsidian: bool = True, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Sync all 5 local knowledge silos into palantir.db causal graph."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    con = _connect(p)
    now = int(time.time())
    counts = {"walls": 0, "memories": 0, "past_fixes": 0, "episodes": 0, "self_model": 0, "obsidian": 0, "edges": 0}
    try:
        # 1. Hard walls / vetoes
        for w in KNOWN_HARD_WALLS:
            if _upsert(con, w["key"], w["kind"], w["title"], w["body"], w["source"], now):
                counts["walls"] += 1

        # 2. omega_vault.db (memories + past_fixes + memory_edges)
        if os.path.isfile(p.vault_db):
            try:
                vc = sqlite3.connect(f"file:{p.vault_db}?mode=ro", uri=True, timeout=8.0)
                vc.row_factory = sqlite3.Row
                for r in vc.execute("SELECT key, tags, text, status, origin_uri FROM memories WHERE status='active' LIMIT 400").fetchall():
                    kind = "veto" if any(k in (r["key"] + " " + r["text"]).lower() for k in ("never ", "veto", "forbidden", "no_risky")) else "fact"
                    if _upsert(con, f"mem/{r['key']}", kind, f"{r['key']} ({r['tags']})", r["text"], r["origin_uri"] or "omega_vault.db", now):
                        counts["memories"] += 1
                try:
                    for r in vc.execute("SELECT id, symptom, root_cause, verified_fix, provenance_uri FROM past_fixes ORDER BY id DESC LIMIT 200").fetchall():
                        body = f"Symptom: {r['symptom']} | Root cause: {r['root_cause']} | Verified fix: {r['verified_fix']}"
                        if _upsert(con, f"fix/{r['id']}", "fix", r["symptom"], body, r["provenance_uri"] or "past_fixes", now):
                            counts["past_fixes"] += 1
                except sqlite3.OperationalError:
                    pass
                try:
                    for r in vc.execute("SELECT src_key, rel, dst_key, weight FROM memory_edges LIMIT 500").fetchall():
                        con.execute(
                            "INSERT OR REPLACE INTO edges(src_key, rel, dst_key, weight) VALUES (?,?,?,?)",
                            (f"mem/{r['src_key']}", r["rel"], f"mem/{r['dst_key']}", float(r["weight"] or 1.0)),
                        )
                        counts["edges"] += 1
                except sqlite3.OperationalError:
                    pass
                vc.close()
            except Exception as _exc:
                _omega_swallow("palantir_vault", _exc)

        # 3. evolution.db (episodic_bank traps & wins)
        if os.path.isfile(p.evolution_db):
            try:
                ec = sqlite3.connect(f"file:{p.evolution_db}?mode=ro", uri=True, timeout=8.0)
                ec.row_factory = sqlite3.Row
                for r in ec.execute("SELECT ep_id, domain, goal, strategy, outcome, lesson FROM episodic_bank ORDER BY ts DESC LIMIT 250").fetchall():
                    kind = "trap" if str(r["outcome"]).lower() in ("trap", "fail", "loss", "revise") else "win"
                    body = f"[{r['domain']}] {r['goal']} | {r['strategy']} | Lesson: {r['lesson']}"
                    if _upsert(con, f"ep/{r['ep_id']}", kind, f"{r['domain']}: {r['goal']}", body, "evolution.db", now):
                        counts["episodes"] += 1
                ec.close()
            except Exception as _exc:
                _omega_swallow("palantir_evo", _exc)

        # 4. self_model.db (known failure patterns)
        smdb = os.path.join(os.path.dirname(p.vault_db), "self_model.db")
        if os.path.isfile(smdb):
            try:
                sc = sqlite3.connect(f"file:{smdb}?mode=ro", uri=True, timeout=8.0)
                sc.row_factory = sqlite3.Row
                for r in sc.execute("SELECT id, error_type, pattern, context, count FROM self_model_errors LIMIT 100").fetchall():
                    if _upsert(con, f"sm/{r['id']}", "trap", f"[{r['error_type']}] {r['pattern']}", f"{r['pattern']} ({r['context']}, seen {r['count']}x)", "self_model.db", now):
                        counts["self_model"] += 1
                sc.close()
            except Exception as _exc:
                _omega_swallow("palantir_sm", _exc)

        # 5. Obsidian vault notes (/sdcard/Documents/OmegaVault)
        obs_dir = "/sdcard/Documents/OmegaVault"
        if include_obsidian and os.path.isdir(obs_dir):
            link_rx = re.compile(r"\[\[([^\]|]+)")
            for root, _, fns in os.walk(obs_dir):
                if ".obsidian" in root:
                    continue
                for fn in fns:
                    if not fn.endswith(".md"):
                        continue
                    fp = os.path.join(root, fn)
                    rel = os.path.relpath(fp, obs_dir)
                    stem = os.path.splitext(fn)[0]
                    try:
                        txt = Path(fp).read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        continue
                    if _upsert(con, f"obs/{stem}", "note", stem, txt[:1600], f"obsidian://{rel}", now):
                        counts["obsidian"] += 1
                    for tgt in link_rx.findall(txt)[:15]:
                        con.execute(
                            "INSERT OR IGNORE INTO edges(src_key, rel, dst_key, weight) VALUES (?,?,?,1.0)",
                            (f"obs/{stem}", "links_to", f"obs/{tgt.strip()}"),
                        )
                        counts["edges"] += 1

        con.commit()
        total_nodes = con.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        total_edges = con.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
    finally:
        con.close()

    return {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "total_nodes": total_nodes,
        "total_edges": total_edges,
        "updated": counts,
    }


def palantir_check(proposal: str, *, limit: int = 6, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Active contradiction, veto, trap, and blind-spot check against your entire unified knowledge graph."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    q = (proposal or "").strip()
    if not q:
        return {"ok": False, "error": "empty_proposal"}

    if not os.path.isfile(_db_path(p)):
        sync_palantir(paths=p)

    con = _connect(p)
    try:
        fts_q = safe_fts_query(q, mode="OR", max_terms=10)
        raw_hits: list[dict[str, Any]] = []
        if fts_q:
            try:
                rows = con.execute(
                    """
                    SELECT n.key, n.kind, n.title, n.body, n.source
                    FROM nodes_fts f JOIN nodes n ON n.id = f.rowid
                    WHERE nodes_fts MATCH ?
                    ORDER BY bm25(nodes_fts) LIMIT 40
                    """,
                    (fts_q,),
                ).fetchall()
                raw_hits = [dict(r) for r in rows]
            except sqlite3.OperationalError:
                raw_hits = []

        # Always include all veto/wall nodes in semantic rerank so hard vetoes NEVER slip past FTS!
        wall_rows = [dict(r) for r in con.execute("SELECT key, kind, title, body, source FROM nodes WHERE kind IN ('veto', 'trap') LIMIT 60").fetchall()]
        seen_k = {h["key"] for h in raw_hits}
        for wr in wall_rows:
            if wr["key"] not in seen_k:
                raw_hits.append(wr)
                seen_k.add(wr["key"])

        reranked = semantic_rerank(q, raw_hits, text_key="body", top_k=24)

        contradictions: list[dict[str, Any]] = []
        supporting: list[dict[str, Any]] = []
        q_low = q.lower()
        for item in reranked:
            sim = float(item.get("semantic_sim") or 0.0)
            kind = item["kind"]
            # Boost direct lexical hits on vetoes/traps
            kw_hit = any(w in (item["title"] + " " + item["body"]).lower() for w in re.findall(r"[a-z0-9_]{4,}", q_low)[:10])
            if kind in ("veto", "trap") and (sim >= 0.14 or (kw_hit and sim >= 0.08)):
                contradictions.append({
                    "key": item["key"],
                    "kind": kind.upper(),
                    "title": item["title"],
                    "detail": item["body"][:240],
                    "source": item["source"],
                    "sim": sim,
                })
            elif kind in ("fix", "fact", "win", "note") and sim >= 0.12:
                supporting.append({
                    "key": item["key"],
                    "kind": kind,
                    "title": item["title"],
                    "detail": item["body"][:200],
                    "source": item["source"],
                    "sim": sim,
                })

        # 1-hop graph expansion on top hit keys
        graph_neighbors: list[dict[str, str]] = []
        top_keys = [x["key"] for x in (contradictions[:3] + supporting[:3])]
        if top_keys:
            ph = ",".join("?" for _ in top_keys)
            erows = con.execute(
                f"SELECT src_key, rel, dst_key FROM edges WHERE src_key IN ({ph}) OR dst_key IN ({ph}) LIMIT 10",
                [*top_keys, *top_keys],
            ).fetchall()
            graph_neighbors = [dict(r) for r in erows]

        # Structural blind-spot flags
        blind_spots: list[str] = []
        if any(k in q_low for k in ("real money", "live trade", "deploy bot", "fund wallet")):
            blind_spots.append("Live capital risk: verify positive walk-forward OOS EV via `omega quant-lab run` before risking $1.")
        if any(k in q_low for k in ("su ", "adb ", "rish ", "axsh ", "device_config", "setprop", "settings put")):
            blind_spots.append("Device mutation: verify BootGuard snapshot exists in /sdcard/Documents/OmegaVault/bootguard/ before writing.")
        if not contradictions and not supporting:
            blind_spots.append("Cold domain: no prior graph evidence yet — run `omega expert '<topic>' --acquire` before committing.")

        risk_level = "HIGH_CONTRADICTION" if any(c["kind"] == "VETO" for c in contradictions) else ("WARN_PRIOR_TRAPS" if contradictions else "CLEAR")
        return {
            "ok": True,
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "proposal": q[:200],
            "risk_level": risk_level,
            "contradictions_and_traps": contradictions[:limit],
            "supporting_evidence": supporting[:limit],
            "graph_links": graph_neighbors,
            "blind_spots": blind_spots,
        }
    finally:
        con.close()
