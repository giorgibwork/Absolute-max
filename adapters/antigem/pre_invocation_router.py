#!/usr/bin/env python3
"""Ultra-fast AntiGem PreInvocation adapter (OMEGA APEX v9.0).

Checks `<conv_id>_router.json` hash + `transcript.jsonl` mtime using pure stdlib
BEFORE importing `omega_core.router` / `sqlite3` / `memory` / `forge`, cutting
duplicate/mid-turn hook overhead by >2.5x while guaranteeing post-compact anchors
ALWAYS fire immediately on the 1st invocation after compaction.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys

_REPO = os.environ.get("OMEGA_REPO") or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


_EXP_RX = re.compile(r"<antigem-expansion\b[^>]*>[\s\S]*?</antigem-expansion>", re.IGNORECASE)


def _fast_skip_possible(payload: dict) -> bool:
    """Return True ONLY if user input is unchanged AND transcript.jsonl has not changed since last anchor check."""
    raw_u = str(payload.get("lastUserInput") or "")
    user_input = _EXP_RX.sub("", raw_u).strip() if "<antigem-expansion" in raw_u.lower() else raw_u.strip()
    raw_cid = str(payload.get("conversationId") or "default")
    conv_id = re.sub(r"[^a-zA-Z0-9_-]", "", raw_cid)[:48] or "default"
    if conv_id != raw_cid:
        # Sanitization collapses distinct IDs (ab, a/b, ab!) to the same key -> cross-conv skip.
        conv_id = f"{conv_id}-{hashlib.sha256(raw_cid.encode('utf-8')).hexdigest()[:8]}"
    env_home = os.environ.get("OMEGA_HOME")
    state_dir = os.path.join(os.path.abspath(os.path.expanduser(env_home)), "state") if env_home else os.path.expanduser("~/.antigem/state")

    st_path = os.path.join(state_dir, f"{conv_id}_router.json")
    if not os.path.isfile(st_path):
        return False
    # Never fast-skip when a background semantic drift steer or livelock veto is waiting for delivery
    if os.path.isfile(os.path.join(state_dir, f"drift_alert_{conv_id}.json")):
        return False
    _conv_st_path = os.path.join(state_dir, f"{conv_id}.json")
    if os.path.isfile(_conv_st_path):
        try:
            with open(_conv_st_path, encoding="utf-8") as _csf:
                if json.load(_csf).get("livelock_veto"):
                    return False
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("pre_invoke_livelock_state_read", _exc, hot=True)

    try:
        with open(st_path, encoding="utf-8") as f:
            st = json.load(f)
    except Exception:
        return False

    msg_hash = hashlib.sha256(user_input.encode("utf-8")).hexdigest()[:16] if user_input else ""
    if st.get("last_msg_hash") != msg_hash:
        return False

    # Even if user_input is unchanged, verify transcript.jsonl hasn't shrunk (compaction check).
    # Normal tool calls append to transcript.jsonl (size grows, mtime advances) — those MUST fast-skip
    # so we never spam duplicate System Notifications on every mid-turn tool call.
    tfile = str(payload.get("transcriptPath") or "").strip()
    if not tfile and conv_id != "default":
        tfile = os.path.expanduser(f"~/.gemini/antigravity-cli/brain/{conv_id}/.system_generated/logs/transcript.jsonl")
    if tfile and os.path.isfile(tfile):
        saved_size = st.get("transcript_size")
        try:
            cur_size = os.path.getsize(tfile)
        except OSError:
            return False
        if isinstance(saved_size, int) and saved_size > 0:
            if cur_size < saved_size:
                return False
        else:
            anc_path = os.path.join(state_dir, f"{conv_id}.anchor.json")
            try:
                cur_mtime = os.path.getmtime(tfile)
                if not os.path.isfile(anc_path):
                    return False
                with open(anc_path, encoding="utf-8") as af:
                    anc = json.load(af)
                if cur_mtime != anc.get("transcript_mtime"):
                    return False
            except Exception:
                return False

    return True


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

    if _fast_skip_possible(payload):
        print("{}")
        return

    if _REPO not in sys.path:
        sys.path.insert(0, _REPO)

    from omega_core.router import route_invocation

    out = route_invocation(payload)
    try:
        from omega_core import get_paths as _get_paths

        _p = _get_paths()
        _raw_user = str(payload.get("lastUserInput") or "")
        _user = _EXP_RX.sub("", _raw_user).strip() if "<antigem-expansion" in _raw_user.lower() else _raw_user.strip()
        _cid = str(payload.get("conversationId") or "")
        _extra: list[str] = []

        # Router-state tracking (pinned digest + goal sync hash + transcript size):
        # read the same <cid>_router.json route_invocation just maintained.
        _cid_san = re.sub(r"[^a-zA-Z0-9_-]", "", _cid)[:48] or "default"
        if _cid_san != _cid:
            _cid_san = f"{_cid_san}-{hashlib.sha256(_cid.encode('utf-8')).hexdigest()[:8]}"
        _router_state_path = os.path.join(_p.state_dir, f"{_cid_san}_router.json")
        _router_state: dict = {}
        if os.path.isfile(_router_state_path):
            try:
                with open(_router_state_path, encoding="utf-8") as _rsf:
                    _loaded_state = json.load(_rsf)
                if isinstance(_loaded_state, dict):
                    _router_state = _loaded_state
            except Exception as _exc:
                from omega_core.errors import swallow as _sw_state
                _sw_state("pre_invoke_router_state_read", _exc, hot=True)
        _prev_digest = str(_router_state.get("pinned_digest") or "")
        _prev_goal_uh = str(_router_state.get("last_goal_sync_uh") or "")
        _prev_transcript_size = _router_state.get("transcript_size")
        _tpath_main = str(payload.get("transcriptPath") or "").strip()
        if not _tpath_main and _cid_san != "default":
            _tpath_main = os.path.expanduser(f"~/.gemini/antigravity-cli/brain/{_cid_san}/.system_generated/logs/transcript.jsonl")
        _cur_transcript_size = None
        try:
            if _tpath_main and os.path.isfile(_tpath_main):
                _cur_transcript_size = os.path.getsize(_tpath_main)
        except OSError:
            _cur_transcript_size = None
        _transcript_shrunk = (
            isinstance(_prev_transcript_size, int)
            and isinstance(_cur_transcript_size, int)
            and _cur_transcript_size < _prev_transcript_size
        )
        _post_compact = bool(_router_state.get("compacted_now") or _router_state.get("post_compact"))
        _uh = hashlib.sha256(_user.encode("utf-8")).hexdigest()[:16] if _user else ""
        _same_turn_repeat = bool(_uh and _uh == _prev_goal_uh and not _transcript_shrunk and not _post_compact)
        _new_digest = _prev_digest
        _sync_uh_to_store = ""
        _sync_line_to_store = ""

        # Automatic goal synchronization once per user turn (skip mid-turn tool-loop repeats)
        if not _same_turn_repeat and _user and len(_user.strip()) >= 8 and _user.strip().lower() not in ("hi", "hello", "hey", "ok", "yes", "no", "thanks"):
            try:
                from omega_core.goal_state import extract_bounds_from_text as _ext_bounds, sync_goal as _sync_goal

                _mh, _ms = _ext_bounds(_user)
                _sr = _sync_goal(
                    _user[:500],
                    max_hours_to_close=_mh,
                    max_stake=_ms,
                    check_daemon=False,
                    paths=_p,
                )
                _parts = [f"floor={_sr.get('principal_floor')}"]
                if _sr.get("max_hours_to_close") is not None:
                    _parts.append(f"max_h={_sr['max_hours_to_close']}")
                if _sr.get("max_stake") is not None:
                    _parts.append(f"max_stake={_sr['max_stake']}")
                if _sr.get("slop_blocked"):
                    _parts.append("SLOP_BLOCKED=" + ",".join(v.get("code", "") for v in (_sr.get("axiom_violations") or [])))
                _goal_line = "<omega_goal_sync " + " ".join(_parts) + " />"
                _extra.append(_goal_line)
                if _uh:
                    _sync_uh_to_store = _uh
                    _sync_line_to_store = _goal_line
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("pre_invoke_goal_sync", _exc, hot=True)

        try:
            from omega_core.constitution import block as _pin_block, digest as _pin_digest, load as _pin_load

            _cur_digest = _pin_digest(_p)
            _force_full = os.environ.get("OMEGA_FORCE_FULL_PINNED") == "1"
            _need_full = (
                _force_full
                or not _prev_digest
                or _prev_digest != _cur_digest
                or _transcript_shrunk
                or _post_compact
            )
            if _need_full:
                _pb = _pin_block(_p)
                if _pb:
                    _extra.append(_pb)
            elif not _same_turn_repeat:
                _extra.append(f'<pinned_constraints digest="{_cur_digest}" active="{len(_pin_load(_p))}" />')
            _new_digest = _cur_digest
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("pre_invoke_pin_block", _exc, hot=True)

        if not _same_turn_repeat:
            try:
                from omega_core.extreme_mode import anchor_block as _ext_anchor, detect as _ext_detect, latch as _ext_latch

                if _ext_detect(_user) and _cid:
                    _ext_latch(_user[:1200], _p, conv_id=_cid)
                _ea = _ext_anchor(_p, conv_id=_cid)
                if _ea:
                    _extra.append(_ea)
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("pre_invoke_extreme_anchor", _exc, hot=True)

        # Deliver live Compaction Livelock alert (set by post_tool_audit) and clear once delivered
        try:
            _conv_st = os.path.join(_p.state_dir, f"{_cid_san}.json")
            if os.path.isfile(_conv_st):
                with open(_conv_st, encoding="utf-8") as _csf:
                    _cst = json.load(_csf)
                if isinstance(_cst, dict) and _cst.get("livelock_veto"):
                    _targets = ", ".join(str(x) for x in (_cst.get("livelock_targets") or [])[:4]) or "recent file"
                    _extra.append(
                        f"<omega_livelock_alert targets=\"{_targets}\">"
                        "Repeated re-reads detected (compaction livelock risk). "
                        "Stop re-reading the same file — consult docs/AOCI_MAP.txt or rehydrate [CB:...] bookmarks instead."
                        "</omega_livelock_alert>"
                    )
                    _cst["livelock_veto"] = False
                    from omega_core import atomic_json_write as _ajw

                    _ajw(_conv_st, _cst)
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("pre_invoke_livelock_alert", _exc, hot=True)

        if not _same_turn_repeat:
            try:
                from omega_core.goal_drive import block as _drive_block

                _d = _drive_block(_p, conv_id=_cid)
                if _d:
                    _extra.append(_d)
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("pre_invoke_drive_block", _exc, hot=True)

        # Persist router tracking keys atomically for the next turn.
        try:
            from omega_core import atomic_json_write as _ajw

            _out_state = dict(_router_state)
            if _new_digest:
                _out_state["pinned_digest"] = _new_digest
            if _sync_uh_to_store:
                _out_state["last_goal_sync_uh"] = _sync_uh_to_store
                _out_state["last_goal_sync_line"] = _sync_line_to_store
            if _cur_transcript_size is not None:
                _out_state["transcript_size"] = _cur_transcript_size
            if _out_state != _router_state:
                _ajw(_router_state_path, _out_state)
        except Exception as _exc:
            from omega_core.errors import swallow as _sw_persist
            _sw_persist("pre_invoke_router_state_write", _exc, hot=True)

        if _extra:
            _extra_txt = "\n".join(_extra)
            _steps = out.get("injectSteps")
            if isinstance(_steps, list) and _steps and isinstance(_steps[0], dict) and isinstance(_steps[0].get("systemMessage"), dict):
                _cur = str(_steps[0]["systemMessage"].get("systemMessage") or "")
                _steps[0]["systemMessage"]["systemMessage"] = (_cur + "\n" + _extra_txt) if _cur else _extra_txt
            else:
                out["injectSteps"] = [{"systemMessage": {"systemMessage": _extra_txt}}]
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("pre_invoke_extra_block", _exc, hot=True)
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
