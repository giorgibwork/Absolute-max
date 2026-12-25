"""OMEGA Context Physics — AOCI-CODE Map, Byte-Stable Frames, Delta Turns & Recoverable Bookmarks.

Four zero-LLM deterministic primitives distilled from v5.49:
  1. AOCI-CODE (`build_aoci_map` / `write_aoci_map` / `check_aoci_freshness`):
     Git-versioned 1-line-per-file FRAS cognition index (File, Responsibility,
     Relations/Imports, API entrypoints) with SHA-256 freshness attestation.
  2. FRAMES (`compile_stable_frame`): byte-stable, versioned prompt-cache prefix
     guaranteed free of volatile timestamps/counters.
  3. UNDERPAR (`compute_turn_delta`): append-only delta between consecutive turns.
  4. CB + Livelock Monitor (`bookmark_spill`, `rehydrate_bookmark`,
     `detect_compaction_livelock`): recoverable context compression that prevents
     post-compaction infinite re-read loops.
"""
from __future__ import annotations

import ast
import hashlib
import os
import re
from pathlib import Path
from typing import Any

from omega_core.errors import swallow as _sw

BOOKMARK_DIR = Path.home() / ".antigem" / "vfs" / "bookmarks"
AOCI_CACHE_PATH = Path.home() / ".antigem" / "state" / "aoci_fras_cache.json"
DEFAULT_AOCI_REL = "docs/AOCI_MAP.txt"
_VOLATILE_RX = re.compile(r"\b20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}|\bepoch=\d{10}\b")


def _load_fras_cache() -> dict[str, list[Any]]:
    import json

    try:
        if AOCI_CACHE_PATH.is_file():
            data = json.loads(AOCI_CACHE_PATH.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict):
                return data
    except Exception as exc:
        _sw("context_frames_cache_load", exc, hot=True)
    return {}


def _save_fras_cache(cache: dict[str, list[Any]]) -> None:
    import json

    try:
        AOCI_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = AOCI_CACHE_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cache, separators=(",", ":")), encoding="utf-8")
        os.replace(str(tmp), str(AOCI_CACHE_PATH))
    except Exception as exc:
        _sw("context_frames_cache_save", exc, hot=True)


def _compute_aoci_sha256(repo_root: str | Path, *, subdirs: tuple[str, ...] = ("omega_core", "adapters/antigem")) -> tuple[int, str]:
    """Compute AOCI corpus SHA-256 directly from file bytes without running ast.parse."""
    root = Path(repo_root)
    file_hashes = hashlib.sha256()
    count = 0
    for sub in subdirs:
        base = root / sub
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            rel = str(p.relative_to(root)).replace("\\", "/")
            try:
                raw = p.read_bytes()
                fsha = hashlib.sha256(raw).hexdigest()[:12]
            except OSError:
                fsha = "err"
            file_hashes.update(f"{rel}:{fsha}\n".encode())
            count += 1
    return count, file_hashes.hexdigest()[:16]


def _extract_py_fras(path: Path, rel: str) -> str:
    """Build a single compact FRAS line for a Python file using AST (zero LLM)."""
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src)
    except Exception:
        return f"{rel} | F:unparsed | R:- | A:-"

    doc = (ast.get_docstring(tree) or "").strip().splitlines()
    resp = doc[0][:90].replace("|", "/") if doc else rel.rsplit("/", 1)[-1]

    imports: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(("omega_core", "adapters", "exocortex")):
            imports.append(node.module.split(".")[-1])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(("omega_core", "adapters", "exocortex")):
                    imports.append(alias.name.split(".")[-1])
    rels = ",".join(sorted(set(imports))[:5]) or "-"

    apis: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not node.name.startswith("_"):
            apis.append(node.name)
    api_str = ",".join(apis[:5]) or "-"
    return f"{rel} | F:{resp} | R:{rels} | A:{api_str}"


