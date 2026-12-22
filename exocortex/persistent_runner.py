#!/usr/bin/env python3
"""persistent_runner — Phase 1 OMEGA Persistent Mode.

A deterministic, stdlib-only, deadline-driven autonomous loop (LLM is NOT
the loop): PLAN -> BUILD -> VERIFY -> REFINE -> DONE, with zero-token
SLEEPING backoff between failed passes. Safety locks are hard:

  * Tier-2 hard lock — a Tier-2 mission (or a goal hitting the Tier-2
    classifier: money movement, external sends, premise traps) is refused
    before any pass runs: mode=ESCALATED, active=False, exit code 2.
  * Deadline lock — past deadline_ts the loop stops cleanly (ESCALATED
    unless already verified/DONE) without executing extra passes.
  * Identical-error circuit breaker — the same normalized error
    max_same_error times in a row stops the spin (ESCALATED).
  * Pause/Stop flags — the state file is re-read before every phase; while
    PAUSED the loop sleeps in 1s slices with zero LLM calls until resumed
    or stopped; STOPPED exits cleanly.

State is one JSON file (OMEGA_PERSISTENT_STATE) written atomically
(tmp + os.replace) with a bounded history (last 20 events), so a crash
never corrupts it and a later process can resume from it.

Usage:
  persistent_runner.py start --goal "<goal>" [--budget-minutes 240]
      [--max-passes 6] [--sleep-seconds 30] [--build-cmd "..."]
      [--verify-cmd "..."] [--refine-cmd "..."] [--mission-id ID]
      [--tier 0|1|2] [--detach]
  persistent_runner.py status | pause | resume | stop
"""
from __future__ import annotations

import logging
import argparse
import contextlib
import fcntl
import inspect
import json
import math
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time

_OMEGA_LOG = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import claim_ledger  # noqa: E402
import decree  # noqa: E402
import mission_exec  # noqa: E402
import mission_queue  # noqa: E402
import orchestrator  # noqa: E402
import persistent_supervisor  # noqa: E402
import persistent_tree  # noqa: E402

__all__ = [
    "state_path", "queue_path", "ledger_path", "checkpoint_path",
    "deliverables_root", "tree_path", "inbox_path",
    "enqueue_steer", "enqueue_followup", "pop_pending", "count_pending",
    "load_state", "save_state", "add_history",
    "is_tier2_goal", "tier2_reason", "classify_tier", "normalize_error",
    "create_state", "create_mission_and_state", "init_state",
    "do_start", "run_loop", "status", "pause", "resume", "stop",
    "pause_state", "resume_state", "stop_state", "main",
]

TIER2_ERROR = "tier-2 hard lock: requires human approval in chat"
PLACEHOLDER_VERIFY_CMDS = {"", "true", ":"}
PLACEHOLDER_MARKERS = ("build output for ", "todo: placeholder", "lorem ipsum")
DEFAULT_MAX_SAME_ERROR = 3
DEFAULT_STEP_TIMEOUT = 900

