"""OMEGA v21 Speed & Runtime Engine:
Fast-Path Dispatcher, Out-of-Order Speculative Executor, Observation Masking,
TypeCompact 3-Lane Compaction, AST Symbol Indexer, Affected-Test Runner,
Model-Health Router, Context-Window Auto-Sharder, and Rolling 10-Step Undo Tree.
"""
from __future__ import annotations

import ast
from contextlib import closing
import concurrent.futures
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .errors import swallow as _swallow

HOME = Path.home()
REPO_ROOT = HOME / "projects" / "Absolute-max"
STATE_DIR = HOME / ".antigem" / "state"
VFS_DIR = HOME / ".antigem" / "vfs"


# --- Original #4: Live Zero-Token Fast-Path Dispatcher ---
BUILTIN_FASTPATHS = [
    {"id": "fp_builtin_preflight", "tool": "bash", "pattern": f"{HOME}/.local/bin/omega preflight", "stage": "approved", "deterministic": True},
    {"id": "fp_builtin_wiring", "tool": "bash", "pattern": f"{HOME}/.local/bin/omega verify-wiring", "stage": "approved", "deterministic": True},
    {"id": "fp_builtin_redteam", "tool": "bash", "pattern": f"{HOME}/.local/bin/omega redteam", "stage": "approved", "deterministic": True},
    {"id": "fp_builtin_bench", "tool": "bash", "pattern": f"{HOME}/.local/bin/omega v21 bench-gate", "stage": "approved", "deterministic": True},
    {"id": "fp_builtin_stale", "tool": "bash", "pattern": f"{HOME}/.local/bin/omega v21 staleness-audit", "stage": "approved", "deterministic": True},
]


def dispatch_fastpath(query: str, execute: bool = False) -> dict[str, Any]:
    """Match a recurring command/intent against compiled fastpaths.json + built-ins for <50ms 0-token execution."""
    fp_path = STATE_DIR / "fastpaths.json"
    items: list[dict[str, Any]] = []
    if fp_path.exists():
        items.extend(json.loads(fp_path.read_text(encoding="utf-8")).get("fastpaths", []))
    items.extend(BUILTIN_FASTPATHS)
    q = query.strip().lower()
    if not q:
        return {"ok": True, "matched": False, "available": len(items), "sample": [x.get("pattern", "")[:80] for x in items[:8]]}
    best = None
    for item in items:
        pat = str(item.get("pattern") or "")
        if q in pat.lower() or pat.lower() in q:
            best = item
            break
    if not best:
        return {"ok": False, "matched": False, "available": len(items)}
    out: dict[str, Any] = {"ok": True, "matched": True, "fastpath": best, "executed": False}
    if execute and best.get("tool") in ("run_command", "bash"):
        # Safety gate: never auto-exec destructive commands
        pat = str(best.get("pattern") or "")
        if re.search(r"\b(rm\s+-rf|sudo|su|pkg|apt|git\s+push|dd\s+if=)\b", pat):
            return {"ok": False, "matched": True, "blocked_unsafe": True, "pattern": pat}
        t0 = time.perf_counter()
        r = subprocess.run(pat, shell=True, cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=20)
        out.update({"executed": True, "rc": r.returncode, "ms": round((time.perf_counter() - t0) * 1000.0, 1), "stdout": (r.stdout or r.stderr)[:400]})
    return out


# --- Upgrade #7: Out-of-Order Speculative Parallel Executor (TomasuLLM-style) ---
def speculate_parallel(commands: list[str], timeout: int = 20) -> dict[str, Any]:
    """Execute independent read/check commands concurrently and advance the validated commit prefix."""
    t0 = time.perf_counter()
    results: list[dict[str, Any]] = [{} for _ in commands]

    def _run(idx: int, cmd: str) -> tuple[int, dict[str, Any]]:
        ts = time.perf_counter()
        r = subprocess.run(cmd, shell=True, cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=timeout)
        return idx, {
            "index": idx,
            "cmd": cmd[:120],
            "ok": r.returncode == 0,
            "rc": r.returncode,
            "ms": round((time.perf_counter() - ts) * 1000.0, 1),
            "out": (r.stdout or r.stderr).strip()[:240],
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, len(commands)))) as ex:
        futs = [ex.submit(_run, i, c) for i, c in enumerate(commands)]
        for f in concurrent.futures.as_completed(futs):
            idx, res = f.result()
            results[idx] = res

    validated_prefix = 0
    for r in results:
        if r.get("ok"):
            validated_prefix += 1
        else:
            break
    return {
        "ok": validated_prefix == len(commands),
        "validated_prefix": validated_prefix,
        "total": len(commands),
        "wall_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "results": results,
    }


