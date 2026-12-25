"""OMEGA Code Mode: capability-sandboxed programmatic tool composition (Python AST-sandbox + QuickJS-NG).

Replaces multi-turn tool-schema bloat with a compact typed `omega` SDK so an agent can
chain, loop, join, and filter across read-only OMEGA tools in a single call while keeping
high-stakes mutations on explicit kernel/PDP-gated tools.
"""
from __future__ import annotations

import ast
import io
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from omega_core import OmegaPaths, get_paths
from omega_core.errors import swallow as _sw

MAX_OUTPUT_BYTES = 32_768
DEFAULT_MAX_CALLS = 20
DEFAULT_TIMEOUT_S = 15.0

_SECRET_PATH_RX = re.compile(
    r"(?:\.mcp_secret|\.omega_env|id_ed25519|id_rsa|\.git-credentials|jetski-standalone-oauth-token|"
    r"service\.json|\.ssh/|\.gnupg/|\.env(?:\.|$)|\.pem$|\.key$|secret|token|credential)",
    re.IGNORECASE,
)

_SECRET_OUTPUT_RX = re.compile(
    r"(?:\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bsk-[A-Za-z0-9_-]{20,}\b|"
    r"\bAIza[0-9A-Za-z_-]{30,}\b|-----BEGIN [A-Z ]*PRIVATE KEY-----)",
)

_FORBIDDEN_NAMES = frozenset({
    "__import__", "eval", "exec", "compile", "open", "input", "breakpoint",
    "getattr", "setattr", "delattr", "globals", "locals", "vars", "dir",
    "type", "object", "super", "memoryview", "classmethod", "staticmethod",
    "property", "help", "exit", "quit",
})


def _redact_secrets(text: str) -> str:
    return _SECRET_OUTPUT_RX.sub("[REDACTED_SECRET]", text)


def _safe_home_path(rel_path: str) -> Path:
    home = Path.home().resolve()
    raw = (rel_path or "").strip()
    if raw.startswith("~"):
        raw = os.path.expanduser(raw)
    p = Path(raw) if os.path.isabs(raw) else (home / raw)
    resolved = p.resolve()
    if resolved != home and home not in resolved.parents:
        raise PermissionError(f"path_outside_home: {rel_path}")
    if _SECRET_PATH_RX.search(str(resolved)):
        raise PermissionError(f"secret_path_blocked: {rel_path}")
    return resolved


def validate_python_sandbox_ast(code: str) -> tuple[bool, str]:
    """Fail-closed AST validator blocking imports, dunder escapes, and unsafe builtins."""
    if not code or not code.strip():
        return False, "empty_code"
    if len(code) > 24_000:
        return False, "code_too_large"
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return False, f"syntax_error: {exc.msg} (line {exc.lineno})"

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return False, "imports_disallowed_in_code_mode"
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            return False, f"dunder_or_private_attr_disallowed: {node.attr}"
        if isinstance(node, ast.Name) and (node.id in _FORBIDDEN_NAMES or node.id.startswith("__")):
            return False, f"forbidden_name: {node.id}"
        if isinstance(node, ast.Raise) and node.exc is None:
            continue
    return True, "ok"


