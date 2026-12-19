#!/usr/bin/env python3
"""Ultra-fast Flock-Safe AntiGem PostToolUse adapter (OMEGA APEX v9.0 — Zero SQLite DDL on hot path).

Eliminates the 80ms SQLite KnowledgeFabric init & parallel-hook race conditions:
- Flock-protected SHA-256 audit chain + bounded size-triggered rotation
- Flock-protected zero-SQLite GrepMem append (`append_grepmem_fast`)
- Flock-protected lossless post-compact anchor update
- Accurate SPIDES web-taint (ignores local `--query-only`) & accurate `tests_passed` tracking
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

_REPO = os.path.expanduser("~/projects/Absolute-max")
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from omega_core import (  # noqa: E402
    append_grepmem_fast,
    atomic_json_write,
    ensure_dirs,
    get_paths,
    locked_file_op,
)
from omega_core.compact_anchor import update_anchor_from_tool  # noqa: E402

MAX_AUDIT_LINES = 500

def _v20_spill_large_output(tool_name: str, payload: dict) -> None:
    """V20_VFS_SPILL: Save >4KB tool outputs to ~/.antigem/vfs so live chat stays cache-clean."""
    try:
        out = str(payload.get("output") or payload.get("tool_output") or "")
        if len(out) <= 4096:
            return
        vfs = Path.home() / ".antigem" / "vfs"
        vfs.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha256(out.encode("utf-8", errors="ignore")).hexdigest()[:12]
        (vfs / f"spill_{tool_name}_{h}.txt").write_text(out, encoding="utf-8", errors="ignore")
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("post_tool_vfs_spill", _exc, hot=True)

WEB_RX = re.compile(
    r"\b(?:web_gather\.py|deep_crawl\.py|search_web|read_url_content|omega\s+(?:crawl|research|feed|expert\b[^\n]*--acquire)|curl|browser_)",
    re.IGNORECASE,
)
LOCAL_ONLY_RX = re.compile(r"--(?:query-only|offline|fast)\b", re.IGNORECASE)
TEST_EXEC_RX = re.compile(
    r"(?:^|[;&|\n]\s*|/)(?:python3?\s+(?:-m\s+(?:unittest|pytest)|[^\s]*run_tests_parallel\.py)|pytest\b|omega['\"]?\s+suite\b)",
    re.IGNORECASE,
)
NON_TEST_PREFIX_RX = re.compile(r"^\s*(?:echo|printf|grep|rg|cat|head|tail|sed|awk)\b", re.IGNORECASE)
WRITE_TOOL_NAMES = {"write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"}
CODE_EXTS = (".py", ".sh", ".js", ".ts")


def _last_hash(audit_path: str) -> str:
    if not os.path.exists(audit_path):
        return "0" * 64
    try:
        with open(audit_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 4096))
            for ln in reversed(f.read().decode("utf-8", "replace").splitlines()):
                if ln.strip():
                    return json.loads(ln).get("hash", "0" * 64)
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("post_tool_chain_hash", _exc, hot=True)
    return "0" * 64


def main() -> None:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        print("{}")
        return
    if not isinstance(payload, dict):
        print("{}")
        return

    paths = get_paths()
    ensure_dirs(paths)

    tc = payload.get("toolCall") or {}
    tool = str(tc.get("name") or "")
    args = tc.get("args") or {}
    cmd = str(
        args.get("CommandLine")
        or args.get("command")
        or args.get("cmd")
        or args.get("Path")
        or args.get("TargetFile")
        or args.get("AbsolutePath")
        or args.get("file_path")
        or args.get("path")
        or ""
    )
    conv_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(payload.get("conversationId") or "default"))[:48] or "default"
    err = str(payload.get("error") or "")
    _v20_spill_large_output(tool, payload)

    # 1. Flock-safe lossless post-compact anchor update (<3ms, 0 LLM tokens)
    try:
        update_anchor_from_tool(conv_id, tool, args, ok=not bool(err), err=err, paths=paths)
    except Exception as e:
        sys.stderr.write(f"[omega post_tool_audit anchor_err] {type(e).__name__}: {e}\n")

    # 1b. Cognitive Kernel state machine update (tracks walls, bypass rungs, search & edit counts)
    try:
        from omega_core.cognitive_kernel import record_post_tool_cognition
        record_post_tool_cognition(conv_id, tool, args, ok=not bool(err), err=err, paths=paths)
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("post_tool_cog", _exc, hot=True)

    # 1c. Local Session Monitor activity + test-peak tracking + async $0 drift check
    _mon_res = {}
    try:
        from omega_core.session_monitor import record_tool_activity
        _out_txt = str(payload.get("output") or payload.get("result") or payload.get("stdout") or "")
        _mon_res = record_tool_activity(conv_id, tool, args, ok=not bool(err), err=err, output=_out_txt, paths=paths)
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("post_tool_monitor", _exc, hot=True)

    # 2. Flock-safe SHA-256 hash-chained audit log (rotates ONLY when >120KB, zero whole-file read per call)
    cmd_hash = hashlib.sha256(f"{tool}:{cmd}".encode()).hexdigest()[:16]
    rec = {
        "ts": int(time.time()),
        "conv": conv_id,
        "tool": tool,
        "cmd_hash": cmd_hash,
        "cmd_preview": cmd[:120],
        "ok": not bool(err),
        "err": err[:160],
    }

    def _append_audit() -> None:
        rec["prev"] = _last_hash(paths.audit_log)
        rec["hash"] = hashlib.sha256(json.dumps(rec, sort_keys=True).encode("utf-8")).hexdigest()
        with open(paths.audit_log, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if os.path.getsize(paths.audit_log) > 120_000:
            with open(paths.audit_log, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            keep = min(MAX_AUDIT_LINES, 250)
            if len(lines) > keep:
                tmp = f"{paths.audit_log}.{os.getpid()}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.writelines(lines[-keep:])
                os.replace(tmp, paths.audit_log)

    try:
        locked_file_op(paths.audit_log + ".lock", _append_audit)
    except Exception as e:
        sys.stderr.write(f"[omega post_tool_audit log_err] {type(e).__name__}: {e}\n")

    # 3. Zero-SQLite flock-safe GrepMem append (<1ms)
    try:
        append_grepmem_fast(
            paths,
            "TOOL_CALL",
            {"tool": tool, "cmd_preview": cmd[:120], "ok": rec["ok"], "err": rec["err"]},
            task_family="runtime",
        )
    except Exception as e:
        sys.stderr.write(f"[omega post_tool_audit grepmem_err] {type(e).__name__}: {e}\n")

    # 4. Flock-safe per-session SPIDES taint + circuit-breaker + Stop-hook verification state
    st_path = os.path.join(paths.state_dir, f"{conv_id}.json")

    def _update_state() -> None:
        state = {
            "tainted_web": False,
            "last_fail_hash": "",
            "fail_streak": 0,
            "bash_streak": 0,
            "code_edited": False,
            "tests_passed": False,
            "stop_continues": 0,
            "critic_continues": 0,
            "last_critiqued_user_hash": "",
        }
        if os.path.exists(st_path):
            try:
                with open(st_path, encoding="utf-8") as sf:
                    loaded = json.load(sf)
                if isinstance(loaded, dict):
                    state.update(loaded)
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("post_tool_state_load", _exc, hot=True)

        # Do NOT taint on local zero-network `--query-only` / `--offline` / `--fast` commands
        if (WEB_RX.search(tool) or WEB_RX.search(cmd)) and not LOCAL_ONLY_RX.search(cmd):
            state["tainted_web"] = True

        if tool in WRITE_TOOL_NAMES and cmd.endswith(CODE_EXTS) and not err:
            state["code_edited"] = True
            state["tests_passed"] = False
            state["stop_continues"] = 0

        if tool in ("run_command", "bash") and not err and TEST_EXEC_RX.search(cmd) and not NON_TEST_PREFIX_RX.match(cmd):
            state["tests_passed"] = True
            state["code_edited"] = False
            state["stop_continues"] = 0

        if err:
            if state.get("last_fail_hash") == cmd_hash:
                state["fail_streak"] = int(state.get("fail_streak", 0)) + 1
            else:
                state["last_fail_hash"] = cmd_hash
                state["fail_streak"] = 1
        else:
            state["last_fail_hash"] = ""
            state["fail_streak"] = 0

        # Hybrid CodeMode streak enforcer: catch >=3 sequential non-codemode bash micro-calls
        _is_bash = tool in ("run_command", "bash")
        _is_codemode = "codemode" in cmd.lower()
        _is_test = bool(TEST_EXEC_RX.search(cmd) and not NON_TEST_PREFIX_RX.match(cmd))
        if _is_bash and not _is_codemode and not _is_test:
            state["bash_streak"] = int(state.get("bash_streak", 0)) + 1
        else:
            state["bash_streak"] = 0

        atomic_json_write(st_path, state)
        return int(state.get("bash_streak", 0))

    bash_streak = 0
    try:
        bash_streak = int(locked_file_op(st_path + ".lock", _update_state) or 0)
    except Exception as e:
        sys.stderr.write(f"[omega post_tool_audit state_err] {type(e).__name__}: {e}\n")

    nudges = []
    if bash_streak >= 3:
        nudges.append(
            f"[OMEGA CodeMode Enforcer] {bash_streak} sequential bash calls in a row detected. "
            "Batch remaining reads, patches, and tests into ONE `omega codemode run -` or single Python script."
        )
    _sl = _mon_res.get("semantic_lint") if isinstance(_mon_res, dict) else None
    if isinstance(_sl, dict) and _sl.get("violations"):
        _v_str = ", ".join(f"{v['rule']}({v['prob']:.2f})" for v in _sl["violations"][:5])
        nudges.append(
            f"[OMEGA Decision-2 Semantic Linter] Flagged >15-line edit: {_v_str}. Fix before finishing."
        )
    if nudges:
        nudge = "\n".join(nudges)
        sys.stderr.write(nudge + "\n")
        print(json.dumps({"additionalContext": nudge}))
    else:
        print("{}")


if __name__ == "__main__":
    main()
