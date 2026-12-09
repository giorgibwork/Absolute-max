"""Capability radar: .venv packages, local binaries, swallowed-error hotspots.
find_spec importability against .venv paths; refs = word hits in omega_core/*.py.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import time
from importlib.machinery import PathFinder
from pathlib import Path
from typing import Any

from .errors import swallow as _omega_swallow

HIGH_LEVERAGE_PACKAGES = ("curl_cffi", "scrapling", "trafilatura", "pypdf", "lxml", "networkx", "sympy", "mpmath", "htmldate", "dateparser", "docx", "openpyxl", "yt_dlp", "youtube_transcript_api", "websockets", "httpx", "bs4", "html2text", "orjson")
BINARIES = ("clang", "clang++", "ffmpeg", "rg", "tokei", "gh", "ruff", "sqlite3", "opencode", "git", "node", "pnpm", "yt-dlp")
_ALIASES: dict[str, tuple[str, ...]] = {"bs4": ("beautifulsoup4",), "docx": ("python-docx", "python_docx")}
_HINTS: dict[str, str] = {
    "curl_cffi": "JA4/HTTP2 stealth fetch", "scrapling": "self-healing extractors", "trafilatura": "article extraction", "pypdf": "PDF harvest",
    "lxml": "XPath/HTML parsing", "networkx": "graph analysis", "sympy": "symbolic math", "mpmath": "high-precision math",
    "htmldate": "article dates", "dateparser": "flexible dates", "docx": "Word ingest", "openpyxl": "spreadsheet ingest",
    "yt_dlp": "subtitle fallback", "youtube_transcript_api": "caption harvest", "websockets": "live socket feeds", "httpx": "HTTP/2 calls",
    "bs4": "forgiving HTML parsing", "html2text": "HTML-to-markdown", "orjson": "fast JSON for hot paths",
}
_NORM_RE = re.compile(r"[-_.]+")

def _norm(name: str) -> str: return _NORM_RE.sub("_", name.lower())
def _tokens(pkg: str) -> tuple[str, ...]: return tuple(sorted({pkg, pkg.replace("_", "-"), *_ALIASES.get(pkg, ())}, key=len, reverse=True))
def _default_repo_root() -> str: return str(Path(__file__).resolve().parent.parent)

_REF_TOKENS = {p: _tokens(p) for p in HIGH_LEVERAGE_PACKAGES}
_REF_TOKEN_BYTES = {p: tuple(t.encode() for t in toks) for p, toks in _REF_TOKENS.items()}
_REF_RES = {p: re.compile(rf"\b(?:{'|'.join(re.escape(t) for t in _REF_TOKENS[p])})\b".encode()) for p in HIGH_LEVERAGE_PACKAGES}

def _coerce_root(repo_root: Any) -> str:
    if repo_root is None: return _default_repo_root()
    try: return str(os.fspath(repo_root))
    except Exception as exc:  # noqa: BLE001 - fail-safe default root
        _omega_swallow("capability_radar_root", exc, hot=True); return _default_repo_root()

def _read_bytes(path: str | Path) -> bytes | None:
    try: return Path(path).read_bytes()
    except Exception as exc:  # noqa: BLE001 - unreadable file reads as missing
        _omega_swallow("capability_radar_read", exc, hot=True); return None

def _safe_glob(base: str, pattern: str) -> list[Path]:
    try: return sorted(Path(base).glob(pattern))
    except Exception as exc:  # noqa: BLE001 - unglobable dir reads as empty
        _omega_swallow("capability_radar_glob", exc, hot=True); return []

def _site_packages(root: str) -> list[str]:
    found: list[str] = []
    for pat in (".venv/lib/*/site-packages", ".venv/lib/site-packages", ".venv/Lib/site-packages", ".venv/site-packages"):
        found.extend(str(p) for p in _safe_glob(root, pat) if p.is_dir())
    return sorted(set(found))

def _pth_info(site_packages: list[str]) -> tuple[list[str], list[str]]:
    names: list[str] = []; dirs: list[str] = []
    for sp in site_packages:
        for fp in _safe_glob(sp, "*.pth"):
            names.append(fp.name)
            data = _read_bytes(fp)
            if data is None: continue
            for raw in data.splitlines():
                line = raw.strip()
                if not line or line.startswith((b"#", b"import ")):
                    continue
                cand = os.fsdecode(line)
                if not os.path.isabs(cand):
                    cand = os.path.normpath(os.path.join(sp, cand))
                if os.path.isdir(cand):
                    dirs.append(cand)
    return sorted(set(names)), dirs

def _importable(name: str, search_paths: list[str]) -> bool:
    try: spec = PathFinder.find_spec(name, search_paths) if search_paths else importlib.util.find_spec(name)
    except Exception as exc:  # noqa: BLE001 - unprobeable import counts as not importable
        _omega_swallow("capability_radar_importable", exc, hot=True); return False
    return spec is not None

def _ref_map(core_dir: str) -> dict[str, list[str]]:
    refs: dict[str, list[str]] = {p: [] for p in HIGH_LEVERAGE_PACKAGES}
    for fp in _safe_glob(core_dir, "*.py"):
        if fp.name == Path(__file__).name: continue  # radar listing every package must not inflate its own refs
        data = _read_bytes(fp)
        if data is None: continue
        for pkg in HIGH_LEVERAGE_PACKAGES:
            if any(tok in data for tok in _REF_TOKEN_BYTES[pkg]) and _REF_RES[pkg].search(data): refs[pkg].append(fp.name)
    return refs

def _default_errors_path() -> str:
    base = os.environ.get("OMEGA_HOME"); return os.path.join(base, "state", "errors.jsonl") if base else os.path.join(os.path.expanduser("~"), ".antigem", "state", "errors.jsonl")

def _errors_files(paths: Any) -> list[str]:
    if paths is None: return [_default_errors_path()]
    if isinstance(paths, (list, tuple, set)): return [f for item in paths for f in _errors_files(item)]
    if isinstance(paths, dict):
        for key in ("errors_jsonl", "errors_path", "errors", "state_dir", "path"):
            if key in paths: return _errors_files(paths[key])
        return [_default_errors_path()]
    if isinstance(paths, (str, os.PathLike)):
        p = str(os.fspath(paths)); return [p] if os.path.isfile(p) or p.endswith(".jsonl") else [os.path.join(p, "errors.jsonl"), os.path.join(p, "state", "errors.jsonl")]
    state_dir = getattr(paths, "state_dir", None); return [os.path.join(str(state_dir), "errors.jsonl")] if state_dir else [_default_errors_path()]

def _recommendations(venv: dict[str, Any], binaries: dict[str, Any], hotspots: list[dict[str, Any]]) -> list[str]:
    recs: list[str] = []
    if not venv["venv_mounted"]: recs.append(f"Create .venv in {venv['repo_root']} (python3 -m venv .venv) to unlock the high-leverage stack")
    for name, info in venv["packages"].items():
        hint = _HINTS.get(name, "new capability")
        if info["installed"] and not info["importable"]: recs.append(f"Repair the {name} install in .venv so it imports cleanly — ready for {hint}")
        elif not info["installed"] and info["refs"] > 1: recs.append(f"Install {name} into .venv — {info['refs']} modules already reference it for {hint}")
        elif info["installed"] and info["importable"] and info["refs"] <= 1: recs.append(f"Put dormant-but-ready {name} to work ({info['refs']} module ref) for {hint}")
    recs.extend(f"Provide `{n}` on PATH to unlock faster local tooling" for n, found in binaries.items() if not found)
    if hotspots and hotspots[0]["count"] >= 3: recs.append(f"Burn down top swallowed hotspot {hotspots[0]['tag']}/{hotspots[0]['type']} x{hotspots[0]['count']} ({hotspots[0]['sample_msg'][:80]})")
    return recs[:12] or ["Capability surface is fully wired — keep .venv and local binaries pinned, then re-run the radar after installs"]

def scan_venv_packages(repo_root: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """List .venv site-packages/.pth files; per-package installed/importable/refs for the high-leverage set."""
    root = _coerce_root(repo_root); site_packages = _site_packages(root)
    dist_map: dict[str, str | None] = {}; top: set[str] = set()
    for sp in site_packages:
        try: entries = os.listdir(sp)
        except Exception as exc:  # noqa: BLE001 - unreadable site-packages reads as empty
            _omega_swallow("capability_radar_listdir", exc, hot=True); continue
        for entry in entries:
            if entry.endswith(".dist-info"):
                base = entry.removesuffix(".dist-info"); name_part, sep, version = base.rpartition("-"); dist_map[_norm(name_part if sep else base)] = version if sep else None
            elif not entry.endswith(".pth"): top.add(_norm(entry.removesuffix(".py")))
    pth_files, pth_dirs = _pth_info(site_packages); search_paths = [*site_packages, *pth_dirs]; refs = _ref_map(os.path.join(root, "omega_core"))
    packages: dict[str, Any] = {}; dormant: list[str] = []
    for pkg in HIGH_LEVERAGE_PACKAGES:
        cand = (_norm(pkg),) + tuple(_norm(a) for a in _ALIASES.get(pkg, ())); modules = refs[pkg]
        importable = _importable(pkg, search_paths) if search_paths else False
        installed = any(c in top or c in dist_map for c in cand) or importable
        packages[pkg] = {"installed": installed, "importable": importable, "refs": len(modules), "modules": modules, "version": next((dist_map[c] for c in cand if c in dist_map), None)}
        if (installed or importable) and len(modules) <= 1: dormant.append(pkg)
    return {"ok": os.path.isdir(root), "repo_root": root, "venv_mounted": bool(site_packages), "site_packages": site_packages,
            "pth_files": pth_files, "installed_packages": sorted(dist_map), "venv_packages": packages, "packages": packages, "dormant_packages": dormant}

def _which(name: str) -> str | None:
    try: return shutil.which(name)
    except Exception as exc:  # noqa: BLE001 - unprobeable binary counts as absent
        _omega_swallow("capability_radar_which", exc, hot=True); return None
def scan_local_binaries() -> dict[str, str | None]:
    """Map each expected binary to its shutil.which() path, or None when absent."""
    return {name: _which(name) for name in BINARIES}

def scan_swallowed_hotspots(paths: Any = None, top_n: int | None = 10) -> list[dict[str, Any]]:
    """Group errors.jsonl by (tag, type); top entries carry a sample msg."""
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    try: limit = None if top_n is None else max(0, int(top_n))
    except Exception as exc:  # noqa: BLE001 - bogus top_n falls back to the default window
        _omega_swallow("capability_radar_topn", exc, hot=True); limit = 10
    for fp in _errors_files(paths):
        if not os.path.isfile(fp): continue
        data = _read_bytes(fp)
        if data is None: continue
        for line in data.splitlines():
            if not line.strip(): continue
            try: row = json.loads(line)
            except Exception as exc:  # noqa: BLE001 - malformed log line is skipped, never fatal
                _omega_swallow("capability_radar_errors_parse", exc, hot=True); continue
            if not isinstance(row, dict): continue
            key = (str(row.get("tag") or "unknown"), str(row.get("type") or "unknown")); msg = str(row.get("msg") or "")[:200]
            entry = groups.setdefault(key, {"tag": key[0], "type": key[1], "count": 0, "sample_msg": msg, "msg": msg}); entry["count"] += 1
    return sorted(groups.values(), key=lambda e: (-e["count"], e["tag"], e["type"]))[:limit]

def _resolve_repo_root(paths: Any, repo_root: Any) -> str:
    if repo_root is not None: return _coerce_root(repo_root)
    candidate = getattr(paths, "repo_root", None)
    if candidate is None and isinstance(paths, dict): candidate = paths.get("repo_root")
    if candidate is None and isinstance(paths, (str, os.PathLike)):
        p = str(os.fspath(paths))
        if os.path.isdir(os.path.join(p, "omega_core")) or os.path.isdir(os.path.join(p, ".venv")): candidate = p
    return _coerce_root(candidate)

def scan_capabilities(paths: Any = None, repo_root: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Full radar in one JSON-serializable dict; fail-safe on missing dirs/files."""
    start = time.perf_counter(); root = _resolve_repo_root(paths, repo_root); venv = scan_venv_packages(root)
    binaries = scan_local_binaries(); hotspots = scan_swallowed_hotspots(paths); ms = round((time.perf_counter() - start) * 1000)
    return {"ok": venv["ok"], "ms": ms, "venv_mounted": venv["venv_mounted"], "venv_packages": venv["packages"], "dormant_packages": venv["dormant_packages"],
            "binaries": binaries, "swallowed_hotspots": hotspots, "recommendations": _recommendations(venv, binaries, hotspots)}
