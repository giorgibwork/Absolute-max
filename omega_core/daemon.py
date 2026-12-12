#!/usr/bin/env python3
"""Warm Resident Unix-Domain Socket Daemon (`omegactld`, OMEGA APEX v9.5).

Eliminates Python's ~25-100ms cold-start tax on Android by keeping all OMEGA modules,
compiled regexes, and SQLite PRAGMA-tuned paths hot in RAM (~18 MB RSS), serving the
compiled ARM64 C `omega-fast` client over a strictly user-owned (`0600`) Unix-domain
socket in ~2-5ms end-to-end!

Features:
- Single-instance flock lock + PID file (`~/.antigem/state/omegactld.pid`).
- Automatic source-code hot-reload: monitors newest mtime across `omega_core/` &
  `adapters/antigem/`; if any `.py` file changes, exits cleanly after current request
  so the next `omega-fast` call auto-respawns with fresh code (ZERO stale daemon bugs!).
- Strict `OMEGA_HOME` isolation per request (safe for sandboxes & unit tests).
- Thread-pool concurrency (`max_workers=6`) + 4-byte big-endian length-prefixed framing.
"""
from __future__ import annotations

import concurrent.futures
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import socket
import struct
import sys
import threading
import time
from typing import Any

_REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)
from omega_core import (
    R0_READONLY,
    R2_WORKSPACE,
    VERSION,
    OmegaPaths,
    append_grepmem_fast,
    atomic_json_write,
    ensure_dirs,
    get_paths,
    locked_file_op,
)
from omega_core.bavar import allocate_verification
from omega_core.cache_audit import audit_transcript, find_latest_transcript
from omega_core.codegraph import CodeGraph
from omega_core.compact_anchor import update_anchor_from_tool
from omega_core.critic import critique_response, extract_last_turn_from_transcript
from omega_core.errors import swallow as _omega_swallow
from omega_core.evo import EvolutionLab
from omega_core.expert import build_expert_brief
from omega_core.fabric import IntelligenceFabric
from omega_core.forge import SkillForge
from omega_core.kernel import evaluate_tool_call
from omega_core.memory import KnowledgeFabric
from omega_core.mission import MissionKernel
from omega_core.omni import query_local_corpus
from omega_core.router import route_invocation

MAX_FRAME = 4 * 1024 * 1024

# Load stop_verify module cleanly once at daemon startup
_STOP_PATH = os.path.join(_REPO, "adapters", "antigem", "stop_verify.py")
_stop_spec = importlib.util.spec_from_file_location("omega_stop_verify", _STOP_PATH)
_stop_mod = importlib.util.module_from_spec(_stop_spec)
assert _stop_spec and _stop_spec.loader
_stop_spec.loader.exec_module(_stop_mod)

# PostToolUse compiled regexes (identical to adapters/antigem/post_tool_audit.py)
_WEB_RX = re.compile(
    r"\b(?:web_gather\.py|deep_crawl\.py|search_web|read_url_content|omega\s+(?:crawl|research|feed|expert\b[^\n]*--acquire)|curl|browser_)",
    re.IGNORECASE,
)
_LOCAL_ONLY_RX = re.compile(r"--(?:query-only|offline|fast)\b", re.IGNORECASE)
_TEST_EXEC_RX = re.compile(r"(?:^|[;&|]\s*|/)(?:python3?\s+-m\s+(?:unittest|pytest)|pytest\b|omega['\"]?\s+(?:suite|preflight)\b)", re.IGNORECASE)
_NON_TEST_PREFIX_RX = re.compile(r"^\s*(?:echo|printf|grep|rg|cat|head|tail|sed|awk)\b", re.IGNORECASE)
_WRITE_TOOL_NAMES = {"write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"}
_CODE_EXTS = (".py", ".sh", ".js", ".ts", ".c", ".h")
_MAX_AUDIT_LINES = 500


def default_socket_path() -> str:
    return os.environ.get("OMEGA_SOCK") or os.path.expanduser("~/.antigem/state/omegactld.sock")


def default_pid_path() -> str:
    return os.path.expanduser("~/.antigem/state/omegactld.pid")


def _source_fingerprint() -> dict[str, tuple[int, int]]:
    """Per-file (mtime_ns, size) fingerprint: detects restores with preserved/older mtime."""
    out: dict[str, tuple[int, int]] = {}
    for sub in ("omega_core", os.path.join("adapters", "antigem")):
        d = os.path.join(_REPO, sub)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if fn.endswith(".py"):
                fp = os.path.join(d, fn)
                try:
                    st = os.stat(fp)
                    out[fp] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    pass
    return out


def _last_audit_hash(audit_path: str) -> str:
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
        _omega_swallow("daemon", _exc, hot=True)
    return "0" * 64


