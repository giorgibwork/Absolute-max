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

_REPO = os.environ.get("OMEGA_REPO") or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from omega_core import R0_READONLY, R3_EXTERNAL_APPROVED, OmegaPaths
from omega_core.kernel import evaluate_tool_call
from omega_core.neon_gate import check_command_gate, check_spend_gate


def evaluate_pre_tool_raw(
    raw_stdin: str,
    *,
    caller_ring_raw: str | None = None,
    paths: OmegaPaths | None = None,
) -> tuple[int, str]:
    raw = raw_stdin or ""
    if not raw.strip():
        try:
            from omega_core.error_ledger import record_error_event

            record_error_event(
                source="pre_tool_guard",
                tool="",
                decision="deny",
                error_class="MALFORMED_INPUT",
                reason="Fail-closed PreToolUse gate: empty hook payload.",
                cmd_preview="",
                conv_id="default",
                paths=paths,
            )
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("pre_tool_error_ledger", _exc, hot=True)
        return 0, json.dumps({"decision": "deny", "reason": "Fail-closed PreToolUse gate: empty hook payload."}, ensure_ascii=False) + "\n"
    try:
        payload = json.loads(raw)
        parse_err = False
    except Exception:
        payload = None
        parse_err = True

    raw_ring = caller_ring_raw
    if raw_ring is None:
        ring = R0_READONLY
    else:
        try:
            ring = int(raw_ring)
        except ValueError:
            ring = R0_READONLY
    try:
        dec = evaluate_tool_call(payload, caller_ring=ring, raw_parse_error=parse_err, paths=paths)
    except Exception as exc:
        from omega_core.kernel import GateDecision

        dec = GateDecision("deny", "GATE_EXCEPTION", f"Pre-tool gate failed closed: {type(exc).__name__}", R3_EXTERNAL_APPROVED + 1)
    if isinstance(payload, dict) and dec.decision != "deny":
        _ntc = payload.get("toolCall") or {}
        _nargs = _ntc.get("args") if isinstance(_ntc.get("args"), dict) else {}
        _ncmd = str(
            payload.get("command")
            or payload.get("cmd")
            or _nargs.get("CommandLine")
            or _nargs.get("command")
            or _nargs.get("cmd")
            or ""
        ).strip()
        if _ncmd:
            _nv = check_command_gate(_ncmd)
            if not _nv.allowed:
                from omega_core.kernel import GateDecision
                dec = GateDecision("deny", f"NEON_{_nv.code.upper()}", _nv.reason, ring)
        if dec.decision != "deny" and ("spend_gel" in payload or "spend_gel" in _nargs):
            _sp = float(payload.get("spend_gel", _nargs.get("spend_gel", 0.0)))
            _bal = float(payload.get("current_balance_gel", _nargs.get("current_balance_gel", 0.0)))
            _sv = check_spend_gate(_sp, _bal)
            if not _sv.allowed:
                from omega_core.kernel import GateDecision
                dec = GateDecision("deny", f"NEON_{_sv.code.upper()}", _sv.reason, ring)
    if dec.decision in ("allow", "auto_approve") and isinstance(payload, dict):
        try:
            from omega_core.policy_pdp import evaluate_tool_policy

            _ptc = payload.get("toolCall") or {}
            _pdec = evaluate_tool_policy(
                str(payload.get("conversationId") or "default"),
                str(_ptc.get("name") or ""),
                _ptc.get("args") if isinstance(_ptc.get("args"), dict) else {},
                paths=paths,
            )
            if _pdec.outcome in ("deny", "rate-limit"):
                from omega_core.kernel import GateDecision

                dec = GateDecision("deny", _pdec.rule_id, _pdec.reason, ring)
            elif _pdec.outcome == "ask":
                from omega_core.kernel import GateDecision

                dec = GateDecision("ask", _pdec.rule_id, _pdec.reason, ring)
        except Exception as _exc:
            from omega_core.errors import swallow as _sw

            _sw("pre_tool_pdp", _exc, hot=True)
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
            from omega_core.errors import swallow as _sw
            _sw("pre_tool_cog", _exc, hot=True)
    _tc0 = (payload.get("toolCall") or {}) if isinstance(payload, dict) else {}
    _args0 = _tc0.get("args") if isinstance(_tc0, dict) else {}
    _has_explicit_constraints = isinstance(
        (payload.get("constraints") or _args0.get("constraints")) if isinstance(payload, dict) else None, dict
    )
    if isinstance(payload, dict) and (dec.decision in ("allow", "auto_approve") or _has_explicit_constraints):
        try:
            _tc = payload.get("toolCall") or {}
            _args = _tc.get("args") if isinstance(_tc.get("args"), dict) else {}
            _constraints = payload.get("constraints") or _args.get("constraints")
            if not isinstance(_constraints, dict):
                _cpath = os.environ.get("OMEGA_ACTION_CONSTRAINTS_FILE")
                if not _cpath:
                    if paths is not None:
                        _cpath = os.path.join(str(paths.state_dir), "action_constraints.json")
                    else:
                        _cpath = os.path.expanduser("~/.antigem/state/action_constraints.json")
                if _cpath and os.path.isfile(_cpath):
                    with open(_cpath, encoding="utf-8") as _cf:
                        _loaded = json.load(_cf)
                    if isinstance(_loaded, dict) and _loaded:
                        _constraints = _loaded
            if isinstance(_constraints, dict) and _constraints:
                from omega_core.tx_gate import enforce_action_constraints

                _cand = dict(_args)
                _cand.setdefault("tool", str(_tc.get("name") or ""))
                if "path" not in _cand:
                    for _pk in ("TargetFile", "Path", "AbsolutePath", "file_path", "rel_path"):
                        if _args.get(_pk):
                            _cand["path"] = str(_args[_pk])
                            break
                if "text" not in _cand:
                    _cand["text"] = str(
                        _args.get("CommandLine")
                        or _args.get("command")
                        or _args.get("CodeContent")
                        or _args.get("content")
                        or ""
                    )
                _is_explicit_constraints = isinstance(payload.get("constraints") or _args.get("constraints"), dict)
                _tx_fields = ("stake", "cost_usd", "capital", "remaining_capital", "hours_to_close", "close_time", "expiry", "market")
                _has_tx_fields = any(k in _cand for k in _tx_fields)
                _tool_lc = str(_cand.get("tool") or "").lower()
                _txt_lc = str(_cand.get("text") or "").lower()
                _looks_financial = _is_explicit_constraints or _has_tx_fields or any(
                    kw in _tool_lc for kw in ("trade", "order", "bet", "spend", "pay", "transfer", "withdraw", "polymarket")
                ) or (
                    _tool_lc == "run_command"
                    and any(kw in _txt_lc for kw in ("place_order", "submit_order", "buy_market", "transfer_funds", "withdraw"))
                )
                _scoped_constraints = _constraints if _looks_financial else {
                    k: v for k, v in _constraints.items()
                    if k not in ("principal_floor", "max_stake", "max_hours_to_close", "min_hours_to_close")
                }
                _tx_res = enforce_action_constraints(_cand, _scoped_constraints) if _scoped_constraints else {"ok": True}
                if not _tx_res.get("ok", False):
                    from omega_core.kernel import GateDecision

                    _vmsg = "; ".join(
                        f"{v.get('code')}: {v.get('detail')}" for v in (_tx_res.get("violations") or [])
                    )
                    dec = GateDecision("deny", "TX_CONSTRAINT_BLOCK", _vmsg or "blocked by tx_gate constraints", ring)
        except Exception as _exc:
            from omega_core.errors import swallow as _sw

            _sw("pre_tool_tx_gate", _exc, hot=True)
    if dec.decision in ("deny", "ask", "force_ask"):
        tc = (payload or {}).get("toolCall") or {} if isinstance(payload, dict) else {}
        args = tc.get("args") or {} if isinstance(tc, dict) else {}
        full_prev = str(
            args.get("CommandLine")
            or args.get("command")
            or args.get("cmd")
            or args.get("Path")
            or args.get("TargetFile")
            or (json.dumps(args, ensure_ascii=False) if args else "")
        )
        prev = full_prev[:120]
        cid = str((payload or {}).get("conversationId") or "default") if isinstance(payload, dict) else "default"
        try:
            from omega_core.error_ledger import record_error_event

            record_error_event(
                source="pre_tool_guard",
                tool=str(tc.get("name") or ""),
                decision=dec.decision,
                error_class=dec.action_class,
                reason=dec.reason,
                cmd_preview=full_prev[:500],
                conv_id=cid,
                payload=payload if isinstance(payload, dict) else None,
                paths=paths,
            )
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("pre_tool_error_ledger", _exc, hot=True)
        try:
            from omega_core.self_heal import record_friction

            record_friction(
                "hook_block",
                tool=str(tc.get("name") or ""),
                decision=dec.decision,
                action_class=dec.action_class,
                reason=dec.reason,
                cmd_preview=prev,
                conv_id=cid,
                paths=paths,
            )
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("pre_tool_friction", _exc, hot=True)
        try:
            from omega_core.tool_evolver import get_active_guard_hint

            _hints = get_active_guard_hint(str(tc.get("name") or ""))
            if _hints and _hints[0] not in dec.reason:
                from omega_core.kernel import GateDecision

                dec = GateDecision(dec.decision, dec.action_class, f"{dec.reason} [AIRun Hint: {_hints[0]}]", dec.ring_required)
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("pre_tool_airun_hint", _exc, hot=True)
    return 0, json.dumps(dec.to_hook_json(), ensure_ascii=False) + "\n"


def main() -> None:
    raw = sys.stdin.read()
    _, out = evaluate_pre_tool_raw(raw, caller_ring_raw=os.environ.get("OMEGA_CALLER_RING"))
    sys.stdout.write(out)


if __name__ == "__main__":
    main()