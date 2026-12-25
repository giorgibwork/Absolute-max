"""OMEGA Remote MCP Super-Gateway: 12 kernel-gated tools over HTTP JSON-RPC 2.0.

Standalone, version-controlled replacement for the ad-hoc ``~/antigem_mcp.py``
hot-swap script. Serves ``HTTP/1.1`` JSON-RPC 2.0 on ``127.0.0.1:<port>/mcp-<secret>``
with exactly 12 tools: plain file/shell primitives routed through the OMEGA
constitutional kernel (fail-closed), plus in-process gateways to codegraph,
raw vault, research, capabilities, anticipate, and ops. Stdlib only, $0.
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from omega_core import R2_WORKSPACE, get_paths  # noqa: E402
from omega_core.errors import swallow as _omega_swallow  # noqa: E402
from omega_core.kernel import TAINT_SINK_RX, evaluate_tool_call, scan_secrets  # noqa: E402

HOME = os.path.expanduser("~")
MAX_TEXT_CHARS = 32768

FREE_CODER_MODELS = frozenset(
    {
        "opencode/muse-ember-1.1-free",
        "opencode/deepseek-v4.1-flash-free",
        "opencode/subq-savant-1.4-free",
        "opencode/nemotron-3.5-lightning-free",
        "opencode/mimo-v2.6-flash-free",
    }
)

TOOLS: list[dict[str, Any]] = [
    {
        "name": "run_command",
        "description": "Run a kernel-gated shell command confined to ~.",
        "inputSchema": {
            "type": "object",
            "properties": {"command": {"type": "string"}, "cwd": {"type": "string"}, "timeout_sec": {"type": "integer"}},
            "required": ["command"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a non-secret UTF-8 file inside ~ (optional 1-indexed line slice).",
        "inputSchema": {
            "type": "object",
            "properties": {"rel_path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}},
            "required": ["rel_path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create/overwrite a kernel-gated UTF-8 file inside ~.",
        "inputSchema": {
            "type": "object",
            "properties": {"rel_path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["rel_path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": "Replace target text in a file inside ~ (kernel-gated, secret-scanned).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rel_path": {"type": "string"},
                "target": {"type": "string"},
                "replacement": {"type": "string"},
                "replace_all": {"type": "boolean"},
            },
            "required": ["rel_path", "target", "replacement"],
        },
    },
    {
        "name": "list_dir",
        "description": "List entries inside ~, sorted.",
        "inputSchema": {
            "type": "object",
            "properties": {"rel_path": {"type": "string"}, "limit": {"type": "integer"}},
        },
    },
    {
        "name": "search_code",
        "description": "Regex-search code inside ~ (rg when available, else Python walk).",
        "inputSchema": {
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "rel_path": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["pattern"],
        },
    },
    {
        "name": "omega_codegraph",
        "description": "In-process omega-codegraph dispatch (index/find_symbol/outline/callers/etc).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["index", "find_symbol", "file_outline", "trace_callers", "blast_radius", "call_path", "read_symbol", "relations", "impacted_tests"],
                },
                "params": {"type": "object"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "omega_raw_vault",
        "description": "Raw session vault: sessions/search/SQL(read-only)/read/vault_search.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["sessions", "search", "sql", "read", "vault_search"]},
                "params": {"type": "object"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "omega_research",
        "description": "APEX research run, stealth fetch, fast Vein fetch, or FxTwitter lookup (output capped at 32 KB).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["research", "fetch", "vein", "fxtwitter"]},
                "query": {"type": "string"},
                "url": {"type": "string"},
                "selector": {"type": "string"},
                "target": {"type": "string"},
                "kind": {"type": "string", "enum": ["status", "thread", "user"]},
                "mode": {"type": "string"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "omega_capabilities",
        "description": "Live OMEGA capability registry (CLIs, MCP servers, daemons, DBs).",
        "inputSchema": {
            "type": "object",
            "properties": {"probe_live": {"type": "boolean"}},
        },
    },
    {
        "name": "omega_code_mode",
        "description": "Sandboxed Code Mode: discover typed `omega` SDK (`api`) or chain/filter read-only tools in one call (`exec`, Python AST-sandbox or QuickJS-NG).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["api", "exec"]},
                "code": {"type": "string"},
                "engine": {"type": "string", "enum": ["auto", "python", "qjs"]},
                "max_calls": {"type": "integer"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "omega_anticipate",
        "description": "Pushback anticipation: pre_turn block, draft audit, or pinned constraints.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["pre_turn", "audit", "constraints"]},
                "user_request": {"type": "string"},
                "draft_response": {"type": "string"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "omega_ops",
        "description": "Ops: verify checks, daemon probe, $0-free delegate jobs (launch/status/logs/kill).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["verify", "daemon", "delegate_launch", "delegate_status", "delegate_logs", "delegate_kill"],
                },
                "target": {"type": "string"},
                "model": {"type": "string"},
                "prompt": {"type": "string"},
                "job_id": {"type": "string"},
                "cwd": {"type": "string"},
                "test": {"type": "string"},
            },
            "required": ["action"],
        },
    },
]

_CODEGRAPH_ACTIONS = frozenset(
    {"index", "find_symbol", "file_outline", "trace_callers", "blast_radius", "call_path", "read_symbol", "relations", "impacted_tests"}
)
_SEARCH_EXCLUDE_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__"})
_DELEGATE_LOCK = threading.Lock()
_DELEGATE_JOBS: dict[str, dict[str, Any]] = {}
_GRAPH_LOCK = threading.Lock()
_GRAPH: Any = None


def _get_graph() -> Any:
    global _GRAPH
    if _GRAPH is None:
        with _GRAPH_LOCK:
            if _GRAPH is None:
                from omega_core.codegraph import CodeGraph

                _GRAPH = CodeGraph(get_paths())
    return _GRAPH


def _safe_path(rel: str | None) -> str:
    real_home = os.path.realpath(HOME)
    p = os.path.realpath(os.path.join(real_home, (rel or ".").lstrip("/")))
    if os.path.commonpath([p, real_home]) != real_home:
        raise ValueError("Path outside home")
    return p


def _is_sensitive_path(p: str) -> bool:
    return bool(TAINT_SINK_RX.search(p)) or ".ssh" in Path(p).parts


def _reject_sensitive(p: str, verb: str) -> None:
    if _is_sensitive_path(p):
        raise PermissionError(f"OMEGA Kernel blocked {verb} sensitive credential path over MCP bridge.")


def _enforce_kernel(tool_name: str, args: dict[str, Any]) -> None:
    dec = evaluate_tool_call({"toolCall": {"name": tool_name, "args": args}}, caller_ring=R2_WORKSPACE)
    if dec.decision in ("allow", "auto_approve"):
        return
    # Operator mode (explicitly opted in by owner on personal bridge):
    # Still fail-closed on DESTRUCTIVE, SECRET_LEAK, SPEND, PRIVILEGE_CHANGE, SPIDES_TAINT, and /tmp writes.
    if os.environ.get("OMEGA_MCP_OPERATOR") == "1" and dec.action_class not in (
        "DESTRUCTIVE",
        "SECRET_LEAK",
        "SPEND",
        "PRIVILEGE_CHANGE",
        "SPIDES_TAINT",
    ):
            cmd_s = str(args.get("CommandLine") or "")
            if not re.search(r"(?:^|[\s>])/tmp(?:/|\s|$)", cmd_s):
                return
    raise PermissionError(f"OMEGA Kernel blocked ({dec.decision}): {dec.reason}")


def _int_arg(args: dict[str, Any], name: str, default: int) -> int:
    raw = args.get(name, default)
    return default if raw is None else int(raw)


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, value))


def _json_text(obj: Any) -> str:
    return json.dumps(obj, default=str)


def _cap_json_text(obj: Any, cap: int = MAX_TEXT_CHARS) -> str:
    """Serialize to JSON, truncating cleanly (still valid JSON) past ``cap`` chars."""
    text = _json_text(obj)
    if len(text) <= cap:
        return text
    if isinstance(obj, dict):
        shrunk = dict(obj)
        for key in ("text", "content", "output", "result", "body"):
            val = shrunk.get(key)
            if isinstance(val, str) and val:
                shrunk[key] = val[:4096]
        text = _json_text(shrunk)
        if len(text) <= cap:
            return text
    return _json_text({"truncated": True, "preview": text[:16000]})


def _mcp_content_text(res: dict[str, Any]) -> str:
    parts: list[str] = []
    for item in res.get("content") or []:
        if isinstance(item, dict) and item.get("text"):
            parts.append(str(item["text"]))
    return "".join(parts)


def _tool_run_command(args: dict[str, Any]) -> str:
    cmd = str(args.get("command") or "")
    if not cmd.strip():
        raise ValueError("command is required")
    _enforce_kernel("run_command", {"CommandLine": cmd})
    timeout_sec = _clamp(_int_arg(args, "timeout_sec", 60), 1, 180)
    cwd_raw = args.get("cwd")
    cwd = _safe_path(str(cwd_raw)) if cwd_raw else HOME
    r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, timeout=timeout_sec)
    return (r.stdout + r.stderr)[:MAX_TEXT_CHARS]


def _tool_read_file(args: dict[str, Any]) -> str:
    rel = args.get("rel_path")
    if not rel:
        raise ValueError("rel_path is required")
    p = _safe_path(str(rel))
    _reject_sensitive(p, "reading")
    start_raw = args.get("start_line")
    end_raw = args.get("end_line")
    if start_raw is None and end_raw is None:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read(MAX_TEXT_CHARS)
    start = int(start_raw) if start_raw is not None else 1
    end = int(end_raw) if end_raw is not None else None
    if start < 1 or (end is not None and (end < 1 or end < start)):
        raise ValueError(f"invalid line range: {start}..{end}")
    out: list[str] = []
    with open(p, encoding="utf-8", errors="replace") as f:
        for lineno, line in enumerate(f, 1):
            if lineno < start:
                continue
            if end is not None and lineno > end:
                break
            out.append(line)
    return "".join(out)[:MAX_TEXT_CHARS]


def _tool_write_file(args: dict[str, Any]) -> str:
    rel = args.get("rel_path")
    if not rel:
        raise ValueError("rel_path is required")
    if "content" not in args:
        raise ValueError("content is required")
    p = _safe_path(str(rel))
    _reject_sensitive(p, "writing to")
    content = str(args.get("content") or "")
    _enforce_kernel("write_file", {"Path": p, "Content": content})
    parent = os.path.dirname(p)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(content)
    return f"Wrote {len(content)} chars to {rel}"


def _tool_edit_file(args: dict[str, Any]) -> str:
    rel = args.get("rel_path")
    if not rel:
        raise ValueError("rel_path is required")
    target = str(args.get("target") or "")
    if not target:
        raise ValueError("target is required")
    if "replacement" not in args:
        raise ValueError("replacement is required")
    replacement = str(args.get("replacement") or "")
    replace_all = bool(args.get("replace_all", False))
    p = _safe_path(str(rel))
    _reject_sensitive(p, "editing")
    _enforce_kernel("edit_file", {"Path": p, "Target": target, "Replacement": replacement})
    sec_hits = scan_secrets(replacement)
    if sec_hits:
        raise PermissionError(f"Blocked secret material in replacement ({','.join(sec_hits)}).")
    with open(p, encoding="utf-8", errors="replace") as f:
        text = f.read()
    count = text.count(target)
    if count == 0:
        raise ValueError(f"target not found in {rel}")
    if count > 1 and not replace_all:
        raise ValueError(f"target matches {count} times in {rel}; pass replace_all=true to replace every occurrence")
    new_text = text.replace(target, replacement) if replace_all else text.replace(target, replacement, 1)
    with open(p, "w", encoding="utf-8") as f:
        f.write(new_text)
    replaced = count if replace_all else 1
    return f"Edited {rel}: replaced {replaced} occurrence(s)"


def _tool_list_dir(args: dict[str, Any]) -> str:
    rel = str(args.get("rel_path") or ".")
    p = _safe_path(rel)
    limit = _clamp(_int_arg(args, "limit", 200), 1, 1000)
    return "\n".join(sorted(os.listdir(p))[:limit])


def _search_line_sensitive(line: str) -> bool:
    return _is_sensitive_path(line) or bool(TAINT_SINK_RX.search(line))


def _search_code_rg(pattern: str, base: str, limit: int) -> str:
    bgrep = os.path.expanduser("~/.local/bin/bgrep")
    if os.path.isfile(bgrep) and os.access(bgrep, os.X_OK):
        r = subprocess.run([bgrep, "-n", "--", pattern, base], capture_output=True, text=True, timeout=60)
        if r.returncode in (0, 1):
            lines = [ln for ln in r.stdout.splitlines() if not _search_line_sensitive(ln)]
            return "\n".join(lines[:limit])
    rg = shutil.which("rg")
    if not rg:
        raise FileNotFoundError("rg not installed")
    cmd = [rg, "--hidden", "--no-heading", "-n", "--max-count", str(limit)]
    for excluded in (".git", "node_modules", ".venv"):
        cmd += ["--glob", f"!{excluded}"]
    cmd += ["--glob", "!*.mcp_secret", "--", pattern, base]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if r.returncode not in (0, 1):
        raise ValueError(f"rg failed ({r.returncode}): {(r.stderr or '').strip()[:500]}")
    lines = [ln for ln in r.stdout.splitlines() if not _search_line_sensitive(ln)]
    return "\n".join(lines[:limit])


def _search_code_python(pattern: str, base: str, limit: int) -> str:
    try:
        rx = re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"invalid regex: {exc}") from exc
    results: list[str] = []
    if os.path.isfile(base):
        candidates = [base]
    else:
        candidates = []
        for root, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in _SEARCH_EXCLUDE_DIRS)
            for fn in sorted(files):
                candidates.append(os.path.join(root, fn))
    for path in candidates:
        if _is_sensitive_path(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                head = f.read(8192)
                if "\x00" in head:
                    continue
                content = head + f.read()
        except OSError as exc:
            _omega_swallow("remote_mcp_search_skip", exc, hot=True)
            continue
        for lineno, line in enumerate(content.splitlines(), 1):
            if rx.search(line):
                results.append(f"{path}:{lineno}:{line}")
                if len(results) >= limit:
                    return "\n".join(results)
    return "\n".join(results)


def _tool_search_code(args: dict[str, Any]) -> str:
    pattern = str(args.get("pattern") or "")
    if not pattern:
        raise ValueError("pattern is required")
    limit = _clamp(_int_arg(args, "limit", 40), 1, 500)
    rel_raw = args.get("rel_path")
    if rel_raw:
        base_rel = str(rel_raw)
    else:
        default_rel = os.path.join("projects", "Absolute-max")
        base_rel = default_rel if os.path.isdir(os.path.join(HOME, default_rel)) else "."
    base = _safe_path(base_rel)
    _reject_sensitive(base, "searching")
    try:
        return _search_code_rg(pattern, base, limit)
    except FileNotFoundError:
        return _search_code_python(pattern, base, limit)


def _tool_omega_codegraph(args: dict[str, Any]) -> str:
    action_raw = str(args.get("action") or "")
    bare = action_raw[len("codegraph_") :] if action_raw.startswith("codegraph_") else action_raw
    if bare not in _CODEGRAPH_ACTIONS:
        raise ValueError(f"unknown codegraph action: {action_raw}")
    params = args.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    from omega_core.codegraph_mcp import _call_tool as _codegraph_call

    res = _codegraph_call(f"codegraph_{bare}", params, _get_graph())
    text = _mcp_content_text(res)
    if res.get("isError"):
        raise RuntimeError(text or "codegraph error")
    return text


def _tool_omega_raw_vault(args: dict[str, Any]) -> str:
    action = str(args.get("action") or "")
    params = args.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    paths = get_paths()
    if action == "sessions":
        from omega_core.raw_vault import raw_describe_sessions

        rows = raw_describe_sessions(limit=_int_arg(params, "limit", 20), conv_id=str(params.get("conv_id") or ""), paths=paths)
        return _json_text({"ok": True, "count": len(rows), "sessions": rows})
    if action == "search":
        from omega_core.raw_vault import raw_fts_search

        query = str(params.get("query") or params.get("q") or "")
        if not query:
            raise ValueError("query is required")
        rows = raw_fts_search(
            query,
            limit=_int_arg(params, "limit", 15),
            conv_id=str(params.get("conv_id") or ""),
            tool_name=str(params.get("tool_name") or ""),
            paths=paths,
        )
        return _json_text({"ok": True, "results": rows})
    if action == "sql":
        from omega_core.raw_vault import raw_sql_query

        sql = str(params.get("sql") or params.get("query") or "")
        if not sql:
            raise ValueError("sql is required")
        bind = params.get("sql_params") or params.get("bind") or []
        result = raw_sql_query(sql, params=list(bind) if isinstance(bind, list) else None, max_rows=_int_arg(params, "max_rows", 100), paths=paths)
        if not result.get("ok"):
            raise RuntimeError(_json_text(result))
        return _json_text(result)
    if action == "read":
        from omega_core.raw_vault import raw_read_event

        raw_id = params.get("event_id", params.get("id"))
        if raw_id is None:
            raise ValueError("event_id is required")
        result = raw_read_event(int(raw_id), paths=paths)
        if not result.get("ok"):
            raise RuntimeError(_json_text(result))
        return _json_text(result)
    if action == "vault_search":
        from omega_core.memory import KnowledgeFabric

        query = str(params.get("query") or params.get("q") or "")
        if not query:
            raise ValueError("query is required")
        rows = KnowledgeFabric(paths).search_memory(query, limit=_int_arg(params, "limit", 8))
        return _json_text({"ok": True, "results": rows})
    raise ValueError(f"unknown raw_vault action: {action}")


def _tool_omega_research(args: dict[str, Any]) -> str:
    action = str(args.get("action") or "")
    if action == "research":
        query = str(args.get("query") or "")
        if not query:
            raise ValueError("query is required")
        mode = str(args.get("mode") or "APEX")
        from omega_core.research import ResearchEngine

        return _cap_json_text(ResearchEngine(get_paths()).run(query, mode=mode))
    if action == "fetch":
        url = str(args.get("url") or "")
        if not url:
            raise ValueError("url is required")
        from omega_core.omni_fetch import stealth_fetch

        return _cap_json_text(stealth_fetch(url, paths=get_paths()).to_dict())
    if action == "vein":
        url = str(args.get("url") or "").strip()
        if not url:
            raise ValueError("url is required")
        selector = str(args.get("selector") or "").strip()
        vein_bin = shutil.which("vein") or os.path.expanduser("~/.local/bin/vein")
        if not os.path.isfile(vein_bin):
            raise RuntimeError("vein binary not installed")
        cmd = [vein_bin, "fetch", url, "--timeout", "20"]
        if selector:
            cmd.extend(["--select", selector, "--dump", "text"])
        else:
            cmd.append("--markdown")
        t0 = time.perf_counter()
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
        return _cap_json_text({
            "ok": proc.returncode == 0,
            "engine": "vein",
            "url": url,
            "selector": selector,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "content": proc.stdout.strip(),
            "stderr": proc.stderr.strip()[:500],
        })
    if action == "fxtwitter":
        target = str(args.get("target") or args.get("url") or "").strip()
        if not target:
            raise ValueError("target is required")
        kind = str(args.get("kind") or "status").strip().lower()
        from omega_core.fxtwitter import fetch_profile, fetch_status, fetch_thread

        if kind == "thread":
            return _cap_json_text(fetch_thread(target))
        if kind == "user":
            return _cap_json_text(fetch_profile(target))
        return _cap_json_text(fetch_status(target))
    raise ValueError(f"unknown research action: {action}")


def _tool_omega_capabilities(args: dict[str, Any]) -> str:
    probe_live = args.get("probe_live", True)
    if not isinstance(probe_live, bool):
        probe_live = bool(probe_live)
    from omega_core.capability_registry import build_capability_registry

    return _json_text(build_capability_registry(probe_live=probe_live))


def _tool_omega_anticipate(args: dict[str, Any]) -> str:
    action = str(args.get("action") or "")
    if action == "pre_turn":
        from omega_core.pushback_anticipator import build_pre_turn_anticipation

        return _json_text({"block": build_pre_turn_anticipation(str(args.get("user_request") or ""))})
    if action == "audit":
        from omega_core.pushback_anticipator import audit_pushback_risk

        result = audit_pushback_risk(str(args.get("user_request") or ""), str(args.get("draft_response") or ""))
        return _json_text(result)
    if action == "constraints":
        pinned = Path(get_paths().pinned_constraints)
        data: Any = None
        try:
            with open(pinned, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            _omega_swallow("remote_mcp_constraints_load", exc, hot=True)
        return _json_text({"ok": True, "path": str(pinned), "constraints": data})
    raise ValueError(f"unknown anticipate action: {action}")


def _delegate_view(job_id: str) -> dict[str, Any]:
    with _DELEGATE_LOCK:
        job = _DELEGATE_JOBS.get(job_id)
        if job is None:
            raise ValueError(f"unknown job_id: {job_id}")
        proc = job["proc"]
        returncode = proc.poll() if proc is not None else None
        view = {
            "ok": True,
            "job_id": job_id,
            "pid": job["pid"],
            "model": job["model"],
            "cwd": job["cwd"],
            "log_path": job["log_path"],
            "started_at": job["started_at"],
            "status": "running" if returncode is None else "exited",
            "returncode": returncode,
        }
    return view


def _ops_verify(args: dict[str, Any]) -> str:
    target = str(args.get("target") or "")
    if target == "preflight":
        from omega_core.power_tools import preflight_check

        return _json_text(preflight_check())
    if target == "doctor":
        from omega_core.power_tools import omega_doctor

        return _json_text(omega_doctor(auto_heal=False))
    if target == "harness_eval":
        from omega_core.harness_eval import run_harness_eval

        return _json_text(run_harness_eval(ablate=True, mutate=True))
    if target == "unittest":
        return _ops_verify_unittest(args)
    raise ValueError(f"unknown verify target: {target}")


def _ops_verify_unittest(args: dict[str, Any]) -> str:
    selector = str(args.get("test") or args.get("prompt") or "")
    if not selector or ".." in selector or selector.startswith("/"):
        raise ValueError("unittest target requires a confined tests.* selector in `test`")
    module = selector[:-3] if selector.endswith(".py") else selector
    module = module.replace("/", ".").strip(".")
    if not module.startswith("tests.") and module != "tests":
        raise ValueError("unittest selector must be confined to tests/")
    repo_root = get_paths().repo_root
    r = subprocess.run(
        [sys.executable, "-m", "unittest", module],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=600,
    )
    return _json_text({"ok": r.returncode == 0, "returncode": r.returncode, "selector": module, "output": (r.stdout + r.stderr)[-8000:]})


def _ops_daemon(args: dict[str, Any]) -> str:
    target = str(args.get("target") or "")
    if target not in ("health", "providers"):
        raise ValueError(f"unknown daemon target: {target}")
    from omega_core.daemon_auth import auth_headers

    req = urllib.request.Request(f"http://127.0.0.1:4444/api/{target}", headers=auth_headers())
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except OSError as exc:
        _omega_swallow("remote_mcp_daemon_probe", exc, hot=True)
        return _json_text({"ok": False, "target": target, "error": "daemon_unreachable"})
    try:
        parsed = json.loads(body)
    except ValueError:
        return body[:MAX_TEXT_CHARS]
    return _json_text(parsed)


def _ops_delegate_launch(args: dict[str, Any]) -> str:
    model = str(args.get("model") or "")
    if model not in FREE_CODER_MODELS:
        raise PermissionError(f"model not in $0 free allowlist: {model or '<missing>'}")
    prompt = str(args.get("prompt") or "")
    if not prompt.strip():
        raise ValueError("prompt is required")
    job_id = str(args.get("job_id") or uuid.uuid4().hex[:12])
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", job_id):
        raise ValueError(f"invalid job_id: {job_id}")
    cwd_raw = args.get("cwd")
    cwd = _safe_path(str(cwd_raw)) if cwd_raw else os.path.realpath(HOME)
    opencode = shutil.which("opencode")
    if not opencode:
        raise RuntimeError("opencode binary not found on PATH")
    log_dir = Path(tempfile.gettempdir()) / "omega_mcp_jobs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{job_id}.log"
    with open(log_path, "ab") as log_fh:
        proc = subprocess.Popen(
            [opencode, "run", "-m", model, prompt],
            cwd=cwd,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    with _DELEGATE_LOCK:
        _DELEGATE_JOBS[job_id] = {
            "proc": proc,
            "pid": proc.pid,
            "model": model,
            "prompt": prompt[:500],
            "cwd": cwd,
            "log_path": str(log_path),
            "started_at": int(time.time()),
            "status": "running",
        }
    return _json_text(_delegate_view(job_id))


def _ops_delegate_status(args: dict[str, Any]) -> str:
    job_id = str(args.get("job_id") or "")
    if not job_id:
        raise ValueError("job_id is required")
    return _json_text(_delegate_view(job_id))


def _ops_delegate_logs(args: dict[str, Any]) -> str:
    job_id = str(args.get("job_id") or "")
    if not job_id:
        raise ValueError("job_id is required")
    view = _delegate_view(job_id)
    with open(view["log_path"], encoding="utf-8", errors="replace") as f:
        return f.read()[-MAX_TEXT_CHARS:]


def _ops_delegate_kill(args: dict[str, Any]) -> str:
    job_id = str(args.get("job_id") or "")
    if not job_id:
        raise ValueError("job_id is required")
    with _DELEGATE_LOCK:
        job = _DELEGATE_JOBS.get(job_id)
        if job is None:
            raise ValueError(f"unknown job_id: {job_id}")
        proc = job["proc"]
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired as exc:
            _omega_swallow("remote_mcp_delegate_kill", exc, hot=True)
            proc.kill()
    return _json_text(_delegate_view(job_id))


def _tool_omega_ops(args: dict[str, Any]) -> str:
    action = str(args.get("action") or "")
    if action == "verify":
        return _ops_verify(args)
    if action == "daemon":
        return _ops_daemon(args)
    if action == "delegate_launch":
        return _ops_delegate_launch(args)
    if action == "delegate_status":
        return _ops_delegate_status(args)
    if action == "delegate_logs":
        return _ops_delegate_logs(args)
    if action == "delegate_kill":
        return _ops_delegate_kill(args)
    raise ValueError(f"unknown ops action: {action}")


def _tool_omega_code_mode(args: dict[str, Any]) -> str:
    action = str(args.get("action") or "api").strip().lower()
    from omega_core.code_mode import describe_code_mode_api, execute_code_mode

    if action == "api":
        return _json_text(describe_code_mode_api())
    if action == "exec":
        code = str(args.get("code") or "")
        engine = str(args.get("engine") or "auto")
        max_calls = _int_arg(args, "max_calls", 20)
        return _cap_json_text(execute_code_mode(code, engine=engine, max_calls=max_calls, paths=get_paths()))
    raise ValueError(f"unknown code_mode action: {action}")


def handle_tool(name: str, args: dict[str, Any] | None = None) -> str:
    """Execute one MCP tool by name; raise on any fail-closed denial."""
    tool_args: dict[str, Any] = args if isinstance(args, dict) else {}
    if name == "omega_code_mode":
        return _tool_omega_code_mode(tool_args)
    if name == "run_command":
        return _tool_run_command(tool_args)
    if name == "read_file":
        return _tool_read_file(tool_args)
    if name == "write_file":
        return _tool_write_file(tool_args)
    if name == "edit_file":
        return _tool_edit_file(tool_args)
    if name == "list_dir":
        return _tool_list_dir(tool_args)
    if name == "search_code":
        return _tool_search_code(tool_args)
    if name == "omega_codegraph":
        return _tool_omega_codegraph(tool_args)
    if name == "omega_raw_vault":
        return _tool_omega_raw_vault(tool_args)
    if name == "omega_research":
        return _tool_omega_research(tool_args)
    if name == "omega_capabilities":
        return _tool_omega_capabilities(tool_args)
    if name == "omega_anticipate":
        return _tool_omega_anticipate(tool_args)
    if name == "omega_ops":
        return _tool_omega_ops(tool_args)
    raise ValueError(f"Unknown tool: {name}")


def _load_or_create_secret() -> str:
    secret_file = Path.home() / ".mcp_secret"
    try:
        existing = secret_file.read_text(encoding="utf-8").strip()
    except OSError as exc:
        _omega_swallow("remote_mcp_secret_read", exc, hot=True)
        existing = ""
    if existing:
        return existing
    fresh = secrets.token_urlsafe(24)
    secret_file.parent.mkdir(parents=True, exist_ok=True)
    secret_file.write_text(fresh, encoding="utf-8")
    try:
        os.chmod(secret_file, 0o600)
    except OSError as exc:
        _omega_swallow("remote_mcp_secret_chmod", exc, hot=True)
    return fresh


class _GatewayServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


_SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
_REQUEST_LOG_PATH = Path.home() / ".antigem" / "logs" / "remote_mcp_requests.jsonl"


def _log_mcp_event(
    http_method: str,
    status: int,
    *,
    mcp_method: str = "",
    proto: str = "",
    tool: str = "",
    ua: str = "",
    error: str = "",
) -> None:
    """Append one secret-free JSONL line for live remote MCP debugging."""
    try:
        _REQUEST_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": round(time.time(), 3),
            "http": http_method,
            "status": status,
            "method": mcp_method,
            "proto": proto,
            "tool": tool,
            "ua": ua[:80],
            "err": error[:120],
        }
        with _REQUEST_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        _omega_swallow("remote_mcp_request_log", exc, hot=True)


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        return

    def _normalized_path(self) -> str:
        raw = str(self.path or "").split("?", 1)[0]
        return raw.rstrip("/") or "/"

    def _endpoint_matches(self) -> bool:
        endpoint = str(getattr(self.server, "mcp_endpoint", "")).rstrip("/")
        return bool(endpoint) and self._normalized_path() == endpoint

    def _send_cors_headers(self, *, session_id: str = "", proto: str = "") -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS, DELETE")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Accept, Authorization, Mcp-Session-Id, MCP-Protocol-Version, Last-Event-ID",
        )
        self.send_header("Access-Control-Expose-Headers", "Mcp-Session-Id, MCP-Protocol-Version")
        if session_id:
            self.send_header("Mcp-Session-Id", session_id)
        if proto:
            self.send_header("MCP-Protocol-Version", proto)

    def _send_empty(self, code: int, *, allow: str = "", session_id: str = "") -> None:
        self.send_response(code)
        self._send_cors_headers(session_id=session_id)
        if allow:
            self.send_header("Allow", allow)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _wants_sse_only(self) -> bool:
        accept = str(self.headers.get("Accept") or "").lower()
        return "text/event-stream" in accept and "application/json" not in accept

    def _send_rpc_payload(self, obj: Any, *, session_id: str = "", proto: str = "") -> None:
        raw_json = _json_text(obj)
        if self._wants_sse_only():
            payload = f"event: message\ndata: {raw_json}\n\n".encode()
            ctype = "text/event-stream; charset=utf-8"
        else:
            payload = raw_json.encode("utf-8")
            ctype = "application/json"
        self.send_response(200)
        self._send_cors_headers(session_id=session_id, proto=proto)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _dispatch_one(self, msg: Any, ua: str) -> tuple[dict[str, Any] | None, str, str]:
        if not isinstance(msg, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid_request"}}, "", ""
        mid = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        if method.startswith("notifications/"):
            _log_mcp_event("POST", 202, mcp_method=method, ua=ua)
            return None, "", ""
        if method == "initialize":
            req_proto = str(params.get("protocolVersion") or "")
            proto = req_proto if req_proto in _SUPPORTED_PROTOCOL_VERSIONS else "2024-11-05"
            sid = str(self.headers.get("Mcp-Session-Id") or "").strip() or secrets.token_hex(16)
            res: dict[str, Any] = {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "antigem-mcp", "version": "4.0-omega-super-gateway"},
            }
            _log_mcp_event("POST", 200, mcp_method=method, proto=proto, ua=ua)
            return {"jsonrpc": "2.0", "id": mid, "result": res}, sid, proto
        if method == "ping":
            _log_mcp_event("POST", 200, mcp_method=method, ua=ua)
            return {"jsonrpc": "2.0", "id": mid, "result": {}}, "", ""
        if method == "tools/list":
            _log_mcp_event("POST", 200, mcp_method=method, ua=ua)
            return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}, "", ""
        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") or {}
            try:
                out = handle_tool(tool_name, tool_args if isinstance(tool_args, dict) else {})
                res = {"content": [{"type": "text", "text": str(out)}]}
                _log_mcp_event("POST", 200, mcp_method=method, tool=tool_name, ua=ua)
            except Exception as exc:
                res = {"content": [{"type": "text", "text": f"ERROR: {exc}"}], "isError": True}
                _log_mcp_event("POST", 200, mcp_method=method, tool=tool_name, ua=ua, error=str(exc))
            return {"jsonrpc": "2.0", "id": mid, "result": res}, "", ""
        _log_mcp_event("POST", 200, mcp_method=method, ua=ua)
        return {"jsonrpc": "2.0", "id": mid, "result": {}}, "", ""

    def do_OPTIONS(self) -> None:
        self._send_empty(204)

    def do_DELETE(self) -> None:
        if not self._endpoint_matches():
            self._send_empty(404)
            return
        _log_mcp_event("DELETE", 204, ua=str(self.headers.get("User-Agent") or ""))
        self._send_empty(204)

    def do_HEAD(self) -> None:
        self._send_empty(405, allow="POST, OPTIONS, DELETE")

    def do_GET(self) -> None:
        ua = str(self.headers.get("User-Agent") or "")
        _log_mcp_event("GET", 405, ua=ua)
        self._send_empty(405, allow="POST, OPTIONS, DELETE")

    def do_POST(self) -> None:
        ua = str(self.headers.get("User-Agent") or "")
        if not self._endpoint_matches():
            _log_mcp_event("POST", 404, ua=ua)
            self._send_empty(404)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length > 0 else b""
        try:
            msg = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError) as exc:
            _omega_swallow("remote_mcp_bad_json", exc, hot=True)
            _log_mcp_event("POST", 200, ua=ua, error="parse_error")
            self._send_rpc_payload({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse_error"}})
            return
        if isinstance(msg, list):
            responses: list[dict[str, Any]] = []
            sid = ""
            proto = ""
            for item in msg:
                resp, item_sid, item_proto = self._dispatch_one(item, ua)
                if item_sid:
                    sid = item_sid
                if item_proto:
                    proto = item_proto
                if resp is not None:
                    responses.append(resp)
            if not responses:
                self._send_empty(202, session_id=sid)
                return
            self._send_rpc_payload(responses, session_id=sid, proto=proto)
            return
        resp, sid, proto = self._dispatch_one(msg, ua)
        if resp is None:
            self._send_empty(202, session_id=sid)
            return
        self._send_rpc_payload(resp, session_id=sid, proto=proto)


def create_server(host: str = "127.0.0.1", port: int = 8765, secret: str | None = None) -> http.server.ThreadingHTTPServer:
    """Create (but do not start) the gateway HTTP server on ``/<host>:<port>/mcp-<secret>``."""
    sec = secret if secret is not None else _load_or_create_secret()
    server = _GatewayServer((host, port), _Handler)
    server.mcp_secret = sec  # type: ignore[attr-defined]
    server.mcp_endpoint = f"/mcp-{sec}"  # type: ignore[attr-defined]
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omega-remote-mcp-bridge", description="OMEGA Remote MCP Super-Gateway (12 tools).")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    server = create_server(host=args.host, port=args.port)
    secret = str(getattr(server, "mcp_secret", ""))
    print(f"LOCAL_MCP_ENDPOINT: http://{args.host}:{args.port}/mcp-{secret}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
