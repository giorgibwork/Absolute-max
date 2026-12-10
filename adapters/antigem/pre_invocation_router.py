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

_REPO = os.path.expanduser("~/projects/Absolute-max")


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
    # Never fast-skip when a background semantic drift steer is waiting for delivery
    if os.path.isfile(os.path.join(state_dir, f"drift_alert_{conv_id}.json")):
        return False

    try:
        with open(st_path, "r", encoding="utf-8") as f:
            st = json.load(f)
    except Exception:
        return False

    msg_hash = hashlib.sha256(user_input.encode("utf-8")).hexdigest()[:16] if user_input else ""
    if st.get("last_msg_hash") != msg_hash:
        return False

    # Even if user_input is unchanged, verify transcript.jsonl mtime hasn't advanced (mid-turn /compact check!)
    tfile = str(payload.get("transcriptPath") or "").strip()
    if not tfile and conv_id != "default":
        tfile = os.path.expanduser(f"~/.gemini/antigravity-cli/brain/{conv_id}/.system_generated/logs/transcript.jsonl")
    if tfile and not os.path.isfile(tfile):
        return False
    if tfile and os.path.isfile(tfile):
        anc_path = os.path.join(state_dir, f"{conv_id}.anchor.json")
        try:
            cur_mtime = os.path.getmtime(tfile)
            if not os.path.isfile(anc_path):
                return False
            with open(anc_path, "r", encoding="utf-8") as af:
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
        from omega_core.constitution import block as _pin_block
        from omega_core.extreme_mode import anchor_block as _ext_anchor, detect as _ext_detect, latch as _ext_latch
        _p = _get_paths()
        _raw_user = str(payload.get("lastUserInput") or "")
        _user = _EXP_RX.sub("", _raw_user).strip() if "<antigem-expansion" in _raw_user.lower() else _raw_user.strip()
        _cid = str(payload.get("conversationId") or "")
        if _ext_detect(_user) and _cid:
            _ext_latch(_user[:1200], _p, conv_id=_cid)
        try:
            from omega_core.goal_drive import block as _drive_block
            _d = _drive_block(_p, conv_id=_cid)
        except Exception:
            _d = ""
        _contract = ""
        if _cid and (_ext_detect(_user) or "/goal" in _user) and not _d:
            _contract = ("<build_contract>\nBefore building, declare a pass/fail check for the real deliverable: "
                         f"omega goal --drive \"<deliverable>\" --until \"<shell check that proves it>\" --conv {_cid} --max-attempts 8\n"
                         "Stop is blocked until it exits 0. Ambition = scope of the check, not adjectives. "
                         "No 'maxed/perfect/100x' claims without a number, file or link.\n</build_contract>")
        _extra = [b for b in (_pin_block(_p), _ext_anchor(_p, conv_id=_cid), _d, _contract) if b]
        if _extra:
            out["context"] = (str(out.get("context") or "") + "\n" + "\n".join(_extra))[:8000]
    except Exception:
        pass
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
