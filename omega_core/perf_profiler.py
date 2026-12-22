#!/usr/bin/env python3
"""OMEGA APEX Phase II — Iteration 16: Extreme Performance & Simplification Profiler.

Pure-stdlib empirical profiler measuring OMEGA's real hot paths with ZERO mocks
and isolated temporary OMEGA_HOME directories so live user state is never mutated:
  - cold_startup_ms: subprocess `python3 -c "import omega_core"`
  - warm_local_routing_ms: `omega_core.router.route_invocation` + `omega_core.maximizer.maximize_request`
  - indexed_context_retrieval_ms: `StructureAwareRetriever` + SQLite FTS5 corpus/vault queries
  - repeat_hook_overhead_cut_pct & duplicate_context_injection_cut_pct:
      `adapters/antigem/pre_invocation_router.py` Turn 1 vs Turns 2..5
  - sqlite_wal_ops_ms: SQLite WAL read/write latency distribution
  - serialization_ms: JSON dump/load on realistic mission contracts
  - daemon_health_ms: live HTTP GET to `127.0.0.1:4444/api/health` with Bearer auth
  - rss_peak_kb & storage_footprint: process peak RSS + repo/state footprint
  - replay_network_dedup: zero redundant network calls on cache replay
  - idle_wakelock_audit: static AST scan of `omega_core/daemon.py` & `exocortex/`
"""
from __future__ import annotations

import argparse
import ast
from collections.abc import Callable
from datetime import UTC, datetime
import json
import math
import os
from pathlib import Path
import platform
import re
import resource
import socket
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any
import urllib.error
import urllib.request

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_WAIT_OR_SLEEP_NAMES = frozenset({
    "sleep",
    "wait",
    "waitpid",
    "accept",
    "recv",
    "recvfrom",
    "recv_into",
    "select",
    "poll",
    "epoll",
    "kqueue",
    "acquire",
    "get",
    "input",
    "readline",
    "readlines",
    "communicate",
    "join",
})


def _percentile(sorted_samples: list[float], pct: float) -> float:
    if not sorted_samples:
        return 0.0
    if len(sorted_samples) == 1:
        return sorted_samples[0]
    rank = (len(sorted_samples) - 1) * (pct / 100.0)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return sorted_samples[lo]
    frac = rank - lo
    return sorted_samples[lo] * (1.0 - frac) + sorted_samples[hi] * frac


def measure_distribution(
    fn: Callable[[], Any],
    iterations: int = 15,
    warmup: int = 2,
) -> dict[str, Any]:
    """Time `fn()` across `warmup` + `iterations` calls and return latency stats in ms."""
    if iterations < 1:
        raise ValueError("iterations must be >= 1")
    if warmup < 0:
        raise ValueError("warmup must be >= 0")

    for _ in range(warmup):
        fn()

    samples: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        fn()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        samples.append(round(elapsed_ms, 4))

    ordered = sorted(samples)
    return {
        "iterations": iterations,
        "warmup": warmup,
        "median_ms": round(float(statistics.median(ordered)), 4),
        "p95_ms": round(float(_percentile(ordered, 95.0)), 4),
        "worst_ms": round(float(ordered[-1]), 4),
        "mean_ms": round(float(statistics.fmean(ordered)), 4),
        "min_ms": round(float(ordered[0]), 4),
        "samples": samples,
    }


def profile_cold_startup(
    repo_root: Path | None = None,
    *,
    iterations: int = 7,
    warmup: int = 1,
) -> dict[str, Any]:
    """Measure fresh subprocess `python3 -c 'import omega_core'` latency."""
    root = Path(repo_root) if repo_root else REPO_ROOT
    with tempfile.TemporaryDirectory(prefix="omega_perf_cold_") as td:
        env = dict(os.environ)
        env["OMEGA_HOME"] = td
        env["PYTHONPATH"] = str(root)
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        def _spawn() -> None:
            proc = subprocess.run(
                [sys.executable, "-c", "import omega_core"],
                cwd=str(root),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"cold import failed rc={proc.returncode}: {proc.stderr.strip()}")

        stats = measure_distribution(_spawn, iterations=iterations, warmup=warmup)
    stats["command"] = "python3 -c 'import omega_core'"
    return stats


