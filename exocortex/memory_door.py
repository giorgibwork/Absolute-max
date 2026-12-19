#!/usr/bin/env python3
"""memory_door — one recall door over all memory stores.

Stdlib-only. Registers SQLite FTS5 databases and markdown/text corpora in
stores.json, and answers queries across ALL of them with exact sources.
Nothing else may index or read memory directly (OMEGA rule: one door).

stores.json format:
  {"dbs": [{"path": "~/.antigem/omega/pagegram_store.db", "table": "session_turns_fts",
            "text_col": "text", "meta_col": "path"}],
   "dirs": [{"path": "~/chat_handoffs", "glob": "*.md"}]}

Usage:
  memory_door.py search "what did I decide about the visa timeline"
  memory_door.py remember "decision: freeze features until Jan" --source voice
  memory_door.py unified-search "search query"
  memory_door.py doctor
"""
from __future__ import annotations

import logging
import argparse
import contextlib
import glob
import inspect
import json
import os
import re
import sqlite3
import sys
import time

_OMEGA_LOG = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _io_safety  # noqa: E402

STORES = os.environ.get(
    "OMEGA_STORES", os.path.expanduser("~/.antigem/omega/stores.json")
)
NOTES_DB = os.environ.get(
    "OMEGA_NOTES_DB",
    os.path.expanduser("~/.antigem/omega/notes_fts5.db"),
)


def _expand(p: str) -> str:
    return os.path.expanduser(p)


def _fts_query(query: str) -> str:
    """Recall-friendly FTS query: OR the tokens so partial matches rank, not vanish."""
    toks = re.findall(r"\w+", query)
    return " OR ".join(toks) if toks else '""' 


def load_stores() -> dict:
    return _io_safety.safe_json_load(STORES, {"dbs": [], "dirs": []}, dict)


def _ensure_notes_db() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(NOTES_DB), exist_ok=True)
    con = sqlite3.connect(NOTES_DB)
    con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS notes USING fts5(body, source, ts)")
    return con


def remember(body: str, source: str = "manual") -> dict:
    con = _ensure_notes_db()
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    con.execute("INSERT INTO notes(body, source, ts) VALUES (?,?,?)", (body, source, ts))
    con.commit()
    con.close()
    return {"ok": True, "ts": ts, "source": source}


_TEXT_COL_PREFS = ("content", "text", "body", "lesson", "rule", "summary", "title", "name")
_META_COL_PREFS = ("key", "source", "file_path", "path", "domain", "url", "id")
_CANDIDATE_DB_RELS = (
    ".antigem/memory/omega_vault.db",
    ".antigem/memory/omega_corpus.db",
    ".antigem/omega/codegraph.db",
    ".antigem/omega/evolution.db",
    ".antigem/state/ace_playbook.db",
    ".antigem/memory/palantir.db",
    ".antigem/state/skill_crystals.db",
    ".antigem/omega/notes_fts5.db",
)


def _candidate_db_paths(home_dir: str | None = None, shared_root: str | None = None) -> list:
    if home_dir is not None:
        home = os.path.expanduser(str(home_dir))
    elif os.environ.get("OMEGA_HOME"):
        home = os.path.expanduser(os.environ["OMEGA_HOME"])
    else:
        home = os.path.expanduser("~")
    if shared_root is not None:
        shared = os.path.expanduser(str(shared_root))
    elif os.environ.get("OMEGA_SHARED_ROOT"):
        shared = os.path.expanduser(os.environ["OMEGA_SHARED_ROOT"])
    else:
        shared = "/sdcard/Documents/OmegaVault/omega_shared"
    ordered_rels = []
    for rel in _CANDIDATE_DB_RELS[:4]:
        ordered_rels.append(rel)
    ordered_rels.append("__SHARED_OM__")
    for rel in _CANDIDATE_DB_RELS[4:]:
        ordered_rels.append(rel)
    paths: list[str] = []
    seen: set[str] = set()

    def _add(p: str) -> None:
        key = os.path.abspath(p)
        if key not in seen:
            seen.add(key)
            paths.append(p)

    for rel in ordered_rels:
        if rel == "__SHARED_OM__":
            _add(os.path.join(shared, "om", "om_raw_fts.db"))
            _add(os.path.join(shared, "om_raw_fts.db"))
            continue
        _add(os.path.join(home, rel))
        if rel.startswith(".antigem/"):
            _add(os.path.join(home, rel[len(".antigem/"):]))
    return paths


