#!/usr/bin/env python3
"""Proof harness for the omega_vault.db upgrade (stdlib only, no LLM).

Phases
  baseline : 20-query medians for the pre-upgrade query paths
  upgrade  : run the idempotent migration twice and prove nothing drifts
  eval     : 25-query ground-truth recall (new vs old), fuzz, integrity
  all      : upgrade + eval + baseline (default)

The DB defaults to ``$OMEGA_HOME/omega_vault.db`` so every run stays inside
the experiment worktree. Exit 0 only when all gates pass.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sqlite3
import statistics
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from omega_core.vault_upgrade import (  # noqa: E402
    ensure_vault_schema,
    seed_past_fixes_from_git,
    sha256_text,
    vault_recall,
    vault_stats,
)

STOP = {
    "about", "which", "there", "their", "would", "could", "should", "other", "using", "where", "while",
    "these", "those", "after", "before", "between", "through", "because", "without", "within", "during",
    "under", "over", "more", "most", "some", "such", "than", "then", "them", "they", "this", "that",
    "with", "from", "have", "been", "will", "were", "what", "when", "your", "you", "our", "and", "for",
    "the", "are", "not", "but", "can", "all", "any", "into", "only", "also", "just", "like", "make",
    "made", "being", "does", "doing", "done", "each", "every", "both", "few", "many", "much",
    "own", "same", "very",
}


def resolve_db(raw: str | None) -> Path:
    if raw:
        return Path(raw).expanduser().resolve()
    home = os.environ.get("OMEGA_HOME")
    if home:
        return (Path(home) / "omega_vault.db").resolve()
    return (Path.home() / ".antigem" / "memory" / "omega_vault.db").resolve()


def connect(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def fts_query_old(query: str, max_terms: int = 8) -> str:
    toks = [t for t in re.split(r"[^\w\u4e00-\u9fff\u0400-\u04ff]+", query) if len(t) >= 2]
    return " OR ".join(f'"{t}"' for t in toks[:max_terms]) or f'"{query}"'


# ---------------------------------------------------------------------------
# baseline: pre-upgrade query paths
# ---------------------------------------------------------------------------
def phase_baseline(conn: sqlite3.Connection, queries: list[str]) -> dict:
    c = conn
    def chats_q(q):
        return c.execute(
            "SELECT rowid FROM chats_fts WHERE chats_fts MATCH ? "
            "ORDER BY bm25(chats_fts) LIMIT 5",
            (fts_query_old(q),),
        ).fetchall()

    def mem_q(q):
        return c.execute(
            "SELECT rowid FROM memories_fts WHERE memories_fts MATCH ? "
            "ORDER BY bm25(memories_fts) LIMIT 5",
            (fts_query_old(q),),
        ).fetchall()

    def search_memory(q):
        from omega_core.memory import KnowledgeFabric

        return KnowledgeFabric().search_memory(q, limit=5)

    def unified(q):
        from omega_core.power_tools import unified_recall

        return unified_recall(q, limit=5)

    def med(fn):
        xs = []
        for q in queries:
            t0 = time.perf_counter()
            with contextlib.suppress(Exception):
                fn(q)
            xs.append((time.perf_counter() - t0) * 1000.0)
        return round(statistics.median(xs), 3)

    return {
        "n_queries": len(queries),
        "chats_fts_median_ms": med(chats_q),
        "memories_fts_median_ms": med(mem_q),
        "search_memory_median_ms": med(search_memory),
        "unified_recall_median_ms": med(unified),
    }


# ---------------------------------------------------------------------------
# ground truth
# ---------------------------------------------------------------------------
def _rare_tokens(text: str, k: int = 4) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z0-9_-]{4,}", text or "")
    counts: dict[str, int] = {}
    for w in words:
        lw = w.lower()
        if len(lw) < 5 or lw in STOP:
            continue
        counts[lw] = counts.get(lw, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-len(kv[0]), kv[1], kv[0]))
    return [w for w, _ in ranked[:k]]


def build_targets(conn: sqlite3.Connection) -> list[dict]:
    targets: list[dict] = []
    try:
        for r in conn.execute("SELECT id, key, text, tags FROM memories"):
            targets.append(
                {"kind": "memory", "ref": r["key"], "title": r["key"],
                 "body": (r["text"] or "") + " " + (r["tags"] or "")}
            )
    except sqlite3.OperationalError:
        pass
    try:
        for r in conn.execute(
            "SELECT rowid, c0, c1, c2, c3 FROM chats_fts_content WHERE COALESCE(c3,'')<>''"
        ):
            targets.append(
                {"kind": "chat", "ref": str(r[0]), "title": r[2] or "chat",
                 "body": (r[3] or "") + " " + (r[4] or "")}
            )
    except sqlite3.OperationalError:
        pass
    try:
        for r in conn.execute(
            "SELECT id, symptom, root_cause, verified_fix FROM past_fixes"
        ):
            targets.append(
                {"kind": "past_fix", "ref": str(r["id"]), "title": r["symptom"] or "fix",
                 "body": " ".join(x for x in (r["symptom"], r["root_cause"], r["verified_fix"]) if x)}
            )
    except sqlite3.OperationalError:
        pass
    try:
        for r in conn.execute(
            "SELECT ref_id, body FROM vault_docs WHERE kind='doc'"
        ):
            targets.append(
                {"kind": "doc", "ref": r["ref_id"], "title": r["ref_id"],
                 "body": r["body"] or ""}
            )
    except sqlite3.OperationalError:
        pass
    return targets


def build_ground_truth(conn: sqlite3.Connection, n: int = 25) -> list[dict]:
    targets = build_targets(conn)
    by_kind: dict[str, list[dict]] = {}
    for t in targets:
        by_kind.setdefault(t["kind"], []).append(t)
    # Balanced allocation, then fill from the largest pools.
    alloc = {"memory": 8, "chat": 8, "past_fix": 5, "doc": 4}
    picked: list[dict] = []
    for kind, want in alloc.items():
        pool = sorted(by_kind.get(kind, []), key=lambda t: len(t["body"]), reverse=True)
        picked.extend(pool[:want])
    for kind in ("memory", "chat", "past_fix", "doc"):
        if len(picked) >= n:
            break
        for t in by_kind.get(kind, []):
            if t not in picked:
                picked.append(t)
                if len(picked) >= n:
                    break
    picked = picked[:n]
    truth: list[dict] = []
    for t in picked:
        toks = _rare_tokens(t["body"])
        if len(toks) < 2:
            toks = _rare_tokens(t["title"])
        if not toks:
            continue
        sha_row = conn.execute(
            "SELECT content_sha256 FROM vault_docs WHERE kind=? AND ref_id=?",
            (t["kind"], t["ref"]),
        ).fetchone()
        sha = sha_row[0] if sha_row else ""
        if sha:
            expected = {
                r[0]
                for r in conn.execute(
                    "SELECT ref_id FROM vault_docs WHERE kind=? AND content_sha256=?",
                    (t["kind"], sha),
                )
            }
        else:
            expected = {t["ref"]}
        truth.append(
            {"kind": t["kind"], "ref": t["ref"], "expected": sorted(expected),
             "query": " ".join(toks), "title": t["title"]}
        )
    return truth


def old_path_hit(query: str, kind: str, expected: set[str], title: str) -> bool:
    """Generous pre-upgrade baseline: target in any single-source top-5."""
    try:
        c = connect(resolve_db(None))
    except Exception:
        return False
    try:
        if kind == "memory":
            rows = c.execute(
                "SELECT key FROM memories_fts WHERE memories_fts MATCH ? "
                "ORDER BY bm25(memories_fts) LIMIT 5",
                (fts_query_old(query),),
            ).fetchall()
            return any(r[0] in expected for r in rows)
        if kind == "chat":
            rows = c.execute(
                "SELECT rowid FROM chats_fts WHERE chats_fts MATCH ? "
                "ORDER BY bm25(chats_fts) LIMIT 5",
                (fts_query_old(query),),
            ).fetchall()
            return any(str(r[0]) in expected for r in rows)
        if kind == "past_fix":
            from omega_core.memory import search_past_fixes

            rows = search_past_fixes(query, limit=5)
            return any(str(r.get("id")) in expected for r in rows)
        return False  # docs were never indexed in the old path
    except Exception:
        return False
    finally:
        c.close()


def phase_eval(conn: sqlite3.Connection, n: int = 25) -> dict:
    truth = build_ground_truth(conn, n=n)
    hits = 0
    mrr = 0.0
    lat: list[float] = []
    old_hits = 0
    rows: list[dict] = []
    for item in truth:
        expected = set(item["expected"])
        t0 = time.perf_counter()
        res = vault_recall(conn, item["query"], limit=5)
        dt = (time.perf_counter() - t0) * 1000.0
        lat.append(dt)
        rank = 0
        for i, h in enumerate(res.get("hits") or [], 1):
            if h.get("kind") == item["kind"] and h.get("ref_id") in expected:
                rank = i
                break
        if rank:
            hits += 1
            mrr += 1.0 / rank
        oh = old_path_hit(item["query"], item["kind"], expected, item["title"])
        if oh:
            old_hits += 1
        rows.append(
            {"kind": item["kind"], "query": item["query"],
             "expected": item["expected"][:3], "rank": rank, "old_hit": oh,
             "ms": round(dt, 3)}
        )
    med = round(statistics.median(lat), 3) if lat else 0.0
    p95 = round(sorted(lat)[int(len(lat) * 0.95) - 1], 3) if lat else 0.0
    return {
        "n": len(truth),
        "recall_at_5": round(hits / len(truth), 4) if truth else 0.0,
        "mrr": round(mrr / len(truth), 4) if truth else 0.0,
        "old_path_recall_at_5": round(old_hits / len(truth), 4) if truth else 0.0,
        "median_ms": med,
        "p95_ms": p95,
        "rows": rows,
    }


# ---------------------------------------------------------------------------
# idempotency + fuzz
# ---------------------------------------------------------------------------
def _index_fingerprint(conn: sqlite3.Connection) -> dict:
    fp: dict = {}
    fp["count"] = int(conn.execute("SELECT COUNT(*) FROM vault_docs").fetchone()[0])
    fp["sha_multiset"] = sha256_text(
        "\n".join(
            f"{r[0]}:{r[1]}:{r[2]}"
            for r in conn.execute(
                "SELECT kind, ref_id, content_sha256 FROM vault_docs "
                "ORDER BY kind, ref_id"
            )
        )
    )
    fp["fts_rows"] = int(conn.execute("SELECT COUNT(*) FROM vault_fts").fetchone()[0])
    fp["memories"] = int(conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0])
    fp["fixes"] = int(conn.execute("SELECT COUNT(*) FROM past_fixes").fetchone()[0])
    return fp


def phase_upgrade(conn: sqlite3.Connection, repo: Path, seed: bool) -> dict:
    first = ensure_vault_schema(conn, repo_root=repo, force=True)
    fp1 = _index_fingerprint(conn)
    second = ensure_vault_schema(conn, repo_root=repo, force=True)
    fp2 = _index_fingerprint(conn)
    seeded = None
    if seed:
        seeded = seed_past_fixes_from_git(conn, repo, "e0b938d..HEAD")
        fp1 = _index_fingerprint(conn)
        ensure_vault_schema(conn, repo_root=repo, force=False)
        fp2 = _index_fingerprint(conn)
    return {
        "first": first,
        "second": second,
        "idempotent": fp1 == fp2,
        "fingerprint": fp2,
        "seed": seeded,
    }


FUZZ = [
    "", " ", "*", '"', "'", "(", ")", "OR", "AND", "NEAR(",
    "a" * 10000, "中文查询测试", "Ошибка поиска", "null\x00byte",
    "'; DROP TABLE vault_docs;--", "../../" * 50, "%" * 1000,
    "\n\n\n", "0" * 5000,
    "FileNotFoundError: [Errno 2] No such file or directory: 'x'",
    "Traceback (most recent call last):", "SyntaxError:", "sqlite3.OperationalError",
    "😀🚀💥", "e" * 50000, "MATCH*", '"quoted phrase"', "-minus +plus",
    "a:b c:d", "\\x00\\x01",
]


def phase_fuzz(conn: sqlite3.Connection) -> dict:
    failures: list[str] = []
    slow: list[str] = []
    for q in FUZZ:
        t0 = time.perf_counter()
        try:
            vault_recall(conn, q, limit=5)
        except Exception as exc:  # noqa: BLE001 - fuzz must prove no raise
            failures.append(f"{q[:20]!r}: {type(exc).__name__}: {exc}")
        dt = (time.perf_counter() - t0) * 1000.0
        if dt > 100.0:
            slow.append(f"{q[:20]!r}: {dt:.1f}ms")
    still_there = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vault_docs'"
        ).fetchone()
    )
    return {
        "n": len(FUZZ),
        "failures": failures,
        "slow": slow,
        "vault_docs_alive": still_there,
        "ok": not failures and still_there and not slow,
    }


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--repo", default=str(REPO))
    ap.add_argument("--phase", choices=["baseline", "upgrade", "eval", "all"], default="all")
    ap.add_argument("--queries", type=int, default=25)
    ap.add_argument("--no-seed", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    db = resolve_db(args.db)
    repo = Path(args.repo).resolve()
    if not db.is_file():
        print(json.dumps({"ok": False, "error": f"db not found: {db}"}, indent=2))
        return 1
    conn = connect(db)
    t_start = time.perf_counter()
    out: dict = {"db": str(db), "repo": str(repo)}

    try:
        if args.phase in ("all", "upgrade"):
            out["upgrade"] = phase_upgrade(conn, repo, seed=not args.no_seed)
        if args.phase in ("all", "baseline"):
            # Pre-upgrade paths only make sense before the migration; on an
            # already-upgraded DB these tables still exist unchanged.
            queries = [
                "preflight fast path", "spill hook", "omega vault",
                "git worktree isolation", "FTS5 bm25 recall", "past fixes",
                "native binary", "sig verification", "taint probe",
                "unified recall", "chat handoff", "agent enforcement",
                "memory provenance", "sqlite integrity", "launch and land",
                "goldfish audit", "content sha256", "recency weighting",
                "document indexing", "sync triggers",
            ]
            out["baseline"] = phase_baseline(conn, queries)
        if args.phase in ("all", "eval"):
            out["stats"] = vault_stats(conn)
            out["eval"] = phase_eval(conn, n=args.queries)
            out["fuzz_idempotent"] = phase_fuzz(conn)
            fp1 = _index_fingerprint(conn)
            ensure_vault_schema(conn, repo_root=repo, force=True)
            fp2 = _index_fingerprint(conn)
            out["post_fuzz_idempotent"] = fp1 == fp2
    finally:
        conn.close()

    elapsed = round((time.perf_counter() - t_start) * 1000.0, 1)
    ev = out.get("eval") or {}
    st = out.get("stats") or {}
    checks = {
        "upgrade_idempotent": out.get("upgrade", {}).get("idempotent", True),
        "integrity_ok": st.get("integrity") == "ok",
        "recall_at_5_ge_0.80": (ev.get("recall_at_5") or 0.0) >= 0.80,
        "median_lt_10ms": (ev.get("median_ms") or 999.0) < 10.0,
        "fuzz_ok": out.get("fuzz_idempotent", {}).get("ok", True),
        "post_fuzz_idempotent": out.get("post_fuzz_idempotent", True),
        "no_duplicate_refs": st.get("duplicate_refs", 0) == 0,
    }
    out["checks"] = checks
    out["ok"] = all(checks.values())
    out["elapsed_ms"] = elapsed
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