# Money movement / external send / irreversible outward actions must never
# run unattended in a 1h-24h loop. These patterns upgrade a goal to the
# Tier-2 hard lock even when decree would call it Tier-1.
TIER2_PATTERNS = (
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

# Deliverable scan markers for the default REFINE (adversarial) pass.
STUB_RE = re.compile(r"\b(TODO|FIXME)\b|lorem ipsum|build output for |\bstub\s*:", re.I)


# --------------------------------------------------------------------------
# Paths (resolved per call so tests / subprocesses stay isolated)
# --------------------------------------------------------------------------

def _sync_paths() -> None:
    """Point sibling modules at the env-configured paths (they read env at
    import time; re-syncing per call makes in-process isolation work)."""
    if os.environ.get("OMEGA_QUEUE"):
        mission_queue.QUEUE = os.environ["OMEGA_QUEUE"]
    if os.environ.get("OMEGA_ACTION_QUEUE"):
        mission_queue.ACTION_MD = os.environ["OMEGA_ACTION_QUEUE"]
    if os.environ.get("OMEGA_LEDGER"):
        claim_ledger.LEDGER = os.environ["OMEGA_LEDGER"]
    if os.environ.get("OMEGA_CHECKPOINT"):
        orchestrator.CHECKPOINT = os.environ["OMEGA_CHECKPOINT"]
    if os.environ.get("OMEGA_EXOCORTEX_CONFIG"):
        orchestrator.CONFIG = os.environ["OMEGA_EXOCORTEX_CONFIG"]
        decree.CONFIG = os.environ["OMEGA_EXOCORTEX_CONFIG"]
    if os.environ.get("OMEGA_DELIVERABLES"):
        mission_exec.DELIVERABLES_ROOT = os.environ["OMEGA_DELIVERABLES"]


def state_path() -> str:
    env = os.environ.get("OMEGA_PERSISTENT_STATE")
    if env:
        return os.path.expanduser(env)
    shared = "/sdcard/Documents/OmegaVault/omega_shared/queue/persistent_state.json"
    if os.path.isdir(os.path.dirname(shared)):
        return shared
    return os.path.expanduser("~/.antigem/omega/queue/persistent_state.json")


def queue_path() -> str:
    return os.environ.get("OMEGA_QUEUE") or mission_queue.QUEUE


def ledger_path() -> str:
    return os.environ.get("OMEGA_LEDGER") or claim_ledger.LEDGER


def checkpoint_path() -> str:
    return os.environ.get("OMEGA_CHECKPOINT") or getattr(
        orchestrator, "CHECKPOINT", os.path.expanduser("~/.antigem/omega/queue/checkpoints.json"))


def deliverables_root() -> str:
    return os.environ.get("OMEGA_DELIVERABLES") or mission_exec.DELIVERABLES_ROOT


def tree_path() -> str:
    """OMEGA_PERSISTENT_TREE, else persistent_tree.jsonl beside the state."""
    env = os.environ.get("OMEGA_PERSISTENT_TREE")
    if env:
        return os.path.expanduser(env)
    return os.path.join(os.path.dirname(state_path()), "persistent_tree.jsonl")


def inbox_path() -> str:
    """OMEGA_PERSISTENT_INBOX, else persistent_inbox.jsonl beside the state."""
    env = os.environ.get("OMEGA_PERSISTENT_INBOX")
    if env:
        return os.path.expanduser(env)
    return os.path.join(os.path.dirname(state_path()), "persistent_inbox.jsonl")


# --------------------------------------------------------------------------
# State load/save (atomic, bounded history)
# --------------------------------------------------------------------------

_V2_DEFAULTS = {
    "active_node_id": "",
    "tree_branches": 0,
    "tree_nodes": 0,
    "last_supervisor_action": "",
    "last_diagnosis": "",
    "pending_steers": 0,
    "pending_followups": 0,
    "worktree_path": "",
    "current_branch": "b1",
}


_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict = {}
_ACTIVE_FLOCKS = threading.local()


def _get_thread_lock(lock_path: str) -> threading.RLock:
    key = os.path.abspath(lock_path)
    with _THREAD_LOCKS_GUARD:
        lk = _THREAD_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _THREAD_LOCKS[key] = lk
        return lk


def _locked_op(target_path: str, fn):
    import errno as _errno
    import hashlib as _hashlib
    import tempfile as _tempfile

    lock_path = target_path + ".lock"
    key = os.path.abspath(lock_path)
    held = getattr(_ACTIVE_FLOCKS, "held", None)
    if held is None:
        held = set()
        _ACTIVE_FLOCKS.held = held
    if key in held:
        return fn()
    parent = os.path.dirname(lock_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tlock = _get_thread_lock(lock_path)
    with tlock, contextlib.ExitStack() as stack:
        lf = stack.enter_context(open(lock_path, "a+", encoding="utf-8"))
        flocked = False
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            flocked = True
        except OSError as exc:
            if exc.errno not in (_errno.ENOSYS, _errno.EOPNOTSUPP, _errno.EINVAL):
                raise
            # Android /sdcard FUSE does not support flock(): mirror lock into $TMPDIR (f2fs/ext4).
            tmp_lock_dir = os.path.join(_tempfile.gettempdir(), "omega_locks")
            os.makedirs(tmp_lock_dir, exist_ok=True)
            digest = _hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
            fallback_lock = os.path.join(tmp_lock_dir, f"pr_{digest}.lock")
            lf = stack.enter_context(open(fallback_lock, "a+", encoding="utf-8"))
            with contextlib.suppress(OSError):
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                flocked = True
        held.add(key)
        try:
            return fn()
        finally:
            held.discard(key)
            if flocked:
                with contextlib.suppress(OSError):
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _ensure_v2_defaults(state: dict) -> dict:
    for key, val in _V2_DEFAULTS.items():
        state.setdefault(key, val)
    return state


def load_state(path: str = None):
    _sync_paths()
    p = path or state_path()
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return _ensure_v2_defaults(data)


def save_state(state: dict, path: str = None) -> dict:
    _sync_paths()
    _ensure_v2_defaults(state)
    p = path or state_path()

    def _write():
        state["updated_ts"] = time.time()
        if isinstance(state.get("history"), list):
            state["history"] = state["history"][-20:]
        parent = os.path.dirname(p)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = f"{p}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        finally:
            if os.path.exists(tmp):
                with contextlib.suppress(OSError):
                    os.remove(tmp)
        return state

    return _locked_op(p, _write)


_load_state = load_state
_save_state = save_state


def add_history(state: dict, phase: str, ok: bool, note: str = "") -> dict:
    hist = state.setdefault("history", [])
    hist.append({
        "ts": time.time(),
        "pass_num": int(state.get("pass_num", 0)),
        "phase": phase,
        "ok": bool(ok),
        "note": str(note)[:500],
    })
    state["history"] = hist[-20:]
    return state


_add_history = add_history


def _idle() -> dict:
    return {"active": False, "mode": "IDLE"}


# --------------------------------------------------------------------------
# Tier classification (hard Tier-2 lock)
# --------------------------------------------------------------------------

def tier2_reason(goal: str):
    """Return a short reason if `goal` hits the Tier-2 classifier, else None."""
    if not goal:
        return None
    try:
        objections = decree.spar(goal)
    except Exception:
        objections = []
    if objections:
        return "premise trap: " + objections[0]
    for pattern, label in TIER2_PATTERNS:
        if pattern.search(goal):
            return label
    return None


def is_tier2_goal(goal: str) -> bool:
    return tier2_reason(goal) is not None


def classify_tier(goal: str, forced: int = None, mission_tier: int = None) -> int:
    if forced is not None and int(forced) >= 2:
        return 2
    if mission_tier is not None and int(mission_tier) >= 2:
        return 2
    if tier2_reason(goal or ""):
        return 2
    tier = 0
    if forced is not None:
        tier = max(tier, int(forced))
    if mission_tier is not None:
        tier = max(tier, int(mission_tier))
    with contextlib.suppress(Exception):
        tier = max(tier, int(decree._guess_tier(goal or "")))  # noqa: SLF001 - sibling convention
    try:
        import packs
        tier = max(tier, int(packs.match(goal or "").get("tier_floor", 0)))
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at persistent_runner.py:360: %s", type(_exc).__name__, _exc)
    return tier


def normalize_error(err: str) -> str:
    return " ".join(str(err or "").lower().split()).strip()


# --------------------------------------------------------------------------
# Mission helpers
# --------------------------------------------------------------------------

def _find_mission(mission_id: str):
    _sync_paths()
    try:
        for m in mission_queue._load():  # noqa: SLF001 - same convention as orchestrator
            if m.get("id") == mission_id:
                return m
    except Exception:
        return None
    return None


def _mission_domain(mission, goal: str) -> str:
    if mission and mission.get("domain"):
        return mission["domain"]
    try:
        return decree._classify_domain(goal or "")  # noqa: SLF001
    except Exception:
        return "general"


def _set_mission_status(mission_id: str, status: str, note: str = None) -> None:
    _sync_paths()
    with contextlib.suppress(Exception):
        mission_queue.set_status(mission_id, status, note=note)


def _attach_claims(mission_id: str, claim_ids: list) -> None:
    if not claim_ids:
        return
    _sync_paths()
    with contextlib.suppress(Exception):
        mission_queue.attach_evidence(mission_id, list(claim_ids))


def _write_checkpoint(mission_id: str, phase: str, extra: dict = None) -> None:
    _sync_paths()
    try:
        orchestrator._checkpoint(mission_id, phase, extra or {})  # noqa: SLF001
        return
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at persistent_runner.py:412: %s", type(_exc).__name__, _exc)
    # Fallback: write the same shape directly to OMEGA_CHECKPOINT.
    try:
        cp = checkpoint_path()
        data = {}
        if os.path.exists(cp):
            with open(cp, encoding="utf-8") as f:
                data = json.load(f)
        data[mission_id] = {"state": phase, "ts": time.time(), **(extra or {})}
        parent = os.path.dirname(cp)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(cp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at persistent_runner.py:427: %s", type(_exc).__name__, _exc)


def _record_claim(mission_id: str, claim: str, command, exit_code, output) -> str:
    _sync_paths()
    try:
        entry = claim_ledger.record(
            claim, command=command, exit_code=exit_code, output=output,
            session=f"persistent:{mission_id}", ledger=ledger_path())
        return entry.get("id", "")
    except Exception:
        return ""


def _config_cmds() -> dict:
    """build/verify commands from a real exocortex.json, if one is wired."""
    cfg_path = os.environ.get("OMEGA_EXOCORTEX_CONFIG") or getattr(orchestrator, "CONFIG", "")
    if cfg_path and os.path.exists(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                cfg = json.load(f)
            return {"build_cmd": cfg.get("build_cmd") or None,
                    "verify_cmd": cfg.get("verify_cmd") or None,
                    "refine_cmd": cfg.get("refine_cmd") or None}
        except Exception:
            return {}
    return {}


def _resolve_cmds(state: dict, build_cmd=None, verify_cmd=None, refine_cmd=None) -> tuple:
    cfg = _config_cmds()
    build = (build_cmd if build_cmd is not None else state.get("build_cmd")
             or os.environ.get("OMEGA_PERSISTENT_BUILD_CMD") or cfg.get("build_cmd"))
    verify = (verify_cmd if verify_cmd is not None else state.get("verify_cmd")
              or os.environ.get("OMEGA_PERSISTENT_VERIFY_CMD") or cfg.get("verify_cmd"))
    refine = (refine_cmd if refine_cmd is not None else state.get("refine_cmd")
              or os.environ.get("OMEGA_PERSISTENT_REFINE_CMD") or cfg.get("refine_cmd"))
    return build, verify, refine


# --------------------------------------------------------------------------
# Command execution
# --------------------------------------------------------------------------

def _step_timeout(state: dict) -> int:
    try:
        cap = int(os.environ.get("OMEGA_PERSISTENT_STEP_TIMEOUT", DEFAULT_STEP_TIMEOUT))
    except ValueError:
        cap = DEFAULT_STEP_TIMEOUT
    remaining = float(state.get("deadline_ts", 0) or 0) - time.time()
    if remaining > 0:
        return max(1, min(cap, int(remaining) if remaining < cap else cap))
    return max(1, cap)


def _render_cmd_with_env(cmd: str, tmpl_vars: dict) -> tuple:
    """Substitute {{KEY}} safely via env var indirection so quotes/$()/` cannot inject."""
    extra_env = {}
    env_names = {}
    for key, val in tmpl_vars.items():
        ename = f"OMEGA_TMPL_{key}"
        extra_env[ename] = str(val)
        env_names[key] = ename
    out = []
    i = 0
    n = len(cmd)
    in_sq = False
    in_dq = False
    while i < n:
        ch = cmd[i]
        if ch == "\\" and not in_sq and i + 1 < n:
            out.append(cmd[i:i + 2])
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            out.append(ch)
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            out.append(ch)
            i += 1
            continue
        if cmd.startswith("{{", i):
            end = cmd.find("}}", i + 2)
            if end > i + 2:
                key = cmd[i + 2:end]
                if key in env_names:
                    ename = env_names[key]
                    if in_dq:
                        out.append(f"${{{ename}}}")
                    elif in_sq:
                        out.append(f"\x27\"${{{ename}}}\"\x27")
                    else:
                        out.append(f'"${{{ename}}}"')
                    i = end + 2
                    continue
        out.append(ch)
        i += 1
    return "".join(out), extra_env


def _record_runner_outcome(state: dict, phase: str, ok: bool, detail: str, command: str = "",
                           organism_paths=None, synthetic: bool = False) -> None:
    try:
        from omega_core.organism import record_subsystem_outcome, record_truth_outcome

        mission = _find_mission(str(state.get("mission_id") or "")) if state.get("mission_id") else {}
        goal = str(state.get("goal") or mission.get("goal") or "")
        domain = str(state.get("domain") or mission.get("domain") or "general")
        model = str(state.get("model") or state.get("supervisor_model") or mission.get("engine") or "")
        outcome = "win" if ok else "failure"
        key = f"{phase}|{command or state.get('mission_id') or 'unknown'}"
        record_subsystem_outcome(
            "persistent_runner", key, outcome, metric=0 if ok else 1,
            question=goal, scope=domain, paths=organism_paths, synthetic=synthetic,
        )
        if model:
            record_truth_outcome(model=model, outcome=outcome, metric=0 if ok else 1,
                                 paths=organism_paths, synthetic=synthetic)
        urls = re.findall(r"https?://[^\s\"'<>]+", str(detail or ""))[:8]
        for url in urls:
            record_truth_outcome(source=url.rstrip(".,;)"), outcome=outcome,
                                 metric=0 if ok else 1, paths=organism_paths, synthetic=synthetic)
    except Exception as _exc:
        _OMEGA_LOG.debug("organism runner outcome suppressed: %s", type(_exc).__name__)


def _run_cmd(cmd: str, state: dict, pass_num: int) -> tuple:
    """Run a configured shell command. Returns (ok, error, tail)."""
    last_error = str(state.get("last_error", "") or "")
    context_text = _build_context(state)
    mission_id = str(state.get("mission_id", ""))
    mission = _find_mission(mission_id) if mission_id else None
    domain_val = str(state.get("domain") or _mission_domain(mission, state.get("goal", "")) or "general")
    tmpl_vars = {
        "GOAL": str(state.get("goal", "")),
        "MISSION_ID": mission_id,
        "PASS_NUM": str(pass_num),
        "LAST_ERROR": last_error[:500],
        "CONTEXT": context_text,
        "TREE_BRIEF": str(state.get("_tree_brief", "")),
        "STEER_NOTES": str(state.get("_steer_notes", "")),
        "SUPERVISOR_SPEC": str(state.get("_supervisor_spec", "")),
        "DOMAIN": domain_val,
    }
    rendered, tmpl_env = _render_cmd_with_env(cmd, tmpl_vars)
    env = dict(os.environ)
    env.update(tmpl_env)
    env.update({
        "MISSION_ID": mission_id,
        "GOAL": str(state.get("goal", "")),
        "DOMAIN": domain_val,
        "PASS_NUM": str(pass_num),
        "LAST_ERROR": last_error[:500],
        "OMEGA_PERSISTENT_MISSION_ID": mission_id,
        "OMEGA_PERSISTENT_GOAL": str(state.get("goal", "")),
        "OMEGA_PERSISTENT_DOMAIN": domain_val,
        "OMEGA_PERSISTENT_PASS_NUM": str(pass_num),
        "OMEGA_PERSISTENT_LAST_ERROR": last_error[:500],
        "OMEGA_PERSISTENT_STATE": state_path(),
        "OMEGA_PERSISTENT_TREE": tree_path(),
        "OMEGA_PERSISTENT_INBOX": inbox_path(),
        "OMEGA_TREE_BRIEF": str(state.get("_tree_brief", ""))[:4000],
        "OMEGA_STEER_NOTES": str(state.get("_steer_notes", ""))[:2000],
        "OMEGA_SUPERVISOR_SPEC": str(
            state.get("_supervisor_spec") or state.get("last_diagnosis", ""))[:2000],
        "OMEGA_LAST_DIAGNOSIS": str(state.get("last_diagnosis", ""))[:1000],
        "CONTEXT": context_text[:4000],
        "OMEGA_MISSION_EXEC_OFFLINE": os.environ.get("OMEGA_MISSION_EXEC_OFFLINE", "0"),
    })
    try:
        proc = subprocess.run(rendered, shell=True, capture_output=True, text=True,
                              timeout=_step_timeout(state), env=env)
        tail = ((proc.stdout or "") + (proc.stderr or ""))[-4000:]
        if proc.returncode == 0:
            return True, "", tail
        err = tail.strip() or f"exit {proc.returncode} with no output"
        return False, f"exit {proc.returncode}: {err}"[-2000:], tail
    except subprocess.TimeoutExpired:
        return False, f"STEP TIMEOUT after {_step_timeout(state)}s", ""
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc}", ""


def _register_error(state: dict, err: str, max_same_error: int) -> bool:
    """Track consecutive identical errors. Returns True when the breaker trips.

    The streak survives intermediate step successes (build ok -> verify
    fails the same way every pass is still a consecutive identical error),
    so streak state lives beside last_error, which is cleared on success.
    """
    norm = normalize_error(err)
    if not norm:
        return False
    prev_norm = state.get("_error_streak_norm") or normalize_error(state.get("last_error", ""))
    if norm and norm == prev_norm:
        abandoned = state.get("_branch_abandoned_norm") or ""
        baseline = state.get("_branch_baseline_count")
        if abandoned and normalize_error(abandoned) == norm and baseline is not None:
            # A BRANCH reset the visible streak for a fair shot at a new
            # hypothesis, but reproducing the *identical* abandoned error
            # resumes the pre-branch streak (v1 circuit breaker preserved).
            try:
                streak = int(baseline) + 1
            except (TypeError, ValueError):
                streak = int(state.get("same_error_count", 0)) + 1
            state.pop("_branch_abandoned_norm", None)
            state.pop("_branch_baseline_count", None)
        else:
            streak = int(state.get("same_error_count", 0)) + 1
    else:
        streak = 1
        state.pop("_branch_abandoned_norm", None)
        state.pop("_branch_baseline_count", None)
    state["_error_streak_norm"] = norm
    state["same_error_count"] = streak
    state["last_error"] = str(err).strip()[:1000]
    return streak >= max(1, int(max_same_error))


def _trip_circuit_breaker(state: dict, max_same_error: int) -> dict:
    state["mode"] = "ESCALATED"
    state["active"] = False
    state["phase"] = "ESCALATED"
    state["last_error"] = f"circuit breaker: repeated identical error {max_same_error}x"
    add_history(state, "ESCALATED", False, state["last_error"])
    save_state(state)
    _set_mission_status(state.get("mission_id", ""), "escalated", note=state["last_error"])
    return state


def _deadline_exceeded(state: dict) -> bool:
    dl = state.get("deadline_ts")
    if dl is None or dl == "" or dl == 0:
        try:
            st = float(state.get("started_ts") or 0)
            bm = float(state.get("budget_minutes") or 0)
            if st > 0 and bm > 0:
                return time.time() >= (st + bm * 60.0)
        except (TypeError, ValueError):
            pass
        return False
    try:
        return time.time() >= float(dl)
    except (TypeError, ValueError):
        return False


def _stop_for_deadline(state: dict, verified: bool = False) -> dict:
    if verified or state.get("mode") == "DONE":
        state["mode"] = "DONE"
        state["phase"] = "DONE"
        state["active"] = False
        if not state.get("last_error"):
            state["last_error"] = ""
        note = "deadline reached after verification -> DONE"
    else:
        state["mode"] = "ESCALATED"
        state["phase"] = "ESCALATED"
        state["active"] = False
        state["last_error"] = "deadline exceeded before verification"
        note = state["last_error"]
    add_history(state, state["phase"], state["mode"] == "DONE", note)
    save_state(state)
    if state["mode"] == "ESCALATED":
        _set_mission_status(state.get("mission_id", ""), "escalated", note=note)
    return state


def _tier2_lock(state: dict) -> dict:
    state["mode"] = "ESCALATED"
    state["active"] = False
    state["phase"] = "ESCALATED"
    state["last_error"] = TIER2_ERROR
    add_history(state, "ESCALATED", False, TIER2_ERROR)
    save_state(state)
    _set_mission_status(state.get("mission_id", ""), "escalated", note=TIER2_ERROR)
    return state


# --------------------------------------------------------------------------
# Persistent inbox (steer / followup queue) — v2
# --------------------------------------------------------------------------

def _load_inbox() -> list:
    p = inbox_path()
    if not os.path.isfile(p):
        return []
    items = []
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("type"):
                    items.append(obj)
    except OSError:
        return items
    return items


def _save_inbox(items: list) -> None:
    p = inbox_path()
    parent = os.path.dirname(p)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{p}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            for it in items:
                f.write(json.dumps(it, ensure_ascii=False) + "\n")
            f.flush()
            with contextlib.suppress(OSError):
                os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            with contextlib.suppress(OSError):
                os.remove(tmp)


def _append_inbox(item: dict) -> dict:
    p = inbox_path()
    parent = os.path.dirname(p)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=False) + "\n")
        f.flush()
        with contextlib.suppress(OSError):
            os.fsync(f.fileno())
    return item


def _new_inbox_id(existing: set) -> str:
    for _ in range(64):
        cand = secrets.token_hex(4)
        if cand not in existing:
            return cand
    return secrets.token_hex(8)


def _normalize_kind(kind: str) -> str:
    k = str(kind or "").strip().lower()
    if k.endswith("s"):
        k = k[:-1]
    return k


def _count_items(items: list) -> tuple:
    s_count = 0
    f_count = 0
    for it in items:
        if it.get("consumed"):
            continue
        t = _normalize_kind(it.get("type", ""))
        if t == "steer":
            s_count += 1
        elif t == "followup":
            f_count += 1
    return s_count, f_count


def _sync_pending_to_state_file(s_count: int = None, f_count: int = None) -> None:
    """Best-effort: mirror inbox counts into persistent_state.json."""
    try:
        if s_count is None or f_count is None:
            s_count, f_count = count_pending()

        def _op():
            st = load_state()
            if st is None:
                return
            st["pending_steers"] = s_count
            st["pending_followups"] = f_count
            save_state(st)

        _locked_op(state_path(), _op)
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at persistent_runner.py:787: %s", type(_exc).__name__, _exc)


def enqueue_steer(message: str) -> dict:
    def _op():
        items = _load_inbox()
        item = {
            "id": _new_inbox_id({i.get("id") for i in items}),
            "type": "steer",
            "message": str(message or ""),
            "ts": time.time(),
            "consumed": False,
        }
        _append_inbox(item)
        s_c, f_c = _count_items(items + [item])
        return dict(item), s_c, f_c

    item, s_c, f_c = _locked_op(inbox_path(), _op)
    _sync_pending_to_state_file(s_c, f_c)
    return item


def enqueue_followup(goal: str, budget_minutes: int = None) -> dict:
    def _op():
        items = _load_inbox()
        item = {
            "id": _new_inbox_id({i.get("id") for i in items}),
            "type": "followup",
            "goal": str(goal or ""),
            "budget_minutes": (None if budget_minutes is None
                               else int(budget_minutes)),
            "ts": time.time(),
            "consumed": False,
        }
        _append_inbox(item)
        s_c, f_c = _count_items(items + [item])
        return dict(item), s_c, f_c

    item, s_c, f_c = _locked_op(inbox_path(), _op)
    _sync_pending_to_state_file(s_c, f_c)
    return item


def _peek_pending(kind: str) -> list:
    k = _normalize_kind(kind)
    items = _locked_op(inbox_path(), _load_inbox)
    return [dict(i) for i in items
            if _normalize_kind(i.get("type", "")) == k and not i.get("consumed")]


def _consume_ids(ids) -> list:
    ids = set(ids or [])
    if not ids:
        return []

    def _op():
        items = _load_inbox()
        consumed = []
        for it in items:
            if it.get("id") in ids and not it.get("consumed"):
                it["consumed"] = True
                consumed.append(dict(it))
        if consumed:
            _save_inbox(items)
            s_c, f_c = _count_items(items)
            return consumed, s_c, f_c
        return consumed, None, None

    consumed, s_c, f_c = _locked_op(inbox_path(), _op)
    if consumed and s_c is not None:
        _sync_pending_to_state_file(s_c, f_c)
    return consumed


def pop_pending(kind: str) -> list:
    """Atomically mark matching unconsumed items consumed; return them."""
    k = _normalize_kind(kind)

    def _op():
        items = _load_inbox()
        consumed = []
        for it in items:
            if _normalize_kind(it.get("type", "")) == k and not it.get("consumed"):
                it["consumed"] = True
                consumed.append(dict(it))
        if consumed:
            _save_inbox(items)
            s_c, f_c = _count_items(items)
            return consumed, s_c, f_c
        return consumed, None, None

    consumed, s_c, f_c = _locked_op(inbox_path(), _op)
    if consumed and s_c is not None:
        _sync_pending_to_state_file(s_c, f_c)
    return consumed


def count_pending() -> tuple:
    """Return (pending_steers, pending_followups)."""
    items = _locked_op(inbox_path(), _load_inbox)
    return _count_items(items)


def _steer_texts(items) -> list:
    out = []
    for it in items or []:
        txt = it.get("message") or it.get("goal") or it.get("text") or "" if isinstance(it, dict) else it
        txt = str(txt or "").strip()
        if txt:
            out.append(txt)
    return out


def _build_context(state: dict) -> str:
    parts = []
    if state.get("_tree_brief"):
        parts.append("Tree brief:\n" + str(state["_tree_brief"]))
    if state.get("_steer_notes"):
        parts.append("Human steer notes: " + str(state["_steer_notes"]))
    spec = state.get("_supervisor_spec") or state.get("last_diagnosis") or ""
    if spec:
        parts.append("Supervisor spec: " + str(spec))
    if state.get("last_error"):
        parts.append("Previous pass failed with: "
                     + str(state["last_error"])[:500])
    return "\n\n".join(parts)


# --------------------------------------------------------------------------
# Supervisor + tree integration — v2
# --------------------------------------------------------------------------

_ALLOWED_SUPERVISOR_ACTIONS = ("APPROVE", "STEER", "BRANCH", "SLEEP", "ESCALATE")


def _normalize_decision(raw, fallback: dict) -> dict:
    if isinstance(raw, str):
        action = raw.strip().upper()
        if action in _ALLOWED_SUPERVISOR_ACTIONS:
            return {"action": action, "diagnosis": "",
                    "next_spec": "", "branch_reason": ""}
        return dict(fallback)
    if not isinstance(raw, dict):
        return dict(fallback)
    action = str(raw.get("action") or "").strip().upper()
    if action not in _ALLOWED_SUPERVISOR_ACTIONS:
        return dict(fallback)
    return {
        "action": action,
        "diagnosis": str(raw.get("diagnosis") or fallback.get("diagnosis", "")),
        "next_spec": str(raw.get("next_spec") or fallback.get("next_spec", "")),
        "branch_reason": str(raw.get("branch_reason")
                             or fallback.get("branch_reason", "")),
    }


def _call_supervisor(state: dict, pass_num: int, verify_ok: bool,
                     verify_tail: str, diff_text: str, tree_brief: str,
                     steers: list, same_error_count: int,
                     max_same_error: int, supervisor_fn=None,
                     supervisor_cmd=None) -> dict:
    fallback = persistent_supervisor.supervise_pass(
        state.get("goal", ""), pass_num, verify_ok, verify_tail, diff_text,
        tree_brief, steers, same_error_count, max_same_error=max_same_error,
        model_cmd=None, deadline_ts=state.get("deadline_ts"))
    if supervisor_fn is None:
        if supervisor_cmd:
            decided = persistent_supervisor.supervise_pass(
                state.get("goal", ""), pass_num, verify_ok, verify_tail,
                diff_text, tree_brief, steers, same_error_count,
                max_same_error=max_same_error, model_cmd=supervisor_cmd,
                deadline_ts=state.get("deadline_ts"))
            return _normalize_decision(decided, fallback)
        return _normalize_decision(fallback, fallback)
    kwargs_all = {
        "goal": state.get("goal", ""), "pass_num": pass_num,
        "verify_ok": bool(verify_ok), "verify_tail": verify_tail,
        "diff_text": diff_text, "tree_brief": tree_brief,
        "steers": list(steers or []), "same_error_count": same_error_count,
        "max_same_error": max_same_error, "model_cmd": supervisor_cmd,
        "state": state,
    }
    try:
        try:
            sig = inspect.signature(supervisor_fn)
            params = sig.parameters
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD
                             for p in params.values())
        except (TypeError, ValueError):
            params, has_var_kw = {}, True
        if has_var_kw:
            raw = supervisor_fn(**kwargs_all)
        else:
            filtered = {k: v for k, v in kwargs_all.items() if k in params}
            if filtered:
                raw = supervisor_fn(**filtered)
            elif params:
                first = next(iter(params.values()))
                if first.name in ("state", "context", "ctx", "info"):
                    raw = supervisor_fn(state if first.name == "state"
                                        else kwargs_all)
                else:
                    raw = supervisor_fn(**kwargs_all)
            else:
                raw = supervisor_fn()
    except Exception:
        return _normalize_decision(fallback, fallback)
    return _normalize_decision(raw, fallback)