def _pick_column(cols: list, prefs: tuple, fallback):
    lower_map = {str(c).lower(): c for c in cols}
    for pref in prefs:
        if pref in lower_map:
            return lower_map[pref]
    return fallback


def discover_fts_stores(home_dir: str | None = None, shared_root: str | None = None) -> dict:
    """Probe candidate SQLite DBs for FTS5 tables and build a stores dict.

    Existing ``dirs`` from :func:`load_stores` are preserved verbatim;
    ``dbs`` are freshly discovered (read-only) with real text/meta columns
    picked from ``PRAGMA table_info``.
    """
    try:
        existing = load_stores()
    except Exception:
        existing = {"dbs": [], "dirs": []}
    dirs = existing.get("dirs", []) if isinstance(existing, dict) else []
    if not isinstance(dirs, list):
        dirs = []
    dbs: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for path in _candidate_db_paths(home_dir=home_dir, shared_root=shared_root):
        if not os.path.isfile(path):
            continue
        real = os.path.realpath(path)
        try:
            with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as con:
                rows = con.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type='table' AND sql LIKE '%fts5%'"
                ).fetchall()
                for table, _sql in rows:
                    table = str(table or "")
                    if not table:
                        continue
                    quoted = table.replace('"', '""')
                    info = con.execute(f'PRAGMA table_info("{quoted}")').fetchall()
                    cols = [str(r[1]) for r in info if len(r) > 1]
                    if not cols:
                        continue
                    text_col = _pick_column(cols, _TEXT_COL_PREFS, cols[0])
                    meta_col = _pick_column(cols, _META_COL_PREFS, cols[-1])
                    key = (real, table)
                    if key in seen:
                        continue
                    seen.add(key)
                    dbs.append({
                        "path": os.path.abspath(path),
                        "table": table,
                        "text_col": text_col,
                        "meta_col": meta_col,
                    })
        except sqlite3.Error:
            continue
    return {"dbs": dbs, "dirs": list(dirs)}


def sync_default_stores() -> dict:
    """Discover FTS stores and persist them, only outside isolated runs.

    When ``OMEGA_STORES`` is set in the environment this is a no-write
    pass-through returning the currently loaded stores, so isolated
    tests/daemons never overwrite the operator's real stores.json.
    """
    if "OMEGA_STORES" in os.environ:
        return load_stores()
    discovered = discover_fts_stores()
    targets: list[str] = []
    current_default = os.path.expanduser("~/.antigem/omega/stores.json")
    targets.append(current_default)
    stores_val = str(STORES or "")
    if stores_val and stores_val != current_default and not stores_val.endswith("/.antigem/omega/stores.json"):
        # A patched/env-derived STORES location (not merely a stale
        # import-time default under a previous HOME) also receives a copy.
        targets.append(stores_val)
    mirrors: list[str] = []
    sdcard_shared = "/sdcard/Documents/OmegaVault/omega_shared"
    if os.path.isdir(sdcard_shared):
        mirrors.append(os.path.join(sdcard_shared, "stores.json"))
    env_shared = os.environ.get("OMEGA_SHARED_ROOT")
    if env_shared and os.path.isdir(os.path.expanduser(env_shared)):
        mirrors.append(os.path.join(os.path.expanduser(env_shared), "stores.json"))
    seen_targets: set[str] = set()
    for target in targets + mirrors:
        norm = os.path.abspath(target)
        if norm in seen_targets:
            continue
        seen_targets.add(norm)
        with contextlib.suppress(Exception):
            _io_safety.atomic_json_save(target, discovered)
    return discovered