def _v20_spill_large_output(tool_name: str, payload: dict[str, Any]) -> None:
    """V20_VFS_SPILL: Save >4KB tool outputs to ~/.antigem/vfs so live chat stays cache-clean."""
    try:
        out = str(payload.get("output") or payload.get("tool_output") or payload.get("stdout") or "")
        if len(out) <= 4096:
            return
        vfs = Path.home() / ".antigem" / "vfs"
        vfs.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha256(out.encode("utf-8", errors="ignore")).hexdigest()[:12]
        (vfs / f"spill_{tool_name}_{h}.txt").write_text(out, encoding="utf-8", errors="ignore")
    except Exception as _exc:
        _omega_swallow("daemon_vfs_spill", _exc, hot=True)


def _handle_post_tool(payload: dict[str, Any], paths: OmegaPaths) -> dict[str, Any]:
    t0_post = time.perf_counter()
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
        or args.get("filePath")
        or args.get("file_path")
        or args.get("path")
        or ""
    )
    conv_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(payload.get("conversationId") or "default"))[:48] or "default"
    err = str(payload.get("error") or "")
    _v20_spill_large_output(tool, payload)

    try:
        update_anchor_from_tool(conv_id, tool, args, ok=not bool(err), err=err, paths=paths)
    except Exception as e:
        print(f"[DAEMON] anchor update failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)

    try:
        from omega_core.cognitive_kernel import record_post_tool_cognition
        record_post_tool_cognition(conv_id, tool, args, ok=not bool(err), err=err, paths=paths)
    except Exception as _exc:
        _omega_swallow("daemon_post_cog", _exc, hot=True)

    try:
        from omega_core.session_monitor import record_tool_activity
        _out_txt = str(payload.get("output") or payload.get("result") or payload.get("stdout") or "")
        record_tool_activity(conv_id, tool, args, ok=not bool(err), err=err, output=_out_txt, paths=paths)
    except Exception as _exc:
        _omega_swallow("daemon_post_monitor", _exc, hot=True)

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
        rec["prev"] = _last_audit_hash(paths.audit_log)
        rec["hash"] = hashlib.sha256(json.dumps(rec, sort_keys=True).encode("utf-8")).hexdigest()
        with open(paths.audit_log, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if os.path.getsize(paths.audit_log) > 120_000:
            with open(paths.audit_log, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            keep = min(_MAX_AUDIT_LINES, 250)
            if len(lines) > keep:
                tmp = f"{paths.audit_log}.{os.getpid()}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.writelines(lines[-keep:])
                os.replace(tmp, paths.audit_log)

    try:
        locked_file_op(paths.audit_log + ".lock", _append_audit)
    except Exception as e:
        print(f"[DAEMON] audit append failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)

    try:
        append_grepmem_fast(
            paths,
            "TOOL_CALL",
            {"tool": tool, "cmd_preview": cmd[:120], "ok": rec["ok"], "err": rec["err"]},
            task_family="runtime",
        )
    except Exception as _exc:
        _omega_swallow("daemon", _exc, hot=True)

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
                with open(st_path, "r", encoding="utf-8") as sf:
                    loaded = json.load(sf)
                if isinstance(loaded, dict):
                    state.update(loaded)
            except Exception as _exc:
                _omega_swallow("daemon", _exc, hot=True)

        served = state.get("served_memory_keys") or []
        if isinstance(served, list) and served:
            served_to_credit.extend(str(k) for k in served)
            state["served_memory_keys"] = []

        if (_WEB_RX.search(tool) or _WEB_RX.search(cmd)) and not _LOCAL_ONLY_RX.search(cmd):
            state["tainted_web"] = True
        if tool in _WRITE_TOOL_NAMES and cmd.endswith(_CODE_EXTS) and not err:
            state["code_edited"] = True
            state["tests_passed"] = False
            state["stop_continues"] = 0
        if tool in ("run_command", "bash") and not err and _TEST_EXEC_RX.search(cmd) and not _NON_TEST_PREFIX_RX.match(cmd):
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

        # Hybrid CodeMode streak enforcer on live hot path
        _is_bash = tool in ("run_command", "bash")
        _is_codemode = "codemode" in cmd.lower()
        _is_test = bool(_TEST_EXEC_RX.search(cmd) and not _NON_TEST_PREFIX_RX.match(cmd))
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
        print(f"[DAEMON] state update failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)

    # Offload AEL SQLite feedback to a daemon thread so PostToolUse never blocks on SQLite locks
    if served_to_credit:
        def _bg_credit(keys: list[str], positive: bool) -> None:
            try:
                kf = KnowledgeFabric(paths)
                for k in keys:
                    try:
                        kf.record_memory_feedback(k, positive=positive, note=f"turn:{'ok' if positive else 'fail'}")
                    except Exception as _exc:
                        _omega_swallow("daemon", _exc, hot=True)
            except Exception as _exc:
                _omega_swallow("daemon", _exc, hot=True)
        threading.Thread(target=_bg_credit, args=(list(served_to_credit), not bool(err)), daemon=True).start()
    dt_post_ms = (time.perf_counter() - t0_post) * 1000.0
    if err or dt_post_ms >= 250.0:
        try:
            from omega_core.self_heal import record_friction
            record_friction(
                "tool_error" if err else "hook_slow",
                tool=tool,
                reason=err[:160] if err else f"post_tool_daemon took {dt_post_ms:.1f}ms",
                cmd_preview=cmd[:120],
                elapsed_ms=dt_post_ms,
                conv_id=conv_id,
                paths=paths,
            )
        except Exception as _exc:
            _omega_swallow("daemon", _exc, hot=True)
    if bash_streak >= 3:
        hard = bash_streak >= 6 or os.environ.get("OMEGA_HARD_CODEMODE", "0") == "1"
        prefix = "[OMEGA CodeMode HARD GATE]" if hard else "[OMEGA CodeMode Enforcer]"
        nudge = (
            f"{prefix} {bash_streak} sequential bash calls in a row detected. "
            "STOP micro-calling bash and batch all remaining reads, patches, and tests into ONE `omega codemode run -` or single Python script."
        )
        return {"additionalContext": nudge}
    return {}


def handle_hook(event: str, raw_stdin: str, paths: OmegaPaths, caller_ring_raw: str | None) -> tuple[int, str]:
    if event == "pre_tool":
        if not raw_stdin.strip():
            return 0, json.dumps({"decision": "deny", "reason": "Fail-closed PreToolUse gate: empty hook payload."}) + "\n"
        try:
            payload = json.loads(raw_stdin)
            parse_err = False
        except Exception:
            payload = None
            parse_err = True
        if caller_ring_raw is None:
            ring = R2_WORKSPACE
        else:
            try:
                ring = int(caller_ring_raw)
            except ValueError:
                ring = R0_READONLY
        dec = evaluate_tool_call(payload, caller_ring=ring, raw_parse_error=parse_err, paths=paths)
        if dec.decision in ("allow", "auto_approve") and isinstance(payload, dict):
            try:
                from omega_core.cognitive_kernel import check_pre_tool_cognition
                _tc = payload.get("toolCall") or {}
                _ok_cog, _cog_code, _cog_reason = check_pre_tool_cognition(
                    str(payload.get("conversationId") or "default"),
                    str(_tc.get("name") or ""),
                    _tc.get("args") or {},
                    paths=paths,
                )
                _strict_cage = os.environ.get("OMEGA_STRICT_COG_CAGE") == "1"
                if not _ok_cog and (_strict_cage or _cog_code in ("USER_VETO_BLOCK", "KV_CACHE_SHIELD", "LAZY_SEARCH_BLOCK", "LAZY_SEARCH_SPAM", "TEST_TAMPER_BLOCK", "ROLE_CONTRACT_BLOCK")):
                    from omega_core.kernel import GateDecision
                    dec = GateDecision("deny", _cog_code, _cog_reason, ring)
            except Exception as _exc:
                _omega_swallow("daemon_pre_cog", _exc, hot=True)
        if dec.decision in ("deny", "ask", "force_ask"):
            try:
                from omega_core.self_heal import record_friction
                tc = (payload or {}).get("toolCall") or {} if isinstance(payload, dict) else {}
                args = tc.get("args") or {} if isinstance(tc, dict) else {}
                prev = str(args.get("CommandLine") or args.get("Path") or args.get("TargetFile") or "")[:120]
                record_friction(
                    "hook_block",
                    tool=str(tc.get("name") or ""),
                    decision=dec.decision,
                    action_class=dec.action_class,
                    reason=dec.reason,
                    cmd_preview=prev,
                    conv_id=str((payload or {}).get("conversationId") or "default") if isinstance(payload, dict) else "default",
                    paths=paths,
                )
            except Exception as _exc:
                _omega_swallow("daemon", _exc, hot=True)
        return 0, json.dumps(dec.to_hook_json(), ensure_ascii=False) + "\n"

    try:
        payload = json.loads(raw_stdin) if raw_stdin.strip() else {}
    except Exception:
        payload = {}

    if event == "session_start":
        cid = re.sub(r"[^a-zA-Z0-9_-]", "", str(payload.get("conversationId") or "default"))[:48] or "default"
        kf = KnowledgeFabric(paths)
        compiled = kf.compile_context(task_family="global", mission_id=None, caller_ring=R2_WORKSPACE, budget_chars=4000, telegraphic=True, conv_id=cid)
        ctx = compiled["context"].strip()
        if not ctx:
            return 0, "{}\n"
        return 0, json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": ctx}}]}, ensure_ascii=False) + "\n"

    if event == "pre_invocation":
        out = route_invocation(payload, paths=paths)
        return 0, json.dumps(out, ensure_ascii=False) + "\n"

    if event == "post_tool":
        out = _handle_post_tool(payload, paths)
        return 0, json.dumps(out, ensure_ascii=False) + "\n"

    if event == "stop":
        out = _stop_mod.evaluate_stop(payload, paths=paths)
        return 0, json.dumps(out, ensure_ascii=False) + "\n"

    return 1, json.dumps({"error": f"unknown_hook:{event}"}) + "\n"


def handle_cli(argv: list[str], paths: OmegaPaths, cwd: str | None = None) -> tuple[int, str]:
    """Execute fast local CLI subcommands directly in-process (<2ms!)."""
    if not argv:
        return 1, "omega requires a subcommand\n"
    cmd = argv[0]
    rest = argv[1:]

    def _j(obj: Any) -> str:
        return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"

    def _resolve(p: str) -> str:
        """Resolve caller-relative paths against the invoking directory, not daemon CWD."""
        if not p:
            return p
        p = os.path.expanduser(p)
        if os.path.isabs(p):
            return p
        return os.path.normpath(os.path.join(cwd or os.getcwd(), p))

    def _flag_val(flag: str, default: str = "") -> str:
        eq = flag + "="
        for i, tok in enumerate(rest):
            if tok == flag and i + 1 < len(rest):
                return rest[i + 1]
            if tok.startswith(eq):
                return tok[len(eq):]
        return default

    def _flag_present(flag: str) -> bool:
        eq = flag + "="
        return any(tok == flag or tok.startswith(eq) for tok in rest)

    def _pos_args(val_flags: set[str]) -> list[str]:
        out = []
        i = 0
        while i < len(rest):
            tok = rest[i]
            if any(tok == f or tok.startswith(f + "=") for f in val_flags):
                i += 2 if tok in val_flags else 1
                continue
            if tok.startswith("-"):
                i += 1
                continue
            out.append(tok)
            i += 1
        return out

    try:
        if cmd == "status":
            mk = MissionKernel(paths)
            fab = IntelligenceFabric(paths)
            lab = EvolutionLab(paths)
            active = mk.list_missions(state="ACTIVE", limit=10)
            pending_apr = mk.list_approvals(status="PENDING")
            models = fab.list_models()
            base_models = fab.list_base_models()
            qualified_base = [m["base_model"] for m in base_models if m["qualification_state"] == "QUALIFIED"]
            return 0, _j({
                "version": VERSION,
                "daemon": "omegactld_warm",
                "primary_model": "gemini-4-neon-xhigh",
                "critic_model": "gemini-4-carbon-high",
                "omega_home": paths.omega_home,
                "active_missions": len(active),
                "pending_approvals": len(pending_apr),
                "base_models_total": len(base_models),
                "base_models_qualified": len(qualified_base),
                "effort_endpoints_total": len(models),
                "qualified_base_models": qualified_base,
                "experiments_recorded": len(lab.list_experiments(limit=50)),
                "event_chain": mk.verify_event_chain(),
                "host_resources": fab.host_resources(),
            })

        if cmd == "code" and rest:
            cg = CodeGraph(paths)
            act = rest[0]
            pos = _pos_args({"--limit", "--hops"})[1:]
            if act == "find" and pos:
                return 0, _j(cg.find_symbol(pos[0], limit=int(_flag_val("--limit", "12"))))
            if act == "callers" and pos:
                return 0, _j(cg.trace_callers(pos[0], max_hops=int(_flag_val("--hops", "2")), limit=int(_flag_val("--limit", "25"))))
            if act == "outline" and pos:
                return 0, _j(cg.file_outline(_resolve(pos[0])))

        if cmd == "crawl" and _flag_present("--query-only"):
            pos = _pos_args({"--pages", "--bfs", "--workers", "--top"})
            if pos:
                return 0, _j(query_local_corpus(pos[0], top_k=int(_flag_val("--top", "8"))))

        if cmd == "expert" and _flag_present("--fast"):
            pos = _pos_args({"--pages", "--top"})
            if pos:
                res = build_expert_brief(
                    pos[0],
                    acquire=False,
                    auto_acquire_if_cold=False,
                    top_k=int(_flag_val("--top", "10")),
                    save_skill=(not _flag_present("--no-save")),
                    export_obsidian=_flag_present("--obsidian"),
                    paths=paths,
                )
                return 0, (res["brief_markdown"] + "\n") if _flag_present("--markdown") else _j(res)

        if cmd == "mem" and rest:
            kf = KnowledgeFabric(paths)
            act = rest[0]
            pos = _pos_args({"--family", "--ring", "--limit", "--budget", "--hops", "--mission-id"})[1:]
            fam = _flag_val("--family", "") or None
            ring = int(_flag_val("--ring", str(R2_WORKSPACE)))
            lim = int(_flag_val("--limit", "8"))
            if act == "search" and pos:
                return 0, _j(kf.search_memory(pos[0], task_family=fam, caller_ring=ring, include_global=(not _flag_present("--strict-family")), limit=lim))
            if act == "graph" and pos:
                return 0, _j(kf.graph_search(pos[0], task_family=fam, caller_ring=ring, hops=int(_flag_val("--hops", "2")), limit=lim))
            if act == "context":
                return 0, _j(kf.compile_context(task_family=fam or "general", mission_id=_flag_val("--mission-id", "") or None, caller_ring=ring, budget_chars=int(_flag_val("--budget", "5600"))))
            if act == "grep" and pos:
                return 0, _j(kf.grep_history(pos[0], task_family=fam, mission_id=_flag_val("--mission-id", "") or None, limit=int(_flag_val("--limit", "25"))))

        if cmd == "models" and rest:
            fab = IntelligenceFabric(paths)
            if rest[0] == "list":
                return 0, _j(fab.list_models() if _flag_present("--variants") else fab.list_base_models())
            if rest[0] == "route" and len(rest) >= 2:
                return 0, _j(fab.select_chain(rest[1]))

        if cmd == "forge" and len(rest) >= 2 and rest[0] == "match":
            sf = SkillForge(paths)
            pos = _pos_args({"--family", "--limit"})[1:]
            if pos:
                return 0, _j(sf.match_skills(pos[0], task_family=_flag_val("--family", "") or None, limit=int(_flag_val("--limit", "5"))))

        if cmd == "gate":
            pos = _pos_args({"--ring"})
            if pos:
                d = evaluate_tool_call({"toolCall": {"name": "run_command", "args": {"CommandLine": pos[0]}}}, caller_ring=int(_flag_val("--ring", str(R2_WORKSPACE))), paths=paths)
                return 0, _j(d.to_dict())

        if cmd == "cache-audit":
            tp = _flag_val("--transcript", "") or find_latest_transcript() or ""
            tp = _resolve(tp) if tp else tp
            thr = float(_flag_val("--threshold", "97.0"))
            if not tp:
                return 2, _j({"ok": False, "error": "no_transcript_with_telemetry"})
            res = audit_transcript(tp, threshold_pct=thr)
            fail_below = _flag_val("--fail-below", "")
            if fail_below:
                steady = res.get("steady_state_cache_hit_pct", 0.0) if res.get("ok") else 0.0
                if steady < float(fail_below) or not res.get("ok"):
                    return 1, _j({**res, "gate": "steady_state_cache_hit_pct", "threshold": float(fail_below), "verdict": "FAIL"})
            return 0, _j(res)

        if cmd == "critic":
            req = _flag_val("--request", "")
            draft = _flag_val("--draft", "")
            tpath = _resolve(_flag_val("--transcript", ""))
            dfile = _resolve(_flag_val("--draft-file", ""))
            tool_events, failed_tools, ver_ran = [], [], False
            if tpath:
                turn = extract_last_turn_from_transcript(tpath)
                req = req or turn["user_request"]
                draft = draft or turn["assistant_response"]
                tool_events = turn["tool_events"]
                failed_tools = turn["failed_tools"]
                ver_ran = bool(turn["verification_ran"])
            if dfile and os.path.isfile(os.path.expanduser(dfile)):
                with open(os.path.expanduser(dfile), "r", encoding="utf-8", errors="replace") as f:
                    draft = f.read()
            res = critique_response(req, draft, tool_events=tool_events, failed_tools=failed_tools, verification_ran=ver_ran, use_llm=False, paths=paths)
            return (0 if res.get("verdict") == "PASS" else 2), _j(res)

        if cmd == "bavar":
            pos = _pos_args({"--uncertainty", "--budget"})
            if pos:
                return 0, _j(allocate_verification(pos[0], uncertainty=float(_flag_val("--uncertainty", "0.2")), irreversible=_flag_present("--irreversible"), budget_remaining=float(_flag_val("--budget", "1.0"))))

        if cmd == "ledger":
            lp = os.path.join(paths.repo_root, "ledger", "status.json")
            with open(lp, "r", encoding="utf-8") as f:
                return 0, f.read()

        if cmd == "dashboard":
            from omega_core.cli import render_dashboard
            return 0, render_dashboard(paths)

        if cmd == "codemode" and rest and rest[0] == "stubs":
            from omega_core.codemode import render_codemode_stubs
            lang = "ts" if _flag_present("--ts") else "python"
            return 0, render_codemode_stubs(lang=lang)

        if cmd == "recall":
            from omega_core.power_tools import unified_recall
            pos = _pos_args({"--limit", "-n"})
            q = " ".join(pos).strip()
            if not q:
                return 1, "Usage: omega recall <query> [--limit N]\n"
            lim = int(_flag_val("--limit", _flag_val("-n", "10")) or 10)
            return 0, _j(unified_recall(q, limit=lim, paths=paths))

        if cmd == "chat-recall":
            import contextlib
            import io
            from types import SimpleNamespace

            from omega_core.cli import cmd_chat_recall
            pos = _pos_args({"--limit", "-n"})
            q = " ".join(pos).strip()
            if not q:
                return 1, "Usage: omega chat-recall <query> [--limit N]\n"
            lim = int(_flag_val("--limit", _flag_val("-n", "8")) or 8)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_chat_recall(SimpleNamespace(query=q, limit=lim))
            return 0, buf.getvalue()

        if cmd == "episode" and rest and rest[0] == "recall":
            from omega_core.power_tools import episode_recall
            pos = _pos_args({"--limit", "-n"})
            q = " ".join(pos[1:]).strip()
            lim = int(_flag_val("--limit", _flag_val("-n", "5")) or 5)
            return 0, _j(episode_recall(q, limit=lim))

        if cmd == "tools":
            from omega_core.tool_manifest import (
                get_live_tool_manifest,
                get_live_tool_summary,
            )
            force = _flag_present("--refresh")
            if _flag_present("--json"):
                return 0, _j(get_live_tool_summary(paths, force=force))
            return 0, get_live_tool_manifest(paths, force=force) + "\n"

        if cmd == "doctor":
            from omega_core.power_tools import omega_doctor
            return 0, _j(omega_doctor(auto_heal=not _flag_present("--no-heal")))

        if cmd == "code-metrics":
            from omega_core.oss_arsenal import code_metrics
            pos = _pos_args(set())
            target = _resolve(pos[0]) if pos else cwd
            return 0, _j(code_metrics(target))

        if cmd == "ast-search":
            from omega_core.oss_arsenal import ast_search
            pos = _pos_args({"--name", "--limit", "-n"})
            if not pos:
                return 1, "Usage: omega ast-search <kind> [dir] [--name RX] [--limit N]\n"
            kind = pos[0]
            target = _resolve(pos[1]) if len(pos) > 1 else cwd
            lim = int(_flag_val("--limit", _flag_val("-n", "40")) or 40)
            return 0, _j(ast_search(kind, target, name_rx=_flag_val("--name", ""), limit=lim))

        if cmd == "thinking-allocate":
            from omega_core.thinking_allocator import allocate_thinking
            pos = _pos_args(set())
            return 0, _j(allocate_thinking(" ".join(pos)))

        if cmd == "vault" and rest and rest[0] == "recall":
            from omega_core.memory import search_past_fixes
            pos = _pos_args({"--limit", "-n"})
            q = " ".join(pos[1:]).strip()
            lim = int(_flag_val("--limit", _flag_val("-n", "6")) or 6)
            return 0, _j({"ok": True, "hits": search_past_fixes(q, limit=lim, paths=paths)})

        if cmd == "voice" and rest and rest[0] in ("status", "search"):
            from omega_core.voice_transcribe import (
                search_voice_transcripts,
                voice_status,
            )
            if rest[0] == "status":
                return 0, _j(voice_status(paths))
            pos = _pos_args({"--limit", "-n"})
            q = " ".join(pos[1:]).strip()
            lim = int(_flag_val("--limit", _flag_val("-n", "6")) or 6)
            return 0, _j({"ok": True, "hits": search_voice_transcripts(q, limit=lim, paths=paths)})

        if cmd == "palantir" and rest and rest[0] in ("check", "brief"):
            from omega_core.palantir import palantir_brief, palantir_check
            pos = _pos_args({"--limit", "-n"})
            q = " ".join(pos[1:]).strip()
            if rest[0] == "brief":
                return 0, _j(palantir_brief(q, use_llm=False, paths=paths))
            lim = int(_flag_val("--limit", _flag_val("-n", "6")) or 6)
            return 0, _j(palantir_check(q, limit=lim, paths=paths))

        if cmd == "hive" and rest and rest[0] == "status":
            from omega_core.hive_mind import hive_status
            return 0, _j(hive_status(paths))

        if cmd == "darwin" and rest and rest[0] == "queue":
            from omega_core.darwin_loop import load_queue
            q = load_queue(paths)
            return 0, _j({"ok": True, "count": len(q), "winners": q})

        if cmd == "cognitive" and rest and rest[0] == "status":
            from omega_core.cognitive_kernel import load_cognitive_state
            cid = _flag_val("--conv", "default")
            return 0, _j({"ok": True, "state": load_cognitive_state(cid, paths=paths)})

        if cmd == "ship" and rest and rest[0] in ("workspace", "deploy-check"):
            from omega_core.project_ship import deploy_readiness, workspace_board
            if rest[0] == "deploy-check":
                return 0, _j(deploy_readiness())
            return 0, _j(workspace_board(root=_flag_val("--root", "~/projects")))

        if cmd == "repomap":
            from omega_core.power_tools import repo_map
            pos = _pos_args({"--max-files"})
            target = _resolve(pos[0]) if pos else (cwd or os.getcwd())
            mf = int(_flag_val("--max-files", "80") or 80)
            return 0, _j(repo_map(target, max_files=mf))



    except Exception as e:
        return 1, json.dumps({"error": f"{type(e).__name__}: {e}"}) + "\n"

    return 1, json.dumps({"error": f"unsupported_fast_cli:{argv}"}) + "\n"


def _recv_exact(conn: socket.socket, n: int) -> bytes | None:
    chunks = bytearray()
    while len(chunks) < n:
        part = conn.recv(n - len(chunks))
        if not part:
            return None
        chunks.extend(part)
    return bytes(chunks)


def serve(sock_path: str | None = None) -> None:
    sp = sock_path or default_socket_path()
    if os.path.dirname(sp):
        os.makedirs(os.path.dirname(sp), exist_ok=True)
    pid_path = (sp + ".pid") if sock_path else default_pid_path()
    if os.path.dirname(pid_path):
        os.makedirs(os.path.dirname(pid_path), exist_ok=True)
    lock_fd = open(pid_path + ".lock", "a+", encoding="utf-8")
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_fd.close()
        return

    with open(pid_path, "w", encoding="utf-8") as pf:
        pf.write(str(os.getpid()))

    if os.path.exists(sp):
        # Never unlink a live daemon's socket (e.g. pid lock was deleted externally).
        stale = True
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.settimeout(0.3)
            probe.connect(sp)
            stale = False
        except OSError:
            pass
        finally:
            probe.close()
        if stale:
            try:
                os.unlink(sp)
            except OSError:
                pass

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sp)
    os.chmod(sp, 0o600)
    srv.listen(32)
    srv.settimeout(1.5)

    boot_fp = _source_fingerprint()
    stop_event = threading.Event()
    slots = threading.Semaphore(6)  # bounds queued fds so EMFILE cannot kill the daemon

    def _sig_handler(*_a):
        stop_event.set()
        try:
            srv.close()  # unblock accept() immediately instead of waiting up to 1.5s
        except Exception as _exc:
            _omega_swallow("daemon", _exc, hot=True)

    signal.signal(signal.SIGTERM, _sig_handler)
    signal.signal(signal.SIGINT, _sig_handler)

    def _reply(conn: socket.socket, rc: int, out: str) -> None:
        try:
            body = f"{rc}\n{out}".encode()
            conn.sendall(struct.pack("!I", len(body)) + body)
        except Exception as _exc:
            _omega_swallow("daemon", _exc, hot=True)

    def _serve_client(conn: socket.socket) -> None:
        try:
            conn.settimeout(4.0)
            hdr = _recv_exact(conn, 4)
            if not hdr:
                return
            (length,) = struct.unpack("!I", hdr)
            if length == 0 or length > MAX_FRAME:
                _reply(conn, 1, json.dumps({"error": "bad_frame_length"}) + "\n")
                return
            raw = _recv_exact(conn, length)
            if not raw:
                return
            req = json.loads(raw.decode("utf-8", errors="replace"))
            op = str(req.get("op") or "")
            paths = get_paths(omega_home=req.get("omega_home") or None)
            if op == "hook":
                rc, out = handle_hook(str(req.get("event") or ""), str(req.get("stdin") or ""), paths, req.get("caller_ring"))
            elif op == "cli":
                cwd = str(req.get("cwd") or "") or None
                rc, out = handle_cli(list(req.get("argv") or []), paths, cwd=cwd)
            elif op == "ping":
                rc, out = 0, json.dumps({"ok": True, "pid": os.getpid(), "version": VERSION}) + "\n"
            else:
                rc, out = 1, json.dumps({"error": f"unknown_op:{op}"}) + "\n"
            _reply(conn, rc, out)
        except Exception as e:
            # Always send a framed error: silent zero-byte replies force the C client
            # into a 4s stall + cold fallback + spurious daemon spawn.
            _reply(conn, 1, json.dumps({"error": f"{type(e).__name__}: {e}"}) + "\n")
        finally:
            try:
                conn.close()
            except Exception as _exc:
                _omega_swallow("daemon", _exc, hot=True)
            slots.release()

    hook_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="omega-hook")
    cli_pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="omega-cli")
    _lat_lock = threading.Lock()
    _op_latencies: dict[str, list[float]] = {}

    def _dispatch_conn(c: socket.socket) -> None:
        t0 = time.perf_counter()
        try:
            c.settimeout(1.5)
            hdr = _recv_exact(c, 4)
            if not hdr:
                slots.release()
                c.close()
                return
            (length,) = struct.unpack(">I", hdr)
            if length == 0 or length > 4 * 1024 * 1024:
                _reply(c, 1, json.dumps({"error": "invalid_request_size"}) + "\n")
                slots.release()
                c.close()
                return
            raw = _recv_exact(c, length)
            if not raw:
                slots.release()
                c.close()
                return
            req = json.loads(raw.decode("utf-8", errors="replace"))
            op = str(req.get("op", ""))
        except Exception as _exc:
            _omega_swallow("daemon", _exc, hot=True)
            try:
                _reply(c, 1, json.dumps({"error": f"{type(_exc).__name__}: {_exc}"}) + "\n")
                c.close()
            except Exception as _exc2:
                _omega_swallow("daemon", _exc2, hot=True)
            slots.release()
            return

        def _run_req() -> None:
            try:
                oh = req.get("omega_home") or None
                paths = get_paths(oh)
                if op == "hook":
                    rc, out = handle_hook(str(req.get("event") or ""), str(req.get("stdin") or ""), paths, req.get("caller_ring"))
                elif op == "cli":
                    argv = req.get("argv") or []
                    if argv == ["status"]:
                        rc, out = handle_cli(argv, paths, cwd=req.get("cwd") or None)
                        try:
                            d = json.loads(out)
                            with _lat_lock:
                                d["daemon_op_p50_ms"] = {
                                    k: round(sorted(v)[len(v) // 2], 2) for k, v in _op_latencies.items() if v
                                }
                            out = json.dumps(d, indent=2, ensure_ascii=False) + "\n"
                        except Exception as _exc:
                            _omega_swallow("daemon", _exc, hot=True)
                    else:
                        rc, out = handle_cli(argv, paths, cwd=req.get("cwd") or None)
                elif op == "ping":
                    rc, out = 0, json.dumps({"ok": True, "pid": os.getpid(), "version": VERSION}) + "\n"
                else:
                    rc, out = 1, json.dumps({"error": f"unknown_op:{op}"}) + "\n"
                _reply(c, rc, out)
                dt = (time.perf_counter() - t0) * 1000.0
                key = f"{op}:{req.get('event') or (req.get('argv') or [''])[0]}"
                with _lat_lock:
                    buf = _op_latencies.setdefault(key, [])
                    buf.append(dt)
                    if len(buf) > 64:
                        del buf[:-64]
            except Exception as _exc:
                _omega_swallow("daemon", _exc, hot=True)
                try:
                    _reply(c, 1, json.dumps({"error": f"{type(_exc).__name__}: {_exc}"}) + "\n")
                except Exception as _exc2:
                    _omega_swallow("daemon", _exc2, hot=True)
            finally:
                try:
                    c.close()
                except Exception as _exc:
                    _omega_swallow("daemon", _exc, hot=True)
                slots.release()

        target_pool = hook_pool if op in ("hook", "ping") else cli_pool
        target_pool.submit(_run_req)

    last_mtime_check = time.monotonic()
    try:
        while not stop_event.is_set():
            # Traffic-independent hot-reload check: run at top of loop so a steady
            # request stream cannot starve it (socket.timeout never fires under load).
            now = time.monotonic()
            if now - last_mtime_check >= 2.0:
                last_mtime_check = now
                if _source_fingerprint() != boot_fp:
                    # Clean hot-reload exit so next omega-fast auto-spawns updated code!
                    break
            if not slots.acquire(timeout=0.5):
                continue
            try:
                c, _ = srv.accept()
                _dispatch_conn(c)
            except TimeoutError:
                slots.release()
                continue
            except OSError:
                slots.release()
                if stop_event.is_set():
                    break
                # EMFILE/ENFILE: shed load, do NOT kill the daemon permanently.
                continue
    finally:
        # Close + unlink before waiting so clients never see a dead accept loop.
        try:
            srv.close()
        except Exception as _exc:
            _omega_swallow("daemon", _exc, hot=True)
        if os.path.exists(sp):
            try:
                os.unlink(sp)
            except OSError:
                pass
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
            lock_fd.close()
        except Exception as _exc:
            _omega_swallow("daemon", _exc, hot=True)
        hook_pool.shutdown(wait=True, cancel_futures=False)
        cli_pool.shutdown(wait=True, cancel_futures=False)


def daemon_status() -> dict[str, Any]:
    sp = default_socket_path()
    pid_path = default_pid_path()
    pid = 0
    if os.path.isfile(pid_path):
        try:
            with open(pid_path, "r", encoding="utf-8") as pf:
                pid = int(pf.read().strip())
        except Exception:
            pid = 0
    alive = False
    if os.path.exists(sp):
        c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            c.settimeout(1.0)
            c.connect(sp)
            payload = b'{"op":"ping"}'
            c.sendall(struct.pack("!I", len(payload)) + payload)
            hdr = _recv_exact(c, 4)
            if hdr:
                (n,) = struct.unpack("!I", hdr)
                resp = _recv_exact(c, n)
                if resp and b'"ok": true' in resp:
                    alive = True
        except Exception:
            alive = False
        finally:
            c.close()
    return {"running": alive, "pid": pid if alive else 0, "socket": sp}


def stop_daemon() -> dict[str, Any]:
    st = daemon_status()
    if st["running"] and st["pid"] > 0:
        try:
            os.kill(st["pid"], signal.SIGTERM)
        except OSError:
            pass
        # Poll until the socket is actually gone (fast now that SIGTERM closes srv).
        for _ in range(40):
            time.sleep(0.05)
            st = daemon_status()
            if not st["running"]:
                break
    return st


def _daemon_child_env() -> dict[str, str]:
    """Scrub per-request OMEGA_* context so an autostarted daemon cannot inherit caller isolation."""
    env = dict(os.environ)
    for k in ("OMEGA_HOME", "OMEGA_CALLER_RING", "OMEGA_NO_DAEMON"):
        env.pop(k, None)
    return env


def main() -> None:
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action == "serve":
        serve()
    elif action == "stop":
        print(json.dumps(stop_daemon(), indent=2))
    elif action == "status":
        print(json.dumps(daemon_status(), indent=2))
    elif action == "start":
        import subprocess
        st = daemon_status()
        if not st["running"]:
            subprocess.Popen(
                ["python3", "-S", os.path.realpath(__file__), "serve"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=_daemon_child_env(),
            )
            for _ in range(30):
                time.sleep(0.05)
                st = daemon_status()
                if st["running"]:
                    break
        print(json.dumps(st, indent=2))
    elif action == "restart":
        stop_daemon()
        import subprocess
        subprocess.Popen(
            ["python3", "-S", os.path.realpath(__file__), "serve"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=_daemon_child_env(),
        )
        st = {"running": False}
        for _ in range(30):
            time.sleep(0.05)
            st = daemon_status()
            if st["running"]:
                break
        print(json.dumps(st, indent=2))


if __name__ == "__main__":
    main()