def build_aoci_map(repo_root: str | Path, *, subdirs: tuple[str, ...] = ("omega_core", "adapters/antigem")) -> dict[str, Any]:
    """Generate a deterministic 1-line-per-file FRAS cognition index + SHA-256 fingerprint."""
    root = Path(repo_root)
    cache = _load_fras_cache()
    cache_dirty = False
    lines: list[str] = []
    file_hashes = hashlib.sha256()
    count = 0
    for sub in subdirs:
        base = root / sub
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            rel = str(p.relative_to(root)).replace("\\", "/")
            try:
                st = p.stat()
                sig = [st.st_mtime_ns, st.st_size]
                raw = p.read_bytes()
                fsha = hashlib.sha256(raw).hexdigest()[:12]
            except OSError:
                sig = [0, 0]
                fsha = "err"
            file_hashes.update(f"{rel}:{fsha}\n".encode())
            ckey = f"{root}:{rel}"
            hit = cache.get(ckey)
            if isinstance(hit, list) and len(hit) == 3 and hit[0] == sig[0] and hit[1] == sig[1]:
                lines.append(str(hit[2]))
            else:
                fras_line = _extract_py_fras(p, rel)
                lines.append(fras_line)
                cache[ckey] = [sig[0], sig[1], fras_line]
                cache_dirty = True
            count += 1

    if cache_dirty:
        _save_fras_cache(cache)

    corpus_sha = file_hashes.hexdigest()[:16]
    header = f"# AOCI-CODE FRAS MAP v1 | files={count} | sha256={corpus_sha}"
    body = "\n".join([header, *lines]) + "\n"
    return {
        "ok": True,
        "files": count,
        "sha256": corpus_sha,
        "text": body,
    }


def write_aoci_map(repo_root: str | Path, *, rel_path: str = DEFAULT_AOCI_REL) -> dict[str, Any]:
    """Write the FRAS map atomically to `docs/AOCI_MAP.txt`."""
    res = build_aoci_map(repo_root)
    out_path = Path(repo_root) / rel_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".txt.tmp")
    tmp.write_text(res["text"], encoding="utf-8")
    os.replace(str(tmp), str(out_path))
    res["path"] = str(out_path)
    return res


def check_aoci_freshness(repo_root: str | Path, *, rel_path: str = DEFAULT_AOCI_REL) -> dict[str, Any]:
    """Verify whether `docs/AOCI_MAP.txt` matches the live SHA-256 of tracked Python files."""
    map_path = Path(repo_root) / rel_path
    if not map_path.is_file():
        return {"fresh": False, "status": "MISSING", "recorded_sha256": "", "live_sha256": ""}
    first_line = map_path.read_text(encoding="utf-8", errors="replace").splitlines()[0] if map_path.stat().st_size > 0 else ""
    m = re.search(r"sha256=([0-9a-f]{16})", first_line)
    recorded = m.group(1) if m else ""
    _, live = _compute_aoci_sha256(repo_root)
    return {
        "fresh": bool(recorded and recorded == live),
        "status": "FRESH" if (recorded and recorded == live) else "STALE",
        "recorded_sha256": recorded,
        "live_sha256": live,
        "path": str(map_path),
    }


def compile_stable_frame(blocks: list[tuple[str, str]], *, frame_name: str = "omega_l1_v1") -> dict[str, Any]:
    """FRAMES: build a byte-stable, cache-safe prompt prefix and flag any volatile leak."""
    parts: list[str] = []
    volatile_blocks: list[str] = []
    for name, content in blocks:
        clean = (content or "").strip()
        if not clean:
            continue
        if _VOLATILE_RX.search(clean):
            volatile_blocks.append(name)
        parts.append(f"<{name}>\n{clean}\n</{name}>")
    prefix = "\n\n".join(parts)
    sha = hashlib.sha256(prefix.encode("utf-8")).hexdigest()
    return {
        "frame_name": frame_name,
        "sha256": sha,
        "bytes": len(prefix.encode("utf-8")),
        "cache_safe": len(volatile_blocks) == 0,
        "volatile_blocks": volatile_blocks,
        "prefix": prefix,
    }


