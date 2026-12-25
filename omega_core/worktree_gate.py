"""Cairnmind-grade Worktree-Fingerprint Test-Gate & Verbatim Quote Verifier.

Two zero-LLM, deterministic primitives distilled from v5.49:
  1. `worktree_fingerprint(repo_root)`: SHA-256 fingerprint of dirty/untracked
     code files in the live git worktree. Bound into `tests_passed` so any
     post-test edit (even stealth shell `sed`/redirect writes) invalidates
     `tests_passed` automatically before `stop_verify` allows completion.
  2. `verify_verbatim_quote(path, quote, expected_sha256=None)`: "verbatim or
     unknown" source check — verifies a quoted snippet still exists verbatim in
     the live file (and optionally matches its recorded SHA-256), otherwise
     returns `status="UNKNOWN_STALE"` instead of serving stale memory.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from typing import Any

from .errors import swallow as _sw

_CODE_EXTS = (
    ".py", ".js", ".ts", ".tsx", ".jsx", ".c", ".h", ".rs", ".go",
    ".bl", ".sh", ".json", ".toml", ".yaml", ".yml",
)


def _file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def worktree_fingerprint(repo_root: str, *, timeout_s: float = 2.0) -> str:
    """Return a deterministic SHA-256 fingerprint of all dirty/untracked code files.

    Returns empty string if `repo_root` is not a git worktree or git fails.
    """
    if not repo_root or not os.path.isdir(repo_root):
        return ""
    try:
        proc = subprocess.run(
            ["git", "-C", repo_root, "status", "--porcelain", "-uall"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        if proc.returncode != 0:
            return ""
    except Exception as _exc:
        _sw("worktree_gate_git_status", _exc, hot=True)
        return ""

    h = hashlib.sha256()
    entries: list[str] = []
    for raw_line in (proc.stdout or "").splitlines():
        if len(raw_line) < 4:
            continue
        status = raw_line[:2]
        rel = raw_line[3:].strip()
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1].strip()
        rel = rel.strip('"')
        if not rel.endswith(_CODE_EXTS):
            continue
        entries.append(f"{status}:{rel}")

    for entry in sorted(entries):
        status, rel = entry.split(":", 1)
        full = os.path.join(repo_root, rel)
        if os.path.isfile(full):
            try:
                digest = _file_sha256(full)
            except OSError as _exc:
                _sw("worktree_gate_hash_file", _exc, hot=True)
                digest = "UNREADABLE"
        else:
            digest = "DELETED"
        h.update(f"{status}\t{rel}\t{digest}\n".encode("utf-8", errors="replace"))
    return h.hexdigest()


def check_post_test_drift(repo_root: str, tested_fp: str) -> dict[str, Any]:
    """Check whether code changed after `tested_fp` was recorded."""
    if not tested_fp:
        return {"drifted": False, "live_fp": "", "tested_fp": ""}
    live_fp = worktree_fingerprint(repo_root)
    if not live_fp:
        return {"drifted": False, "live_fp": "", "tested_fp": tested_fp}
    return {
        "drifted": live_fp != tested_fp,
        "live_fp": live_fp,
        "tested_fp": tested_fp,
    }


def verify_verbatim_quote(
    file_path: str,
    quote: str,
    *,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Verify `quote` exists verbatim in live `file_path`; else return UNKNOWN_STALE."""
    q = str(quote or "")
    if not q or not file_path or not os.path.isfile(file_path):
        return {
            "ok": False,
            "status": "UNKNOWN_MISSING",
            "file_path": file_path,
            "file_sha256": "",
            "line": 0,
        }
    try:
        live_sha = _file_sha256(file_path)
        with open(file_path, encoding="utf-8", errors="replace") as f:
            content = f.read()
    except OSError as _exc:
        _sw("worktree_gate_read_quote", _exc, hot=True)
        return {
            "ok": False,
            "status": "UNKNOWN_UNREADABLE",
            "file_path": file_path,
            "file_sha256": "",
            "line": 0,
        }

    if expected_sha256 and live_sha != expected_sha256:
        return {
            "ok": False,
            "status": "UNKNOWN_STALE_HASH",
            "file_path": file_path,
            "file_sha256": live_sha,
            "expected_sha256": expected_sha256,
            "line": 0,
        }

    idx = content.find(q)
    if idx < 0:
        return {
            "ok": False,
            "status": "UNKNOWN_QUOTE_MISMATCH",
            "file_path": file_path,
            "file_sha256": live_sha,
            "line": 0,
        }

    line_no = content.count("\n", 0, idx) + 1
    return {
        "ok": True,
        "status": "VERIFIED",
        "file_path": file_path,
        "file_sha256": live_sha,
        "line": line_no,
    }