def compound_ingest(kind: str, summary: str, source: str = "omega_os", metadata: dict | None = None) -> dict:
    """Store one distilled fact everywhere it belongs, best-effort.

    Always lands in the notes FTS store via :func:`remember`. When the
    run is not isolated (neither ``OMEGA_STORES`` nor ``OMEGA_HOME`` is
    set) it also forwards to observational_memory; and whenever
    ``omega_core.episodes.record_episode`` is importable with a matching
    signature it forwards there too. Every forward is fully guarded so a
    missing/broken sibling never loses the primary notes write.
    """
    text = f"[{kind}] {summary}"
    updated: list[str] = []
    remember(text, source=source)
    updated.append("notes")
    isolated = ("OMEGA_STORES" in os.environ) or ("OMEGA_HOME" in os.environ)
    if not isolated:
        try:
            om = _io_safety.load_sibling_safe(__file__, "observational_memory")
            observe = getattr(om, "observe", None) if om is not None else None
            if callable(observe):
                observe([text])
                updated.append("observational_memory")
        except Exception as _exc:
            _OMEGA_LOG.debug("suppressed %s at memory_door.py:244: %s", type(_exc).__name__, _exc)
    try:
        from omega_core.episodes import episode_add as _record_episode
    except Exception:
        _record_episode = None
    if callable(_record_episode):
        try:
            kwargs: dict = {}
            has_var_kw = False
            has_var_pos = False
            named_params = 0
            try:
                sig = inspect.signature(_record_episode)
                params = list(sig.parameters.values())
            except (TypeError, ValueError):
                params = []
            for param in params:
                if param.kind == inspect.Parameter.VAR_KEYWORD:
                    has_var_kw = True
                    continue
                if param.kind == inspect.Parameter.VAR_POSITIONAL:
                    has_var_pos = True
                    continue
                named_params += 1
                name = param.name
                lname = name.lower()
                if lname in ("kind", "domain", "category", "type", "event_type"):
                    kwargs[name] = kind
                elif lname in ("summary", "goal", "title", "lesson"):
                    kwargs[name] = summary
                elif lname in ("text", "content", "body", "message", "episode", "episode_text", "strategy", "observation", "record"):
                    kwargs[name] = text
                elif lname == "source":
                    kwargs[name] = source
                elif lname in ("metadata", "meta", "context", "extra", "details"):
                    kwargs[name] = metadata or {}
                elif lname == "outcome":
                    kwargs[name] = "win"
                elif lname == "tools_used":
                    kwargs[name] = source
                elif lname == "leverage_metric":
                    kwargs[name] = ""
                elif lname == "paths":
                    continue
                elif param.default is inspect.Parameter.empty:
                    kwargs[name] = text
            if has_var_kw:
                kwargs.setdefault("source", source)
                kwargs.setdefault("metadata", metadata or {})
            if has_var_pos and named_params == 0:
                _record_episode(text, **kwargs)
                updated.append("episodes")
                kwargs = None  # sentinel: already called
            if kwargs is not None:
                if kwargs:
                    _record_episode(**kwargs)
                else:
                    _record_episode(text)
                updated.append("episodes")
        except Exception as _exc:
            _OMEGA_LOG.debug("suppressed %s at memory_door.py:304: %s", type(_exc).__name__, _exc)
    return {"ok": True, "kind": kind, "stores_updated": updated}