def compute_turn_delta(prev_state: dict[str, Any], curr_state: dict[str, Any]) -> dict[str, Any]:
    """UNDERPAR: emit only newly added or modified keys between turns to slash uncached tokens."""
    delta: dict[str, Any] = {}
    removed: list[str] = []
    for k, v in curr_state.items():
        if k not in prev_state or prev_state[k] != v:
            delta[k] = v
    for k in prev_state:
        if k not in curr_state:
            removed.append(k)
    return {
        "changed_keys": sorted(delta.keys()),
        "removed_keys": sorted(removed),
        "delta": delta,
        "unchanged_count": len(curr_state) - len(delta),
    }


def bookmark_spill(
    content: str,
    *,
    label: str = "obs",
    bookmark_dir: Path = BOOKMARK_DIR,
) -> dict[str, Any]:
    """CB: spill large observation to disk and return a recoverable bookmark token."""
    raw = (content or "").encode("utf-8", errors="replace")
    bid = hashlib.sha256(raw).hexdigest()[:12]
    safe_label = re.sub(r"[^a-zA-Z0-9_.-]", "_", label)[:32] or "obs"
    bookmark_dir.mkdir(parents=True, exist_ok=True)
    target = bookmark_dir / f"{bid}.txt"
    if not target.exists():
        try:
            tmp = bookmark_dir / f"{bid}.txt.tmp.{os.getpid()}"
            tmp.write_bytes(raw)
            os.replace(str(tmp), str(target))
        except OSError as exc:
            _sw("context_frames_bookmark_spill", exc, hot=True)
    token = f"[CB:{bid}:{safe_label}:{len(raw)}B]"
    return {
        "bookmark_id": bid,
        "token": token,
        "bytes": len(raw),
        "path": str(target),
    }


def rehydrate_bookmark(
    bookmark_id: str,
    *,
    max_chars: int = 8000,
    bookmark_dir: Path = BOOKMARK_DIR,
) -> dict[str, Any]:
    """CB: recover original content by bookmark ID without information loss."""
    clean_id = re.sub(r"[^0-9a-f]", "", str(bookmark_id or "").lower())[:16]
    if not clean_id:
        return {"ok": False, "status": "INVALID_ID", "content": ""}
    target = bookmark_dir / f"{clean_id}.txt"
    if not target.is_file():
        return {"ok": False, "status": "NOT_FOUND", "content": ""}
    text = target.read_text(encoding="utf-8", errors="replace")
    return {
        "ok": True,
        "status": "REHYDRATED",
        "bookmark_id": clean_id,
        "total_chars": len(text),
        "content": text[:max_chars],
        "truncated": len(text) > max_chars,
    }


def detect_compaction_livelock(
    recent_reads: list[str],
    *,
    compaction_count: int,
    residual_budget_bytes: int,
    working_set_bytes: int,
    repeat_threshold: int = 2,
) -> dict[str, Any]:
    """Detect self-induced compaction livelock and veto destructive compaction."""
    counts: dict[str, int] = {}
    for item in recent_reads:
        key = str(item or "").strip()
        if key:
            counts[key] = counts.get(key, 0) + 1
    repeated = sorted([k for k, c in counts.items() if c >= repeat_threshold])
    budget_starved = residual_budget_bytes < working_set_bytes
    livelock_risk = (compaction_count >= 1 and len(repeated) >= 1) or budget_starved
    return {
        "veto_compaction": livelock_risk,
        "reason": (
            "repeated_post_compaction_reread" if (compaction_count >= 1 and repeated)
            else ("residual_budget_below_working_set" if budget_starved else "safe")
        ),
        "repeated_targets": repeated,
        "compaction_count": compaction_count,
        "residual_budget_bytes": residual_budget_bytes,
        "working_set_bytes": working_set_bytes,
    }
