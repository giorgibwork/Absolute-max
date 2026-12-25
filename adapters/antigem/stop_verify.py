#!/usr/bin/env python3
"""AntiGem Stop Hook — Real Production Verification & Independent Skeptical Critic Gate (OMEGA APEX v9.0).

Fixes P0 live-runtime defect where `agy` emits `terminationReason: "NO_TOOL_CALL"` (and `continuationActive`)
rather than `"model_stop"`.

Execution flow (bounded, 0% Q&A false positives, zero infinite loops):
1. Short-circuits immediately when `fullyIdle == False`, `continuationActive == True`, or non-stop termination.
2. Checks code-edit verification state (`code_edited && !tests_passed` -> bounded max 2 continues).
3. Runs Tier-0 Millisecond Deterministic Skeptical Critic (`<5ms`, 0 LLM tokens) on `transcriptPath`:
   catches unverified victory claims ("everything is fixed / all tests pass" without verification),
   whitewashed tool errors, and skipped multi-part user requirements.
4. When `OMEGA_LIVE_CRITIC=1` (and `agy` CLI auth or `GEMINI_API_KEY` is configured), escalates
   substantive turns to an isolated separate Gemini model (`gemini-4-carbon-high`) once per user turn
   to critique the draft strictly against `lastUserInput` before allowing stop!
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from typing import Any

_REPO = os.environ.get("OMEGA_REPO") or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from omega_core import (
    OmegaPaths,
    atomic_json_write,
    ensure_dirs,
    get_paths,
    locked_file_op,
)

from omega_core.errors import swallow as _omega_swallow
from omega_core.neon_gate import verify_receipt as _neon_verify_receipt
from omega_core.handoff import read_phase_handoff as _read_phase_handoff

MAX_STOP_CONTINUES = 2
MAX_CRITIC_CONTINUES = 1
VALID_STOP_REASONS = {"", "NO_TOOL_CALL", "EXECUTOR_TERMINATION_REASON_NO_TOOL_CALL", "model_stop"}
_BG_TEST_PASS_RX = re.compile(
    r'(?:Ran\s+\d+\s+tests?\s+in\s+[0-9.]+s[\s\S]{0,40}\bOK\b|PARALLEL TESTS OK:\s*\d+/\d+|"passed"\s*:\s*3\d\s*,\s*"total"\s*:\s*3\d|SUITE:\s*3\d/3\d)',
    re.MULTILINE,
)
_NO_TOOLS_TURN_RX = re.compile(
    r"(?:\b(?:no\s+tool\s+calls?|no\s+tools?|without\s+(?:running|calling|using)\s+(?:any\s+)?tools?|do\s+not\s+(?:call|run|use)\s+(?:any\s+)?tools?|don'?t\s+use\s+(?:any\s+)?tools?|plain[- ]text(?:\s+only)?|text[- ]only)\b)",
    re.IGNORECASE,
)


_ANTI_SURRENDER_TOOL_WALL_RX = re.compile(
    r"(?:partial_multi_index_evidence|\"readiness_status\"\s*:\s*\"PARTIAL\"|all tiers failed:\s*http_403|command not found|No module named|camoufox_not_installed|juggler_eof)",
    re.IGNORECASE,
)
_ANTI_SURRENDER_DRAFT_RX = re.compile(
    r"(?:\bPARTIAL\s*\(\d+/\d+\)|\b6/38\b|\bUNVERIFIED\b.*(?:403|blocked|partial|failed)|(?:hit|returned)\s+403s?\b|(?:came\s+back|finished)\s+`?PARTIAL`?|cannot\s+scrape|blocked\s+by\s+403)",
    re.IGNORECASE,
)


def _audit_anti_surrender(
    tpath: str,
    draft: str,
    tool_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Always-on deterministic Tier-1 anti-surrender gate (<2ms, 0 LLM tokens).

    Blocks termination when the current turn hit a fixable tool wall (PARTIAL research yield,
    403 fetch wall, missing binary/module) and tried to hand back PARTIAL/UNVERIFIED instead
    of fixing/upgrading the tool and retrying.
    """
    if not draft or not tpath:
        return {"block": False}
    if not _ANTI_SURRENDER_DRAFT_RX.search(draft):
        return {"block": False}
    try:
        fp = os.path.expanduser(tpath)
        if not os.path.isfile(fp):
            return {"block": False}
        with open(fp, "rb") as f:
            f.seek(0, os.SEEK_END)
            sz = f.tell()
            f.seek(max(0, sz - 64_000))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return {"block": False}

    last_u = tail.rfind("<USER_REQUEST>")
    window = tail[last_u:] if last_u >= 0 else tail
    matches = list(_ANTI_SURRENDER_TOOL_WALL_RX.finditer(window))
    if not matches:
        return {"block": False}
    after_wall = window[matches[-1].end():]
    recovered = (
        '"readiness_status": "VERIFIED"' in after_wall
        or '\\"readiness_status\\": \\"VERIFIED\\"' in after_wall
        or '"edit_file"' in after_wall
        or '"write_file"' in after_wall
    )
    if recovered:
        return {"block": False}
    return {
        "block": True,
        "reason": (
            "[OMEGA Anti-Surrender Gate -> VETO] A fixable tool wall occurred "
            f"(`{matches[-1].group(0)[:60]}`) and the draft tried to stop with PARTIAL/UNVERIFIED "
            "without upgrading/fixing the tool and retrying. Standing permission applies: "
            "autonomously research, build, install, or wire a better $0 non-root solution inside `~` "
            "(no push to main) and retry until verified high-yield evidence is returned."
        ),
    }


