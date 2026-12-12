"""OMEGA APEX v12.5 — Personal Palantir (6-Silo Causal Knowledge, Contradiction & Briefing Engine).

Unifies ALL 6 local knowledge silos into one fast FTS5 + semantic + multi-hop causal graph:
  1. Hard-won device/system KNOWN_HARD_WALLS (never re-probe proven dead ends!)
  2. omega_vault.db (memories + past_fixes + memory_edges)
  3. evolution.db (MemoHarness episodic_bank traps & wins)
  4. self_model.db (recurring failure patterns)
  5. /sdcard/Documents/OmegaVault/ (Obsidian notes + wikilinks)
  6. Voice transcripts (`voice_transcripts.json`) + Cloud-synced reports + top authority `omega_corpus.db`!

Capabilities:
- `sync_palantir()`: syncs all 6 silos + synthesizes typed causal edges (`fixes`, `contradicts`,
  `directs`, `relates_to`) across shared domain entities.
- `palantir_check(proposal)`: active contradiction, veto, trap, blind-spot, and **2-hop recursive
  CTE causal chain tracer** (<20ms)!
- `palantir_brief(topic)`: cross-silo executive intelligence dossier pulling every veto, trap,
  verified fix, voice directive, Obsidian note, and causal chain for any topic.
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
    {
        "key": "wall/whisper_mcpu_native_sigill",
        "kind": "trap",
        "title": "whisper.cpp -mcpu=native causes SIGILL on Snapdragon 8 Gen 2 big.LITTLE",
        "body": "Compiling whisper.cpp with -mcpu=native emits core-specific instructions that SIGILL on POCO F6 Pro; compile with -march=armv8.2-a+fp16+dotprod instead.",
        "source": "verified://whisper-cli-build",
    },
)

CAUSAL_ENTITIES: tuple[str, ...] = (
    "sqlite", "perfd", "miui", "vermeer", "whisper", "compact", "kv_cache",
    "polymarket", "meme_paper", "bounty", "darwin", "biomech", "frame_watch",
    "omegactld", "critic", "bootguard", "opencode", "shizuku", "axmanager",
    "armwrestling", "palantir", "hive", "cloud_army",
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
        CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_key);
        CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_key);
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
        (key, kind, title[:220], body[:2200], source[:200], sha, now),
    )
    return True


def _synthesize_causal_edges(con: sqlite3.Connection) -> int:
    """Build typed causal edges (fixes, contradicts, directs, shares_domain) across silos."""
    rows = con.execute("SELECT key, kind, title, body FROM nodes LIMIT 900").fetchall()
    by_ent: dict[str, list[dict[str, str]]] = {}
    for r in rows:
        blob = (r["key"] + " " + r["title"] + " " + r["body"][:600]).lower()
        for ent in CAUSAL_ENTITIES:
            if ent in blob:
                by_ent.setdefault(ent, []).append({"key": r["key"], "kind": r["kind"]})

    added = 0
    for ent, members in by_ent.items():
        if len(members) < 2:
            continue
        vetoes = [m["key"] for m in members if m["kind"] == "veto"][:6]
        traps = [m["key"] for m in members if m["kind"] == "trap"][:8]
        fixes = [m["key"] for m in members if m["kind"] == "fix"][:8]
        voices = [m["key"] for m in members if m["kind"] == "voice"][:6]
        facts = [m["key"] for m in members if m["kind"] in ("fact", "note", "cloud", "corpus")][:8]

        for fk in fixes:
            for tk in traps[:4]:
                if fk != tk:
                    con.execute("INSERT OR IGNORE INTO edges(src_key, rel, dst_key, weight) VALUES (?,?,?,1.4)", (fk, f"fixes:{ent}", tk))
                    added += 1
        for vk in vetoes:
            for nk in (facts[:4] + traps[:3]):
                if vk != nk:
                    con.execute("INSERT OR IGNORE INTO edges(src_key, rel, dst_key, weight) VALUES (?,?,?,1.5)", (vk, f"governs:{ent}", nk))
                    added += 1
        for vok in voices:
            for tgt in (vetoes[:3] + fixes[:3] + facts[:3]):
                if vok != tgt:
                    con.execute("INSERT OR IGNORE INTO edges(src_key, rel, dst_key, weight) VALUES (?,?,?,1.3)", (vok, f"directs:{ent}", tgt))
                    added += 1
    return added


def sync_palantir(*, include_obsidian: bool = True, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Sync all 6 local knowledge silos + synthesize typed causal edges into palantir.db."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    con = _connect(p)
    now = int(time.time())
    counts = {
        "walls": 0, "memories": 0, "past_fixes": 0, "episodes": 0,
        "self_model": 0, "obsidian": 0, "voice": 0, "cloud": 0, "corpus": 0, "edges": 0,
    }
    try:
        # 1. Hard walls / vetoes (Atomic batch ingestion via single transaction)
        with con:
            for w in KNOWN_HARD_WALLS:
                if _upsert(con, w["key"], w["kind"], w["title"], w["body"], w["source"], now):
                    counts["walls"] += 1

        # 2. omega_vault.db
        if os.path.isfile(p.vault_db):
            try:
                vc = sqlite3.connect(f"file:{p.vault_db}?mode=ro", uri=True, timeout=8.0)
                vc.row_factory = sqlite3.Row
                with con:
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

        # 3. evolution.db
        if os.path.isfile(p.evolution_db):
            try:
                # Heal old-schema DBs first (adds missing columns like `domain`);
                # without this the SELECT below dies on restored legacy databases.
                try:
                    from .episodes import _connect_episodes

                    _connect_episodes(p).close()
                except Exception as _exc:
                    _omega_swallow("palantir_evo_ensure", _exc)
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

        # 4. self_model.db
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

        # 5. Obsidian vault notes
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

        # 6A. Voice transcripts (user's spoken directives & context!)
        vpath = os.path.join(p.state_dir, "voice_transcripts.json")
        if os.path.isfile(vpath):
            try:
                vdata = json.loads(Path(vpath).read_text(encoding="utf-8"))
                for sha, rec in list((vdata.get("by_sha") or {}).items())[-120:]:
                    txt = str(rec.get("text") or "").strip()
                    if len(txt) < 10:
                        continue
                    fn = str(rec.get("filename") or sha)
                    if _upsert(con, f"voice/{sha[:12]}", "voice", f"Voice Note: {fn}", txt[:1800], f"voice://{fn}", now):
                        counts["voice"] += 1
            except Exception as _exc:
                _omega_swallow("palantir_voice", _exc)

        # 6B. Cloud-synced & quant/bounty intelligence reports
        omega_dir = os.path.dirname(p.evolution_db)
        for fname, key_prefix, label in (
            ("bounty_radar.json", "cloud/bounty_radar", "Latest Paid Bounty Radar"),
            ("quant_lab_latest.json", "cloud/quant_lab", "Latest Quant Hypothesis & Polymarket Lab"),
        ):
            fp = os.path.join(omega_dir, fname)
            if os.path.isfile(fp):
                try:
                    raw_j = json.loads(Path(fp).read_text(encoding="utf-8"))
                    summary = json.dumps(raw_j, ensure_ascii=False)[:1900]
                    if _upsert(con, key_prefix, "cloud", label, summary, f"omega://{fname}", now):
                        counts["cloud"] += 1
                except Exception as _exc:
                    _omega_swallow("palantir_cloud", _exc)

        # 6C. Top authority omega_corpus.db research docs
        cdb = os.path.join(os.path.dirname(p.vault_db), "omega_corpus.db")
        if os.path.isfile(cdb):
            try:
                cc = sqlite3.connect(f"file:{cdb}?mode=ro", uri=True, timeout=6.0)
                cc.row_factory = sqlite3.Row
                for r in cc.execute("SELECT url, source, title, substr(text,1,900) AS snip, lane FROM docs ORDER BY fetched_at DESC LIMIT 120").fetchall():
                    k = "corpus/" + hashlib.sha1(str(r["url"]).encode("utf-8", errors="ignore")).hexdigest()[:12]
                    if _upsert(con, k, "corpus", str(r["title"] or r["source"]), f"{r['title']} ({r['source']}/{r['lane']}): {r['snip']}", str(r["url"]), now):
                        counts["corpus"] += 1
                cc.close()
            except Exception as _exc:
                _omega_swallow("palantir_corpus", _exc)

        # Synthesize cross-silo causal edges!
        counts["edges"] += _synthesize_causal_edges(con)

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


def _trace_2hop_chains(con: sqlite3.Connection, seed_keys: list[str], limit: int = 12) -> list[dict[str, Any]]:
    """Recursive CTE 2-hop causal chain tracer across palantir.db edges."""
    if not seed_keys:
        return []
    ph = ",".join("?" for _ in seed_keys)
    try:
        rows = con.execute(
            f"""
            WITH RECURSIVE walk(hop, start_key, cur_key, rel_path, target_key, weight) AS (
                SELECT 1, src_key, dst_key, rel, dst_key, weight
                FROM edges WHERE src_key IN ({ph})
                UNION ALL
                SELECT 1, dst_key, src_key, '<-' || rel, src_key, weight
                FROM edges WHERE dst_key IN ({ph})
                UNION ALL
                SELECT w.hop + 1, w.start_key, e.dst_key, w.rel_path || ' -> ' || e.rel, e.dst_key, w.weight * e.weight
                FROM walk w JOIN edges e ON e.src_key = w.cur_key
                WHERE w.hop < 2 AND e.dst_key != w.start_key
            )
            SELECT DISTINCT w.hop, w.start_key, w.rel_path, w.target_key,
                   COALESCE(n.kind, '') AS target_kind, COALESCE(n.title, w.target_key) AS target_title
            FROM walk w LEFT JOIN nodes n ON n.key = w.target_key
            ORDER BY w.weight DESC, w.hop ASC
            LIMIT ?
            """,
            [*seed_keys, *seed_keys, limit],
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception as _exc:
        _omega_swallow("palantir_2hop", _exc, hot=True)
        return []


def palantir_check(proposal: str, *, limit: int = 6, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Active contradiction, veto, trap, 2-hop causal chain, and blind-spot radar (<20ms)."""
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
                    ORDER BY bm25(nodes_fts) LIMIT 45
                    """,
                    (fts_q,),
                ).fetchall()
                raw_hits = [dict(r) for r in rows]
            except sqlite3.OperationalError:
                raw_hits = []

        wall_rows = [dict(r) for r in con.execute("SELECT key, kind, title, body, source FROM nodes WHERE kind IN ('veto', 'trap') LIMIT 60").fetchall()]
        seen_k = {h["key"] for h in raw_hits}
        for wr in wall_rows:
            if wr["key"] not in seen_k:
                raw_hits.append(wr)
                seen_k.add(wr["key"])

        reranked = semantic_rerank(q, raw_hits, text_key="body", top_k=28)

        contradictions: list[dict[str, Any]] = []
        supporting: list[dict[str, Any]] = []
        voice_context: list[dict[str, Any]] = []
        q_low = q.lower()
        q_toks = re.findall(r"[a-z0-9_]{4,}", q_low)[:10]
        for item in reranked:
            sim = float(item.get("semantic_sim") or 0.0)
            kind = item["kind"]
            kw_hit = any(w in (item["title"] + " " + item["body"]).lower() for w in q_toks)
            if kind in ("veto", "trap") and (sim >= 0.14 or (kw_hit and sim >= 0.08)):
                contradictions.append({
                    "key": item["key"],
                    "kind": kind.upper(),
                    "title": item["title"],
                    "detail": item["body"][:240],
                    "source": item["source"],
                    "sim": sim,
                })
            elif kind == "voice" and (sim >= 0.10 or kw_hit):
                voice_context.append({
                    "key": item["key"],
                    "title": item["title"],
                    "detail": item["body"][:240],
                    "sim": sim,
                })
            elif kind in ("fix", "fact", "win", "note", "cloud", "corpus") and sim >= 0.11:
                supporting.append({
                    "key": item["key"],
                    "kind": kind,
                    "title": item["title"],
                    "detail": item["body"][:200],
                    "source": item["source"],
                    "sim": sim,
                })

        seed_keys = [x["key"] for x in (contradictions[:3] + supporting[:3] + voice_context[:2])]
        causal_chains = _trace_2hop_chains(con, seed_keys, limit=12)

        blind_spots: list[str] = []
        if any(k in q_low for k in ("real money", "live trade", "deploy bot", "fund wallet")):
            blind_spots.append("Live capital risk: verify positive walk-forward OOS EV via `omega quant-lab run` before risking $1.")
        if any(k in q_low for k in ("su ", "adb ", "rish ", "axsh ", "device_config", "setprop", "settings put")):
            blind_spots.append("Device mutation: verify BootGuard snapshot exists in /sdcard/Documents/OmegaVault/bootguard/ before writing.")
        if not contradictions and not supporting and not voice_context:
            blind_spots.append("Cold domain: no prior graph evidence yet — run `omega expert '<topic>' --acquire` before committing.")

        risk_level = "HIGH_CONTRADICTION" if any(c["kind"] == "VETO" for c in contradictions) else ("WARN_PRIOR_TRAPS" if contradictions else "CLEAR")
        return {
            "ok": True,
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "proposal": q[:200],
            "risk_level": risk_level,
            "contradictions_and_traps": contradictions[:limit],
            "supporting_evidence": supporting[:limit],
            "voice_directives": voice_context[:3],
            "causal_chains_2hop": causal_chains,
            "graph_links": causal_chains[:8],
            "blind_spots": blind_spots,
        }
    finally:
        con.close()


def palantir_brief(topic: str, *, use_llm: bool = False, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Cross-silo executive intelligence brief for any topic across all 6 silos + 2-hop chains."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    chk = palantir_check(topic, limit=10, paths=p)
    if not chk.get("ok"):
        return chk

    lines = [
        f"# Personal Palantir Dossier — {topic}",
        f"- **Risk Level:** `{chk['risk_level']}`",
        f"- **Vetoes & Past Traps:** {len(chk['contradictions_and_traps'])}",
        f"- **Supporting Fixes/Facts/Corpus:** {len(chk['supporting_evidence'])}",
        f"- **Spoken Voice Directives:** {len(chk['voice_directives'])}",
        f"- **2-Hop Causal Chains:** {len(chk['causal_chains_2hop'])}",
    ]
    if chk["contradictions_and_traps"]:
        lines.append("\n## Hard Vetoes & Traps")
        for c in chk["contradictions_and_traps"][:5]:
            lines.append(f"- [{c['kind']}] **{c['title']}**: {c['detail'][:180]}")
    if chk["voice_directives"]:
        lines.append("\n## Your Spoken Voice Directives")
        for v in chk["voice_directives"][:3]:
            lines.append(f"- **{v['title']}**: {v['detail'][:200]}")
    if chk["supporting_evidence"]:
        lines.append("\n## Verified Fixes, Facts & Research")
        for s in chk["supporting_evidence"][:6]:
            lines.append(f"- [{s['kind']}] **{s['title']}**: {s['detail'][:180]}")
    if chk["causal_chains_2hop"]:
        lines.append("\n## 2-Hop Causal Chains")
        for ch in chk["causal_chains_2hop"][:6]:
            lines.append(f"- `{ch['start_key']}` --({ch['rel_path']})--> `{ch['target_key']}` ({ch['target_title'][:80]})")

    brief_md = "\n".join(lines)
    llm_synthesis = ""
    if use_llm:
        try:
            from .critic import call_gemini_rest
            r = call_gemini_rest(
                f"Synthesize a brutal, zero-fluff 5-bullet executive action brief from this Personal Palantir dossier for '{topic}'. "
                f"Lead with traps/vetoes first.\n\n{brief_md[:5000]}",
                timeout_s=20,
            )
            if r.get("ok"):
                llm_synthesis = str(r.get("text") or "")
        except Exception as _exc:
            _omega_swallow("palantir_brief_llm", _exc)

    return {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "topic": topic,
        "risk_level": chk["risk_level"],
        "brief_markdown": brief_md,
        "llm_synthesis": llm_synthesis,
        "counts": {
            "contradictions": len(chk["contradictions_and_traps"]),
            "supporting": len(chk["supporting_evidence"]),
            "voice": len(chk["voice_directives"]),
            "causal_chains": len(chk["causal_chains_2hop"]),
        },
    }