# --- Upgrade #8: True Observation Masking ---
def mask_observations(turns: list[dict[str, Any]], keep_recent: int = 3) -> dict[str, Any]:
    """Collapse tool outputs older than `keep_recent` turns into 1-line VFS pointers."""
    VFS_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = max(0, len(turns) - keep_recent)
    masked: list[dict[str, Any]] = []
    saved_chars = 0
    for i, t in enumerate(turns):
        item = dict(t)
        out = str(item.get("output") or "")
        if i < cutoff and len(out) > 120:
            h = hashlib.sha256(out.encode("utf-8", "ignore")).hexdigest()[:12]
            vfs_p = VFS_DIR / f"obs_{h}.txt"
            if not vfs_p.exists():
                vfs_p.write_text(out, encoding="utf-8", errors="ignore")
            ptr = f"[masked_obs tool={item.get('tool','tool')} len={len(out)} hash={h} vfs={vfs_p.name}]"
            saved_chars += max(0, len(out) - len(ptr))
            item["output"] = ptr
        masked.append(item)
    return {"ok": True, "turns": len(masked), "saved_chars": saved_chars, "masked": masked}


# --- Upgrade #9: TypeCompact 3-Lane Compaction (arXiv:2608.22752) ---
def type_compact(items: list[dict[str, Any]], budget_chars: int = 2400) -> dict[str, Any]:
    """3-lane compaction: hard constraints verbatim, preferences compressed, episodic as 1-line pointers + verifier."""
    hard: list[str] = []
    prefs: list[str] = []
    episodic: list[str] = []
    for it in items:
        lane = str(it.get("lane") or "episodic").lower()
        txt = str(it.get("text") or "").strip()
        if not txt:
            continue
        if lane in ("constraint", "hard", "procedure"):
            hard.append(txt)
        elif lane in ("preference", "belief"):
            prefs.append(txt[:160])
        else:
            h = hashlib.sha256(txt.encode("utf-8", "ignore")).hexdigest()[:8]
            episodic.append(f"[ep:{h}] {txt[:70]}")

    hard_block = "\n".join(f"- {x}" for x in hard)
    if len(hard_block) > budget_chars:
        return {"ok": False, "status": "UNSAFE_BUDGET_TOO_SMALL", "hard_chars": len(hard_block), "budget_chars": budget_chars}

    remaining = budget_chars - len(hard_block)
    pref_block = "\n".join(f"- {x}" for x in prefs)[: max(0, int(remaining * 0.6))]
    ep_block = "\n".join(f"- {x}" for x in episodic)[: max(0, remaining - len(pref_block))]
    compacted = f"## Hard Constraints (Verbatim)\n{hard_block}\n\n## Preferences\n{pref_block}\n\n## Episodic Pointers\n{ep_block}".strip()

    # Deterministic verifier: every single hard constraint must survive verbatim
    missing = [c for c in hard if c not in compacted]
    return {
        "ok": len(missing) == 0,
        "hard_preserved": len(hard) - len(missing),
        "hard_total": len(hard),
        "missing_constraints": missing,
        "compacted_chars": len(compacted),
        "compacted": compacted,
    }


