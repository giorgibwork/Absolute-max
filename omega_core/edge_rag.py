"""Native ARM64 NEON C++17 Vector + Hybrid BM25 RAG Engine (EdgeVDB v0.3.0 + NumPy).

Indexes Giorgi's live `~/.antigem/memory/omega_vault.db` (`memories`, `past_fixes`,
`vault_docs`, and optional `evidence`) into a persistent local EdgeVDB HNSW + BM25
store (`~/.antigem/memory/edgevdb_store`) for sub-millisecond offline semantic +
lexical retrieval with $0 API cost.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from omega_core import OmegaPaths, get_paths

_EDGEVDB_PY = Path.home() / "tools" / "edgevdb" / "python"
if _EDGEVDB_PY.is_dir() and str(_EDGEVDB_PY) not in sys.path:
    sys.path.insert(0, str(_EDGEVDB_PY))

_TOKEN_RX = re.compile(r"[a-z0-9_]{2,}", re.IGNORECASE)
DEFAULT_DIM = 384


def _load_edgevdb() -> Any | None:
    try:
        import edgevdb  # type: ignore

        return edgevdb
    except Exception:
        return None


def edgevdb_available() -> bool:
    ev = _load_edgevdb()
    if ev is None:
        return False
    try:
        return bool(ev.version())
    except Exception:
        return False


def fast_embed(text: str, dim: int = DEFAULT_DIM) -> list[float]:
    """Deterministic zero-API signed random-projection embedding (word + char n-grams)."""
    import numpy as np

    vec = np.zeros(dim, dtype=np.float32)
    low = (text or "").lower().strip()
    if not low:
        return vec.tolist()

    tokens = _TOKEN_RX.findall(low)
    features: list[tuple[str, float]] = []
    for tok in tokens[:256]:
        features.append((f"w:{tok}", 1.5))
        if len(tok) >= 4:
            for i in range(len(tok) - 2):
                features.append((f"c3:{tok[i:i+3]}", 0.7))
    for i in range(min(len(tokens) - 1, 128)):
        features.append((f"b:{tokens[i]}_{tokens[i+1]}", 1.2))

    for feat, weight in features:
        h = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(h, "little")
        idx = val % dim
        sign = 1.0 if ((val >> 16) & 1) == 0 else -1.0
        vec[idx] += sign * weight

    norm = float(np.linalg.norm(vec))
    if norm > 1e-8:
        vec /= norm
    return vec.tolist()


def default_store_dir(paths: OmegaPaths | None = None) -> Path:
    p = paths or get_paths()
    return Path(p.vault_db).parent / "edgevdb_store"


def sync_vault_to_edgevdb(
    *,
    vault_db: str | Path | None = None,
    storage_dir: str | Path | None = None,
    include_evidence: bool = False,
    max_rows: int = 1500,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Index live `omega_vault.db` records into native ARM64 EdgeVDB HNSW+BM25 store."""
    ev = _load_edgevdb()
    if ev is None:
        return {"ok": False, "error": "edgevdb_not_installed"}

    p = paths or get_paths()
    db_path = Path(vault_db) if vault_db else Path(p.vault_db)
    if not db_path.is_file():
        return {"ok": False, "error": f"vault_db_missing:{db_path}"}

    store = Path(storage_dir) if storage_dir else default_store_dir(p)
    staging = store.parent / f".{store.name}.staging_{os.getpid()}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    records: list[tuple[int, str]] = []
    conn = sqlite3.connect(str(db_path))
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        doc_seq = 1
        if "memories" in tables:
            for key, tags, txt in conn.execute(
                "SELECT key, COALESCE(tags,''), COALESCE(text,'') FROM memories WHERE COALESCE(status,'active') != 'deleted'"
            ):
                body = f"[MEMORY:{key}] ({tags}) {txt}".strip()
                if body:
                    records.append((doc_seq, body[:2000]))
                    doc_seq += 1
        if "past_fixes" in tables:
            for sym, rc, fix in conn.execute(
                "SELECT COALESCE(symptom,''), COALESCE(root_cause,''), COALESCE(verified_fix,'') FROM past_fixes"
            ):
                body = f"[PAST_FIX] Symptom: {sym} | Cause: {rc} | Fix: {fix}".strip()
                if body:
                    records.append((doc_seq, body[:2000]))
                    doc_seq += 1
        if "vault_docs" in tables:
            rem = max(0, max_rows - len(records))
            if rem > 0:
                for kind, title, body_txt in conn.execute(
                    "SELECT COALESCE(kind,'doc'), COALESCE(title,''), COALESCE(body,'') FROM vault_docs ORDER BY id DESC LIMIT ?",
                    (rem,),
                ):
                    body = f"[VAULT:{kind}] {title} — {body_txt}".strip()
                    if body:
                        records.append((doc_seq, body[:2000]))
                        doc_seq += 1
        if include_evidence and "evidence" in tables:
            rem = max(0, max_rows - len(records))
            if rem > 0:
                for claim, loc in conn.execute(
                    "SELECT COALESCE(claim_text,''), COALESCE(locator,'') FROM evidence ORDER BY rowid DESC LIMIT ?",
                    (rem,),
                ):
                    body = f"[EVIDENCE] {claim} ({loc})".strip()
                    if body:
                        records.append((doc_seq, body[:2000]))
                        doc_seq += 1
    finally:
        conn.close()

    ed = ev.EdgeVDB(str(staging))
    try:
        for doc_id, text in records:
            emb = fast_embed(text, dim=DEFAULT_DIM)
            ed.insert_chunk(text, emb, doc_id=doc_id, page_number=0)
        ed.save()
    finally:
        ed.close()

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    meta = {
        "engine": f"EdgeVDB-{ev.version()}",
        "indexed": len(records),
        "dim": DEFAULT_DIM,
        "vault_db": str(db_path),
        "synced_at": int(time.time()),
        "elapsed_ms": elapsed_ms,
    }
    (staging / "omega_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    # Atomic swap into live store directory
    old_bak = store.parent / f".{store.name}.old_{os.getpid()}"
    if old_bak.exists():
        shutil.rmtree(old_bak, ignore_errors=True)
    if store.exists():
        os.replace(store, old_bak)
    os.replace(staging, store)
    if old_bak.exists():
        shutil.rmtree(old_bak, ignore_errors=True)

    return {
        "ok": True,
        "storage_dir": str(store),
        **meta,
    }


def query_edgevdb(
    query: str,
    *,
    top_k: int = 5,
    mode: str = "hybrid",
    storage_dir: str | Path | None = None,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Query the persistent native ARM64 EdgeVDB store (hybrid vector+BM25 or bm25)."""
    ev = _load_edgevdb()
    if ev is None:
        return {"ok": False, "error": "edgevdb_not_installed", "hits": []}

    p = paths or get_paths()
    store = Path(storage_dir) if storage_dir else default_store_dir(p)
    if not store.is_dir():
        return {"ok": False, "error": "edgevdb_store_not_synced", "hits": []}

    t_open = time.perf_counter()
    ed = ev.EdgeVDB(str(store))
    try:
        t_q = time.perf_counter()
        if mode == "bm25":
            res = ed.query_bm25(query, top_k=int(top_k))
        else:
            emb = fast_embed(query, dim=DEFAULT_DIM)
            res = ed.query_vector(emb, query_text=query, top_k=int(top_k))
        query_ms = round((time.perf_counter() - t_q) * 1000.0, 3)
        raw_hits = res.to_list() if hasattr(res, "to_list") else []
        if hasattr(res, "free"):
            res.free()
    finally:
        ed.close()
    total_ms = round((time.perf_counter() - t_open) * 1000.0, 2)

    hits: list[dict[str, Any]] = []
    for h in raw_hits:
        if isinstance(h, dict):
            sc = round(float(h.get("score", 0.0)), 4)
            if sc <= 0.0:
                continue
            hits.append({
                "chunk_id": h.get("chunk_id"),
                "doc_id": h.get("doc_id"),
                "score": sc,
                "text": str(h.get("text") or "")[:400],
            })
        else:
            sc = round(float(getattr(h, "score", 0.0)), 4)
            if sc <= 0.0:
                continue
            hits.append({
                "chunk_id": getattr(h, "chunk_id", None),
                "doc_id": getattr(h, "doc_id", None),
                "score": sc,
                "text": str(getattr(h, "text", ""))[:400],
            })
    hits = hits[: int(top_k)]

    return {
        "ok": True,
        "engine": f"EdgeVDB-{ev.version()}",
        "mode": mode,
        "query": query,
        "count": len(hits),
        "query_ms": query_ms,
        "total_ms": total_ms,
        "hits": hits,
    }


def edge_rag_status(*, storage_dir: str | Path | None = None, paths: OmegaPaths | None = None) -> dict[str, Any]:
    ev = _load_edgevdb()
    p = paths or get_paths()
    store = Path(storage_dir) if storage_dir else default_store_dir(p)
    meta_path = store / "omega_meta.json"
    meta: dict[str, Any] = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    return {
        "ok": ev is not None,
        "available": ev is not None,
        "version": ev.version() if ev is not None else "",
        "synced": meta_path.is_file(),
        "indexed": int(meta.get("indexed") or 0),
        "storage_dir": str(store),
    }