def _head_sha_for_state(state: dict) -> str:
    wp = state.get("worktree_path") or ""
    if wp:
        try:
            return persistent_supervisor.WorktreeSandbox.head_sha(wp)
        except Exception:
            return ""
    try:
        return persistent_supervisor.WorktreeSandbox.head_sha(os.getcwd())
    except Exception:
        return ""


def _mission_tree_nodes(mission_id: str) -> list:
    try:
        nodes = persistent_tree.load_tree(tree_path())
    except Exception:
        return []
    mid = str(mission_id or "")
    if not mid:
        return nodes
    return [n for n in nodes if str(n.get("mission_id") or "") == mid]


def _append_pass_node(state: dict, pass_num: int, verdict: str, action: str,
                      diagnosis: str, err: str = "", files_touched=None,
                      branch_summary: str = None, hypothesis: str = None) -> dict:
    branch = state.get("current_branch") or "b1"
    parent_id = state.get("_parent_node_id")
    if parent_id is None:
        parent_id = state.get("active_node_id") or ""
    if branch_summary is None:
        branch_summary = state.pop("_pending_branch_summary", "") \
            if verdict != "BRANCH" else ""
    else:
        state.pop("_pending_branch_summary", None)
    node = {
        "parent_id": parent_id,
        "mission_id": state.get("mission_id", ""),
        "pass_num": int(pass_num),
        "branch": branch,
        "git_sha": _head_sha_for_state(state),
        "hypothesis": (hypothesis if hypothesis is not None
                       else str(state.get("goal", ""))[:200]),
        "action": action,
        "files_touched": list(files_touched or []),
        "error_norm": normalize_error(err),
        "verdict": verdict,
        "diagnosis": str(diagnosis or "")[:1000],
        "branch_summary": str(branch_summary or "")[:2000],
    }
    appended = persistent_tree.append_node(tree_path(), node)
    state["active_node_id"] = appended.get("id", "")
    state["_parent_node_id"] = appended.get("id", "")
    if verdict in ("PASS", "APPROVE"):
        state["_clean_node_id"] = appended.get("id", "")
    try:
        nodes = _mission_tree_nodes(state.get("mission_id", ""))
        state["tree_nodes"] = len(nodes)
        state["tree_branches"] = persistent_tree.branch_count(nodes)
    except Exception:
        state["tree_nodes"] = int(state.get("tree_nodes", 0)) + 1
    return appended


