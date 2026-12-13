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
  memory_door.py doctor
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sqlite3
import time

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
    if os.path.exists(STORES):
        with open(STORES, encoding="utf-8") as f:
            return json.load(f)
    return {"dbs": [], "dirs": []}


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


def search(query: str, limit: int = 10) -> list:
    """Search every registered store. Returns hits with exact sources."""
    hits = []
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
    except sqlite3.Error:
        pass

    # 2. registered FTS5 dbs
    for db in stores.get("dbs", []):
        path = _expand(db["path"])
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
    for corp in stores.get("dirs", []):
        pattern = os.path.join(_expand(corp["path"]), corp.get("glob", "*.md"))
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
    return hits[:limit * 2]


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
    import claim_ledger
    import mission_queue
    lines = ["# OMEGA memory export", f"_generated {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}_", ""]
    lines.append("## Missions")
    for m in mission_queue._load():
        lines.append(f"- [{m.get('status')}] T{m.get('tier')} {m.get('goal', '')[:120]}")
    lines.append("\n## Claims")
    for c in claim_ledger.load()[-200:]:
        lines.append(f"- {c.get('ts')} {c.get('claim', '')[:120]}")
    lines.append("\n## Notes")
    try:
        con = _ensure_notes_db()
        for body, source, ts in con.execute("SELECT body, source, ts FROM notes ORDER BY ts DESC LIMIT 500").fetchall():
            lines.append(f"- ({ts}, {source}) {body[:300]}")
        con.close()
    except sqlite3.Error as e:
        lines.append(f"- notes unavailable: {e}")
    with open(_expand(out_path), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return {"ok": True, "out": out_path}


def doctor() -> dict:
    stores = load_stores()
    report = {"notes_db": os.path.exists(NOTES_DB), "dbs": [], "dirs": []}
    for db in stores.get("dbs", []):
        path = _expand(db["path"])
        ok = os.path.exists(path)
        report["dbs"].append({"path": db["path"], "exists": ok})
    for corp in stores.get("dirs", []):
        path = _expand(corp["path"])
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
    args = ap.parse_args()
    if args.cmd == "search":
        for h in search(args.query, args.limit):
            print(f"[{h.get('store')}] {h.get('source', '')}\n   {h.get('snippet', h.get('error', ''))}\n")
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
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
