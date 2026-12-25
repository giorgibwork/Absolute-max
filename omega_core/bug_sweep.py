"""Automated Multi-Angle Bug Sweep across omega_core/ and runtime symlinks."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

HOME = Path.home()
REPO_ROOT = Path(os.environ.get("OMEGA_REPO") or Path(__file__).resolve().parent.parent)
_SWEEP_CACHE: dict[str, tuple[str, dict[str, Any]]] = {}
_FP_CACHE: dict[str, tuple[float, str]] = {}
_FP_TTL_SEC = 2.0


def _repo_ast_fingerprint(root: Path) -> str:
    key = str(root.resolve())
    now = time.monotonic()
    cached = _FP_CACHE.get(key)
    if cached is not None and (now - cached[0]) < _FP_TTL_SEC:
        return cached[1]
    h = hashlib.sha256()
    for sub in ("omega_core", "tests"):
        d = root / sub
        if not d.is_dir():
            continue
        for fp in sorted(d.glob("*.py")):
            try:
                st = fp.stat()
                h.update(f"{sub}/{fp.name}:{st.st_mtime_ns}:{st.st_size}\n".encode())
            except OSError:
                continue
    digest = h.hexdigest()
    _FP_CACHE[key] = (now, digest)
    return digest


def _find_omega_scan(root: Path) -> str | None:
    """Locate native Blood `omega-scan` binary (repo native/ first, then ~/.local/bin)."""
    if os.environ.get("OMEGA_NO_BLOOD") == "1":
        return None
    for cand in (root / "native" / "omega-scan", HOME / ".local" / "bin" / "omega-scan"):
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def _find_unguarded_sqlite_funcs(fp: Path, tree: ast.AST) -> list[str]:
    """Detect any function calling sqlite3.connect without closing(), finally:, or returning the connection."""
    hits: list[str] = []
    if fp.name == "db.py":
        return hits
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        connect_lines: list[int] = []
        has_guard = False
        returns_conn = False
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                if isinstance(sub.func, ast.Attribute) and sub.func.attr == "connect":
                    if isinstance(sub.func.value, ast.Name) and sub.func.value.id == "sqlite3":
                        connect_lines.append(sub.lineno)
                elif isinstance(sub.func, ast.Attribute) and sub.func.attr == "closing" or isinstance(sub.func, ast.Name) and sub.func.id in ("closing", "open_sqlite"):
                    has_guard = True
            elif isinstance(sub, ast.Try) and sub.finalbody:
                has_guard = True
            elif isinstance(sub, ast.Return) and isinstance(sub.value, ast.Name) and sub.value.id in ("conn", "con", "c"):
                returns_conn = True
        if connect_lines and not has_guard and not returns_conn:
            hits.append(f"{fp.name}:{node.name}:{connect_lines[0]}")
    return hits


def run_bug_sweep(repo_root: Path | None = None, *, bypass_cache: bool = False) -> dict[str, Any]:
    """Sweep 7 bug classes mechanically: ruff F/E9/B, missing timeouts, lstrip prefix bugs, unguarded SQLite, broken symlinks."""
    root = Path(repo_root) if repo_root else REPO_ROOT
    no_blood = os.environ.get("OMEGA_NO_BLOOD") == "1"
    cache_key = f"{root.resolve()}|{'py' if no_blood else 'auto'}"
    fp_hash = _repo_ast_fingerprint(root)
    if not bypass_cache:
        cached = _SWEEP_CACHE.get(cache_key)
        if cached is not None and cached[0] == fp_hash:
            return dict(cached[1], cached=True)
    core_dir = root / "omega_core"
    py_files = sorted(core_dir.glob("*.py"))

    ruff_hits: list[str] = []
    r = subprocess.run(
        ["ruff", "check", "--select", "F,E9,B", "--ignore", "B007,B905", "--output-format", "json", str(core_dir)],
        capture_output=True, text=True, timeout=20,
    )
    try:
        for item in json.loads(r.stdout or "[]"):
            ruff_hits.append(f"{Path(item['filename']).name}:{item['location']['row']} [{item['code']}]")
    except (json.JSONDecodeError, KeyError, TypeError):
        if r.returncode != 0:
            ruff_hits.append((r.stderr or r.stdout or "ruff_error")[:160])

    subprocess_no_timeout: list[str] = []
    urlopen_no_timeout: list[str] = []
    lstrip_multi_char: list[str] = []
    unguarded_sqlite: list[str] = []
    non_daemon_wait_false: list[str] = []
    broken_symlinks: list[str] = []
    weak_oracles: list[str] = []
    test_methods_audited = 0
    engine = "python"

    scan_bin = _find_omega_scan(root)
    blood_ok = False
    if scan_bin is not None:
        try:
            br = subprocess.run(
                [scan_bin, "bug-sweep", str(root)],
                capture_output=True,
                text=True,
                timeout=20,
            )
            if br.returncode == 0 and br.stdout.strip():
                bdata = json.loads(br.stdout)
                if isinstance(bdata, dict) and int(bdata.get("files_scanned", -1)) == len(py_files):
                    subprocess_no_timeout = list(bdata.get("subprocess_no_timeout") or [])
                    urlopen_no_timeout = list(bdata.get("urlopen_no_timeout") or [])
                    lstrip_multi_char = list(bdata.get("lstrip_prefix_bugs") or [])
                    unguarded_sqlite = list(bdata.get("unguarded_sqlite_funcs") or [])
                    non_daemon_wait_false = list(bdata.get("non_daemon_wait_false") or [])
                    broken_symlinks = list(bdata.get("broken_symlinks") or [])
                    weak_oracles = list(bdata.get("weak_test_oracles") or [])
                    test_methods_audited = int(bdata.get("test_methods_audited") or 0)
                    engine = "blood:omega-scan"
                    blood_ok = True
        except Exception:
            blood_ok = False

    if not blood_ok:
        for fp in py_files:
            src = fp.read_text(encoding="utf-8", errors="ignore")
            try:
                tree = ast.parse(src, filename=str(fp))
            except SyntaxError as exc:
                ruff_hits.append(f"{fp.name}:SyntaxError:{exc.lineno}")
                continue
            unguarded_sqlite.extend(_find_unguarded_sqlite_funcs(fp, tree))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr == "run" and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess":
                        if "timeout" not in {k.arg for k in node.keywords}:
                            subprocess_no_timeout.append(f"{fp.name}:{node.lineno}")
                    elif node.func.attr == "urlopen":
                        if "timeout" not in {k.arg for k in node.keywords} and len(node.args) < 3:
                            urlopen_no_timeout.append(f"{fp.name}:{node.lineno}")
                    elif node.func.attr == ("shut" + "down") and fp.name not in ("codemode.py",):
                        for kw in node.keywords:
                            if kw.arg == "wait" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                                non_daemon_wait_false.append(f"{fp.name}:{node.lineno}")
                    elif node.func.attr in ("lstrip", "rstrip", "strip") and node.args:
                        arg0 = node.args[0]
                        if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) and arg0.value in ("www.", "http://", "https://"):
                            lstrip_multi_char.append(f"{fp.name}:{node.lineno}")

        for base in (HOME, HOME / ".local" / "bin", HOME / ".config" / "opencode" / "skills"):
            if base.exists():
                for item in base.iterdir():
                    if item.is_symlink() and not item.exists():
                        broken_symlinks.append(str(item))

        from omega_core.verification_engines import audit_test_oracles
        oracle_audit = audit_test_oracles(root)
        weak_oracles = (
            oracle_audit.get("zero_assertion_tests", [])
            + oracle_audit.get("tautology_asserts", [])
            + oracle_audit.get("swallowed_excepts", [])
        )
        test_methods_audited = oracle_audit.get("total_test_methods", 0)

    ok = not (
        ruff_hits
        or subprocess_no_timeout
        or urlopen_no_timeout
        or lstrip_multi_char
        or unguarded_sqlite
        or broken_symlinks
        or weak_oracles
        or non_daemon_wait_false
    )
    result = {
        "ok": ok,
        "engine": engine,
        "cached": False,
        "files_scanned": len(py_files),
        "ruff_fb_errors": ruff_hits[:10],
        "subprocess_no_timeout": subprocess_no_timeout[:10],
        "urlopen_no_timeout": urlopen_no_timeout[:10],
        "lstrip_prefix_bugs": lstrip_multi_char[:10],
        "unguarded_sqlite_funcs": unguarded_sqlite[:20],
        "broken_symlinks": broken_symlinks[:10],
        "weak_test_oracles": weak_oracles[:15],
        "non_daemon_wait_false": non_daemon_wait_false[:10],
        "test_methods_audited": test_methods_audited,
    }
    _SWEEP_CACHE[cache_key] = (fp_hash, result)
    return result