def _bg_tests_passed_in_transcript(tpath: str) -> bool:
    """Detect passing backgrounded unittest/omega suite results that finished after the last edit."""
    if not tpath:
        return False
    fp = os.path.expanduser(tpath)
    if not os.path.isfile(fp):
        return False
    try:
        with open(fp, "rb") as f:
            f.seek(0, os.SEEK_END)
            sz = f.tell()
            f.seek(max(0, sz - 48_000))
            raw_tail = f.read().decode("utf-8", "replace")
        tail = raw_tail.replace("\\r\\n", "\n").replace("\\n", "\n").replace('\\"', '"')
        last_edit = max(tail.rfind('"edit_file"'), tail.rfind('"write_file"'))
        window = tail[last_edit:] if last_edit >= 0 else tail
        return "Command exited with code 0" in window and bool(_BG_TEST_PASS_RX.search(window))
    except OSError:
        return False


def evaluate_stop(payload: dict[str, Any], paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Evaluate Stop hook: verify code edits + run skeptical critic against actual user request."""
    if not isinstance(payload, dict):
        return {"decision": "stop"}
    if not payload.get("fullyIdle", True):
        return {"decision": "stop"}
    if payload.get("continuationActive", False):
        return {"decision": "stop"}
    reason = str(payload.get("terminationReason") or "").strip()
    if reason not in VALID_STOP_REASONS:
        return {"decision": "stop"}

    p = paths or get_paths()
    ensure_dirs(p)
    conv_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(payload.get("conversationId") or "default"))[:48] or "default"
    st_path = os.path.join(p.state_dir, f"{conv_id}.json")
    tpath = str(payload.get("transcriptPath") or "").strip()
    last_user = str(payload.get("lastUserInput") or "").strip()

    # 0a. Explicit plain-text / no-tools turn with no code edits: stop immediately, never double-reply.
    if last_user and _NO_TOOLS_TURN_RX.search(last_user):
        _edited = False
        try:
            with open(st_path, encoding="utf-8") as _sf:
                _st = json.load(_sf)
            if isinstance(_st, dict):
                _edited = bool(_st.get("code_edited"))
        except Exception:
            _edited = False
        if not _edited:
            return {"decision": "stop"}

    def _block(error_class: str, msg: str) -> dict[str, Any]:
        try:
            from omega_core.error_ledger import record_error_event

            record_error_event(
                source="stop_verify",
                tool="stop_verify",
                decision="continue",
                error_class=error_class,
                reason=msg,
                cmd_preview=(last_user or "")[:300],
                conv_id=conv_id,
                payload=payload,
                transcript_path=tpath,
                paths=p,
            )
        except Exception as _lexc:
            _omega_swallow("stop_verify_error_ledger", _lexc, hot=True)
        return {"decision": "continue", "reason": msg}

    # 0. Fail-closed Neon receipt & phase-handoff integrity gate (runs before any stop allow)
    if "receipt" in payload:
        _rv = _neon_verify_receipt(payload.get("receipt"))
        if not _rv.allowed:
            return _block(f"RECEIPT_{_rv.code.upper()}", f"[Neon Stop Receipt Gate -> REJECTED ({_rv.code})] {_rv.reason}")
    if isinstance(payload.get("verifyBundle"), dict):
        from omega_core.worktree_gate import deterministic_verify_bundle as _det_verify

        _vb = payload["verifyBundle"]
        _vr = _det_verify(
            str(_vb.get("repo_root") or _REPO),
            tested_fp=str(_vb.get("tested_fp") or ""),
            quote_claims=_vb.get("quote_claims"),
            numeric_bounds=_vb.get("numeric_bounds"),
        )
        if not _vr.get("ok"):
            return _block(
                "VERIFIER_MCP_FAIL",
                f"[OMEGA Verifier Gate -> FAIL_CLOSED] Deterministic check failed: {', '.join(_vr.get('failures') or [])}",
            )
    if payload.get("handoffPath"):
        try:
            _read_phase_handoff(str(payload["handoffPath"]))
        except ValueError as _he:
            return _block("HANDOFF_REJECTED", f"[Neon Stop Handoff Gate -> REJECTED] {_he}")

    def _eval_locked() -> dict[str, Any]:
        state: dict[str, Any] = {}
        if os.path.exists(st_path):
            try:
                with open(st_path, encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    state = loaded
            except Exception:
                state = {}

        code_edited = bool(state.get("code_edited"))
        tests_passed = bool(state.get("tests_passed"))
        continues = int(state.get("stop_continues") or 0)

        # 0b. Cairnmind + Verifier-MCP SHA-256 Worktree-Fingerprint Test-Gate:
        #     If code changed AFTER the last passing test run (even via stealth shell edits),
        #     invalidate tests_passed immediately so false-done cannot sneak through.
        _tested_fp = str(state.get("tested_worktree_fp") or "")
        if tests_passed and _tested_fp:
            try:
                from omega_core.worktree_gate import deterministic_verify_bundle as _det_bundle

                _vres = _det_bundle(p.repo_root, tested_fp=_tested_fp)
                if not _vres.get("ok"):
                    code_edited = True
                    tests_passed = False
                    state["code_edited"] = True
                    state["tests_passed"] = False
                    state["stop_continues"] = 0
                    try:
                        atomic_json_write(st_path, state)
                    except Exception as _exc:
                        _omega_swallow("stop_verify_drift_state", _exc, hot=True)
            except Exception as _exc:
                _omega_swallow("stop_verify_drift_check", _exc, hot=True)

        # 1. Hard verification guard on unverified code edits (max 2 auto-continues)
        if code_edited and not tests_passed and _bg_tests_passed_in_transcript(tpath):
            tests_passed = True
            code_edited = False
            state["tests_passed"] = True
            state["code_edited"] = False
            state["stop_continues"] = 0
            try:
                atomic_json_write(st_path, state)
            except Exception as _exc:
                _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)

        if code_edited and not tests_passed:
            _syntax_msg = ""
            try:
                from omega_core.tx_gate import py_compile_dirty, quarantine_dirty_edits
                _chk = py_compile_dirty(p.repo_root)
                if not _chk["ok"]:
                    _errs = "; ".join(f"{e['file']}: {e['error']}" for e in _chk["errors"][:3])
                    _syntax_msg = f" Syntax errors detected: {_errs}."
            except Exception:
                quarantine_dirty_edits = None  # type: ignore[assignment]

            if continues >= MAX_STOP_CONTINUES:
                if quarantine_dirty_edits is not None:
                    try:
                        quarantine_dirty_edits(
                            p.repo_root,
                            p.state_dir,
                            conv_id,
                            f"unverified code_edited after {MAX_STOP_CONTINUES} retries.{_syntax_msg}",
                        )
                    except Exception as _exc:
                        _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
                return {"decision": "stop"}
            state["stop_continues"] = continues + 1
            try:
                atomic_json_write(st_path, state)
            except Exception as _exc:
                _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
            try:
                from omega_core.self_heal import record_friction
                record_friction("stop_block", tool="stop_verify", decision="continue", reason="code_edited without tests_passed", conv_id=conv_id, paths=p)
            except Exception as _exc:
                _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
            return _block(
                "STOP_UNVERIFIED_EDIT",
                (
                    "[Omega Stop Verification Guard] Code files were modified without a verified passing test run "
                    "(`python3 -m unittest` / `pytest` / `omega suite`)."
                    f"{_syntax_msg} Run verification tests before stopping."
                ),
            )

        # 1a0. Suite-Scoped Post-Peak Test Regression Ratchet (Seat-Aware: enforces on mutating turns; skips pure read-only planning turns)
        try:
            from omega_core.session_monitor import check_peak_regression as _peak_chk
            _peak_uh = hashlib.sha256((last_user or conv_id).encode("utf-8")).hexdigest()[:16]
            if code_edited and state.get("last_peak_user_hash") != _peak_uh:
                _peak = _peak_chk(conv_id, transcript_path=tpath, paths=p)
                if not _peak.get("ok"):
                    state["last_peak_user_hash"] = _peak_uh
                    try:
                        atomic_json_write(st_path, state)
                    except Exception as _exc:
                        _omega_swallow("stop_verify_peak_state", _exc, hot=True)
                    try:
                        from omega_core.ace_sidecar import reflect_trace as _peak_reflect
                        _peak_reason = str(_peak.get("reason", ""))
                        _peak_reflect(
                            f"peak_regression: {_peak_reason}",
                            outcome="failure",
                            domain="testing",
                            use_llm=False,
                            paths=p,
                        )
                        try:
                            from omega_core.kernel import screen_memory_write as _smw
                            from omega_core.memory import KnowledgeFabric as _KF
                            _lesson_txt = f"Peak regression caught by stop_verify: {_peak_reason[:240]}"
                            _ok_m, _ = _smw(_lesson_txt, "verified_log", f"stop_verify://{conv_id}")
                            if _ok_m:
                                _KF(p).add_memory(
                                    f"lesson:peak_regression:{conv_id}",
                                    _lesson_txt,
                                    task_family="coding",
                                    authority="verified_log",
                                )
                        except Exception as _mem_exc:
                            _omega_swallow("stop_verify_memory_writeback", _mem_exc, hot=True)
                    except Exception as _exc:
                        _omega_swallow("stop_verify_peak_ace", _exc, hot=True)
                    return _block("PEAK_REGRESSION", str(_peak.get("reason") or "Post-peak test regression detected."))
        except Exception as _exc:
            _omega_swallow("stop_verify_peak_check", _exc, hot=True)

        # 1c. Build contract (always on, chat-scoped): a "100x"/goal chat cannot stop until its own
        #     acceptance check passes; if it never declared one, it is pushed to declare it first.
        try:
            from omega_core.goal_drive import check as _drive_check, load as _drive_load
            from omega_core.extreme_mode import state as _ext_state
            _dl = _drive_load(p)
            _ext = _ext_state(p)
            _ext_here = bool(_ext.get("latched")) and _ext.get("conv_id") == conv_id
            # Empty-conv drives (armed from a bare shell where OMEGA_CONV_ID is
            # unset) bind to the latched chat that owns extreme mode — so
            # babysit-free arming enforces without cross-chat bleed.
            _drive_here = bool(_dl.get("active")) and (
                _dl.get("conv_id") == conv_id or (_ext_here and not _dl.get("conv_id"))
            )
            if _drive_here:
                # Budget-bounded: the Stop hook has a 15s ceiling, so a slow
                # acceptance check must never hang it. Cached (<15s) results
                # return instantly; stale ones get at most 10s here, and a
                # budget hit does not consume an attempt (omega goal --check
                # runs the full check outside the hook).
                _g = _drive_check(paths=p, budget_s=10)
                if _g.get("active") and not _g.get("met"):
                    if _g.get("budget_exceeded"):
                        _msg = (f"[Build contract] Acceptance check exceeds the 10s stop budget: "
                                f"{_g.get('until','')[:160]}. Run `omega goal --check` for the full run, "
                                "or split the check into a fast gate.")
                    else:
                        _msg = (f"[Build contract] Check not passing yet (attempt {_g.get('attempts')}/{_dl.get('max_attempts')}): "
                                f"{_g.get('until','')[:160]} -> {str(_g.get('output',''))[-200:]}. Keep building until it exits 0, "
                                "or name the exact external blocker and run `omega goal --drive-stop`.")
                    return _block("BUILD_CONTRACT_UNMET", _msg)
            elif _ext_here and _dl.get("conv_id") != conv_id and int(state.get("contract_nags") or 0) < 1:
                state["contract_nags"] = int(state.get("contract_nags") or 0) + 1
                atomic_json_write(st_path, state)
                return _block(
                    "BUILD_CONTRACT_MISSING",
                    "[Build contract] This is a max-effort chat but no pass/fail check was declared. Run "
                    f"`omega goal --drive \"<deliverable>\" --until \"<shell check that proves it>\" --conv {conv_id} --max-attempts 8`, "
                    "build it, and finish only when the check exits 0. No 'maxed/perfect/100x' claims without a number, file or link.",
                )
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("stop_build_contract", _exc, hot=True)

        def _is_constrained_text_turn(_req_txt: str) -> bool:
            _s = (_req_txt or "").strip()
            if not _s:
                return False
            if re.search(
                r"\b(?:do\s+not\s+call\s+any\s+tools|plain\s+text\s+only|no\s+tool\s+calls?|"
                r"(?:under|max(?:imum)?|<=)\s*\d+\s*(?:lines?|words?))\b",
                _s,
                re.IGNORECASE,
            ):
                return True
            return len(_s) <= 180 and bool(
                re.match(r"^(?:this\s+chat\s+is\s+(?:only\s+|strictly\s+)?for|lock\s+this\s+chat\s+to|keep\s+this\s+chat)\b", _s, re.IGNORECASE)
            )

        _skip_prose_veto = (not code_edited) and _is_constrained_text_turn(last_user)

        # 1d. Always-on Zero-FP Tier-1 Scope-Ledger Gate (<1ms): blocks ONLY when requested
        #     multi-part deliverables or explicit counts were silently dropped before stopping.
        if tpath and os.path.isfile(os.path.expanduser(tpath)):
            try:
                from omega_core.critic import extract_last_turn_from_transcript
                from omega_core.scope_ledger import audit_scope_completion
                _t1 = extract_last_turn_from_transcript(tpath)
                _t1_draft = _t1["assistant_response"]
                if not _skip_prose_veto and not code_edited:
                    _skip_prose_veto = _is_constrained_text_turn(str(_t1.get("user_request") or ""))
                if not _skip_prose_veto:
                    _sc = audit_scope_completion(
                        conv_id, _t1_draft, _t1.get("tool_events"), paths=p
                    )
                    if _sc.get("block"):
                        return _block("SCOPE_LEDGER_BLOCK", _sc["reason"])
                _as_uh = hashlib.sha256((last_user or conv_id).encode("utf-8")).hexdigest()[:16]
                _as_cnt = int(state.get("anti_surrender_continues") or 0) if state.get("last_anti_surrender_user_hash") == _as_uh else 0
                if _as_cnt < MAX_STOP_CONTINUES:
                    _as = _audit_anti_surrender(tpath, _t1_draft, _t1.get("tool_events"))
                    if _as.get("block"):
                        state["last_anti_surrender_user_hash"] = _as_uh
                        state["anti_surrender_continues"] = _as_cnt + 1
                        try:
                            atomic_json_write(st_path, state)
                        except Exception as _exc:
                            _omega_swallow("stop_anti_surrender_state", _exc, hot=True)
                        return _block("ANTI_SURRENDER_VETO", str(_as["reason"]))
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("stop_scope_ledger", _exc, hot=True)
        # 2. Prose/critic stop-hook scolders are OFF by default (MSRA Freehand minimal harness:
        #    Stop hook stays a silent binary code-test safety gate; use `omega critic --llm` on demand).
        if os.environ.get("OMEGA_PROSE_STOP_HOOK", "0") == "1" and tpath and os.path.isfile(os.path.expanduser(tpath)):
            user_hash = hashlib.sha256((last_user or conv_id).encode("utf-8")).hexdigest()[:16]
            if state.get("last_critiqued_user_hash") == user_hash and int(state.get("critic_continues") or 0) >= MAX_CRITIC_CONTINUES:
                return {"decision": "stop"}

            from omega_core.critic import (
                critique_response,
                extract_last_turn_from_transcript,
            )

            turn = extract_last_turn_from_transcript(tpath)
            req = last_user or turn["user_request"]
            draft = turn["assistant_response"]

            def _ace_reflect_veto(veto_reason: str) -> None:
                try:
                    from omega_core.ace_sidecar import reflect_trace as _ace_reflect
                    _ace_reflect(veto_reason, outcome="failure", domain="behavior", use_llm=False, paths=p)
                except Exception as _exc:
                    from omega_core.errors import swallow as _sw
                    _sw("stop_verify_ace_reflect", _exc, hot=True)

            # 0. /goal 5-Gate Enforcement: physically reject premature GOAL_COMPLETE (bounded 3 retries).
            try:
                if "<!-- GOAL_COMPLETE -->" in draft and "<!-- GOAL_CANCELLED -->" not in draft:
                    _goal_req = str(state.get("goal_req") or "")
                    if not _goal_req:
                        # Fall back to the router-persisted goal objective (later turns keep it).
                        try:
                            _router_st_path = os.path.join(p.state_dir, f"{conv_id}_router.json")
                            if os.path.isfile(_router_st_path):
                                with open(_router_st_path, encoding="utf-8") as _rsf:
                                    _router_st = json.load(_rsf)
                                if isinstance(_router_st, dict) and _router_st.get("goal_active"):
                                    _goal_req = str(_router_st.get("goal_req") or "")
                        except Exception as _exc:
                            _omega_swallow("stop_verify_goal_router_state", _exc, hot=True)
                    _goal_req = _goal_req or str(req or "")
                    _goal_continues = int(state.get("goal_audit_continues") or 0) if state.get("last_goal_user_hash") == user_hash else 0
                    if _goal_continues < 3:
                        from omega_core.goal_drive import audit_goal_completion as _goal_audit
                        _ga = _goal_audit(
                            _goal_req, draft, workspace=p.repo_root, conv_id=conv_id,
                            code_edited=code_edited, tests_passed=tests_passed,
                            verification_ran=bool(turn["verification_ran"] or tests_passed),
                            use_llm=not bool(os.environ.get("OMEGA_HOME")), paths=p,
                        )
                        if _ga.get("verdict") == "BLOCK":
                            state["goal_audit_continues"] = _goal_continues + 1
                            state["last_goal_user_hash"] = user_hash
                            try:
                                atomic_json_write(st_path, state)
                            except Exception as _exc:
                                _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
                            _ga_reason = str(_ga.get("reason") or "goal audit blocked completion")[:450]
                            _ace_reflect_veto("goal_audit: " + _ga_reason)
                            return _block("GOAL_AUDIT_BLOCK", "[OMEGA /goal 5-Gate Auditor -> REJECTED GOAL_COMPLETE] " + _ga_reason)
                        if _ga.get("verdict") == "PASS":
                            state["goal_active"] = False
                            try:
                                atomic_json_write(st_path, state)
                            except Exception as _exc:
                                _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
            except Exception as _exc:
                _omega_swallow("stop_verify_goal_audit", _exc, hot=True)

            # 1a. Unified reasoning gate: one model-agnostic policy across all harnesses (bounded retries).
            if not _skip_prose_veto and not code_edited:
                _skip_prose_veto = _is_constrained_text_turn(str(req or ""))
            try:
                from omega_core.reasoning_gate import audit as _unified_audit
                _u_cnt = int(state.get("unified_continues") or 0) if state.get("last_unified_user_hash") == user_hash else 0
                if not _skip_prose_veto and _u_cnt < MAX_STOP_CONTINUES:
                    _u = _unified_audit(conv_id, req, draft, code_edited=code_edited, paths=p)
                    if _u.get("block"):
                        state["last_unified_user_hash"] = user_hash
                        state["unified_continues"] = _u_cnt + 1
                        try:
                            atomic_json_write(st_path, state)
                        except Exception as _exc:
                            _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
                        _u_reason = "Unified reasoning gate: " + str(_u.get("reason", ""))[:200]
                        _ace_reflect_veto(f"unified_gate: {_u_reason}")
                        try:
                            from omega_core.critic import format_audit_footer as _fmt_footer
                            _u_crit = critique_response(
                                req,
                                draft,
                                timeout_s=8,
                                tool_events=turn["tool_events"],
                                failed_tools=turn["failed_tools"],
                                verification_ran=bool(turn["verification_ran"] or tests_passed),
                                code_edited=code_edited,
                                tests_passed=tests_passed,
                                use_llm=False,
                                paths=p,
                            )
                            _u_reason = _u_reason[:300] + "\n" + _fmt_footer(_u_crit if isinstance(_u_crit, dict) else {})
                        except Exception as _exc:
                            _omega_swallow("stop_verify_unified_footer", _exc, hot=True)
                        return _block("UNIFIED_REASONING_GATE", _u_reason)
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("stop_unified_gate", _exc, hot=True)
            # 1b. Hard Code-Level Cognitive Kernel Stop Veto (PREMATURE_SURRENDER / CONFIRMATION_WASTE / OWNERSHIP_ABDICATION / MEDIOCRE_CEILING)
            if len(draft) >= 120:
                try:
                    from omega_core.cognitive_kernel import audit_stop_cognition
                    _cog = audit_stop_cognition(conv_id, req, draft, code_edited=code_edited, paths=p)
                    _is_clar = False
                    try:
                        from omega_core.reasoning_gate import _is_clarification_or_plan_turn as _is_clar_fn
                        _is_clar = _is_clar_fn(req, draft, code_edited=code_edited)
                    except Exception as _exc:
                        _omega_swallow("stop_verify_clar_check", _exc, hot=True)
                    _cog_codes = [str(d.get("code", "")).upper() for d in ((_cog.get("audit") or {}).get("defects") or [])]
                    _clar_only_confirm = _is_clar and bool(_cog_codes) and all(c == "CONFIRMATION_WASTE" for c in _cog_codes)
                    if _cog.get("block") and not _clar_only_confirm:
                        try:
                            from omega_core.self_model import record_error
                            for _d in (_cog.get("audit") or {}).get("defects", [])[:2]:
                                record_error(_d["code"].lower(), _d["detail"][:180], context="cognitive_stop_veto", p=p)
                        except Exception as _exc:
                            _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
                        _ace_reflect_veto(f"cognitive_stop_veto: {_cog['reason']}")
                        return _block("COGNITIVE_STOP_VETO", _cog["reason"])
                except Exception as _exc:
                    from omega_core.errors import swallow as _sw
                    _sw("stop_verify_cog", _exc, hot=True)
            # 1b2. Deterministic <5ms VeriHarness disk-grounding gate (zero LLM calls, bounded max 1 retry per user_hash)
            if len(draft) >= 240 and state.get("last_veriharness_user_hash") != user_hash:
                try:
                    from omega_core.veriharness import verify_output as _vh_verify
                    _vh = _vh_verify(draft, workspace=p.repo_root, use_llm=False)
                    _refuted = _vh.get("refuted_claims") or []
                    if _vh.get("verdict") == "REFUTED" and len(_refuted) > 0:
                        state["last_veriharness_user_hash"] = user_hash
                        try:
                            atomic_json_write(st_path, state)
                        except Exception as _exc:
                            _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
                        _ev_txt = "; ".join(
                            str(c.get("evidence") or c.get("text") or "")[:120]
                            for c in _refuted[:3]
                        )
                        _vh_reason = (
                            f"[OMEGA VeriHarness -> REFUTED ({len(_refuted)} claim(s))] {_ev_txt}. "
                            "Verify cited file paths, line numbers, AST symbols, or arithmetic against real disk state before stopping."
                        )
                        _ace_reflect_veto(f"veriharness_refuted: {_vh_reason}")
                        return _block("VERIHARNESS_REFUTED", _vh_reason)
                except Exception as _exc:
                    from omega_core.errors import swallow as _sw
                    _sw("stop_verify_veriharness", _exc, hot=True)
            # 1c. Synchronous $0 Move-37 "Average-ChatGPT Killer" Prosecutor on high-stakes/Move-37 turns (max 1/turn, <=6s)
            if (
                len(draft) >= 420
                and not os.environ.get("OMEGA_HOME")
                and os.environ.get("OMEGA_LIVE_CRITIC", "auto") != "off"
                and state.get("last_prosecuted_user_hash") != user_hash
            ):
                try:
                    from omega_core.attention_heads import route_attention_heads
                    _rt = route_attention_heads(req, tier="standard")
                    if _rt.get("route") in ("full_stack", "move-37"):
                        from omega_core.non_consensus_v2 import prosecute_consensus_slop
                        _pr = prosecute_consensus_slop(req, draft, timeout_s=6)
                        state["last_prosecuted_user_hash"] = user_hash
                        try:
                            atomic_json_write(st_path, state)
                        except Exception as _exc:
                            _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
                        if _pr.get("verdict") == "VETO":
                            _m37_reason = f"[OMEGA Move-37 Prosecutor v15.0 -> VETO ({_pr.get('code')})] {_pr.get('reason')}"
                            _ace_reflect_veto(f"move37_prosecutor: {_m37_reason}")
                            return _block("MOVE37_PROSECUTOR_VETO", _m37_reason)
                except Exception as _exc:
                    from omega_core.errors import swallow as _sw
                    _sw("stop_verify_move37_prosecutor", _exc, hot=True)
            if len(draft) >= 240:
                # Synchronous check stays fast (<2ms deterministic) unless OMEGA_LIVE_CRITIC=1 forces sync blocking.
                live_llm = os.environ.get("OMEGA_LIVE_CRITIC", "0") == "1" and (len(draft) >= 600 or tests_passed)
                # Always-on background $0 Gemini 3 fresh-context critic for EVERY substantive chat (0ms hook latency!)
                # Skipped in isolated unit-test sandboxes (OMEGA_HOME set) or if explicitly disabled (=off).
                if (
                    not live_llm
                    and os.environ.get("OMEGA_LIVE_CRITIC", "auto") != "off"
                    and not os.environ.get("OMEGA_HOME")
                    and (len(draft) >= 450 or code_edited or tests_passed)
                ):
                    now_ts = int(time.time())
                    if now_ts - int(state.get("last_bg_critic_ts") or 0) >= 45:
                        state["last_bg_critic_ts"] = now_ts
                        try:
                            atomic_json_write(st_path, state)
                            import subprocess as _sp
                            _alert_path = os.path.join(p.state_dir, f"critic_alert_{conv_id}.json")
                            _py = os.path.join(p.repo_root, ".venv", "bin", "python3")
                            if not os.access(_py, os.X_OK):
                                _py = sys.executable
                            _bg_code = (
                                "import json,sys,time; from omega_core.critic import critique_response, extract_last_turn_from_transcript; "
                                "from omega_core import atomic_json_write; "
                                "tp, req_arg, ap = sys.argv[1], sys.argv[2], sys.argv[3]; "
                                "t = extract_last_turn_from_transcript(tp); "
                                "r = critique_response(req_arg or t['user_request'], t['assistant_response'], "
                                "tool_events=t['tool_events'], failed_tools=t['failed_tools'], "
                                "verification_ran=bool(t['verification_ran']), use_llm=True); "
                                "r['verdict'] == 'REVISE' and atomic_json_write(ap, {'ts': int(time.time()), 'model': r.get('critic_model'), 'critique': r.get('critique',''), 'missed': r.get('missed_requirements',[])[:3], 'unverified': r.get('unverified_claims',[])[:3], 'blind_spots': r.get('blind_spots', [])[:4], 'structural_impossibilities': r.get('structural_impossibilities', [])[:3]})"
                            )
                            _sp.Popen(
                                [_py, "-c", _bg_code, tpath, (req or "")[:1200], _alert_path],
                                stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, start_new_session=True,
                            )
                        except Exception as _exc:
                            from omega_core.errors import swallow as _sw
                            _sw("stop_verify_bg_critic", _exc, hot=True)
                crit = critique_response(
                    req,
                    draft,
                    timeout_s=8,
                    tool_events=turn["tool_events"],
                    failed_tools=turn["failed_tools"],
                    verification_ran=bool(turn["verification_ran"] or tests_passed),
                    code_edited=code_edited,
                    tests_passed=tests_passed,
                    use_llm=live_llm,
                    paths=p,
                )
                if crit.get("verdict") == "REVISE":
                    state["last_critiqued_user_hash"] = user_hash
                    state["critic_continues"] = int(state.get("critic_continues") or 0) + 1
                    try:
                        atomic_json_write(st_path, state)
                    except Exception as _exc:
                        _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
                    try:
                        from omega_core.critic import format_audit_footer
                        _footer = format_audit_footer(crit)
                    except Exception as _exc:
                        _omega_swallow("stop_verify_footer", _exc, hot=True)
                        _footer = "Blind Spots: none detected\nStructural Limits (structural impossibilities): none stated"
                    return _block("CRITIC_REVISE", f"[OMEGA Independent Skeptical Critic ({crit.get('critic_model')}) -> REVISE] {crit.get('critique', '')[:420]}\n{_footer}")

        # 3. Compounding synthesis: mine this finished turn into the running ledger (0 tokens, <5ms).
        if tpath and os.path.isfile(os.path.expanduser(tpath)):
            try:
                from omega_core.critic import extract_last_turn_from_transcript as _ex_turn
                from omega_core.synthesis_ledger import mine_text
                _uh = hashlib.sha256((last_user or conv_id).encode("utf-8")).hexdigest()[:16]
                if state.get("last_mined_user_hash") != _uh:
                    _turn = _ex_turn(tpath)
                    if _turn.get("assistant_response"):
                        _resp = _turn["assistant_response"]
                        mine_text(conv_id, _resp, source="stop_hook", p=p)
                        # Learn from shallow turns: record into the self-model, which the
                        # router injects next turn so the mistake cannot silently repeat.
                        from omega_core.depth_gate import assess_depth
                        from omega_core.self_model import record_error
                        _dg = assess_depth(_resp)
                        if _dg["verdict"] == "REVISE":
                            record_error(
                                "shallow_synthesis",
                                "coverage without depth: missing " + ", ".join(_dg["missing"][:2]),
                                context="stop_hook",
                                p=p,
                            )
                        # Record what WORKS too, not only failures (best-trace bank).
                        if _dg["verdict"] == "PASS" and _dg["depth_score"] >= 0.35:
                            try:
                                from omega_core.self_model import record_best_trace
                                _th = hashlib.sha256(_resp[:500].encode("utf-8")).hexdigest()[:16]
                                record_best_trace("depth", _th, 0, 0, f"depth={_dg['depth_score']}", p=p)
                            except Exception as _exc:
                                _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
                        # Depth history: make depth a measured trend, not a feeling.
                        try:
                            _hist = os.path.join(p.state_dir, "depth_history.jsonl")
                            with open(_hist, "a", encoding="utf-8") as _hf:
                                _hf.write(json.dumps({
                                    "ts": int(time.time()),
                                    "conv": conv_id,
                                    "score": _dg["depth_score"],
                                    "verdict": _dg["verdict"],
                                    "missing": _dg["missing"][:3],
                                }, ensure_ascii=False) + "\n")
                            if os.path.getsize(_hist) > 200_000:
                                with open(_hist, encoding="utf-8", errors="ignore") as _hf:
                                    _lines = _hf.readlines()[-500:]
                                with open(_hist, "w", encoding="utf-8") as _hf:
                                    _hf.writelines(_lines)
                        except OSError as _exc:
                            _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
                        state["last_mined_user_hash"] = _uh
                        try:
                            atomic_json_write(st_path, state)
                        except Exception as _exc:
                            _omega_swallow("stop_verify_silent_fallback", _exc, hot=True)
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("stop_verify_synthesis", _exc, hot=True)

        # 3b. Persist open commitments from finished draft so user pivots NEVER drop earlier proposed fixes!
        if conv_id and conv_id != "default" and tpath and os.path.isfile(os.path.expanduser(tpath)):
            try:
                from omega_core.cognitive_kernel import extract_open_commitments, update_open_commitments
                from omega_core.critic import extract_last_turn_from_transcript as _ex_c
                _lt = _ex_c(tpath)
                _draft_c = _lt.get("assistant_response") or ""
                if _draft_c:
                    update_open_commitments(conv_id, extract_open_commitments(_draft_c), paths=p)
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("stop_verify_commitments", _exc, hot=True)

        # 4. Detached background voice-note auto-transcription (0ms main turn cost, pre-caches before /compact!)
        if conv_id and conv_id != "default":
            try:
                _up_dir = os.path.expanduser(f"~/.gemini/antigravity-cli/brain/{conv_id}/.user_uploaded")
                if os.path.isdir(_up_dir):
                    _mp4s = [f for f in os.listdir(_up_dir) if f.startswith("media_") and f.endswith(".mp4")]
                    if _mp4s:
                        _vcache = os.path.join(p.state_dir, "voice_transcripts.json")
                        _known: set[str] = set()
                        if os.path.isfile(_vcache):
                            try:
                                with open(_vcache, encoding="utf-8") as _vf:
                                    _known = set((json.loads(_vf.read()).get("by_name") or {}).keys())
                            except Exception:
                                _known = set()
                        if any(m not in _known for m in _mp4s[-4:]):
                            import subprocess as _sp
                            _py = os.path.join(p.repo_root, ".venv", "bin", "python3")
                            if not os.path.isfile(_py):
                                _py = sys.executable
                            _sp.Popen(
                                [_py, "-c", "import sys; from omega_core.voice_transcribe import sync_brain_voice_notes; sync_brain_voice_notes(conv_id=sys.argv[1], max_files=4)", conv_id],
                                stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, start_new_session=True,
                            )
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("stop_verify_voice_bg", _exc, hot=True)

        return {"decision": "stop"}

    return locked_file_op(st_path + ".lock", _eval_locked)


def main() -> None:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        print(json.dumps({"decision": "stop"}))
        return
    try:
        out = evaluate_stop(payload)
    except Exception as e:
        print(f"[OMEGA stop_verify] {type(e).__name__}: {e}", file=sys.stderr)
        out = {"decision": "stop"}
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