def profile_warm_local_routing(
    *,
    iterations: int = 15,
    warmup: int = 2,
) -> dict[str, Any]:
    """Measure warm `omega_core.router.route_invocation` and `maximizer.maximize_request` latency."""
    from omega_core import get_paths
    from omega_core.maximizer import maximize_request
    from omega_core.router import route_invocation

    prompts = (
        "Optimize SQLite WAL latency and FTS5 retrieval in omega_core",
        "Debug intermittent hook timeout in pre_invocation_router.py",
        "Verify principal floor constraints and free-first routing on local daemon",
        "Inspect StructureAwareRetriever section boundary precision on Phase 2 plan",
        "Profile memory footprint and startup overhead of omega_core modules",
    )

    with tempfile.TemporaryDirectory(prefix="omega_perf_route_") as td:
        paths = get_paths(td)
        route_idx = 0
        max_idx = 0

        def _run_router() -> None:
            nonlocal route_idx
            prompt = prompts[route_idx % len(prompts)]
            cid = f"perf_route_{route_idx}"
            route_idx += 1
            out = route_invocation(
                {"conversationId": cid, "lastUserInput": prompt},
                paths=paths,
            )
            if not isinstance(out, dict):
                raise RuntimeError("route_invocation returned non-dict")

        def _run_maximizer() -> None:
            nonlocal max_idx
            prompt = prompts[max_idx % len(prompts)]
            max_idx += 1
            out = maximize_request(prompt, paths=paths)
            if not out.get("ok"):
                raise RuntimeError("maximize_request returned non-ok")

        router_stats = measure_distribution(_run_router, iterations=iterations, warmup=warmup)
        maximizer_stats = measure_distribution(_run_maximizer, iterations=iterations, warmup=warmup)

    combined_p95 = round(max(router_stats["p95_ms"], maximizer_stats["p95_ms"]), 4)
    combined_median = round(max(router_stats["median_ms"], maximizer_stats["median_ms"]), 4)
    combined_worst = round(max(router_stats["worst_ms"], maximizer_stats["worst_ms"]), 4)
    combined_mean = round((router_stats["mean_ms"] + maximizer_stats["mean_ms"]) / 2.0, 4)

    return {
        "median_ms": combined_median,
        "p95_ms": combined_p95,
        "worst_ms": combined_worst,
        "mean_ms": combined_mean,
        "target_p95_ms": 100.0,
        "passed": combined_p95 <= 100.0,
        "router_route_invocation": router_stats,
        "maximizer_maximize_request": maximizer_stats,
    }


def _load_structured_doc(root: Path) -> str:
    for rel in ("OMEGA_APEX_PHASE2_PLAN.md", "docs/OMEGA_APEX_MASTER_PLAN.md", "README.md"):
        candidate = root / rel
        if candidate.is_file():
            txt = candidate.read_text(encoding="utf-8", errors="replace")
            if len(txt) >= 400 and "#" in txt:
                return txt
    return (
        "# OMEGA Core Manual\n"
        "## 1. SQLite WAL Tuning\nPRAGMA journal_mode=WAL and synchronous=NORMAL.\n"
        "## 2. FTS5 Indexing\nBM25 ranking with multilingual tokenization.\n"
        "## 3. Hook Deduplication\nFast hash-check skips unchanged repeat invocations.\n"
    )