# --- Upgrade #10: Incremental Python AST Symbol Indexer ---
def _ast_db() -> sqlite3.Connection:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(STATE_DIR / "ast_symbols.sqlite"))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS symbols (name TEXT, kind TEXT, file TEXT, line INTEGER, mtime REAL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sym_name ON symbols(name)")
    conn.commit()
    return conn


def build_ast_index() -> dict[str, Any]:
    t0 = time.perf_counter()
    roots = [REPO_ROOT / "omega_core", REPO_ROOT / "adapters" / "antigem"]
    indexed_files = 0
    rows = []
    for root in roots:
        if not root.exists():
            continue
        for pyf in sorted(root.glob("*.py")):
            try:
                src = pyf.read_text(encoding="utf-8", errors="ignore")
                tree = ast.parse(src)
                rel = str(pyf.relative_to(REPO_ROOT))
                mt = pyf.stat().st_mtime
                indexed_files += 1
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        kind = "class" if isinstance(node, ast.ClassDef) else "def"
                        rows.append((node.name, kind, rel, int(node.lineno), mt))
            except Exception as exc:
                _swallow("ast_index", exc, hot=True)
    with closing(_ast_db()) as conn:
        conn.execute("DELETE FROM symbols")
        conn.executemany("INSERT INTO symbols (name, kind, file, line, mtime) VALUES (?, ?, ?, ?, ?)", rows)
        conn.commit()
    return {"ok": True, "files": indexed_files, "symbols": len(rows), "ms": round((time.perf_counter() - t0) * 1000.0, 1)}


def lookup_ast_symbol(name: str, limit: int = 10) -> dict[str, Any]:
    t0 = time.perf_counter()
    with closing(_ast_db()) as conn:
        cnt = int(conn.execute("SELECT count(*) FROM symbols").fetchone()[0])
    if cnt == 0:
        build_ast_index()
    with closing(_ast_db()) as conn:
        rows = conn.execute(
            "SELECT name, kind, file, line FROM symbols WHERE name LIKE ? ORDER BY length(name) ASC LIMIT ?",
            (f"%{name}%", limit),
        ).fetchall()
    return {
        "ok": True,
        "query": name,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "matches": [{"name": r[0], "kind": r[1], "file": r[2], "line": r[3]} for r in rows],
    }


# --- Upgrade #11: Affected-Test Mapper & Fast Runner ---
def run_affected_tests(files: list[str] | None = None) -> dict[str, Any]:
    """Map changed Python modules to their exact test files and run only affected tests first."""
    t0 = time.perf_counter()
    changed = list(files or [])
    if not changed:
        r = subprocess.run(["git", "-C", str(REPO_ROOT), "diff", "--name-only", "HEAD"], capture_output=True, text=True, timeout=10)
        changed = [x.strip() for x in r.stdout.splitlines() if x.strip()]
    tests_dir = REPO_ROOT / "tests"
    all_tests = sorted(tests_dir.glob("test_*.py"))
    selected: list[str] = []
    for cf in changed:
        stem = Path(cf).stem
        if cf.startswith("tests/") and Path(REPO_ROOT / cf).exists():
            selected.append(cf)
            continue
        for tf in all_tests:
            if stem in tf.stem:
                selected.append(str(tf.relative_to(REPO_ROOT)))
                continue
            try:
                if stem in tf.read_text(encoding="utf-8", errors="ignore"):
                    selected.append(str(tf.relative_to(REPO_ROOT)))
            except OSError as exc:
                _swallow("affected_tests_read", exc, hot=True)
    selected = sorted(set(selected))
    if not selected:
        return {"ok": True, "changed": changed, "selected_tests": [], "ran": 0, "ms": round((time.perf_counter() - t0) * 1000.0, 1)}
    r_run = subprocess.run([sys.executable, "-m", "unittest", *selected, "-q"], cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=45)
    return {
        "ok": r_run.returncode == 0,
        "changed": changed,
        "selected_tests": selected,
        "rc": r_run.returncode,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "tail": (r_run.stdout + r_run.stderr).strip()[-300:],
    }


# --- Upgrade #15: Smart Model-Health & Latency Router ---
def _health_db() -> sqlite3.Connection:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(STATE_DIR / "model_health.sqlite"))
    conn.execute(
        """CREATE TABLE IF NOT EXISTS model_health (
            model TEXT PRIMARY KEY,
            ok_count INTEGER DEFAULT 0,
            fail_count INTEGER DEFAULT 0,
            fail_streak INTEGER DEFAULT 0,
            avg_ms REAL DEFAULT 0.0,
            cooldown_until REAL DEFAULT 0.0
        )"""
    )
    conn.commit()
    return conn