def _decision_after(state: dict, pass_num: int, verify_ok: bool,
                    verify_tail: str, err: str, supervisor_fn,
                    supervisor_cmd, max_same_error: int) -> dict:
    """Call the supervisor, append the pass tree node, apply BRANCH."""
    steers = list(state.get("_steer_texts") or [])
    _midpass = False
    for _t in _steer_texts(_peek_pending("steer")):
        if _t not in steers:
            steers.append(_t)
            _midpass = True
    state["_midpass_steer"] = _midpass
    state["_steer_texts"] = []
    files_touched = []
    diff_text = ""
    wp = state.get("worktree_path") or ""
    if wp and os.path.isdir(wp):
        try:
            files_touched, diff_text = (
                persistent_supervisor.WorktreeSandbox.diff_summary(wp))
        except Exception:
            files_touched, diff_text = [], ""
    same_at_call = int(state.get("same_error_count", 0) or 0)
    decision = _call_supervisor(
        state, pass_num, verify_ok, verify_tail, diff_text,
        str(state.get("_tree_brief", "")), steers, same_at_call,
        max_same_error, supervisor_fn=supervisor_fn,
        supervisor_cmd=supervisor_cmd)
    # Circuit breaker safety overrides any non-terminal decision on a
    # failing pass that already hit the identical-error cap.
    if not verify_ok and same_at_call >= max(1, int(max_same_error)):
        decision = {
            "action": "ESCALATE",
            "diagnosis": f"circuit-breaker: same error {same_at_call}x (circuit breaker "
                         f"at {max_same_error}x)",
            "next_spec": decision.get("next_spec", ""),
            "branch_reason": decision.get("branch_reason", ""),
        }
    action = decision["action"]
    state["last_supervisor_action"] = action
    state["last_diagnosis"] = decision.get("diagnosis", "")
    if decision.get("next_spec"):
        state["_supervisor_spec"] = decision["next_spec"]

    if verify_ok and action == "APPROVE":
        # No node yet: the PASS node is appended after REFINE succeeds.
        return decision

    if action == "BRANCH":
        verdict = "BRANCH"
    elif action in ("STEER", "SLEEP"):
        verdict = "STEER"
    else:
        verdict = "FAIL"

    branch_summary = ""
    clean_id = ""
    if action == "BRANCH":
        try:
            nodes_before = _mission_tree_nodes(state.get("mission_id", ""))
        except Exception:
            nodes_before = []
        leaf_before = state.get("active_node_id") or (
            nodes_before[-1].get("id", "") if nodes_before else "")
        lineage_before = (persistent_tree.active_lineage(nodes_before, leaf_before)
                          if nodes_before else [])
        clean_id = state.get("_clean_node_id") or ""
        clean_is_pass = False
        if clean_id:
            for n in lineage_before:
                if n.get("id") == clean_id and \
                        str(n.get("verdict") or "").upper() in ("PASS", "APPROVE"):
                    clean_is_pass = True
        if not clean_id and nodes_before:
            clean_id = nodes_before[0].get("id", "")
            clean_is_pass = False
            for n in nodes_before:
                if n.get("id") == clean_id and \
                        str(n.get("verdict") or "").upper() in ("PASS", "APPROVE"):
                    clean_is_pass = True
        if clean_is_pass and lineage_before:
            idx = [n.get("id") for n in lineage_before].index(clean_id) \
                if clean_id in [n.get("id") for n in lineage_before] else -1
            abandoned = lineage_before[idx + 1:] if idx >= 0 else lineage_before
        else:
            abandoned = list(lineage_before)
        synthetic = {
            "pass_num": int(pass_num), "branch": state.get("current_branch", "b1"),
            "verdict": "FAIL", "hypothesis": str(state.get("goal", ""))[:200],
            "error_norm": normalize_error(err),
            "diagnosis": decision.get("diagnosis", ""),
            "files_touched": list(files_touched),
        }
        reason = decision.get("branch_reason") or decision.get("diagnosis") or ""
        branch_summary = persistent_tree.make_branch_summary(
            abandoned + [synthetic], reason)
        if not clean_id:
            clean_id = lineage_before[0].get("id", "") if lineage_before else ""

    _append_pass_node(
        state, pass_num, verdict, action, decision.get("diagnosis", ""),
        err=err, files_touched=files_touched, branch_summary=branch_summary,
        hypothesis=(decision.get("next_spec") or str(state.get("goal", "")))[:200])

    if action == "BRANCH":
        branch_summary = branch_summary or str(state.get("_pending_branch_summary", ""))
        # Stash the summary for the first node of the new branch too.
        state["_pending_branch_summary"] = branch_summary
        try:
            _raw_br = str(state.get("current_branch") or "b1")
            cur_num = int((_raw_br[1:] if _raw_br.startswith("b") else _raw_br) or 1)
        except ValueError:
            cur_num = 1
        # Prefer branch_count+1 so b2, b3... stay monotonic across reloads.
        with contextlib.suppress(TypeError, ValueError):
            cur_num = max(cur_num, int(state.get("tree_branches", 0) or 0))
        state["_branch_num"] = cur_num + 1
        state["current_branch"] = f"b{cur_num + 1}"
        state["_parent_node_id"] = clean_id or ""
        state["_branch_abandoned_norm"] = normalize_error(err) \
            or str(state.get("_error_streak_norm", "") or "")
        state["_branch_baseline_count"] = same_at_call
        state["same_error_count"] = 0
    return decision


def _escalate_supervisor(state: dict, decision: dict) -> dict:
    note = str(decision.get("diagnosis") or "supervisor escalated")[:1000]
    state["mode"] = "ESCALATED"
    state["active"] = False
    state["phase"] = "ESCALATED"
    state["last_error"] = note
    add_history(state, "ESCALATED", False, note)
    save_state(state)
    _set_mission_status(state.get("mission_id", ""), "escalated", note=note)
    return state


