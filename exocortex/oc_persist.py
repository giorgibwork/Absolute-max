#!/usr/bin/env python3
"""oc_persist — control surface for OMEGA Persistent Mode inside OpenCode.

The OpenCode plugin ``~/.config/opencode/plugins/omega-persist.js`` hooks
``experimental.idle`` and re-prompts the session while this state file is
``active`` and the verify gate still fails. This script only writes/reads that
state (stdlib-only, atomic writes); the loop itself is deterministic JS.

  oc_persist.py start --goal "<goal>" [--verify "<cmd>"] [--max-passes 6]
                      [--budget-minutes 120] [--cwd DIR] [--session-id ID]
  oc_persist.py status | stop [--reason R] | done [--evidence E]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import contextlib

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


def state_path() -> str:
    override = os.environ.get("OMEGA_OC_PERSIST_STATE")
    if override:
        return override
    return os.path.join(os.path.expanduser("~"), ".antigem", "state", "opencode_persist.json")


def load() -> dict:
    try:
        with open(state_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(state: dict) -> dict:
    path = state_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
            f.flush()
            with contextlib.suppress(OSError):
                os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            with contextlib.suppress(OSError):
                os.remove(tmp)
    return state


_TIER2_FALLBACK_PATTERNS = (
    (re.compile(r"\b(send|transfer|wire|pay|withdraw|deposit|move)\b[^.;\n]{0,40}"
                r"\b(money|funds?|cash|payment|invoice|bank|wallet|exchange|crypto|bitcoin|gel|usd|eur)\b", re.I),
     "money movement"),
    (re.compile(r"\b(money|funds?)\b[^.;\n]{0,30}\b(send|transfer|withdraw|pay|wire)\b", re.I),
     "money movement"),
    (re.compile(r"\b(send|forward|post|publish)\b[^.;\n]{0,40}"
                r"\b(email|e-mail|telegram|whatsapp|message|dm|tweet|twitter|facebook|instagram|linkedin)\b", re.I),
     "external send"),
    (re.compile(r"\b(send|forward)\b[^.;\n]{0,40}\bto\s+[a-z]", re.I),
     "external send"),
    (re.compile(r"^\s*(email|message|text)\b[^.;\n]{0,40}\b(to|my|the)\b", re.I),
     "external send"),
    (re.compile(r"\b(buy|sell|trade)\b[^.;\n]{0,40}\b(crypto|bitcoin|shares?|stocks?|polymarket|token)\b", re.I),
     "trading action"),
    (re.compile(r"\bopen\s+(a\s+|the\s+)?(position|trade)\b", re.I), "trading action"),
    (re.compile(r"\b(sign|submit|file)\b[^.;\n]{0,40}\b(contract|visa|tax|application|filing|legal)\b", re.I),
     "legal/signing action"),
    (re.compile(r"\bpay\s+(my\s+|the\s+)?(invoice|supplier|rent|bill|tax)\b", re.I),
     "money movement"),
    (re.compile(r"\b(rm\s+-rf|wipe\s+(all|the|production)|delete\s+(all|everything|the\s+database|production))\b", re.I),
     "destructive action"),
)


def _tier2(goal: str) -> str:
    """Reuse the Phase-1 runner's hard Tier-2 lock (fail-closed regex fallback)."""
    try:
        import persistent_runner

        return str(persistent_runner.tier2_reason(goal) or "")
    except Exception:  # noqa: BLE001 - fail closed via local Tier-2 fallback
        txt = str(goal or "")
        for pat, label in _TIER2_FALLBACK_PATTERNS:
            if pat.search(txt):
                return label
        return ""


