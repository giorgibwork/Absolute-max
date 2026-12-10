#!/usr/bin/env python3
"""KV-Cache-Stable AntiGem SessionStart adapter (OMEGA APEX v9.0).

Maximizes Gemini 4 Neon 95%-discount Implicit Prefix Caching by keeping Step 0
100% deterministic & static (`task_family="global"`, no cross-session mutable mission
bleed into unrelated chats or subagents). Dynamic memories & forged expert skills
auto-hydrate on-demand per turn via PreInvocation JIT hydration.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys

_REPO = os.path.expanduser("~/projects/Absolute-max")
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from omega_core import R2_WORKSPACE
from omega_core.memory import KnowledgeFabric
from omega_core.tool_manifest import get_live_tool_manifest


def main() -> None:
    try:
        _ = sys.stdin.read()
    except Exception:
        pass

    # Keep permanent Gemini App MCP bridge awake (guarded by flock inside start_mcp_bridge.sh)
    try:
        with socket.create_connection(("127.0.0.1", 8765), timeout=0.08):
            pass
    except OSError:
        bridge = os.path.expanduser("~/start_mcp_bridge.sh")
        if os.path.exists(bridge):
            subprocess.Popen(
                ["sh", bridge],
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
    except Exception:
        pass

    # Auto-warm resident omegactld Unix-domain socket daemon (eliminates 200ms cold-daemon p99 spike)
    if not os.path.exists(os.path.expanduser("~/.antigem/state/omegactld.sock")):
        omega_bin = os.path.expanduser("~/.local/bin/omega")
        if os.path.isfile(omega_bin):
            try:
                subprocess.Popen([omega_bin, "prewarm"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            except Exception:
                pass

    # Clean uncaged mode (default): keep Step 0 prompt load at 0 bytes so new chats start sharp
    # without meta-prompt bureaucracy. Set OMEGA_VERBOSE_SESSION=1 to restore legacy L1 prefix dump.
    if os.environ.get("OMEGA_VERBOSE_SESSION", "0") != "1":
        print("{}")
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
    blocks = []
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
    except Exception:
        pass
    try:
        tm = get_live_tool_manifest()
        if tm:
            blocks.append(tm)
    except Exception:
        pass
    # Goal-tracking spine: static hardlines + fresh mission state injected at every chat start.
    try:
        import json as _json
        _hpath = os.path.expanduser("~/projects/hardlines.json")
        if os.path.isfile(_hpath):
            _h = _json.load(open(_hpath))
            _hl = "\n".join("- " + x["rule"] for x in _h.get("hardlines", [])[:10])
            if _hl:
                blocks.append("<os_hardlines>\n" + _hl + "\n</os_hardlines>")
        _gpath = os.path.expanduser("~/projects/GOALS.md")
        if os.path.isfile(_gpath):
            _g = open(_gpath).read()
            # keep ~1200 chars max so the prefix stays lean and KV-cache friendly
            _g = _g.split("## Hard kill-switches")[0][:1200].strip()
            if _g:
                blocks.append("<os_mission>\n" + _g + "\n</os_mission>")
    except Exception:
        pass
    if not blocks:
        print("{}")
        return
    print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": "\n\n".join(blocks)}}]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