def _failure_followup(state: dict, decision: dict, tripped: bool,
                      max_same_error: int, max_p: int, pass_num: int):
    """After a failed/steered pass: RETURN / BREAK / CONTINUE(state)."""
    if decision.get("action") == "ESCALATE":
        if tripped or int(state.get("same_error_count", 0) or 0) >= max(1, int(max_same_error)):
            # Restore the pre-branch count for the breaker record if the
            # supervisor escalated at the cap (v1 semantics).
            if tripped and int(state.get("same_error_count", 0) or 0) < max(1, int(max_same_error)):
                state["same_error_count"] = max(1, int(max_same_error))
            return "RETURN", _trip_circuit_breaker(state, max_same_error)
        return "RETURN", _escalate_supervisor(state, decision)
    if tripped:
        return "RETURN", _trip_circuit_breaker(state, max_same_error)
    if _deadline_exceeded(state):
        return "RETURN", _stop_for_deadline(state, verified=False)
    state["pass_completed"] = True
    if int(pass_num) >= int(max_p):
        save_state(state)
        return "BREAK", state
    action, state = _sleep_between_passes(state, int(state.get("sleep_seconds", 30)))
    if action == "STOPPED":
        return "RETURN", state
    if action == "DEADLINE":
        return "RETURN", _stop_for_deadline(state, verified=False)
    return "CONTINUE", state


def _maybe_chain_followup(state: dict, build_cmd, verify_cmd, refine_cmd,
                          max_p: int, max_same_error: int,
                          supervisor_fn=None, supervisor_cmd=None):
    """After DONE: chain the first safe queued followup, else None."""
    pending = _peek_pending("followup")
    if not pending:
        return None
    if _deadline_exceeded(state):
        return None
    item = pending[0]
    new_goal = str(item.get("goal") or item.get("message") or "").strip()
    if not new_goal:
        _consume_ids([item.get("id")])
        return None
    try:
        if classify_tier(new_goal) >= 2:
            return None  # Tier-2 locked: never auto-chain, leave queued.
    except Exception:
        return None
    _consume_ids([item.get("id")])
    budget = item.get("budget_minutes")
    if budget is None:
        remaining = float(state.get("deadline_ts", 0) or 0) - time.time()
        budget = max(1, int(math.ceil(remaining / 60.0)) if remaining > 0 else 1)
    new_state = create_state(
        goal=new_goal, budget_minutes=int(budget), max_passes=int(max_p),
        sleep_seconds=int(state.get("sleep_seconds", 30)),
        build_cmd=build_cmd or state.get("build_cmd"),
        verify_cmd=verify_cmd or state.get("verify_cmd"),
        refine_cmd=refine_cmd or state.get("refine_cmd"),
        domain=None, max_same_error=int(max_same_error))
    add_history(new_state, "PLAN", True,
                "chained followup {}: {}".format(item.get("id", ""), new_goal[:120]))
    save_state(new_state)
    return run_loop(new_state, build_cmd=build_cmd or state.get("build_cmd"),
                    verify_cmd=verify_cmd or state.get("verify_cmd"),
                    refine_cmd=refine_cmd or state.get("refine_cmd"),
                    sleep_seconds=int(state.get("sleep_seconds", 30)),
                    max_passes=int(max_p), max_same_error=int(max_same_error),
                    supervisor_fn=supervisor_fn, supervisor_cmd=supervisor_cmd)


# --------------------------------------------------------------------------
# Control flags: disk state is re-read before every phase
# --------------------------------------------------------------------------

def _wait_while_paused(state: dict):
    """While the on-disk mode is PAUSED, sleep in 1s slices (0 LLM calls).

    Returns ("STOPPED", state) / ("DEADLINE", state) / ("ACTIVE", state).
    """
    while True:
        disk = load_state()
        if disk is not None and disk.get("mission_id") == state.get("mission_id"):
            mode = disk.get("mode")
            if mode == "STOPPED":
                state = disk
                state["active"] = False
                state["phase"] = "STOPPED"
                save_state(state)
                return "STOPPED", state
            if mode == "ACTIVE":
                # Resume: keep loop-local command config, adopt disk counters.
                merged = dict(state)
                merged.update({k: v for k, v in disk.items()
                               if k not in ("build_cmd", "verify_cmd", "refine_cmd")})
                for key in ("build_cmd", "verify_cmd", "refine_cmd"):
                    if state.get(key) and not disk.get(key):
                        merged[key] = state[key]
                merged["mode"] = "ACTIVE"
                merged["active"] = True
                return "ACTIVE", merged
        if _deadline_exceeded(state):
            return "DEADLINE", state
        time.sleep(1)


def _control_check(state: dict):
    """Returns (action, state): action in CONTINUE/PAUSED_DONE/STOPPED/DEADLINE."""
    disk = load_state()
    if disk is not None and disk.get("mission_id") == state.get("mission_id"):
        mode = disk.get("mode")
        if mode == "STOPPED":
            state = disk
            state["active"] = False
            state["phase"] = "STOPPED"
            save_state(state)
            return "STOPPED", state
        if mode == "PAUSED":
            state = disk
            state["mode"] = "PAUSED"
            save_state(state)
            action, state = _wait_while_paused(state)
            if action == "ACTIVE":
                return "CONTINUE", state
            return action, state
    if _deadline_exceeded(state):
        return "DEADLINE", state
    return "CONTINUE", state


def _sleep_between_passes(state: dict, sleep_seconds: int):
    """Record + perform the zero-token SLEEPING backoff between passes.

    Returns (action, state) with action CONTINUE/STOPPED/DEADLINE.
    """
    state["mode"] = "SLEEPING"
    state["phase"] = "SLEEPING"
    with contextlib.suppress(Exception):
        state["pending_steers"], state["pending_followups"] = count_pending()
    state["sleep_seconds"] = int(sleep_seconds)
    add_history(state, "SLEEPING", False,
                f"sleeping {int(sleep_seconds)}s before pass {int(state.get('pass_num', 0)) + 1}")
    save_state(state)
    end = time.time() + max(0, int(sleep_seconds))
    while time.time() < end:
        disk = load_state()
        if disk is not None and disk.get("mission_id") == state.get("mission_id"):
            if disk.get("mode") == "STOPPED":
                state = disk
                state["active"] = False
                state["phase"] = "STOPPED"
                save_state(state)
                return "STOPPED", state
            if disk.get("mode") == "PAUSED":
                state = disk
                action, state = _wait_while_paused(state)
                if action != "ACTIVE":
                    return action, state
                state["mode"] = "SLEEPING"
                state["phase"] = "SLEEPING"
                save_state(state)
                continue
        # Reactive wake: a fresh human steer wakes us immediately.
        try:
            _pcounts = count_pending()
        except Exception:
            _pcounts = (0, 0)
        if _pcounts[0] > 0:
            state["pending_steers"], state["pending_followups"] = _pcounts
            state["mode"] = "ACTIVE"
            add_history(state, "SLEEPING", True, "woke early on steer")
            save_state(state)
            return "CONTINUE", state
        if _deadline_exceeded(state):
            return "DEADLINE", state
        remaining = end - time.time()
        # Sub-second slices inside the 1s check cadence keep wake < 1s.
        time.sleep(min(0.2, remaining) if remaining > 0 else 0)
    state["mode"] = "ACTIVE"
    return "CONTINUE", state


# --------------------------------------------------------------------------
# Build / verify / refine steps
# --------------------------------------------------------------------------

def _do_build(state: dict, pass_num: int, build_cmd):
    """Returns (ok, error, tail, cmd_repr)."""
    mission_id = state.get("mission_id", "")
    if build_cmd:
        ok, err, tail = _run_cmd(build_cmd, state, pass_num)
        return ok, err, tail, build_cmd
    # Fall back to the real mission builder (offline-safe structured brief).
    mission = _find_mission(mission_id)
    context = _build_context(state) if pass_num > 1 else ""
    if not context and state.get("_tree_brief"):
        context = _build_context(state)
    if pass_num > 1 and state.get("last_error") and "Previous pass failed" not in context:
        context = (context + "\n\n" if context else "") + \
            f"Previous pass failed with: {state['last_error'][:500]}"
    try:
        _sync_paths()
        manifest = mission_exec.build_mission(
            mission_id, state.get("goal", ""),
            domain=_mission_domain(mission, state.get("goal", "")),
            context=context)
        if manifest and os.path.isfile(manifest.get("deliverable_md", "")):
            return True, "", json.dumps(manifest)[:2000], f"mission_exec.build_mission({mission_id})"
        return False, "mission_exec.build_mission produced no deliverable", "", "mission_exec.build_mission"
    except Exception as exc:  # noqa: BLE001 - surfaced as the pass error
        return False, f"{type(exc).__name__}: {exc}", "", "mission_exec.build_mission"


def _do_verify(state: dict, pass_num: int, verify_cmd):
    """Returns (ok, error, tail, cmd_repr). Rejects placeholder verification."""
    mission_id = state.get("mission_id", "")
    if verify_cmd:
        if str(verify_cmd).strip().lower() in PLACEHOLDER_VERIFY_CMDS:
            return (False, "vacuous verification refused: verify_cmd is a placeholder",
                    "", verify_cmd)
        ok, err, tail = _run_cmd(verify_cmd, state, pass_num)
        if ok and any(m in tail.lower() for m in PLACEHOLDER_MARKERS):
            return False, "placeholder marker detected in verification output", tail, verify_cmd
        return ok, err, tail, verify_cmd
    try:
        _sync_paths()
        result = mission_exec.verify_mission(mission_id, state.get("goal", ""))
        tail = json.dumps(result, ensure_ascii=False)[:4000]
        if result.get("ok"):
            return True, "", tail, f"mission_exec.verify_mission({mission_id})"
        errors = "; ".join(result.get("errors") or ["verification failed"])
        return False, errors[:1000], tail, f"mission_exec.verify_mission({mission_id})"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}", "", "mission_exec.verify_mission"


def _scan_deliverable(mission_id: str):
    """Default REFINE integrity scan. Returns (ok, note)."""
    out_dir = os.path.join(deliverables_root(), mission_id)
    if not os.path.isdir(out_dir):
        return True, "no deliverable dir; verify re-run is the integrity check"
    readme = os.path.join(out_dir, "DELIVERABLE.md")
    if os.path.isfile(readme):
        try:
            with open(readme, encoding="utf-8", errors="replace") as f:
                body = f.read()
        except OSError as exc:
            return False, f"DELIVERABLE.md unreadable: {exc}"
        if len(body.strip()) < 160:
            return False, f"DELIVERABLE.md too short ({len(body.strip())} < 160 bytes)"
        if any(m in body.lower() for m in PLACEHOLDER_MARKERS):
            return False, "placeholder marker in DELIVERABLE.md"
    checked = 0
    for root, _dirs, files in os.walk(out_dir):
        for fn in sorted(files):
            if checked >= 200:
                break
            if not fn.lower().endswith((".md", ".txt", ".py", ".sh", ".json")):
                continue
            checked += 1
            fp = os.path.join(root, fn)
            try:
                with open(fp, encoding="utf-8", errors="replace") as f:
                    text = f.read(65536)
            except OSError:
                continue
            if STUB_RE.search(text):
                return False, f"stub marker (TODO/FIXME/stub) in {fp}"
    return True, f"deliverable scan clean ({checked} text file(s) checked)"