def start(goal: str, verify: str = "", max_passes: int = 6, budget_minutes: int = 120,
          cwd: str = "", session_id: str = "") -> dict:
    goal = (goal or "").strip()
    if not goal:
        return {"ok": False, "error": "goal required"}
    reason = _tier2(goal)
    if reason:
        return {"ok": False, "error": f"tier-2 hard lock ({reason}): requires human approval in chat"}
    now = time.time()
    state = {
        "active": True,
        "mode": "RUNNING",
        "goal": goal,
        "verify_cmd": (verify or "").strip(),
        "cwd": cwd or os.getcwd(),
        "session_id": session_id or "",
        "max_passes": max(1, min(int(max_passes), 25)),
        "pass_num": 0,
        "max_same_error": 3,
        "same_error_count": 0,
        "last_error_norm": "",
        "started_ts": now,
        "deadline_ts": now + max(1, int(budget_minutes)) * 60,
        "done_marker": False,
        "history": [{"ts": now, "phase": "START", "note": "persistent mode armed"}],
    }
    save(state)
    return {"ok": True, **state}


def stop(reason: str = "") -> dict:
    st = load()
    if not st:
        return {"ok": True, "active": False, "note": "no state"}
    st["active"] = False
    st["mode"] = "STOPPED"
    st["finished_ts"] = time.time()
    st["history"] = (st.get("history") or [])[-19:] + [{"ts": st["finished_ts"], "phase": "STOPPED", "note": reason or "stopped"}]
    save(st)
    return {"ok": True, "active": False, "mode": "STOPPED"}


def _reconcile(st: dict) -> dict:
    """Transition active state with an expired deadline to ESCALATED."""
    if not st or not st.get("active"):
        return st
    dl = st.get("deadline_ts")
    if dl is None or dl == "":
        return st
    try:
        dl_val = float(dl)
    except (TypeError, ValueError):
        return st
    now = time.time()
    if now > dl_val:
        st["active"] = False
        st["mode"] = "ESCALATED"
        st["finished_ts"] = now
        st["last_error"] = "deadline exceeded"
        st["history"] = (st.get("history") or [])[-19:] + [
            {"ts": now, "phase": "ESCALATED", "note": "deadline exceeded"}
        ]
        save(st)
    return st


def done(evidence: str = "") -> dict:
    st = load()
    if not st:
        return {"ok": False, "error": "no persistent state"}
    st = _reconcile(st)
    if not st.get("active") or st.get("mode") in ("STOPPED", "ESCALATED", "DONE"):
        return {
            "ok": False,
            "error": "no active persistent session",
            "mode": st.get("mode", ""),
        }
    st["done_marker"] = True
    st["evidence"] = evidence
    st["history"] = (st.get("history") or [])[-19:] + [{"ts": time.time(), "phase": "DONE_MARKED", "note": evidence[:200]}]
    save(st)
    return {"ok": True, "done_marker": True}


def status() -> dict:
    st = _reconcile(load())
    fired = {}
    try:
        parent = os.path.dirname(state_path()) or "."
        with open(os.path.join(parent, "opencode_persist_fired.json"), encoding="utf-8") as f:
            fired = json.load(f)
    except (OSError, ValueError):
        fired = {}
    return {"ok": True, "state": st or {"active": False}, "idle_hook_fires": fired.get("count", 0),
            "last_fire_ts": fired.get("ts")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("start")
    p.add_argument("--goal", required=True)
    p.add_argument("--verify", default="")
    p.add_argument("--max-passes", type=int, default=6)
    p.add_argument("--budget-minutes", type=int, default=120)
    p.add_argument("--cwd", default="")
    p.add_argument("--session-id", default="")
    sub.add_parser("status")
    p = sub.add_parser("stop")
    p.add_argument("--reason", default="")
    p = sub.add_parser("done")
    p.add_argument("--evidence", default="")
    args = ap.parse_args(argv)
    if args.cmd == "start":
        out = start(args.goal, args.verify, args.max_passes, args.budget_minutes, args.cwd, args.session_id)
    elif args.cmd == "stop":
        out = stop(args.reason)
    elif args.cmd == "done":
        out = done(args.evidence)
    else:
        out = status()
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if out.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