def search(query: str, limit: int = 10, *, unified: bool = True) -> list:
    """Search every registered store. Returns hits with exact sources.

    By default (:unified=True) also bridges observational_memory and
    omega_core episodes/admem engines, with cross-store deduplication.
    Keep unified=False for the original notes+registered-dbs+dirs-only list,
    so selftest.py & test_exocortex_root_safety.py stay 100% compatible.
    """
    hits: list[dict] = []
    stores = load_stores()

    # 1. the notes db is always searched
    try:
        con = _ensure_notes_db()
        rows = con.execute(
            "SELECT body, source, ts FROM notes WHERE notes MATCH ? ORDER BY rank LIMIT ?",
            (_fts_query(query), limit)).fetchall()
        for body, source, ts in rows:
            hits.append({"store": "notes", "source": source, "ts": ts,
                         "snippet": body[:300]})
        con.close()
    except sqlite3.Error as _exc:
        from omega_core.errors import swallow as _sw
        _sw("memory_door_sqlite", _exc, hot=True)

    # 2. registered FTS5 dbs
    for db in stores.get("dbs", []) if isinstance(stores.get("dbs", []), list) else []:
        if not isinstance(db, dict) or not db.get("path"):
            continue
        path = _expand(str(db["path"]))
        if not os.path.exists(path):
            continue
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            table, tcol = db.get("table", "session_turns_fts"), db.get("text_col", "text")
            mcol = db.get("meta_col", "path")
            sql = f"SELECT {tcol}, {mcol} FROM {table} WHERE {table} MATCH ? ORDER BY rank LIMIT ?"
            for text, meta in con.execute(sql, (_fts_query(query), limit)).fetchall():
                hits.append({"store": os.path.basename(path), "source": str(meta),
                             "snippet": str(text)[:300]})
            con.close()
        except sqlite3.Error as e:
            hits.append({"store": os.path.basename(path), "error": str(e)[:120]})

    # 3. registered text corpora (plain grep)
    q = query.lower()
    for corp in stores.get("dirs", []) if isinstance(stores.get("dirs", []), list) else []:
        if not isinstance(corp, dict) or not corp.get("path"):
            continue
        pattern = os.path.join(_expand(str(corp["path"])), corp.get("glob", "*.md"))
        for path in glob.glob(pattern)[:200]:
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    for i, line in enumerate(f, 1):
                        if q in line.lower():
                            hits.append({"store": "corpus", "source": f"{path}:{i}",
                                         "snippet": line.strip()[:300]})
                            if len(hits) >= limit * 2:
                                break
            except OSError:
                continue

    if unified:
        hits = _unify_and_dedup(hits, query, limit)

    return hits


def _normalize_snippet(snippet: str) -> str:
    """Normalize a snippet for deduplication: first 160 lowercase alnum chars."""
    cleaned = re.sub(r"[^a-z0-9]", "", snippet.lower())[:160]
    return cleaned


def _unify_and_dedup(hits: list[dict], query: str, limit: int) -> list[dict]:
    """Deduplicate hits across stores by normalized snippet text.

    Priority order (highest authority first): notes > registered dbs > corpus
    > observational_memory > episodes > admem.
    """
    # Collect candidate hits from additional stores
    additional_hits: list[dict] = []

    # (a) observational_memory.query_fs
    try:
        om = _io_safety.load_sibling_safe(__file__, "observational_memory")
        if om is not None:
            fm = om.query_fs(query, limit=max(limit, 5))
            for hit in fm.get("hits", []) if isinstance(fm, dict) else []:
                snip = hit.get("snippet", str(hit.get("text", "")))[:300]
                additional_hits.append({
                    "store": "observational_memory",
                    "source": hit.get("source", "om"),
                    "snippet": snip,
                    "_norm": _normalize_snippet(snip),
                    "_authority": 4,  # after notes, before episodes
                })
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at memory_door.py:405: %s", type(_exc).__name__, _exc)

    # (b) omega_core.episodes.episode_recall
    try:
        from omega_core.episodes import episode_recall as _er
        er = _er(query, limit=max(limit, 5))
        for hit in er.get("episodes", []) if isinstance(er, dict) else []:
            strategy = hit.get("strategy", "") or ""
            snip = strategy[:300]
            additional_hits.append({
                "store": "episodes",
                "source": hit.get("ep_id", "ep"),
                "snippet": snip,
                "_norm": _normalize_snippet(snip),
                "_authority": 5,
            })
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at memory_door.py:422: %s", type(_exc).__name__, _exc)

    # (c) omega_core.dsh_engines.admem_retrieve
    try:
        from omega_core.dsh_engines import admem_retrieve as _ar
        ar = _ar(query, limit=max(limit, 5))
        for hit in ar.get("hits", []) if isinstance(ar, dict) else []:
            snip = hit.get("snippet", str(hit.get("text", "")))[:300]
            additional_hits.append({
                "store": "admem",
                "source": hit.get("source", "adm"),
                "snippet": snip,
                "_norm": _normalize_snippet(snip),
                "_authority": 6,
            })
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at memory_door.py:438: %s", type(_exc).__name__, _exc)

    # Merge original hits (authority 1-3) with additional hits
    all_hits: list[dict] = []
    seen_norms: set[str] = set()

    # Assign authority to original hits: notes=1, registered dbs=2, corpus=3
    for h in hits:
        store = h.get("store", "")
        if store == "notes":
            authority = 1
        elif store in ("session_turns_fts",) or ("fts" in store.lower()):
            authority = 2
        else:
            authority = 3
        norm = _normalize_snippet(h.get("snippet", ""))
        if norm not in seen_norms:
            seen_norms.add(norm)
            all_hits.append({**h, "_norm": norm, "_authority": authority})

    # Add additional hits, skipping duplicates by normalized snippet
    for h in additional_hits:
        norm = h["_norm"]
        if norm not in seen_norms:
            seen_norms.add(norm)
            h_copy = dict(h)
            h_copy.pop("_norm", None)
            h_copy.pop("_authority", None)
            all_hits.append(h_copy)

    # Sort: lower authority number = higher priority, then by original rank
    all_hits.sort(key=lambda x: (x.get("_authority", 99), x.get("_norm", "")))

    return all_hits[:limit * 2]