def _do_refine(state: dict, pass_num: int, verify_cmd, refine_cmd):
    """Post-green adversarial pass. Returns (ok, error, tail, cmd_repr)."""
    mission_id = state.get("mission_id", "")
    scan_ok, scan_note = _scan_deliverable(mission_id)
    if refine_cmd:
        ok, err, tail = _run_cmd(refine_cmd, state, pass_num)
        if not ok:
            return False, err, tail, refine_cmd
        if not scan_ok:
            return False, scan_note, tail, refine_cmd
        return True, "", tail, refine_cmd
    if not scan_ok:
        return False, scan_note, "", "deliverable-scan"
    # Verify again: a one-off green is not trusted.
    ok, err, tail, cmd_repr = _do_verify(state, pass_num, verify_cmd)
    if not ok:
        return False, f"refine re-verify failed: {err}", tail, cmd_repr
    return True, "", (scan_note + " | " + tail)[-4000:], cmd_repr


# --------------------------------------------------------------------------
# State creation / mission enqueue
# --------------------------------------------------------------------------

def create_state(goal: str = "", budget_minutes: int = 240, max_passes: int = 6,
                 sleep_seconds: int = 30, build_cmd: str = None, verify_cmd: str = None,
                 refine_cmd: str = None, mission_id: str = None, tier: int = None,
                 domain: str = None, max_same_error: int = DEFAULT_MAX_SAME_ERROR) -> dict:
    """Enqueue (or reuse) the mission and write the initial persistent state.

    Does NOT run the loop. Tier/deadline locks are enforced by run_loop
    (foreground start) — except that a Tier-2 state is written so a
    detached launcher can refuse to spawn.
    """
    _sync_paths()
    now = time.time()
    existing_state = load_state()
    resumable = bool(
        mission_id and existing_state
        and existing_state.get("mission_id") == mission_id
        and existing_state.get("mode") in ("ACTIVE", "SLEEPING", "PAUSED")
        and existing_state.get("active")
        and not _deadline_exceeded(existing_state)
    )

    mission = _find_mission(mission_id) if mission_id else None
    if mission is None and mission_id:
        # Create the mission under the requested id.
        new_mission = mission_queue.add(
            goal=goal or "", tier=int(tier) if tier is not None else 0,
            domain=domain or "general", budget_minutes=int(budget_minutes),
            source="persistent_runner")
        try:
            mission = mission_queue.update(new_mission["id"], {"id": mission_id})
        except Exception:
            mission = new_mission
    elif mission is None:
        effective_pre = classify_tier(goal or "", forced=tier)
        mission = mission_queue.add(
            goal=goal or "", tier=effective_pre,
            domain=domain or _mission_domain(None, goal or ""),
            budget_minutes=int(budget_minutes), source="persistent_runner")

    mission_id = mission["id"]
    goal = goal or mission.get("goal", "")
    resolved_domain = domain or mission.get("domain") or _mission_domain(mission, goal)
    effective_tier = classify_tier(goal, forced=tier, mission_tier=mission.get("tier"))
    if int(mission.get("tier", 0)) != effective_tier:
        with contextlib.suppress(Exception):
            mission_queue.update(mission_id, {"tier": effective_tier})

    if resumable:
        state = dict(existing_state)
        state.update({
            "goal": goal,
            "domain": resolved_domain,
            "tier": effective_tier,
            "max_passes": int(max_passes),
            "sleep_seconds": int(sleep_seconds),
            "max_same_error": int(max_same_error),
            "build_cmd": build_cmd or state.get("build_cmd"),
            "verify_cmd": verify_cmd or state.get("verify_cmd"),
            "refine_cmd": refine_cmd or state.get("refine_cmd"),
            "mode": state.get("mode") if state.get("mode") == "PAUSED" else "ACTIVE",
            "active": True,
            "pid": os.getpid(),
        })
        save_state(state)
        return state

    state = {
        "active": True,
        "mode": "ACTIVE",
        "mission_id": mission_id,
        "goal": goal,
        "domain": resolved_domain,
        "tier": effective_tier,
        "budget_minutes": int(budget_minutes),
        "started_ts": now,
        "deadline_ts": now + int(budget_minutes) * 60,
        "pass_num": 0,
        "max_passes": int(max_passes),
        "phase": "PLAN",
        "sleep_seconds": int(sleep_seconds),
        "same_error_count": 0,
        "last_error": "",
        "claim_ids": [],
        "history": [],
        "updated_ts": now,
        "pid": os.getpid(),
        "build_cmd": build_cmd,
        "verify_cmd": verify_cmd,
        "refine_cmd": refine_cmd,
        "max_same_error": int(max_same_error),
        "active_node_id": "",
        "tree_branches": 0,
        "tree_nodes": 0,
        "last_supervisor_action": "",
        "last_diagnosis": "",
        "pending_steers": 0,
        "pending_followups": 0,
        "worktree_path": "",
        "current_branch": "b1",
    }
    with contextlib.suppress(Exception):
        state["pending_steers"], state["pending_followups"] = count_pending()
    add_history(state, "PLAN", True, f"mission {mission_id} created (tier {effective_tier})")
    save_state(state)
    return state


create_mission_and_state = create_state
init_state = create_state


# --------------------------------------------------------------------------
# The real persistent loop
# --------------------------------------------------------------------------

