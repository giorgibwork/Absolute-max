#!/usr/bin/env python3
"""KV-Cache-Stable AntiGem SessionStart adapter (OMEGA APEX v9.0).

Maximizes Gemini 4 Neon 95%-discount Implicit Prefix Caching by keeping Step 0
100% deterministic & static (`task_family="global"`, no cross-session mutable mission
bleed into unrelated chats or subagents). Dynamic memories & forged expert skills
auto-hydrate on-demand per turn via PreInvocation JIT hydration.
"""
from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys

_REPO = os.environ.get("OMEGA_REPO") or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from omega_core import R2_WORKSPACE
from omega_core.context_frames import check_aoci_freshness, compile_stable_frame, write_aoci_map
from omega_core.memory import KnowledgeFabric
from omega_core.tool_evolver import evolve_tool_guards
from omega_core.tool_manifest import get_live_tool_manifest

# KV-cache drift audit ledger (see record_prefix_audit below).
_PREFIX_AUDIT_PATH = os.path.expanduser("~/.antigem/state/session_prefix_audit.json")


def record_prefix_audit(prefix: str) -> dict:
    """Append the compiled L1 prefix hash to the drift-audit ledger (bounded 50).

    2026 harness research falsifier: a session-context injection that mutates the
    prefix (timestamps, tool lists, memory-recall order) silently collapses the
    98-99% implicit-prefix-cache discount. Hashing every compiled prefix turns
    cross-session prefix drift from invisible into detectable.
    """
    import hashlib
    import json as _json
    import time as _t

    entry = {"sha256": hashlib.sha256(prefix.encode("utf-8")).hexdigest(), "len": len(prefix), "ts": int(_t.time())}
    try:
        data: dict = {"entries": []}
        if os.path.isfile(_PREFIX_AUDIT_PATH):
            with open(_PREFIX_AUDIT_PATH, encoding="utf-8") as f:
                loaded = _json.load(f)
            if isinstance(loaded, dict) and isinstance(loaded.get("entries"), list):
                data = loaded
        data["entries"].append(entry)
        data["entries"] = data["entries"][-50:]
        os.makedirs(os.path.dirname(_PREFIX_AUDIT_PATH), exist_ok=True)
        import threading as _th
        tmp = f"{_PREFIX_AUDIT_PATH}.tmp.{os.getpid()}.{_th.get_ident()}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                _json.dump(data, f)
            os.replace(tmp, _PREFIX_AUDIT_PATH)
        finally:
            if os.path.exists(tmp):
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("session_start_prefix_audit", _exc, hot=True)
    return entry