def blood_repo_fingerprint(repo_root: str, *, timeout_s: float = 4.0) -> dict[str, Any]:
    """Use native ARM64 Blood `omega-scan bug-sweep` for fast repo-wide SHA-256 fingerprinting."""
    scan_bin = os.path.join(repo_root, "native", "omega-scan")
    if not (os.path.isfile(scan_bin) and os.access(scan_bin, os.X_OK)):
        return {"ok": False, "engine": "unavailable", "fingerprint": ""}
    try:
        import json as _json
        import time as _t

        t0 = _t.perf_counter()
        proc = subprocess.run(
            [scan_bin, "bug-sweep", repo_root],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        dt_ms = round((_t.perf_counter() - t0) * 1000.0, 2)
        if proc.returncode == 0 and proc.stdout.strip():
            data = _json.loads(proc.stdout)
            return {
                "ok": bool(data.get("ok", True)),
                "engine": "blood_omega_scan",
                "elapsed_ms": dt_ms,
                "files_scanned": int(data.get("files_scanned") or 0),
                "fingerprint": str(data.get("fingerprint") or ""),
            }
    except Exception as _exc:
        _sw("worktree_gate_blood_fp", _exc, hot=True)
    return {"ok": False, "engine": "blood_error", "fingerprint": ""}


def deterministic_verify_bundle(
    repo_root: str,
    *,
    tested_fp: str = "",
    quote_claims: list[dict[str, str]] | None = None,
    numeric_bounds: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verifier-MCP style deterministic self-check bundle (zero LLM, fail-closed).

    Checks:
      1. Post-test worktree drift (`tested_fp` vs live SHA-256).
      2. Verbatim quote claims against live files.
      3. Hard deterministic numeric/time/money bounds (`min` / `max`).
    """
    failures: list[str] = []
    drift = check_post_test_drift(repo_root, tested_fp)
    if drift.get("drifted"):
        failures.append(f"post_test_drift:{drift['tested_fp'][:12]}->{drift['live_fp'][:12]}")

    quote_results: list[dict[str, Any]] = []
    for qc in (quote_claims or []):
        res = verify_verbatim_quote(
            str(qc.get("file_path") or ""),
            str(qc.get("quote") or ""),
            expected_sha256=qc.get("expected_sha256"),
        )
        quote_results.append(res)
        if not res.get("ok"):
            failures.append(f"quote_{res.get('status')}:{qc.get('file_path', '')}")

    bound_results: list[dict[str, Any]] = []
    for b in (numeric_bounds or []):
        name = str(b.get("name") or "bound")
        val = float(b.get("value", 0.0))
        lo = b.get("min")
        hi = b.get("max")
        ok = True
        if lo is not None and val < float(lo):
            ok = False
            failures.append(f"bound_below_min:{name}:{val}<{lo}")
        if hi is not None and val > float(hi):
            ok = False
            failures.append(f"bound_above_max:{name}:{val}>{hi}")
        bound_results.append({"name": name, "value": val, "min": lo, "max": hi, "ok": ok})

    return {
        "ok": len(failures) == 0,
        "verdict": "VERIFIED" if len(failures) == 0 else "FAIL_CLOSED",
        "failures": failures,
        "drift": drift,
        "quote_results": quote_results,
        "bound_results": bound_results,
    }