def run_loop(state: dict = None, build_cmd: str = None, verify_cmd: str = None,
             refine_cmd: str = None, sleep_seconds: int = None, max_passes: int = None,
             max_same_error: int = None, tier: int = None,
             supervisor_fn=None, supervisor_cmd=None, worktree_path: str = None,
             **_kw) -> dict:
    # Tolerate alias kwargs (supervisor= / model_cmd=) from alternate callers.
    if supervisor_fn is None:
        supervisor_fn = _kw.get("supervisor") or _kw.get("supervisor_callable")
    if supervisor_cmd is None:
        supervisor_cmd = _kw.get("model_cmd") or _kw.get("supervisor_model_cmd")
    organism_paths = _kw.get("organism_paths")
    organism_synthetic = bool(_kw.get("synthetic", False))
    """Run PLAN/BUILD/VERIFY/REFINE passes until DONE, budget exhaustion,
    circuit-breaker trip, STOPPED, or a hard lock. Returns final state.

    Raises PermissionError on the Tier-2 hard lock (after writing the
    ESCALATED state), so library callers and the CLI (exit 2) both see it.
    """
    _sync_paths()
    if state is None:
        state = load_state()
        if state is None:
            return _idle()
    else:
        state = dict(state)

    # Resolve configuration: explicit > state > env > config > mission_exec.
    state["build_cmd"], state["verify_cmd"], state["refine_cmd"] = _resolve_cmds(
        state, build_cmd, verify_cmd, refine_cmd)
    if sleep_seconds is not None:
        state["sleep_seconds"] = int(sleep_seconds)
    if max_passes is not None:
        state["max_passes"] = int(max_passes)
    if max_same_error is None:
        try:
            max_same_error = int(os.environ.get(
                "OMEGA_PERSISTENT_MAX_SAME_ERROR",
                state.get("max_same_error", DEFAULT_MAX_SAME_ERROR)))
        except ValueError:
            max_same_error = DEFAULT_MAX_SAME_ERROR
    max_same_error = max(1, int(max_same_error))
    state.setdefault("max_same_error", max_same_error)
    state.setdefault("sleep_seconds", 30)
    state.setdefault("max_passes", 6)
    state.setdefault("claim_ids", [])
    state.setdefault("history", [])
    state.setdefault("same_error_count", 0)
    state.setdefault("last_error", "")
    state.setdefault("pass_num", 0)
    _ensure_v2_defaults(state)
    if worktree_path is not None:
        state["worktree_path"] = str(worktree_path)
    if state.get("_parent_node_id") is None:
        state["_parent_node_id"] = state.get("active_node_id", "") or ""
    with contextlib.suppress(Exception):
        state["pending_steers"], state["pending_followups"] = count_pending()
    state["pid"] = os.getpid()

    mission_id = state.get("mission_id", "")
    mission = _find_mission(mission_id) if mission_id else None
    if mission and not state.get("goal"):
        state["goal"] = mission.get("goal", "")
    effective_tier = classify_tier(state.get("goal", ""), forced=tier,
                                   mission_tier=mission.get("tier") if mission else state.get("tier"))
    state["tier"] = effective_tier

    # (a) Hard Tier-2 lock — before running any pass.
    if effective_tier >= 2:
        if not (state.get("mode") == "ESCALATED"
                and str(state.get("last_error", "")).startswith("tier-2 hard lock")):
            _tier2_lock(state)
        raise PermissionError(TIER2_ERROR)

    # (b) Deadline lock — before running any pass.
    if _deadline_exceeded(state):
        return _stop_for_deadline(state, verified=False)

    # Initial control check (honours a pause/stop issued before we started).
    action, state = _control_check(state)
    if action == "STOPPED":
        return state
    if action == "DEADLINE":
        return _stop_for_deadline(state, verified=False)
    if action != "CONTINUE":
        return state

    # Refuse explicit placeholder verify_cmd before wasting any build pass.
    if (state.get("verify_cmd") is not None
            and str(state["verify_cmd"]).strip().lower() in PLACEHOLDER_VERIFY_CMDS):
        note = "vacuous verification refused: verify_cmd is a placeholder"
        state["mode"] = "ESCALATED"
        state["phase"] = "ESCALATED"
        state["active"] = False
        state["last_error"] = note
        add_history(state, "ESCALATED", False, note)
        save_state(state)
        _set_mission_status(mission_id, "escalated", note=note)
        return state

    state["mode"] = "ACTIVE"
    state["active"] = True
    save_state(state)

    max_p = max(1, int(state.get("max_passes", 6)))
    # Fresh states start at pass 1; a crash-resumed state re-runs an
    # interrupted pass (pass_completed is False, or legacy mid-pass phase).
    last_pass = int(state.get("pass_num") or 0)
    if last_pass > 0:
        pass_done = state.get("pass_completed")
        if pass_done is False or (
            pass_done is None and state.get("phase") in ("PLAN", "BUILD", "VERIFY", "REFINE")
        ):
            first_pass = last_pass
        else:
            first_pass = last_pass + 1
    else:
        first_pass = 1

    for pass_num in range(first_pass, max_p + 1):
        state["pass_num"] = pass_num
        state["pass_completed"] = False

        # --- control + deadline gates before every pass ---
        action, state = _control_check(state)
        if action == "STOPPED":
            return state
        if action == "DEADLINE":
            return _stop_for_deadline(state, verified=False)
        if _deadline_exceeded(state):
            return _stop_for_deadline(state, verified=False)
        if int(state.get("tier", 0)) >= 2:
            _tier2_lock(state)
            raise PermissionError(TIER2_ERROR)

        # --- v2: consume steers + compacted tree brief for this pass ---
        try:
            _consumed_steers = pop_pending("steer")
        except Exception:
            _consumed_steers = []
        _steer_msgs = _steer_texts(_consumed_steers)
        _deferred = str(state.pop("_deferred_steer_notes", "") or "")
        if _deferred:
            _steer_msgs.insert(0, _deferred)
        state["_steer_notes"] = "; ".join(_steer_msgs)
        state["_steer_texts"] = list(_steer_msgs)
        try:
            _nodes_now = _mission_tree_nodes(mission_id)
        except Exception:
            _nodes_now = []
        state["_tree_brief"] = persistent_tree.build_compacted_brief(
            _nodes_now,
            state.get("active_node_id")
            or (_nodes_now[-1].get("id", "") if _nodes_now else "")) if _nodes_now else ""
        with contextlib.suppress(Exception):
            state["pending_steers"], state["pending_followups"] = count_pending()
        if state.get("_parent_node_id") is None:
            state["_parent_node_id"] = state.get("active_node_id", "") or ""

        # --- 1. PLAN: ensure mission exists + checkpoint ---
        state["phase"] = "PLAN"
        state["mode"] = "ACTIVE"
        mission = _find_mission(mission_id) if mission_id else None
        if mission is None and mission_id:
            try:
                added = mission_queue.add(goal=state.get("goal", ""), tier=int(state.get("tier", 0)),
                                          budget_minutes=int(state.get("budget_minutes", 60)),
                                          source="persistent_runner")
                mission = mission_queue.update(added["id"], {"id": mission_id})
            except Exception:
                mission = None
        if mission and mission.get("status") == "queued":
            _set_mission_status(mission_id, "in_progress")
        with contextlib.suppress(Exception):
            mission_queue.bump_attempt(mission_id)
        _write_checkpoint(mission_id, "PLAN", {"pass_num": pass_num})
        add_history(state, "PLAN", True, f"pass {pass_num} plan mission={mission_id}")
        save_state(state)

        # --- 2. BUILD (last_error feedback is injected on pass > 1) ---
        state["phase"] = "BUILD"
        save_state(state)
        ok, err, tail, cmd_repr = _do_build(state, pass_num, state.get("build_cmd"))
        _record_runner_outcome(state, "BUILD", ok, tail or err, cmd_repr, organism_paths, organism_synthetic)
        if not ok:
            tripped = _register_error(state, err, max_same_error)
            _decision = _decision_after(
                state, pass_num, False, (tail or err), err,
                supervisor_fn, supervisor_cmd, max_same_error)
            add_history(state, "BUILD", False,
                        f"pass {pass_num} build failed: {err[:300]} "
                        f"[supervisor {_decision.get('action', '')}: "
                        f"{str(_decision.get('diagnosis', ''))[:160]}]")
            save_state(state)
            _outcome, state = _failure_followup(
                state, _decision, tripped, max_same_error, max_p, pass_num)
            if _outcome == "RETURN":
                return state
            if _outcome == "BREAK":
                break
            continue
        add_history(state, "BUILD", True, f"pass {pass_num} build ok via {cmd_repr}")
        state["last_error"] = ""
        save_state(state)

        # --- 3. VERIFY (rejects placeholder; records a claim receipt) ---
        state["phase"] = "VERIFY"
        save_state(state)
        ok, err, tail, cmd_repr = _do_verify(state, pass_num, state.get("verify_cmd"))
        _record_runner_outcome(state, "VERIFY", ok, tail or err, cmd_repr, organism_paths, organism_synthetic)
        if not ok:
            tripped = _register_error(state, err, max_same_error)
            _decision = _decision_after(
                state, pass_num, False, (tail or err), err,
                supervisor_fn, supervisor_cmd, max_same_error)
            add_history(state, "VERIFY", False,
                        f"pass {pass_num} verify failed: {err[:300]} "
                        f"[supervisor {_decision.get('action', '')}: "
                        f"{str(_decision.get('diagnosis', ''))[:160]}]")
            save_state(state)
            _outcome, state = _failure_followup(
                state, _decision, tripped, max_same_error, max_p, pass_num)
            if _outcome == "RETURN":
                return state
            if _outcome == "BREAK":
                break
            continue

        claim_id = _record_claim(
            mission_id,
            f"persistent mission {mission_id} verified pass {pass_num}: {state.get('goal', '')[:60]}",
            command=cmd_repr, exit_code=0, output=tail)
        if claim_id and claim_id not in state["claim_ids"]:
            state["claim_ids"].append(claim_id)
        add_history(state, "VERIFY", True, f"pass {pass_num} verify ok claim={claim_id}")
        save_state(state)

        # --- v2: supervisor gate after verify (APPROVE -> REFINE/DONE) ---
        _decision = _decision_after(
            state, pass_num, True, tail, "",
            supervisor_fn, supervisor_cmd, max_same_error)
        save_state(state)
        # A STEER caused only by steers already consumed into this pass's
        # env/context is incorporated: fall through to REFINE/DONE instead
        # of re-sleeping a full backoff. Mid-pass steers force another pass.
        if _decision.get("action") != "APPROVE" and not (
                _decision.get("action") == "STEER"
                and not state.get("_midpass_steer")):
            _record_runner_outcome(
                state, "SUPERVISOR", False, str(_decision.get("diagnosis") or _decision.get("action") or ""),
                cmd_repr, organism_paths, organism_synthetic,
            )
            add_history(state, "VERIFY", False,
                        f"pass {pass_num} supervisor {_decision.get('action', '')}: "
                        f"{str(_decision.get('diagnosis', ''))[:200]}")
            save_state(state)
            _outcome, state = _failure_followup(
                state, _decision, False, max_same_error, max_p, pass_num)
            if _outcome == "RETURN":
                return state
            if _outcome == "BREAK":
                break
            continue

        # --- 4. REFINE: post-green adversarial check ---
        state["phase"] = "REFINE"
        save_state(state)
        ok, err, tail, cmd_repr = _do_refine(state, pass_num, state.get("verify_cmd"),
                                             state.get("refine_cmd"))
        _record_runner_outcome(state, "REFINE", ok, tail or err, cmd_repr, organism_paths, organism_synthetic)
        if not ok:
            tripped = _register_error(state, err, max_same_error)
            _decision = _decision_after(
                state, pass_num, False, (tail or err), err,
                supervisor_fn, supervisor_cmd, max_same_error)
            add_history(state, "REFINE", False,
                        f"pass {pass_num} refine failed: {err[:300]} "
                        f"[supervisor {_decision.get('action', '')}: "
                        f"{str(_decision.get('diagnosis', ''))[:160]}]")
            save_state(state)
            _outcome, state = _failure_followup(
                state, _decision, tripped, max_same_error, max_p, pass_num)
            if _outcome == "RETURN":
                return state
            if _outcome == "BREAK":
                break
            continue

        if cmd_repr and cmd_repr != state.get("verify_cmd"):
            refine_claim = _record_claim(
                mission_id,
                f"persistent mission {mission_id} refine pass {pass_num}: {state.get('goal', '')[:60]}",
                command=cmd_repr, exit_code=0, output=tail)
            if refine_claim and refine_claim not in state["claim_ids"]:
                state["claim_ids"].append(refine_claim)
        add_history(state, "REFINE", True, f"pass {pass_num} refine clean via {cmd_repr}")

        # v2: PASS tree node for the completed pass.
        _append_pass_node(
            state, pass_num, "PASS", "APPROVE",
            state.get("last_diagnosis") or "verifier green + clean diff",
            err="", files_touched=[], branch_summary=None,
            hypothesis=str(state.get("goal", ""))[:200])
        state.pop("_branch_abandoned_norm", None)
        state.pop("_branch_baseline_count", None)
        with contextlib.suppress(Exception):
            state["pending_steers"], state["pending_followups"] = count_pending()

        # Clean -> DONE: deliver the mission and attach every claim receipt.
        state["pass_completed"] = True
        state["mode"] = "DONE"
        state["phase"] = "DONE"
        state["active"] = False
        state["last_error"] = ""
        state["same_error_count"] = 0
        state["_error_streak_norm"] = ""
        save_state(state)
        _attach_claims(mission_id, state.get("claim_ids", []))
        _set_mission_status(mission_id, "delivered",
                            note=f"persistent_runner DONE pass {pass_num}")
        _write_checkpoint(mission_id, "DONE", {"pass_num": pass_num, "ok": True})
        _record_runner_outcome(
            state, "DONE", True, "verified delivery", state.get("verify_cmd") or "", organism_paths, organism_synthetic,
        )
        # v2: seamlessly chain a queued follow-up goal when safe.
        _chained = _maybe_chain_followup(
            state, state.get("build_cmd"), state.get("verify_cmd"),
            state.get("refine_cmd"), max_p, max_same_error,
            supervisor_fn=supervisor_fn, supervisor_cmd=supervisor_cmd)
        if _chained is not None:
            return _chained
        return state

    # Passes exhausted without a verified+refined green.
    if _deadline_exceeded(state):
        return _stop_for_deadline(state, verified=False)
    state["mode"] = "ESCALATED"
    state["phase"] = "ESCALATED"
    state["active"] = False
    if not state.get("last_error"):
        state["last_error"] = f"exhausted max_passes={max_p} without verified delivery"
    add_history(state, "ESCALATED", False, state["last_error"])
    save_state(state)
    _set_mission_status(mission_id, "escalated", note=state["last_error"])
    return state