def main() -> None:
    with contextlib.suppress(Exception):
        _ = sys.stdin.read()

    # Keep permanent Gemini App MCP bridge awake (verify BOTH :8765 and supervisor PID lock)
    _mcp_port_up = False
    try:
        with socket.create_connection(("127.0.0.1", 8765), timeout=0.08):
            _mcp_port_up = True
    except OSError:
        _mcp_port_up = False
    _mcp_sup_up = False
    for _ldir in (os.environ.get("TMPDIR", ""), os.path.expanduser("~/.antigem/vfs")):
        if not _ldir:
            continue
        _pfile = os.path.join(_ldir, "mcp_bridge.lock", "pid")
        try:
            with open(_pfile, encoding="utf-8") as _pf:
                _mpid = int(_pf.read().strip())
            os.kill(_mpid, 0)
            _mcp_sup_up = True
            break
        except (OSError, ValueError):
            continue
    if not (_mcp_port_up and _mcp_sup_up):
        bridge = os.path.expanduser("~/start_mcp_bridge.sh")
        if os.path.exists(bridge):
            subprocess.Popen(
                ["bash", bridge],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )

    # Detached 10-min pre-warm sentinel (bytecode + omegactld + SQLite page cache + parallel DNS/TCP)
    _pw_stamp = os.path.expanduser("~/.antigem/state/last_prewarm.ts")
    try:
        import time as _t
        _age = _t.time() - os.path.getmtime(_pw_stamp) if os.path.isfile(_pw_stamp) else 9999
        if _age > 600:
            open(_pw_stamp, "w").close()
            _ob = os.path.expanduser("~/.local/bin/omega")
            if os.path.isfile(_ob):
                subprocess.Popen([_ob, "prewarm"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("session_start_prewarm", _exc, hot=True)

    # Auto-warm resident omegactld Unix-domain socket daemon (eliminates 200ms cold-daemon p99 spike)
    if not os.path.exists(os.path.expanduser("~/.antigem/state/omegactld.sock")):
        omega_bin = os.path.expanduser("~/.local/bin/omega")
        if os.path.isfile(omega_bin):
            with contextlib.suppress(Exception):
                subprocess.Popen([omega_bin, "prewarm"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    # Compact front-door briefing on every new chat so a fresh AI wakes up knowing
    # the workspace layout, live health, and exact self-check commands (instead of {}).
    # Set OMEGA_VERBOSE_SESSION=1 to also append the full legacy L1 prefix dump.
    _daemon_up = False
    try:
        with socket.create_connection(("127.0.0.1", 4444), timeout=0.06):
            _daemon_up = True
    except OSError:
        _daemon_bin = os.path.expanduser("~/.local/bin/omega-daemon")
        if os.path.isfile(_daemon_bin) and os.access(_daemon_bin, os.X_OK):
            _dlog_dir = os.path.expanduser("~/logs")
            _dlog_path = os.path.join(_dlog_dir, "omega_daemon.log")
            try:
                os.makedirs(_dlog_dir, exist_ok=True)
                with open(_dlog_path, "ab") as _dlog:
                    subprocess.Popen(
                        [_daemon_bin],
                        stdin=subprocess.DEVNULL,
                        stdout=_dlog,
                        stderr=_dlog,
                        start_new_session=True,
                    )
            except Exception as _exc:
                try:
                    os.makedirs(_dlog_dir, exist_ok=True)
                    with open(_dlog_path, "a", encoding="utf-8") as _dlog:
                        _dlog.write(f"omega-daemon spawn failed: {_exc!r}\n")
                except OSError as _log_exc:
                    from omega_core.errors import swallow as _sw_dlog
                    _sw_dlog("session_start_daemon_log", _log_exc, hot=True)
            else:
                import time as _time_mod

                _deadline = _time_mod.monotonic() + 0.6
                while _time_mod.monotonic() < _deadline and not _daemon_up:
                    try:
                        with socket.create_connection(("127.0.0.1", 4444), timeout=0.12):
                            _daemon_up = True
                    except OSError:
                        _time_mod.sleep(0.06)
                if not _daemon_up:
                    try:
                        with open(_dlog_path, "a", encoding="utf-8") as _dlog:
                            _dlog.write("omega-daemon spawn did not answer on 127.0.0.1:4444 within 0.6s\n")
                    except OSError as _log_exc:
                        from omega_core.errors import swallow as _sw_dlog
                        _sw_dlog("session_start_daemon_log", _log_exc, hot=True)
    _err_path = os.path.expanduser("~/.antigem/state/errors.jsonl")
    _err_bytes = os.path.getsize(_err_path) if os.path.isfile(_err_path) else 0
    _pin_count = 0
    try:
        _pin_path = os.path.expanduser("~/.antigem/memory/pinned_constraints.json")
        if os.path.isfile(_pin_path):
            with open(_pin_path, encoding="utf-8") as _pf:
                _pdata = json.load(_pf)
            if isinstance(_pdata, list):
                _pin_count = len(_pdata)
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("session_start_pin_count", _exc, hot=True)
    _active_missions = 0
    try:
        import sqlite3 as _sq
        _mdb = os.path.expanduser("~/.antigem/omega/missions.db")
        if os.path.isfile(_mdb):
            with _sq.connect(f"file:{_mdb}?mode=ro", uri=True, timeout=0.3) as _mc:
                _row = _mc.execute(
                    "SELECT COUNT(*) FROM missions WHERE state IN ('ACTIVE', 'WAITING_APPROVAL', 'BLOCKED')"
                ).fetchone()
                _active_missions = int(_row[0]) if _row else 0
    except Exception:
        _active_missions = 0
    _aoci_status = "MISSING"
    _aoci_sha = ""
    try:
        _aoci = check_aoci_freshness(_REPO)
        if not _aoci.get("fresh"):
            _aoci = write_aoci_map(_REPO)
            _aoci_status = "FRESH"
            _aoci_sha = str(_aoci.get("sha256") or "")
        else:
            _aoci_status = "FRESH"
            _aoci_sha = str(_aoci.get("live_sha256") or "")
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("session_start_aoci_check", _exc, hot=True)
    try:
        evolve_tool_guards()
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("session_start_tool_evolver", _exc, hot=True)
    _brief = (
        "<omega_workspace>\n"
        f"Active workspace: ~/projects/Absolute-max (status: daemon_4444={'UP' if _daemon_up else 'DOWN'}, "
        f"errors_jsonl_bytes={_err_bytes}, pinned_rules={_pin_count}, active_missions={_active_missions}, "
        f"aoci_map={_aoci_status}:{_aoci_sha[:8]} at docs/AOCI_MAP.txt)\n"
        "Map: omega_core/ (core engine & CLI), exocortex/ (memory & mind_mirror.py, Python), "
        "adapters/antigem/ (live hooks), native/omega-daemon/ (Rust :4444 service), tests/ (E2E & checks).\n"
        "Research: omega research <q> (single APEX 500p/300s mode: all lanes + HyperResearch + 2-hop citations + jury). If results are thin, stale, off-topic, or blocked, diagnose why, rewrite the query with sharper/native terms, and search again from multiple angles—never stop at one weak pass.\nVerify first: omega e2e (14 live end-to-end checks), omega fp audit (hard constraints), "
        "omega sync (goal state), omega risk (math/risk gates).\n"
        "Rules: explain changes in plain simple English; keep reliability & self-fixing over speed "
        "(keep exocortex/ & mind_mirror.py in Python); read AGENTS.md for full operator contract.\n"
        "</omega_workspace>"
    )
    if os.environ.get("OMEGA_VERBOSE_SESSION", "0") != "1":
        _frame = compile_stable_frame([("omega_workspace", _brief)], frame_name="omega_brief_v1")
        record_prefix_audit(_frame["prefix"])
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": _brief}}]}, ensure_ascii=False))
        return

    # Strictly deterministic static global L1 prefix -> maximizes cross-turn & cross-session KV-cache hits!
    try:
        kf = KnowledgeFabric()
        compiled = kf.compile_context(
            task_family="global",
            mission_id=None,
            caller_ring=R2_WORKSPACE,
            budget_chars=4000,
            telegraphic=True,
        )
    except Exception:
        print("{}")
        return
    blocks = [_brief]
    ctx = compiled["context"].strip()
    if ctx:
        blocks.append(ctx)
    try:
        from omega_core import get_paths as _get_paths
        from omega_core.constitution import block as _pin_block
        from omega_core.extreme_mode import anchor_block as _ext_anchor
        _p = _get_paths()
        _pin = _pin_block(_p)
        if _pin and "<pinned_constraints>" not in ctx:
            blocks.append(_pin)
        # extreme_mode / goal_drive are chat-scoped now; a fresh chat starts clean.
        _ = _ext_anchor
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("session_start_pin_block", _exc, hot=True)
    try:
        tm = get_live_tool_manifest()
        if tm:
            blocks.append(tm)
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("session_start_tool_manifest", _exc, hot=True)
    # Goal-tracking spine: static hardlines + fresh mission state injected at every chat start.
    try:
        import json as _json
        _hpath = os.path.expanduser("~/projects/hardlines.json")
        if os.path.isfile(_hpath):
            with open(_hpath, encoding="utf-8") as _hf:
                _h = _json.load(_hf)
            _hl = "\n".join("- " + x["rule"] for x in _h.get("hardlines", [])[:10])
            if _hl:
                blocks.append("<os_hardlines>\n" + _hl + "\n</os_hardlines>")
        _gpath = os.path.expanduser("~/projects/GOALS.md")
        if os.path.isfile(_gpath):
            with open(_gpath, encoding="utf-8") as _gf:
                _g = _gf.read()
            # keep ~1200 chars max so the prefix stays lean and KV-cache friendly
            _g = _g.split("## Active mission")[0][:800].strip()
            if _g:
                blocks.append("<os_mission>\n" + _g + "\n</os_mission>")
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("session_start_mission_spine", _exc, hot=True)
    if not blocks:
        print("{}")
        return
    text = "\n\n".join(blocks)
    # KV-cache drift audit: hash every compiled prefix (research falsifier — see docstring).
    record_prefix_audit(text)
    print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text}}]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