def model_health_record(model: str, ok: bool, ms: float) -> dict[str, Any]:
    with closing(_health_db()) as conn:
        row = conn.execute("SELECT ok_count, fail_count, fail_streak, avg_ms FROM model_health WHERE model=?", (model,)).fetchone()
        ok_c, fail_c, streak, avg_ms = row if row else (0, 0, 0, ms)
        if ok:
            ok_c += 1
            streak = 0
            cooldown = 0.0
        else:
            fail_c += 1
            streak += 1
            cooldown = time.time() + 1800.0 if streak >= 2 else 0.0
        new_avg = round((avg_ms * 0.7) + (ms * 0.3), 1)
        conn.execute(
            "INSERT OR REPLACE INTO model_health (model, ok_count, fail_count, fail_streak, avg_ms, cooldown_until) VALUES (?, ?, ?, ?, ?, ?)",
            (model, ok_c, fail_c, streak, new_avg, cooldown),
        )
        conn.commit()
    return {"ok": True, "model": model, "fail_streak": streak, "cooldown_active": cooldown > time.time(), "avg_ms": new_avg}


def model_health_rank(candidates: list[str]) -> dict[str, Any]:
    now = time.time()
    scored = []
    with closing(_health_db()) as conn:
        for m in candidates:
            row = conn.execute("SELECT ok_count, fail_count, fail_streak, avg_ms, cooldown_until FROM model_health WHERE model=?", (m,)).fetchone()
            if not row:
                scored.append({"model": m, "healthy": True, "avg_ms": 1000.0, "fail_streak": 0})
            else:
                ok_c, fail_c, streak, avg_ms, cd = row
                scored.append({"model": m, "healthy": cd <= now, "avg_ms": avg_ms, "fail_streak": streak})
    scored.sort(key=lambda x: (not x["healthy"], x["fail_streak"], x["avg_ms"]))
    return {"ok": True, "ranked": scored, "best": scored[0]["model"] if scored else None}


# --- Upgrade #16: Context-Window Auto-Sharder ---
def shard_route_by_context(text_or_chars: str | int) -> dict[str, Any]:
    chars = text_or_chars if isinstance(text_or_chars, int) else len(text_or_chars)
    est_tokens = max(1, chars // 4)
    if est_tokens > 900_000:
        model = "subquadratic/subq-savant-1.4"
        tier = "ultra_4m"
    elif est_tokens > 100_000:
        model = "nvidia/nemotron-3.5-lightning:free"
        tier = "long_1m"
    else:
        model = "kilo-auto/free"
        tier = "fast_256k"
    return {"ok": True, "est_tokens": est_tokens, "tier": tier, "model": model}


# --- Upgrade #17: Rolling 10-Step Checkpoint Undo Tree ---
def undo_tree_op(action: str = "list", steps: int = 1, apply: bool = False) -> dict[str, Any]:
    """Maintain rolling stack of up to 10 git tags (`omega-undo-0` .. `omega-undo-9`)."""
    if action == "push":
        for i in range(9, 0, -1):
            prev = f"omega-undo-{i-1}"
            chk = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "--verify", prev], capture_output=True, text=True, timeout=15)
            if chk.returncode == 0:
                subprocess.run(["git", "-C", str(REPO_ROOT), "tag", "-f", f"omega-undo-{i}", chk.stdout.strip()], capture_output=True, timeout=15)
        subprocess.run(["git", "-C", str(REPO_ROOT), "tag", "-f", "omega-undo-0", "HEAD"], capture_output=True, timeout=15)
        return {"ok": True, "action": "push", "tag": "omega-undo-0"}

    tags = []
    for i in range(10):
        t = f"omega-undo-{i}"
        chk = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "--verify", t], capture_output=True, text=True, timeout=15)
        if chk.returncode == 0:
            tags.append({"step": i, "tag": t, "sha": chk.stdout.strip()[:12]})
    if action == "rewind":
        idx = max(0, min(9, steps - 1))
        target = f"omega-undo-{idx}"
        chk = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "--verify", target], capture_output=True, text=True, timeout=15)
        if chk.returncode != 0:
            return {"ok": False, "error": f"missing_tag:{target}", "available": tags}
        if not apply:
            return {"ok": True, "mode": "dry_run", "target": target, "sha": chk.stdout.strip()[:12]}
        r = subprocess.run(["git", "-C", str(REPO_ROOT), "checkout", target, "--", "."], capture_output=True, text=True, timeout=15)
        return {"ok": r.returncode == 0, "mode": "applied", "target": target, "sha": chk.stdout.strip()[:12]}
    return {"ok": True, "count": len(tags), "checkpoints": tags}