def profile_indexed_context_retrieval(
    repo_root: Path | None = None,
    *,
    iterations: int = 15,
    warmup: int = 2,
) -> dict[str, Any]:
    """Measure `StructureAwareRetriever` and SQLite FTS5 indexed retrieval latency."""
    from omega_core import get_paths
    from omega_core.corpus_store import _corpus_conn, query_local_corpus
    from omega_core.memory import KnowledgeFabric
    from omega_core.research_institution import StructureAwareRetriever

    root = Path(repo_root) if repo_root else REPO_ROOT
    doc_text = _load_structured_doc(root)
    retriever = StructureAwareRetriever(doc_text, source_id="phase2_spec")
    struct_queries = (
        "Extreme Performance Simplification warm local routing p95",
        "Research Institution evidence lineage StructureAwareRetriever",
        "MissionKernel lifecycle crash recovery leases",
        "Personal Intelligence Memory counterfactual test",
        "Anti-Goodhart evaluator protection",
    )

    s_idx = 0
    struct_hits_seen = 0

    def _run_struct() -> None:
        nonlocal s_idx, struct_hits_seen
        q = struct_queries[s_idx % len(struct_queries)]
        s_idx += 1
        res = retriever.retrieve(q, top_k=3, follow_cross_refs=True)
        hits = res.get("results") or []
        if hits:
            struct_hits_seen += 1

    struct_stats = measure_distribution(_run_struct, iterations=iterations, warmup=warmup)

    with tempfile.TemporaryDirectory(prefix="omega_perf_fts_") as td:
        corpus_db = os.path.join(td, "omega_corpus.db")
        conn = _corpus_conn(corpus_db, read_only=False)
        now = int(time.time())
        seed_docs = [
            (
                f"https://docs.example.org/omega/{i}",
                "sqlite_docs" if i % 2 == 0 else "arxiv_systems",
                f"OMEGA Performance Note {i}: SQLite WAL FTS5 BM25 Latency",
                "2026-12-01",
                (
                    f"Document {i} details SQLite WAL checkpoint overhead, FTS5 inverted index BM25 scoring, "
                    f"TitleTrie hierarchical retrieval, and hook KV-cache prefix stability for OMEGA APEX."
                ),
                now - i,
                "primary" if i % 3 else "hostile",
            )
            for i in range(25)
        ]
        conn.executemany(
            """
            INSERT OR IGNORE INTO docs(url, source, title, published, text, fetched_at, lane)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            seed_docs,
        )
        conn.commit()
        conn.close()

        c_idx = 0
        corpus_hits_seen = 0
        corpus_queries = (
            "SQLite WAL FTS5 BM25 latency",
            "TitleTrie hierarchical retrieval",
            "hook KV-cache prefix stability",
        )

        def _run_corpus_fts() -> None:
            nonlocal c_idx, corpus_hits_seen
            q = corpus_queries[c_idx % len(corpus_queries)]
            c_idx += 1
            res = query_local_corpus(q, db_path=corpus_db, top_k=5)
            if res.get("top_hits"):
                corpus_hits_seen += 1

        corpus_stats = measure_distribution(_run_corpus_fts, iterations=iterations, warmup=warmup)

        paths = get_paths(os.path.join(td, "omega_home"))
        kf = KnowledgeFabric(paths)
        for i in range(12):
            kf.add_memory(
                key=f"perf_mem_{i}",
                text=(
                    f"Memory {i}: WAL journal mode with 64MB mmap and FTS5 content tables "
                    f"keeps indexed context retrieval under 100ms p95."
                ),
                tags="sqlite wal fts5 performance",
                task_family="os",
            )

        v_idx = 0
        vault_hits_seen = 0

        def _run_vault_fts() -> None:
            nonlocal v_idx, vault_hits_seen
            q = corpus_queries[v_idx % len(corpus_queries)]
            v_idx += 1
            hits = kf.search_memory(q, task_family="os", limit=5)
            if hits:
                vault_hits_seen += 1

        vault_stats = measure_distribution(_run_vault_fts, iterations=iterations, warmup=warmup)

    combined_p95 = round(
        max(struct_stats["p95_ms"], corpus_stats["p95_ms"], vault_stats["p95_ms"]),
        4,
    )
    combined_median = round(
        max(struct_stats["median_ms"], corpus_stats["median_ms"], vault_stats["median_ms"]),
        4,
    )
    combined_worst = round(
        max(struct_stats["worst_ms"], corpus_stats["worst_ms"], vault_stats["worst_ms"]),
        4,
    )
    combined_mean = round(
        (struct_stats["mean_ms"] + corpus_stats["mean_ms"] + vault_stats["mean_ms"]) / 3.0,
        4,
    )
    hits_verified = struct_hits_seen > 0 and corpus_hits_seen > 0 and vault_hits_seen > 0

    return {
        "median_ms": combined_median,
        "p95_ms": combined_p95,
        "worst_ms": combined_worst,
        "mean_ms": combined_mean,
        "target_p95_ms": 100.0,
        "hits_verified": hits_verified,
        "passed": hits_verified and combined_p95 <= 100.0,
        "structure_aware_retriever": struct_stats,
        "sqlite_fts5_corpus": corpus_stats,
        "sqlite_fts5_vault": vault_stats,
    }


def _extract_injected_chars(stdout_text: str) -> tuple[int, int]:
    """Return (stdout_chars, system_message_chars) from pre_invocation_router output."""
    stripped = stdout_text.strip()
    stdout_chars = len(stripped)
    if not stripped:
        return 0, 0
    data = json.loads(stripped)
    if not isinstance(data, dict):
        return stdout_chars, 0
    steps = data.get("injectSteps") or []
    sys_chars = 0
    if isinstance(steps, list):
        for step in steps:
            if isinstance(step, dict):
                sm = step.get("systemMessage")
                if isinstance(sm, dict):
                    sys_chars += len(str(sm.get("systemMessage") or ""))
                elif isinstance(sm, str):
                    sys_chars += len(sm)
    return stdout_chars, sys_chars


def profile_hook_overhead_and_injection(repo_root: Path | None = None) -> dict[str, Any]:
    """Run `adapters/antigem/pre_invocation_router.py` Turn 1 vs Turns 2..5 in isolated OMEGA_HOME."""
    root = Path(repo_root) if repo_root else REPO_ROOT
    hook_script = root / "adapters" / "antigem" / "pre_invocation_router.py"
    if not hook_script.is_file():
        raise FileNotFoundError(f"Missing hook script: {hook_script}")

    payload = json.dumps({
        "conversationId": "default",
        "lastUserInput": "Optimize SQLite WAL write amplification and FTS5 retrieval in omega_core",
    })

    turns: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="omega_perf_hook_") as td:
        env = dict(os.environ)
        env["OMEGA_HOME"] = td
        env["OMEGA_REPO"] = str(root)

        for turn_num in range(1, 6):
            t0 = time.perf_counter()
            proc = subprocess.run(
                [sys.executable, str(hook_script)],
                input=payload,
                text=True,
                capture_output=True,
                env=env,
                cwd=str(root),
                timeout=20,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if proc.returncode != 0:
                raise RuntimeError(
                    f"pre_invocation_router turn {turn_num} failed rc={proc.returncode}: {proc.stderr.strip()}"
                )
            stdout_chars, sys_chars = _extract_injected_chars(proc.stdout)
            turns.append({
                "turn": turn_num,
                "elapsed_ms": round(elapsed_ms, 4),
                "stdout_chars": stdout_chars,
                "injected_context_chars": sys_chars,
            })

    t1 = turns[0]
    repeats = turns[1:]
    repeat_latencies = sorted(r["elapsed_ms"] for r in repeats)
    repeat_mean_ms = statistics.fmean(repeat_latencies)
    repeat_mean_ctx_chars = statistics.fmean(r["injected_context_chars"] for r in repeats)
    repeat_mean_stdout_chars = statistics.fmean(r["stdout_chars"] for r in repeats)

    repeat_hook_cut_pct = ((t1["elapsed_ms"] - repeat_mean_ms) / t1["elapsed_ms"]) * 100.0 if t1["elapsed_ms"] > 0 else 0.0

    if t1["injected_context_chars"] > 0:
        dup_ctx_cut_pct = (
            (t1["injected_context_chars"] - repeat_mean_ctx_chars) / t1["injected_context_chars"]
        ) * 100.0
    elif t1["stdout_chars"] > 0:
        dup_ctx_cut_pct = ((t1["stdout_chars"] - repeat_mean_stdout_chars) / t1["stdout_chars"]) * 100.0
    else:
        dup_ctx_cut_pct = 0.0

    stdout_cut_pct = (
        ((t1["stdout_chars"] - repeat_mean_stdout_chars) / t1["stdout_chars"]) * 100.0
        if t1["stdout_chars"] > 0
        else 0.0
    )

    repeat_hook_cut_pct = round(repeat_hook_cut_pct, 2)
    dup_ctx_cut_pct = round(dup_ctx_cut_pct, 2)

    return {
        "turn1_ms": t1["elapsed_ms"],
        "repeat_turns_mean_ms": round(repeat_mean_ms, 4),
        "repeat_turns_median_ms": round(float(statistics.median(repeat_latencies)), 4),
        "repeat_turns_p95_ms": round(float(_percentile(repeat_latencies, 95.0)), 4),
        "repeat_turns_worst_ms": round(float(repeat_latencies[-1]), 4),
        "turn1_injected_chars": t1["injected_context_chars"],
        "repeat_turns_mean_injected_chars": round(repeat_mean_ctx_chars, 2),
        "turn1_stdout_chars": t1["stdout_chars"],
        "repeat_turns_mean_stdout_chars": round(repeat_mean_stdout_chars, 2),
        "repeat_hook_overhead_cut_pct": repeat_hook_cut_pct,
        "duplicate_context_injection_cut_pct": dup_ctx_cut_pct,
        "stdout_reduction_pct": round(stdout_cut_pct, 2),
        "target_repeat_hook_cut_pct": 50.0,
        "target_duplicate_injection_cut_pct": 80.0,
        "passed_repeat_hook_cut": repeat_hook_cut_pct >= 50.0,
        "passed_duplicate_injection_cut": dup_ctx_cut_pct >= 80.0,
        "turns": turns,
    }


def profile_sqlite_wal_ops(
    *,
    iterations: int = 15,
    warmup: int = 2,
) -> dict[str, Any]:
    """Measure isolated SQLite WAL read/write latency using `omega_core.tune_sqlite`."""
    from omega_core import tune_sqlite

    with tempfile.TemporaryDirectory(prefix="omega_perf_wal_") as td:
        db_path = os.path.join(td, "perf_wal.db")
        conn = sqlite3.connect(db_path, timeout=5.0)
        try:
            tune_sqlite(conn, read_only=False)
            journal_mode = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
            conn.execute(
                "CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL, updated_at INTEGER NOT NULL)"
            )
            conn.commit()

            w_idx = 0

            def _write_op() -> None:
                nonlocal w_idx
                key = f"k_{w_idx % 64}"
                val = f"payload_{w_idx}_{'x' * 128}"
                w_idx += 1
                conn.execute(
                    """
                    INSERT INTO kv(k, v, updated_at) VALUES (?, ?, ?)
                    ON CONFLICT(k) DO UPDATE SET v = excluded.v, updated_at = excluded.updated_at
                    """,
                    (key, val, int(time.time())),
                )
                conn.commit()

            r_idx = 0

            def _read_op() -> None:
                nonlocal r_idx
                key = f"k_{r_idx % 64}"
                r_idx += 1
                row = conn.execute("SELECT v FROM kv WHERE k = ?", (key,)).fetchone()
                if row is None:
                    raise RuntimeError(f"missing seeded key {key}")

            write_stats = measure_distribution(_write_op, iterations=iterations, warmup=warmup)
            for i in range(64):
                conn.execute(
                    "INSERT OR IGNORE INTO kv(k, v, updated_at) VALUES (?, ?, ?)",
                    (f"k_{i}", f"seed_{i}", int(time.time())),
                )
            conn.commit()
            read_stats = measure_distribution(_read_op, iterations=iterations, warmup=warmup)
        finally:
            conn.close()

    combined_p95 = round(max(write_stats["p95_ms"], read_stats["p95_ms"]), 4)
    combined_median = round(max(write_stats["median_ms"], read_stats["median_ms"]), 4)
    combined_worst = round(max(write_stats["worst_ms"], read_stats["worst_ms"]), 4)
    combined_mean = round((write_stats["mean_ms"] + read_stats["mean_ms"]) / 2.0, 4)

    return {
        "journal_mode": journal_mode,
        "median_ms": combined_median,
        "p95_ms": combined_p95,
        "worst_ms": combined_worst,
        "mean_ms": combined_mean,
        "target_p95_ms": 50.0,
        "passed": journal_mode == "wal" and combined_p95 <= 50.0,
        "write": write_stats,
        "read": read_stats,
    }


def profile_serialization(
    *,
    iterations: int = 15,
    warmup: int = 2,
) -> dict[str, Any]:
    """Measure JSON dumps/loads round-trip latency on realistic mission contracts."""
    from omega_core import get_paths
    from omega_core.maximizer import maximize_request

    with tempfile.TemporaryDirectory(prefix="omega_perf_ser_") as td:
        paths = get_paths(td)
        contract = maximize_request(
            "Build SQLite WAL telemetry + FTS5 benchmark harness with <=100ms p95 latency",
            paths=paths,
        )
    contract["tasks"] = [
        {
            "task_id": f"tsk_{i:03d}",
            "title": f"Verify deterministic module invariant {i}",
            "status": "VERIFIED" if i % 2 == 0 else "ACTIVE",
            "receipts": [{"exit_code": 0, "bytes": 1024 * (i + 1)}],
        }
        for i in range(12)
    ]

    encoded_sample = json.dumps(contract, ensure_ascii=False)
    payload_bytes = len(encoded_sample.encode("utf-8"))

    def _roundtrip() -> None:
        raw = json.dumps(contract, ensure_ascii=False)
        decoded = json.loads(raw)
        if decoded.get("original_request") != contract.get("original_request"):
            raise RuntimeError("JSON round-trip mismatch")

    stats = measure_distribution(_roundtrip, iterations=iterations, warmup=warmup)
    stats["payload_bytes"] = payload_bytes
    stats["passed"] = stats["p95_ms"] <= 25.0
    return stats


def profile_daemon_health(
    url: str = "http://127.0.0.1:4444/api/health",
    *,
    iterations: int = 15,
    warmup: int = 2,
    timeout_s: float = 1.5,
) -> dict[str, Any]:
    """Measure live HTTP GET latency to `127.0.0.1:4444/api/health` with Bearer auth."""
    from omega_core.daemon_auth import auth_headers

    headers = auth_headers()
    last_payload: dict[str, Any] = {}
    status_code = 0

    def _probe_once() -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            code = int(getattr(resp, "status", 200))
            body = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(body) if body.strip() else {}
            return code, parsed if isinstance(parsed, dict) else {"raw": parsed}

    try:
        status_code, last_payload = _probe_once()
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        return {
            "url": url,
            "available": False,
            "ok": False,
            "status_code": status_code,
            "error": f"{type(exc).__name__}: {exc}",
            "median_ms": None,
            "p95_ms": None,
            "worst_ms": None,
            "mean_ms": None,
            "samples": [],
            "passed": False,
        }

    def _timed_probe() -> None:
        nonlocal status_code, last_payload
        status_code, last_payload = _probe_once()
        if status_code != 200:
            raise RuntimeError(f"daemon health HTTP {status_code}")

    stats = measure_distribution(_timed_probe, iterations=iterations, warmup=warmup)
    healthy = status_code == 200 and bool(last_payload.get("ok"))
    stats.update({
        "url": url,
        "available": True,
        "ok": healthy,
        "status_code": status_code,
        "engine": last_payload.get("engine"),
        "services_count": len(last_payload.get("services") or []) if isinstance(last_payload.get("services"), list) else None,
        "target_p95_ms": 100.0,
        "passed": healthy and stats["p95_ms"] <= 100.0,
    })
    return stats


def _dir_size(path: Path, *, skip_names: frozenset[str] = frozenset()) -> tuple[int, int]:
    """Return (file_count, total_bytes) recursively without following symlinks."""
    if not path.exists():
        return 0, 0
    files = 0
    total = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if entry.name in skip_names:
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            files += 1
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return files, total


def profile_memory_and_storage(repo_root: Path | None = None) -> dict[str, Any]:
    """Capture process peak RSS (KB) and repo/state disk footprint."""
    root = Path(repo_root) if repo_root else REPO_ROOT
    rss_kb = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)

    breakdown: dict[str, dict[str, Any]] = {}
    for sub in ("omega_core", "adapters", "exocortex", "tests", "native"):
        cnt, b = _dir_size(root / sub, skip_names=frozenset({"__pycache__", ".pytest_cache", "target"}))
        breakdown[sub] = {"files": cnt, "bytes": b, "mb": round(b / (1024 * 1024), 3)}

    repo_files, repo_bytes = _dir_size(
        root,
        skip_names=frozenset({".git", "__pycache__", ".venv", ".pytest_cache", "target"}),
    )
    _, git_bytes = _dir_size(root / ".git")

    antigem_dir = Path.home() / ".antigem"
    state_files, state_bytes = _dir_size(antigem_dir, skip_names=frozenset({"__pycache__"}))

    return {
        "rss_peak_kb": rss_kb,
        "rss_peak_mb": round(rss_kb / 1024.0, 2),
        "repo_working_tree": {
            "files": repo_files,
            "bytes": repo_bytes,
            "mb": round(repo_bytes / (1024 * 1024), 3),
        },
        "repo_git_bytes": git_bytes,
        "repo_git_mb": round(git_bytes / (1024 * 1024), 3),
        "repo_breakdown": breakdown,
        "live_antigem_state": {
            "exists": antigem_dir.is_dir(),
            "files": state_files,
            "bytes": state_bytes,
            "mb": round(state_bytes / (1024 * 1024), 3),
        },
    }


def profile_replay_network_dedup() -> dict[str, Any]:
    """Verify zero redundant network calls on cache replay (`ResearchEngine` + `research_institution`)."""
    from omega_core import get_paths
    from omega_core.memory import KnowledgeFabric
    from omega_core.research import ResearchEngine
    from omega_core.research_institution import deduplicate_evidence_lineage

    test_url = "https://sqlite.org/wal.html"
    orig_create_conn = socket.create_connection
    orig_urlopen = urllib.request.urlopen
    network_attempts: list[str] = []

    def _counted_create_connection(address: Any, *args: Any, **kwargs: Any) -> Any:
        network_attempts.append(f"socket:{address}")
        return orig_create_conn(address, *args, **kwargs)

    def _counted_urlopen(url: Any, *args: Any, **kwargs: Any) -> Any:
        network_attempts.append(f"urlopen:{getattr(url, 'full_url', url)}")
        return orig_urlopen(url, *args, **kwargs)

    with tempfile.TemporaryDirectory(prefix="omega_perf_replay_") as td:
        paths = get_paths(td)
        kf = KnowledgeFabric(paths)
        kf.record_evidence(
            claim_text="SQLite WAL mode preserves concurrent readers alongside a single writer.",
            source_id="sqlite_docs",
            locator=test_url,
            content_sample="Write-Ahead Logging allows concurrent read transactions without blocking writers.",
            source_type="primary",
            retrieval_scope="full_page",
            support_type="supports",
            verification_method="direct_inspect",
            verification_status="verified",
        )

        engine = ResearchEngine(paths=paths)
        t0 = time.perf_counter()
        socket.create_connection = _counted_create_connection  # type: ignore[assignment]
        urllib.request.urlopen = _counted_urlopen  # type: ignore[assignment]
        try:
            res = engine.run(
                "SQLite WAL concurrent reader replay verification",
                urls=[test_url, test_url],
                live_search=False,
                offline=False,
            )
        finally:
            socket.create_connection = orig_create_conn  # type: ignore[assignment]
            urllib.request.urlopen = orig_urlopen  # type: ignore[assignment]
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 4)

    lineage = deduplicate_evidence_lineage([
        {
            "url": "https://mirror-a.example.org/wal",
            "title": "SQLite WAL benchmarks",
            "snippet": "SQLite WAL mode achieves 42000 writes/sec with synchronous NORMAL.",
            "published": "2026-10-01",
            "origin_url": test_url,
        },
        {
            "url": "https://mirror-b.example.org/wal",
            "title": "SQLite WAL benchmarks (reprint)",
            "snippet": "SQLite WAL mode achieves 42000 writes/sec with synchronous NORMAL.",
            "published": "2026-10-02",
            "origin_url": test_url,
        },
    ])

    cache_hits = int(res.get("verification_cache_hits") or 0)
    fetched = int(res.get("primary_pages_fetched") or 0)
    dups_dropped = int(res.get("duplicates_dropped") or 0)
    collapsed = int(lineage.get("syndicated_duplicates_collapsed") or 0)

    passed = (
        len(network_attempts) == 0
        and cache_hits >= 1
        and fetched == 0
        and dups_dropped >= 1
        and collapsed >= 1
    )

    return {
        "passed": passed,
        "network_calls_attempted": len(network_attempts),
        "network_attempts": network_attempts,
        "verification_cache_hits": cache_hits,
        "primary_pages_fetched": fetched,
        "duplicates_dropped": dups_dropped,
        "lineage_collapsed_copies": collapsed,
        "elapsed_ms": elapsed_ms,
    }


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _is_constant_true(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return bool(node.value)
    # e.g., `while not stop_event.wait(60.0):` or `while not stop_event.is_set():`
    return isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)


def _subtree_has_wait_or_sleep(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            name = _call_name(child.func).lower()
            if name in _WAIT_OR_SLEEP_NAMES or "sleep" in name or "wait" in name:
                return True
    return False


def _loop_body_always_exits(stmts: list[ast.stmt]) -> bool:
    """True if any direct top-level statement in loop body exits via break/return/raise."""
    return any(isinstance(s, (ast.Break, ast.Return, ast.Raise)) for s in stmts)


def audit_source_for_busy_loops(source: str, filename: str = "<memory>") -> list[dict[str, Any]]:
    """Static AST audit flagging unbounded `while True:` / polling loops lacking sleep/wait."""
    findings: list[dict[str, Any]] = []
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError:
        for lineno, line in enumerate(source.splitlines(), start=1):
            if re.match(r"^\s*while\s+True\s*:", line):
                findings.append({
                    "file": filename,
                    "line": lineno,
                    "reason": "syntax_error_fallback_while_true",
                    "snippet": line.strip()[:120],
                })
        return findings

    lines = source.splitlines()
    for node in ast.walk(tree):
        if not isinstance(node, ast.While):
            continue
        if not _is_constant_true(node.test):
            continue
        if _subtree_has_wait_or_sleep(node.test):
            continue
        if _subtree_has_wait_or_sleep(node):
            continue
        if _loop_body_always_exits(node.body):
            continue
        snippet = lines[node.lineno - 1].strip()[:120] if 0 < node.lineno <= len(lines) else "while ..."
        findings.append({
            "file": filename,
            "line": node.lineno,
            "reason": "unbounded_while_without_sleep_or_wait",
            "snippet": snippet,
        })
    return findings


def profile_idle_wakelock_audit(repo_root: Path | None = None) -> dict[str, Any]:
    """Audit `omega_core/daemon.py` and `exocortex/` for unbounded tight busy-loops."""
    root = Path(repo_root) if repo_root else REPO_ROOT
    scan_paths: list[Path] = []
    daemon_py = root / "omega_core" / "daemon.py"
    if daemon_py.is_file():
        scan_paths.append(daemon_py)
    exo_dir = root / "exocortex"
    if exo_dir.is_dir():
        for p in sorted(exo_dir.rglob("*.py")):
            if "__pycache__" not in p.parts:
                scan_paths.append(p)

    unbounded_busy_loops: list[dict[str, Any]] = []
    while_loops_inspected = 0

    for path in scan_paths:
        src = path.read_text(encoding="utf-8", errors="replace")
        rel = str(path.relative_to(root))
        try:
            tree = ast.parse(src, filename=rel)
            while_loops_inspected += sum(1 for n in ast.walk(tree) if isinstance(n, ast.While))
        except SyntaxError:
            pass
        unbounded_busy_loops.extend(audit_source_for_busy_loops(src, filename=rel))

    # Self-check to prove the detector fails red on a real tight busy-loop
    detector_selftest_caught = len(audit_source_for_busy_loops("while True:\n    x = 1 + 1\n", "<selftest>")) == 1

    return {
        "files_scanned": len(scan_paths),
        "while_loops_inspected": while_loops_inspected,
        "unbounded_busy_loops": unbounded_busy_loops,
        "detector_selftest_caught": detector_selftest_caught,
        "passed": len(unbounded_busy_loops) == 0 and detector_selftest_caught and len(scan_paths) > 0,
    }


def run_full_perf_profile(repo_root: Path | None = None) -> dict[str, Any]:
    """Execute the full OMEGA APEX Iteration 16 empirical performance & audit suite."""
    t0 = time.perf_counter()
    root = Path(repo_root) if repo_root else REPO_ROOT

    cold_startup = profile_cold_startup(root)
    warm_routing = profile_warm_local_routing()
    indexed_retrieval = profile_indexed_context_retrieval(root)
    hook_perf = profile_hook_overhead_and_injection(root)
    sqlite_wal = profile_sqlite_wal_ops()
    serialization = profile_serialization()
    daemon_health = profile_daemon_health()
    replay_dedup = profile_replay_network_dedup()
    wakelock_audit = profile_idle_wakelock_audit(root)
    mem_storage = profile_memory_and_storage(root)

    targets: list[dict[str, Any]] = [
        {
            "name": "warm_local_routing_p95_ms",
            "target": "<= 100.0 ms",
            "measured": warm_routing["p95_ms"],
            "unit": "ms",
            "passed": bool(warm_routing["passed"]),
            "detail": (
                f"router_p95={warm_routing['router_route_invocation']['p95_ms']}ms, "
                f"maximizer_p95={warm_routing['maximizer_maximize_request']['p95_ms']}ms"
            ),
        },
        {
            "name": "indexed_context_retrieval_p95_ms",
            "target": "<= 100.0 ms",
            "measured": indexed_retrieval["p95_ms"],
            "unit": "ms",
            "passed": bool(indexed_retrieval["passed"]),
            "detail": (
                f"stair_p95={indexed_retrieval['structure_aware_retriever']['p95_ms']}ms, "
                f"corpus_fts5_p95={indexed_retrieval['sqlite_fts5_corpus']['p95_ms']}ms, "
                f"vault_fts5_p95={indexed_retrieval['sqlite_fts5_vault']['p95_ms']}ms"
            ),
        },
        {
            "name": "repeat_hook_overhead_cut_pct",
            "target": ">= 50.0 %",
            "measured": hook_perf["repeat_hook_overhead_cut_pct"],
            "unit": "%",
            "passed": bool(hook_perf["passed_repeat_hook_cut"]),
            "detail": f"turn1={hook_perf['turn1_ms']}ms -> repeat_mean={hook_perf['repeat_turns_mean_ms']}ms",
        },
        {
            "name": "duplicate_context_injection_cut_pct",
            "target": ">= 80.0 %",
            "measured": hook_perf["duplicate_context_injection_cut_pct"],
            "unit": "%",
            "passed": bool(hook_perf["passed_duplicate_injection_cut"]),
            "detail": (
                f"turn1_chars={hook_perf['turn1_injected_chars']} -> "
                f"repeat_mean_chars={hook_perf['repeat_turns_mean_injected_chars']}"
            ),
        },
        {
            "name": "sqlite_wal_ops_p95_ms",
            "target": "<= 50.0 ms",
            "measured": sqlite_wal["p95_ms"],
            "unit": "ms",
            "passed": bool(sqlite_wal["passed"]),
            "detail": (
                f"journal={sqlite_wal['journal_mode']}, "
                f"write_p95={sqlite_wal['write']['p95_ms']}ms, read_p95={sqlite_wal['read']['p95_ms']}ms"
            ),
        },
        {
            "name": "daemon_health_p95_ms",
            "target": "HTTP 200 ok & <= 100.0 ms",
            "measured": daemon_health["p95_ms"],
            "unit": "ms",
            "passed": bool(daemon_health["passed"]),
            "detail": (
                f"available={daemon_health['available']}, status={daemon_health['status_code']}, "
                f"engine={daemon_health.get('engine')}"
            ),
        },
        {
            "name": "replay_network_dedup",
            "target": "0 network calls on replay",
            "measured": replay_dedup["network_calls_attempted"],
            "unit": "calls",
            "passed": bool(replay_dedup["passed"]),
            "detail": (
                f"cache_hits={replay_dedup['verification_cache_hits']}, "
                f"fetched={replay_dedup['primary_pages_fetched']}, "
                f"lineage_collapsed={replay_dedup['lineage_collapsed_copies']}"
            ),
        },
        {
            "name": "idle_wakelock_audit",
            "target": "0 unbounded busy-loops",
            "measured": len(wakelock_audit["unbounded_busy_loops"]),
            "unit": "loops",
            "passed": bool(wakelock_audit["passed"]),
            "detail": (
                f"files_scanned={wakelock_audit['files_scanned']}, "
                f"while_loops={wakelock_audit['while_loops_inspected']}"
            ),
        },
    ]

    bottleneck_candidates: list[tuple[str, str, dict[str, Any]]] = [
        ("cold_startup", "startup", cold_startup),
        ("pre_invocation_hook_repeat", "hook", {
            "p95_ms": hook_perf["repeat_turns_p95_ms"],
            "median_ms": hook_perf["repeat_turns_median_ms"],
            "worst_ms": hook_perf["repeat_turns_worst_ms"],
            "mean_ms": hook_perf["repeat_turns_mean_ms"],
        }),
        ("router_route_invocation", "routing", warm_routing["router_route_invocation"]),
        ("maximizer_maximize_request", "routing", warm_routing["maximizer_maximize_request"]),
        ("sqlite_fts5_corpus", "retrieval", indexed_retrieval["sqlite_fts5_corpus"]),
        ("sqlite_fts5_vault", "retrieval", indexed_retrieval["sqlite_fts5_vault"]),
        ("structure_aware_retriever", "retrieval", indexed_retrieval["structure_aware_retriever"]),
        ("sqlite_wal_write", "storage", sqlite_wal["write"]),
        ("sqlite_wal_read", "storage", sqlite_wal["read"]),
        ("mission_contract_serialization", "serialization", serialization),
    ]
    if daemon_health.get("available") and daemon_health.get("p95_ms") is not None:
        bottleneck_candidates.append(("daemon_health_http", "daemon", daemon_health))

    top_bottlenecks = sorted(
        [
            {
                "name": name,
                "category": cat,
                "p95_ms": float(data["p95_ms"]),
                "median_ms": float(data["median_ms"]),
                "worst_ms": float(data["worst_ms"]),
                "mean_ms": float(data["mean_ms"]),
            }
            for name, cat, data in bottleneck_candidates
        ],
        key=lambda row: row["p95_ms"],
        reverse=True,
    )

    targets_passed = sum(1 for t in targets if t["passed"])
    targets_total = len(targets)

    return {
        "schema_version": 1,
        "iteration": "phase2_iter16_perf_profiler",
        "timestamp_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "repo_root": str(root),
        "elapsed_total_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "targets_passed": targets_passed,
        "targets_total": targets_total,
        "overall_passed": targets_passed == targets_total,
        "targets": targets,
        "top_bottlenecks": top_bottlenecks,
        "metrics": {
            "cold_startup_ms": cold_startup,
            "warm_local_routing_ms": warm_routing,
            "indexed_context_retrieval_ms": indexed_retrieval,
            "repeat_hook_overhead_cut_pct": hook_perf["repeat_hook_overhead_cut_pct"],
            "duplicate_context_injection_cut_pct": hook_perf["duplicate_context_injection_cut_pct"],
            "hook_overhead_detail": hook_perf,
            "sqlite_wal_ops_ms": sqlite_wal,
            "serialization_ms": serialization,
            "daemon_health_ms": daemon_health,
            "rss_peak_kb": mem_storage["rss_peak_kb"],
            "storage_footprint": mem_storage,
            "replay_network_dedup": replay_dedup,
            "idle_wakelock_audit": wakelock_audit,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="omega_core.perf_profiler",
        description="OMEGA APEX Phase II Iteration 16 Extreme Performance & Simplification Profiler",
    )
    parser.add_argument("--repo-root", default=None, help="Override repository root")
    parser.add_argument("--compact", action="store_true", help="Emit single-line compact JSON")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit with code 1 if one or more performance targets fail",
    )
    args = parser.parse_args(argv)

    report = run_full_perf_profile(repo_root=Path(args.repo_root) if args.repo_root else None)
    indent = None if args.compact else 2
    print(json.dumps(report, indent=indent, ensure_ascii=False))
    if args.strict and not report.get("overall_passed"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