def unified_search(query: str, limit: int = 10) -> dict:
    """Unified cross-island search bridging notes + observational_memory + episodes + admem.

    Returns a dict with ok, query, count, hits, conflicts, and stores_queried.
    """
    hits = search(query, limit=limit, unified=True)

    # Detect claim conflicts across hit snippets
    conflicts: list[dict] = []
    try:
        from omega_core.dsh_engines import detect_claim_conflicts
        snippets = [h.get("snippet", "") for h in hits]
        if snippets:
            conflict_result = detect_claim_conflicts(snippets)
            conflicts = conflict_result.get("conflicts", [])
    except Exception:
        conflicts = []

    stores_queried = []
    for h in hits:
        s = h.get("store", "")
        if s not in stores_queried:
            stores_queried.append(s)

    return {
        "ok": True,
        "query": query,
        "count": len(hits),
        "hits": hits,
        "conflicts": conflicts,
        "stores_queried": stores_queried,
    }


def ingest(path: str, source: str = None) -> dict:
    """Ingest files, folders, or zips into the memory store (text members only)."""
    import zipfile
    path = _expand(path)
    added, errors = 0, []

    def _store(name, text):
        nonlocal added
        for i in range(0, len(text), 20000):
            remember(f"[{name}] {text[i:i + 20000]}", source=source or name)
            added += 1

    def _file(fp):
        if os.path.splitext(fp)[1].lower() in (".txt", ".md", ".json", ".py", ".sh",
                                               ".yml", ".yaml", ".csv", ".log", ".cfg"):
            try:
                with open(fp, encoding="utf-8", errors="replace") as f:
                    _store(os.path.basename(fp), f.read())
            except OSError as e:
                errors.append(f"{fp}: {e}")

    def _zip(fp):
        try:
            with zipfile.ZipFile(fp) as z:
                for info in z.infolist():
                    if info.is_dir() or info.file_size > 2_000_000:
                        continue
                    if os.path.splitext(info.filename)[1].lower() in (
                            ".txt", ".md", ".json", ".py", ".sh", ".yml", ".yaml", ".csv", ".log"):
                        try:
                            _store(info.filename, z.read(info).decode("utf-8", "replace"))
                        except Exception as e:
                            errors.append(f"{info.filename}: {e}")
        except Exception as e:
            errors.append(f"{fp}: {e}")

    def _any(fp):
        if zipfile.is_zipfile(fp):
            _zip(fp)
        else:
            _file(fp)

    if os.path.isdir(path):
        for root, _, files in os.walk(path):
            for fn in files:
                _any(os.path.join(root, fn))
    else:
        _any(path)
    return {"ok": not errors, "chunks": added, "errors": errors}


