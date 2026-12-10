#!/usr/bin/env python3
"""Thin AntiGem PreToolUse adapter -> omega_core.kernel.evaluate_tool_call (strictly fail-closed).

NOTE on the native fast path: the C accelerator `native/omega-pre-tool` gives a
~7.6x faster path (measured 130ms -> 17ms for a verified-safe read tool with a
declared caller ring on this phone). It is only faster when the host invokes it
DIRECTLY — routing Python through a subprocess cannot help, because Python's
~118ms interpreter start is already paid before the child can be spawned.

So the host hook config should point at the C binary (or ~/tools/hooks/, which
the host reads), with this Python adapter as the documented fail-closed fallback
used when the binary is missing.
"""
from __future__ import annotations

import json
import os
import sys

_REPO = os.environ.get("OMEGA_REPO") or os.path.expanduser("~/projects/Absolute-max")
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from omega_core import R0_READONLY, R2_WORKSPACE
from omega_core.kernel import evaluate_tool_call


def main() -> None:
    raw = sys.stdin.read()
    if not raw.strip():
        print(json.dumps({"decision": "deny", "reason": "Fail-closed PreToolUse gate: empty hook payload."}))
        return
    try:
        payload = json.loads(raw)
        parse_err = False
    except Exception:
        payload = None
        parse_err = True

    raw_ring = os.environ.get("OMEGA_CALLER_RING")
    if raw_ring is None:
        ring = R2_WORKSPACE
    else:
        try:
            ring = int(raw_ring)
        except ValueError:
            # Fail-closed to R0_READONLY on malformed caller ring env var
            ring = R0_READONLY
    dec = evaluate_tool_call(payload, caller_ring=ring, raw_parse_error=parse_err)
    if dec.decision in ("allow", "auto_approve") and isinstance(payload, dict):
        try:
            from omega_core.cognitive_kernel import check_pre_tool_cognition
            _tc = payload.get("toolCall") or {}
            _ok_cog, _cog_code, _cog_reason = check_pre_tool_cognition(
                str(payload.get("conversationId") or "default"),
                str(_tc.get("name") or ""),
                _tc.get("args") or {},
            )
            _strict_cage = os.environ.get("OMEGA_STRICT_COG_CAGE") == "1"
            if not _ok_cog and (_strict_cage or _cog_code in ("USER_VETO_BLOCK", "KV_CACHE_SHIELD", "LAZY_SEARCH_BLOCK", "LAZY_SEARCH_SPAM", "TEST_TAMPER_BLOCK", "ROLE_CONTRACT_BLOCK")):
                from omega_core.kernel import GateDecision
                dec = GateDecision("deny", _cog_code, _cog_reason, ring)
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("pre_tool_cog", _exc, hot=True)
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
            )
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("pre_tool_friction", _exc, hot=True)
    print(json.dumps(dec.to_hook_json(), ensure_ascii=False))


if __name__ == "__main__":
    main()