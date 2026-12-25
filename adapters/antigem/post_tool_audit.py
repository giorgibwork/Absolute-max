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
import threading
import time
from pathlib import Path
from typing import Any

_REPO = os.environ.get("OMEGA_REPO") or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from omega_core import (  # noqa: E402
    OmegaPaths,
    append_grepmem_fast,
    atomic_json_write,
    ensure_dirs,
    get_paths,
    locked_file_op,
)
from omega_core.compact_anchor import update_anchor_from_tool  # noqa: E402

MAX_AUDIT_LINES = 500

def _v20_spill_large_output(tool_name: str, payload: dict) -> dict[str, Any] | None:
    """V20_VFS_SPILL + CB Recoverable Bookmark: spill >4KB outputs with deterministic [CB:...] handle."""
    try:
        out = str(payload.get("output") or payload.get("tool_output") or "")
        if len(out) <= 4096:
            return None
        from omega_core.context_frames import bookmark_spill

        return bookmark_spill(out, label=tool_name or "tool_out")
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("post_tool_vfs_spill", _exc, hot=True)
        return None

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
CODE_EXTS = (".py", ".sh", ".js", ".ts", ".c", ".h")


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


def process_post_tool_payload(payload: dict[str, Any], *, paths: OmegaPaths | None = None) -> dict[str, Any]:
    t0_post = time.perf_counter()
    if not isinstance(payload, dict):
        return {}
    paths = paths or get_paths()
    ensure_dirs(paths)
    p = paths

    tc = payload.get("toolCall") or {}
    if not isinstance(tc, dict):
        tc = {}
    tool = str(tc.get("name") or "")
    args = tc.get("args") or {}
    if not isinstance(args, dict):
        args = {}
    cmd = str(
        args.get("CommandLine")
        or args.get("command")
        or args.get("cmd")
        or args.get("Path")
        or args.get("TargetFile")
        or args.get("AbsolutePath")
        or args.get("filePath")
        or args.get("file_path")
        or args.get("path")
        or ""
    )
    conv_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(payload.get("conversationId") or "default"))[:48] or "default"
    err = str(payload.get("error") or "")
    stderr_txt = str(payload.get("stderr") or "")
    _out_txt = str(payload.get("output") or payload.get("result") or payload.get("stdout") or "")
    try:
        from omega_core.policy_pdp import redact_tool_output

        _red = redact_tool_output(_out_txt, paths=paths)
        if _red.get("outcome") == "redact":
            _out_txt = str(_red.get("text") or _out_txt)
            payload = dict(payload)
            payload["output"] = _out_txt
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("post_tool_pdp_redact", _exc, hot=True)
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

    # 1d. Lossless L2 Raw Event Vault hook (offloaded off hot path to eliminate SQLite WAL write stalls)
    dt_post_ms = (time.perf_counter() - t0_post) * 1000.0
    def _write_raw_vault() -> None:
        try:
            from omega_core.raw_vault import record_raw_event
            record_raw_event(
                conv_id,
                "tool_call",
                tool_name=tool,
                cmd=cmd,
                args=args if isinstance(args, dict) else {},
                output=_out_txt,
                err=err,
                ok=not bool(err),
                elapsed_ms=dt_post_ms,
                paths=p,
            )
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("post_tool_raw_vault", _exc, hot=True)

    if os.environ.get("OMEGA_SYNC_RAW_VAULT") == "1":
        _write_raw_vault()
    else:
        threading.Thread(target=_write_raw_vault, daemon=True).start()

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
    served_to_credit: list[str] = []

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

        served = state.get("served_memory_keys") or []
        if isinstance(served, list) and served:
            served_to_credit.extend(str(k) for k in served)
            state["served_memory_keys"] = []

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
            try:
                from omega_core.worktree_gate import worktree_fingerprint as _wt_fp

                _fp = _wt_fp(p.repo_root)
                if _fp:
                    state["tested_worktree_fp"] = _fp
            except Exception as _exc:
                from omega_core.errors import swallow as _sw

                _sw("post_tool_worktree_fp", _exc, hot=True)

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

        # Live Compaction Livelock Monitor: track recent file reads and flag repeated post-compaction re-reads
        if tool in ("read_file", "view_file", "read") and cmd:
            _reads = list(state.get("recent_reads") or [])
            _reads.append(cmd[:160])
            _reads = _reads[-20:]
            state["recent_reads"] = _reads
            try:
                from omega_core.context_frames import detect_compaction_livelock

                _ll = detect_compaction_livelock(
                    _reads,
                    compaction_count=max(1, int(state.get("compaction_count", 0))),
                    residual_budget_bytes=4096,
                    working_set_bytes=2048,
                    repeat_threshold=3,
                )
                state["livelock_veto"] = bool(_ll.get("veto_compaction"))
                if _ll.get("repeated_targets"):
                    state["livelock_targets"] = _ll["repeated_targets"][:5]
            except Exception as _exc:
                from omega_core.errors import swallow as _sw

                _sw("post_tool_livelock", _exc, hot=True)

        atomic_json_write(st_path, state)
        return int(state.get("bash_streak", 0))

    bash_streak = 0
    try:
        bash_streak = int(locked_file_op(st_path + ".lock", _update_state) or 0)
    except Exception as e:
        sys.stderr.write(f"[omega post_tool_audit state_err] {type(e).__name__}: {e}\n")

    # Offload AEL SQLite feedback to a background thread so PostToolUse never blocks on SQLite locks
    if served_to_credit:
        def _bg_credit(keys: list[str], positive: bool) -> None:
            try:
                from omega_core.memory import KnowledgeFabric
                kf = KnowledgeFabric(p)
                for k in keys:
                    try:
                        kf.record_memory_feedback(k, positive=positive, note=f"turn:{'ok' if positive else 'fail'}")
                    except Exception as _exc:
                        from omega_core.errors import swallow as _sw
                        _sw("post_tool_ael_credit", _exc, hot=True)
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("post_tool_ael_credit_bg", _exc, hot=True)
        threading.Thread(target=_bg_credit, args=(list(served_to_credit), not bool(err)), daemon=True).start()

    dt_post_ms = (time.perf_counter() - t0_post) * 1000.0
    # Unified Error & Tool-Denial Ledger: record errors, non-zero exits, stderr failures, and failed omega-code calls.
    try:
        from omega_core.error_ledger import looks_like_stderr_error, parse_exit_code, record_error_event

        _is_exec_tool = tool in ("run_command", "bash", "sh", "omega-code", "run_workflow")
        _exit_code = parse_exit_code(payload=payload, output=(_out_txt if _is_exec_tool else ""), err=err)
        _has_nonzero_exit = _exit_code is not None and _exit_code != 0
        _has_stderr_err = bool(stderr_txt.strip()) and (_has_nonzero_exit or bool(err) or looks_like_stderr_error(stderr_txt))
        _has_output_tb = _is_exec_tool and (_exit_code is None or _exit_code != 0) and (("Traceback (most recent call last):" in _out_txt) or ("Encountered error in " in _out_txt))
        if err or _has_nonzero_exit or _has_stderr_err or _has_output_tb:
            _is_omega_code = ("omega-code" in cmd) or ("code-run" in cmd) or (tool == "omega-code")
            _src = "omega-code" if _is_omega_code else "post_tool_audit"
            if err and "tool call denied by pre-tool hook" in err.lower():
                _err_cls = "PRE_TOOL_DENIED"
            elif _is_omega_code:
                _err_cls = "OMEGA_CODE_ERROR"
            elif _has_nonzero_exit:
                _err_cls = "NON_ZERO_EXIT"
            elif _has_stderr_err:
                _err_cls = "STDERR_ERROR"
            elif _has_output_tb:
                _err_cls = "OUTPUT_TRACEBACK"
            else:
                _err_cls = "TOOL_ERROR"
            _reason_parts = [p_txt.strip() for p_txt in (err, stderr_txt) if p_txt and p_txt.strip()]
            if not _reason_parts and _has_output_tb:
                _reason_parts.append(_out_txt[-1500:])
            elif not _reason_parts and _has_nonzero_exit:
                _reason_parts.append(_out_txt[-1000:] or f"Command exited with code {_exit_code}")
            _full_cmd = cmd or (json.dumps(args, ensure_ascii=False) if args else "")
            record_error_event(
                source=_src,
                tool=tool,
                decision="error",
                exit_code=_exit_code,
                error_class=_err_cls,
                reason="\n".join(_reason_parts)[:4000],
                cmd_preview=_full_cmd[:500],
                conv_id=conv_id,
                payload=payload,
                elapsed_ms=dt_post_ms,
                paths=p,
            )
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("post_tool_error_ledger", _exc, hot=True)

    if err or dt_post_ms >= 250.0:
        try:
            from omega_core.self_heal import record_friction
            _err_low = err.lower()
            if err and ("context canceled" in _err_low or "aborted" in _err_low) and dt_post_ms < 50.0:
                _fkind = "user_abort"
            else:
                _fkind = "tool_error" if err else "hook_slow"
            record_friction(
                _fkind,
                tool=tool,
                reason=err[:160] if err else f"post_tool took {dt_post_ms:.1f}ms",
                cmd_preview=cmd[:120],
                elapsed_ms=dt_post_ms,
                conv_id=conv_id,
                paths=p,
            )
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("post_tool_friction", _exc, hot=True)

    nudges = []
    if bash_streak >= 3:
        _hard = bash_streak >= 6 or os.environ.get("OMEGA_HARD_CODEMODE", "0") == "1"
        _prefix = "[OMEGA CodeMode HARD GATE]" if _hard else "[OMEGA CodeMode Enforcer]"
        nudges.append(
            f"{_prefix} {bash_streak} sequential bash calls in a row detected. "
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
        return {"additionalContext": nudge}
    return {}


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
    res = process_post_tool_payload(payload)
    print(json.dumps(res))


if __name__ == "__main__":
    main()