def do_start(goal: str = "", budget_minutes: int = 240, max_passes: int = 6,
             sleep_seconds: int = 30, build_cmd: str = None, verify_cmd: str = None,
             refine_cmd: str = None, mission_id: str = None, tier: int = None,
             max_same_error: int = DEFAULT_MAX_SAME_ERROR, detach: bool = False,
             domain: str = None, supervisor_fn=None, supervisor_cmd=None,
             worktree_path: str = None, **_kw) -> dict:
    if supervisor_fn is None:
        supervisor_fn = _kw.get("supervisor")
    if supervisor_cmd is None:
        supervisor_cmd = _kw.get("model_cmd")
    """Create the mission/state and (unless detach) run the loop foreground.

    With detach=True the loop is spawned as a background process writing to
    <state_dir>/persistent_runner.log; the returned state carries its pid.
    Raises PermissionError on the Tier-2 hard lock (state already written).
    """
    state = create_state(goal=goal, budget_minutes=budget_minutes, max_passes=max_passes,
                         sleep_seconds=sleep_seconds, build_cmd=build_cmd,
                         verify_cmd=verify_cmd, refine_cmd=refine_cmd,
                         mission_id=mission_id, tier=tier,
                         max_same_error=max_same_error, domain=domain)
    if int(state.get("tier", 0)) >= 2:
        _tier2_lock(state)
        raise PermissionError(TIER2_ERROR)
    if detach:
        return _spawn_detached(state, goal, budget_minutes, max_passes, sleep_seconds,
                               build_cmd, verify_cmd, refine_cmd, tier, max_same_error)
    return run_loop(state, build_cmd=build_cmd, verify_cmd=verify_cmd,
                    refine_cmd=refine_cmd, sleep_seconds=sleep_seconds,
                    max_passes=max_passes, max_same_error=max_same_error,
                    supervisor_fn=supervisor_fn, supervisor_cmd=supervisor_cmd,
                    worktree_path=worktree_path, organism_paths=_kw.get("organism_paths"),
                    synthetic=bool(_kw.get("synthetic", False)))


def _spawn_detached(state: dict, goal, budget_minutes, max_passes, sleep_seconds,
                    build_cmd, verify_cmd, refine_cmd, tier, max_same_error) -> dict:
    _sync_paths()
    state_dir = os.path.dirname(state_path()) or "."
    os.makedirs(state_dir, exist_ok=True)
    log_path = os.path.join(state_dir, "persistent_runner.log")
    argv = [sys.executable, os.path.abspath(__file__), "start",
            "--goal", goal or state.get("goal", ""),
            "--budget-minutes", str(int(budget_minutes)),
            "--max-passes", str(int(max_passes)),
            "--sleep-seconds", str(int(sleep_seconds)),
            "--mission-id", str(state.get("mission_id", "")),
            "--max-same-error", str(int(max_same_error))]
    if tier is not None:
        argv += ["--tier", str(int(tier))]
    if state.get("domain"):
        argv += ["--domain", str(state["domain"])]
    for flag, val in (("--build-cmd", build_cmd or state.get("build_cmd")),
                      ("--verify-cmd", verify_cmd or state.get("verify_cmd")),
                      ("--refine-cmd", refine_cmd or state.get("refine_cmd"))):
        if val:
            argv += [flag, val]
    env = dict(os.environ)
    env["OMEGA_PERSISTENT_STATE"] = state_path()
    with open(log_path, "a", encoding="utf-8") as log_fh:
        proc = subprocess.Popen(argv, stdout=log_fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=env,
                                start_new_session=True)

    # Record child pid under state lock only if child has not already finished/progressed.
    def _record_pid():
        disk = load_state()
        if disk is not None and disk.get("mission_id") == state.get("mission_id"):
            if disk.get("mode") in ("DONE", "ESCALATED", "STOPPED") or int(disk.get("pass_num") or 0) > 0:
                return disk
            disk["pid"] = proc.pid
            save_state(disk)
            return disk
        updated = dict(state)
        updated["pid"] = proc.pid
        save_state(updated)
        return updated

    return _locked_op(state_path(), _record_pid)


# --------------------------------------------------------------------------
# status / pause / resume / stop
# --------------------------------------------------------------------------

def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
            stat_line = f.read()
        rparen = stat_line.rfind(")")
        if rparen >= 0:
            after = stat_line[rparen + 1:].lstrip()
            if after and after[0] == "Z":
                return False
    except OSError:
        pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _reconcile_state(state):
    if state is None:
        return None
    mode = state.get("mode")
    if mode in ("DONE", "ESCALATED", "STOPPED"):
        if state.get("active"):
            state["active"] = False
            save_state(state)
        return state
    if (state.get("active") or mode in ("ACTIVE", "SLEEPING", "PAUSED")) and _deadline_exceeded(state):
        return _stop_for_deadline(state, verified=(mode == "DONE"))
    if mode in ("ACTIVE", "SLEEPING") and state.get("active"):
        pid = state.get("pid")
        if pid is not None and pid != "":
            try:
                pid_int = int(pid)
            except (TypeError, ValueError):
                pid_int = 0
            if pid_int > 0 and pid_int != os.getpid() and not _pid_alive(pid_int):
                note = f"runner process exited unexpectedly (stale pid {pid_int})"
                state["mode"] = "ESCALATED"
                state["phase"] = "ESCALATED"
                state["active"] = False
                state["last_error"] = note
                add_history(state, "ESCALATED", False, note)
                save_state(state)
                _set_mission_status(state.get("mission_id", ""), "escalated", note=note)
                return state
    return state


def status() -> dict:
    def _op():
        state = _reconcile_state(load_state())
        return state if state is not None else _idle()

    return _locked_op(state_path(), _op)


def pause() -> dict:
    def _op():
        state = _reconcile_state(load_state())
        if state is None:
            return _idle()
        if (not state.get("active")
                or state.get("mode") in ("DONE", "ESCALATED", "STOPPED")
                or int(state.get("tier", 0) or 0) >= 2):
            return state
        state["mode"] = "PAUSED"
        save_state(state)
        return state

    return _locked_op(state_path(), _op)


def resume() -> dict:
    def _op():
        state = _reconcile_state(load_state())
        if state is None:
            return _idle()
        if int(state.get("tier", 0) or 0) >= 2:
            return state
        if _deadline_exceeded(state):
            return _stop_for_deadline(state, verified=(state.get("mode") == "DONE"))
        if state.get("mode") == "PAUSED":
            state["mode"] = "ACTIVE"
            state["active"] = True
            save_state(state)
        return state

    return _locked_op(state_path(), _op)


def _pid_is_runner(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmdline = f.read().replace(b"\x00", b" ").decode("utf-8", "replace")
    except OSError:
        return False
    return "persistent_runner.py" in cmdline


def stop() -> dict:
    state = load_state()
    if state is None:
        return _idle()
    pid = state.get("pid")
    state["mode"] = "STOPPED"
    state["phase"] = "STOPPED"
    state["active"] = False
    state["last_error"] = ""
    add_history(state, "STOPPED", False, "stopped via control flag")
    save_state(state)
    # Terminate the detached loop only if it really is this runner (SIGTERM).
    if _pid_is_runner(pid):
        with contextlib.suppress(OSError):
            os.kill(int(pid), signal.SIGTERM)
    return state


pause_state = pause
resume_state = resume
stop_state = stop


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _summary(state: dict, ok: bool, error: str = None) -> dict:
    out = {
        "ok": bool(ok),
        "mission_id": state.get("mission_id", ""),
        "mode": state.get("mode", "IDLE"),
        "budget_minutes": state.get("budget_minutes"),
        "state_file": state_path(),
        "pid": state.get("pid", os.getpid()),
    }
    if error:
        out["error"] = error
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_start = sub.add_parser("start")
    p_start.add_argument("--goal", required=True)
    p_start.add_argument("--budget-minutes", type=int, default=240)
    p_start.add_argument("--max-passes", type=int, default=6)
    p_start.add_argument("--sleep-seconds", type=int, default=30)
    p_start.add_argument("--verify-cmd")
    p_start.add_argument("--build-cmd")
    p_start.add_argument("--refine-cmd")
    p_start.add_argument("--mission-id")
    p_start.add_argument("--tier", type=int, choices=(0, 1, 2))
    p_start.add_argument("--max-same-error", type=int, default=DEFAULT_MAX_SAME_ERROR)
    p_start.add_argument("--detach", action="store_true")
    p_start.add_argument("--domain")

    sub.add_parser("status")
    sub.add_parser("pause")
    sub.add_parser("resume")
    sub.add_parser("stop")

    p_steer = sub.add_parser("steer")
    p_steer.add_argument("--message", required=True)

    p_followup = sub.add_parser("followup")
    p_followup.add_argument("--goal", required=True)
    p_followup.add_argument("--budget-minutes", type=int, default=None)

    sub.add_parser("tree")

    args = ap.parse_args(argv)
    _sync_paths()

    if args.cmd == "steer":
        item = enqueue_steer(args.message)
        _sc, _fc = count_pending()
        print(json.dumps({"ok": True, "type": "steer", "id": item.get("id", ""),
                          "message": item.get("message", ""),
                          "pending_steers": _sc}, ensure_ascii=False))
        return 0
    if args.cmd == "followup":
        item = enqueue_followup(args.goal, budget_minutes=args.budget_minutes)
        _sc, _fc = count_pending()
        print(json.dumps({"ok": True, "type": "followup", "id": item.get("id", ""),
                          "goal": item.get("goal", ""),
                          "pending_followups": _fc}, ensure_ascii=False))
        return 0
    if args.cmd == "tree":
        _nodes = persistent_tree.load_tree(tree_path())
        _st = load_state()
        _active = ""
        if _st is not None:
            _active = _st.get("active_node_id", "") or ""
        if not _active and _nodes:
            _active = _nodes[-1].get("id", "")
        print(json.dumps({"nodes": _nodes,
                          "branch_count": persistent_tree.branch_count(_nodes),
                          "tree_branches": persistent_tree.branch_count(_nodes),
                          "tree_nodes": len(_nodes),
                          "tree_path": tree_path(),
                          "brief": persistent_tree.build_compacted_brief(_nodes, _active),
                          "active_node_id": _active}, ensure_ascii=False))
        return 0

    if args.cmd == "status":
        print(json.dumps(status(), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "pause":
        print(json.dumps(pause(), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "resume":
        print(json.dumps(resume(), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "stop":
        print(json.dumps(stop(), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "start":
        try:
            state = do_start(
                goal=args.goal, budget_minutes=args.budget_minutes,
                max_passes=args.max_passes, sleep_seconds=args.sleep_seconds,
                build_cmd=args.build_cmd, verify_cmd=args.verify_cmd,
                refine_cmd=args.refine_cmd, mission_id=args.mission_id,
                tier=args.tier, max_same_error=args.max_same_error,
                detach=args.detach, domain=args.domain)
        except PermissionError as exc:
            state = load_state() or {}
            print(json.dumps(_summary(state, False, error=str(exc)), ensure_ascii=False))
            return 2
        if args.detach:
            print(json.dumps(_summary(state, True), ensure_ascii=False))
            return 0
        done = state.get("mode") == "DONE"
        print(json.dumps(_summary(state, done), ensure_ascii=False))
        if done:
            return 0
        if state.get("mode") == "ESCALATED" and int(state.get("tier", 0)) >= 2:
            return 2
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