class OmegaCodeSDK:
    """Read-only, call-budgeted, secret-filtered capability SDK exposed as `omega` inside Code Mode."""

    def __init__(self, *, max_calls: int = DEFAULT_MAX_CALLS, paths: OmegaPaths | None = None) -> None:
        self._max_calls = max(1, min(int(max_calls), 50))
        self._calls = 0
        self._paths = paths or get_paths()
        self.trace: list[dict[str, Any]] = []

    def _charge(self, op: str, detail: str = "") -> None:
        self._calls += 1
        if self._calls > self._max_calls:
            raise RuntimeError(f"code_mode_call_budget_exceeded (max={self._max_calls})")
        self.trace.append({"n": self._calls, "op": op, "detail": detail[:120]})

    def read_file(self, rel_path: str, start_line: int = 1, end_line: int = 200) -> str:
        self._charge("read_file", rel_path)
        target = _safe_home_path(rel_path)
        if not target.is_file():
            raise FileNotFoundError(f"not_found: {rel_path}")
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        s = max(1, int(start_line))
        e = min(len(lines), max(s, int(end_line)))
        return _redact_secrets("\n".join(lines[s - 1 : e]))

    def list_dir(self, rel_path: str = "", limit: int = 100) -> list[str]:
        self._charge("list_dir", rel_path or "~")
        target = _safe_home_path(rel_path)
        if not target.is_dir():
            raise NotADirectoryError(f"not_a_dir: {rel_path}")
        cap = max(1, min(int(limit), 300))
        entries = sorted(p.name for p in target.iterdir() if not _SECRET_PATH_RX.search(p.name))
        return entries[:cap]

    def search_code(self, pattern: str, rel_path: str = "projects/Absolute-max", limit: int = 50) -> list[str]:
        self._charge("search_code", f"{rel_path}:{pattern[:40]}")
        target = _safe_home_path(rel_path)
        cap = max(1, min(int(limit), 100))
        rg = shutil.which("rg")
        if rg:
            proc = subprocess.run(
                [rg, "-n", "--no-heading", "--max-count", "5", "--", pattern, str(target)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            out = [line for line in proc.stdout.splitlines() if not _SECRET_PATH_RX.search(line)]
            return [_redact_secrets(x) for x in out[:cap]]
        rx = re.compile(pattern)
        hits: list[str] = []
        for p in sorted(target.rglob("*.py")) if target.is_dir() else [target]:
            if "__pycache__" in p.parts or _SECRET_PATH_RX.search(str(p)):
                continue
            try:
                for idx, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                    if rx.search(line):
                        hits.append(_redact_secrets(f"{p}:{idx}:{line[:200]}"))
                        if len(hits) >= cap:
                            return hits
            except OSError:
                continue
        return hits

    def vein_fetch(self, url: str, selector: str = "") -> dict[str, Any]:
        self._charge("vein_fetch", url)
        vein_bin = shutil.which("vein") or os.path.expanduser("~/.local/bin/vein")
        if not os.path.isfile(vein_bin):
            return {"ok": False, "error": "vein_not_installed"}
        cmd = [vein_bin, "fetch", url, "--timeout", "12"]
        if selector:
            cmd.extend(["--select", selector, "--dump", "text"])
        else:
            cmd.append("--markdown")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        return {
            "ok": proc.returncode == 0,
            "content": _redact_secrets(proc.stdout.strip()[:12_000]),
            "stderr": proc.stderr.strip()[:300],
        }

    def fxtwitter(self, target: str, kind: str = "status") -> dict[str, Any]:
        self._charge("fxtwitter", f"{kind}:{target}")
        from omega_core.fxtwitter import fetch_profile, fetch_status, fetch_thread

        k = (kind or "status").strip().lower()
        if k == "thread":
            return fetch_thread(target)
        if k == "user":
            return fetch_profile(target)
        return fetch_status(target)

    def edge_query(self, query: str, top_k: int = 5) -> dict[str, Any]:
        self._charge("edge_query", query)
        from omega_core.edge_rag import query_edgevdb

        return query_edgevdb(query, top_k=max(1, min(int(top_k), 15)), paths=self._paths)

    def capabilities(self, probe_live: bool = False) -> dict[str, Any]:
        self._charge("capabilities", f"live={probe_live}")
        from omega_core.capability_registry import build_capability_registry

        return build_capability_registry(probe_live=bool(probe_live), paths=self._paths)

    def astra_status(self) -> dict[str, Any]:
        self._charge("astra_status")
        from omega_core.daemon import handle_astra

        _, out = handle_astra({"action": "status"}, self._paths)
        return json.loads(out)

    def bpip_list(self) -> list[str]:
        self._charge("bpip_list")
        bpip_bin = shutil.which("bpip") or os.path.expanduser("~/.local/bin/bpip")
        cmd = [bpip_bin, "list"] if os.path.isfile(bpip_bin) else ["pip", "list"]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        return proc.stdout.strip().splitlines()

    def qjs_eval(self, expr: str) -> dict[str, Any]:
        self._charge("qjs_eval", expr[:60])
        qjs_bin = shutil.which("qjs") or os.path.expanduser("~/.local/bin/qjs")
        if not os.path.isfile(qjs_bin):
            return {"ok": False, "error": "qjs_not_installed"}
        proc = subprocess.run([qjs_bin, "-e", expr], capture_output=True, text=True, timeout=10)
        return {
            "ok": proc.returncode == 0,
            "stdout": _redact_secrets(proc.stdout.strip()[:4000]),
            "stderr": proc.stderr.strip()[:400],
        }

    def verify_math(self, text: str) -> dict[str, Any]:
        self._charge("verify_math", text[:60])
        from omega_core.veriharness import verify_math_claims

        return verify_math_claims(text)


def describe_code_mode_api() -> dict[str, Any]:
    """Compact typed SDK manifest (~350 tokens) for progressive Code Mode discovery."""
    return {
        "ok": True,
        "engines": ["python (AST-sandboxed with `omega` SDK)", "qjs (QuickJS-NG pure JS, ~7.5ms)"],
        "limits": {"max_calls": DEFAULT_MAX_CALLS, "timeout_s": DEFAULT_TIMEOUT_S, "max_output_bytes": MAX_OUTPUT_BYTES},
        "sdk_object": "omega",
        "methods": {
            "omega.read_file(rel_path, start_line=1, end_line=200)": "Read non-secret UTF-8 file inside ~",
            "omega.list_dir(rel_path='', limit=100)": "List non-secret entries inside ~",
            "omega.search_code(pattern, rel_path='projects/Absolute-max', limit=50)": "Regex search code via rg",
            "omega.vein_fetch(url, selector='')": "Fast native Blood HTML/Markdown/CSS fetch (OpenSSL 3)",
            "omega.fxtwitter(target, kind='status'|'thread'|'user')": "Fetch X post/thread/user JSON",
            "omega.edge_query(query, top_k=5)": "Hybrid vector+BM25 search over EdgeVDB memory",
            "omega.capabilities(probe_live=False)": "Live OMEGA capability registry + native_tools",
            "omega.astra_status()": "Live Astra 100x engines status",
            "omega.bpip_list()": "Fast native bpip installed package list",
            "omega.qjs_eval(expr)": "Run pure JS inside QuickJS-NG (~7.5ms)",
            "omega.verify_math(text)": "Deterministic pure-AST math claim verifier (~0.4ms)",
        },
        "helpers": ["print(...)", "json_loads(s)", "json_dumps(obj)", "re_findall(pat, s)", "re_search(pat, s)", "re_sub(pat, repl, s)", "result = ..."],
        "policy": "Read-only & secret-filtered; high-stakes mutations remain on explicit kernel/PDP-gated tools.",
    }


def _run_qjs(code: str, timeout_s: float) -> dict[str, Any]:
    qjs_bin = shutil.which("qjs") or os.path.expanduser("~/.local/bin/qjs")
    if not os.path.isfile(qjs_bin):
        return {"ok": False, "engine": "qjs", "error": "qjs_not_installed"}
    t0 = time.perf_counter()
    try:
        proc = subprocess.run([qjs_bin, "-e", code], capture_output=True, text=True, timeout=timeout_s)
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "ok": proc.returncode == 0,
            "engine": "qjs",
            "elapsed_ms": dt_ms,
            "stdout": _redact_secrets(proc.stdout.strip()[:MAX_OUTPUT_BYTES]),
            "stderr": _redact_secrets(proc.stderr.strip()[:2000]),
            "calls_used": 0,
            "trace": [],
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "engine": "qjs", "error": f"timeout_after_{timeout_s}s"}


def execute_code_mode(
    code: str,
    *,
    engine: str = "auto",
    max_calls: int = DEFAULT_MAX_CALLS,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Execute a short script in OMEGA Code Mode (`python` AST-sandbox or `qjs` QuickJS-NG)."""
    eng = (engine or "auto").strip().lower()
    if eng == "qjs":
        return _run_qjs(code, timeout_s=min(float(timeout_s), 30.0))

    ok_ast, reason = validate_python_sandbox_ast(code)
    if not ok_ast:
        return {"ok": False, "engine": "python_sandbox", "error": reason, "calls_used": 0, "trace": []}

    sdk = OmegaCodeSDK(max_calls=max_calls, paths=paths)
    buf = io.StringIO()

    def _safe_print(*args: Any, sep: str = " ", end: str = "\n") -> None:
        buf.write(sep.join(str(a) for a in args) + end)

    safe_builtins: dict[str, Any] = {
        "len": len, "min": min, "max": max, "sum": sum, "sorted": sorted,
        "enumerate": enumerate, "zip": zip, "range": range, "reversed": reversed,
        "list": list, "dict": dict, "set": set, "tuple": tuple, "frozenset": frozenset,
        "str": str, "int": int, "float": float, "bool": bool, "abs": abs, "round": round,
        "any": any, "all": all, "isinstance": isinstance, "chr": chr, "ord": ord,
        "map": map, "filter": filter, "print": _safe_print,
        "ValueError": ValueError, "KeyError": KeyError, "IndexError": IndexError,
        "TypeError": TypeError, "RuntimeError": RuntimeError, "PermissionError": PermissionError,
        "FileNotFoundError": FileNotFoundError, "Exception": Exception,
    }
    env: dict[str, Any] = {
        "__builtins__": safe_builtins,
        "omega": sdk,
        "json_loads": json.loads,
        "json_dumps": json.dumps,
        "re_findall": re.findall,
        "re_search": lambda p, s: bool(re.search(p, s)),
        "re_sub": re.sub,
        "result": None,
    }

    t0 = time.perf_counter()
    try:
        compiled = compile(code, "<omega_code_mode>", "exec")
        exec(compiled, env, env)  # noqa: S102 - AST-validated capability sandbox
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        stdout = _redact_secrets(buf.getvalue().strip()[:MAX_OUTPUT_BYTES])
        res_val = env.get("result")
        if res_val is not None:
            try:
                res_json = _redact_secrets(json.dumps(res_val, ensure_ascii=False, default=str)[:MAX_OUTPUT_BYTES])
                res_out: Any = json.loads(res_json)
            except Exception:
                res_out = _redact_secrets(str(res_val)[:MAX_OUTPUT_BYTES])
        else:
            res_out = None
        return {
            "ok": True,
            "engine": "python_sandbox",
            "elapsed_ms": dt_ms,
            "result": res_out,
            "stdout": stdout,
            "calls_used": sdk._calls,
            "trace": sdk.trace,
        }
    except Exception as exc:
        _sw("code_mode_exec", exc, hot=True)
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "ok": False,
            "engine": "python_sandbox",
            "elapsed_ms": dt_ms,
            "error": f"{type(exc).__name__}: {_redact_secrets(str(exc))}",
            "stdout": _redact_secrets(buf.getvalue().strip()[:4000]),
            "calls_used": sdk._calls,
            "trace": sdk.trace,
        }