def export_bundle(out_path: str) -> dict:
    """Export queue + claim ledger + notes into one markdown bundle (full data portability)."""
    # load_sibling_safe works as a script (sibling dir on sys.path) and as
    # a package (exocortex.claim_ledger / exocortex.mission_queue); a
    # broken sibling degrades to an empty section instead of crashing.
    claim_ledger = _io_safety.load_sibling_safe(__file__, "claim_ledger")
    mission_queue = _io_safety.load_sibling_safe(__file__, "mission_queue")
    lines = ["# OMEGA memory export", f"_generated {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}_", ""]
    lines.append("## Missions")
    missions = []
    if mission_queue is not None:
        try:
            missions = mission_queue._load()
        except Exception:
            missions = []
    for m in missions:
        if isinstance(m, dict):
            lines.append(f"- [{m.get('status')}] T{m.get('tier')} {str(m.get('goal') or '')[:120]}")
    lines.append("\n## Claims")
    claims = []
    if claim_ledger is not None:
        try:
            claims = claim_ledger.load()
        except Exception:
            claims = []
    for c in claims[-200:]:
        if isinstance(c, dict):
            lines.append(f"- {c.get('ts')} {str(c.get('claim') or '')[:120]}")
    lines.append("\n## Notes")
    try:
        con = _ensure_notes_db()
        for body, source, ts in con.execute("SELECT body, source, ts FROM notes ORDER BY ts DESC LIMIT 500").fetchall():
            lines.append(f"- ({ts}, {source}) {body[:300]}")
        con.close()
    except sqlite3.Error as e:
        lines.append(f"- notes unavailable: {e}")
    _io_safety.atomic_text_save(_expand(out_path), "\n".join(lines))
    return {"ok": True, "out": out_path}


def doctor() -> dict:
    stores = load_stores()
    report = {"notes_db": os.path.exists(NOTES_DB), "dbs": [], "dirs": []}
    for db in stores.get("dbs", []) if isinstance(stores.get("dbs", []), list) else []:
        if not isinstance(db, dict):
            continue
        raw_path = db.get("path") or ""
        ok = bool(raw_path) and os.path.exists(_expand(str(raw_path)))
        report["dbs"].append({"path": raw_path, "exists": ok})
    for corp in stores.get("dirs", []) if isinstance(stores.get("dirs", []), list) else []:
        if not isinstance(corp, dict) or not corp.get("path"):
            continue
        path = _expand(str(corp["path"]))
        report["dirs"].append({"path": corp["path"],
                               "files": len(glob.glob(os.path.join(path, corp.get("glob", "*.md"))))})
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_s = sub.add_parser("search")
    p_s.add_argument("query")
    p_s.add_argument("--limit", type=int, default=10)
    p_r = sub.add_parser("remember")
    p_r.add_argument("body")
    p_r.add_argument("--source", default="manual")
    p_i = sub.add_parser("ingest")
    p_i.add_argument("path")
    p_i.add_argument("--source")
    p_e = sub.add_parser("export")
    p_e.add_argument("out")
    sub.add_parser("doctor")
    p_u = sub.add_parser("unified-search")
    p_u.add_argument("query")
    p_u.add_argument("--limit", type=int, default=10)
    sub.add_parser("sync-stores")
    p_c = sub.add_parser("compound")
    p_c.add_argument("kind", nargs="?", default="")
    p_c.add_argument("summary", nargs="*", default=[])
    p_c.add_argument("--kind", dest="kind_opt", default="")
    p_c.add_argument("--summary", dest="summary_opt", default="")
    p_c.add_argument("--source", default="omega_os")
    p_c.add_argument("--metadata", default="")
    args = ap.parse_args()
    if args.cmd == "search":
        for h in search(args.query, args.limit):
            print(f"[{h.get('store')}] {h.get('source', '')}\n   {h.get('snippet', h.get('error', ''))}\n")
        return 0
    if args.cmd == "unified-search":
        result = unified_search(args.query, args.limit)
        print(json.dumps(result, indent=2))
        return 0
    if args.cmd == "remember":
        print(json.dumps(remember(args.body, args.source)))
        return 0
    if args.cmd == "ingest":
        print(json.dumps(ingest(args.path, args.source), indent=2))
        return 0
    if args.cmd == "export":
        print(json.dumps(export_bundle(args.out), indent=2))
        return 0
    if args.cmd == "doctor":
        print(json.dumps(doctor(), indent=2))
        return 0
    if args.cmd == "sync-stores":
        print(json.dumps(sync_default_stores(), indent=2))
        return 0
    if args.cmd == "compound":
        _meta = None
        if getattr(args, "metadata", ""):
            try:
                _parsed = json.loads(args.metadata)
                _meta = _parsed if isinstance(_parsed, dict) else {"value": _parsed}
            except (ValueError, TypeError):
                _meta = {"raw": args.metadata}
        print(json.dumps(compound_ingest(
            args.kind_opt or args.kind,
            args.summary_opt or " ".join(args.summary or []),
            source=args.source,
            metadata=_meta,
        ), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
