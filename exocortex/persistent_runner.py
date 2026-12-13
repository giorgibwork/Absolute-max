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

import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import claim_ledger  # noqa: E402
import decree  # noqa: E402
import mission_exec  # noqa: E402
import mission_queue  # noqa: E402
import orchestrator  # noqa: E402

__all__ = [
    "state_path", "queue_path", "ledger_path", "checkpoint_path",
    "deliverables_root", "load_state", "save_state", "add_history",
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


# --------------------------------------------------------------------------
# State load/save (atomic, bounded history)
# --------------------------------------------------------------------------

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
    return data if isinstance(data, dict) else None


def save_state(state: dict, path: str = None) -> dict:
    _sync_paths()
    p = path or state_path()
    state["updated_ts"] = time.time()
    if isinstance(state.get("history"), list):
        state["history"] = state["history"][-20:]
    parent = os.path.dirname(p)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{p}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return state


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
    try:
        tier = max(tier, int(decree._guess_tier(goal or "")))  # noqa: SLF001 - sibling convention
    except Exception:
        pass
    try:
        import packs
        tier = max(tier, int(packs.match(goal or "").get("tier_floor", 0)))
    except Exception:
        pass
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
    try:
        mission_queue.set_status(mission_id, status, note=note)
    except Exception:
        pass


def _attach_claims(mission_id: str, claim_ids: list) -> None:
    if not claim_ids:
        return
    _sync_paths()
    try:
        mission_queue.attach_evidence(mission_id, list(claim_ids))
    except Exception:
        pass


def _write_checkpoint(mission_id: str, phase: str, extra: dict = None) -> None:
    _sync_paths()
    try:
        orchestrator._checkpoint(mission_id, phase, extra or {})  # noqa: SLF001
        return
    except Exception:
        pass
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
    except Exception:
        pass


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


def _run_cmd(cmd: str, state: dict, pass_num: int) -> tuple:
    """Run a configured shell command. Returns (ok, error, tail)."""
    last_error = str(state.get("last_error", "") or "")
    rendered = cmd
    for key, val in (("GOAL", str(state.get("goal", ""))),
                     ("MISSION_ID", str(state.get("mission_id", ""))),
                     ("PASS_NUM", str(pass_num)),
                     ("LAST_ERROR", last_error[:500])):
        rendered = rendered.replace("{{" + key + "}}", val)
    env = dict(os.environ)
    env.update({
        "MISSION_ID": str(state.get("mission_id", "")),
        "GOAL": str(state.get("goal", "")),
        "PASS_NUM": str(pass_num),
        "LAST_ERROR": last_error[:500],
        "OMEGA_PERSISTENT_MISSION_ID": str(state.get("mission_id", "")),
        "OMEGA_PERSISTENT_GOAL": str(state.get("goal", "")),
        "OMEGA_PERSISTENT_PASS_NUM": str(pass_num),
        "OMEGA_PERSISTENT_LAST_ERROR": last_error[:500],
        "OMEGA_PERSISTENT_STATE": state_path(),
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
        streak = int(state.get("same_error_count", 0)) + 1
    else:
        streak = 1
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
    try:
        return time.time() >= float(state.get("deadline_ts", 0) or 0)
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
        if _deadline_exceeded(state):
            return "DEADLINE", state
        time.sleep(1 if end - time.time() > 1 else max(0.0, end - time.time()))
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
    context = ""
    if pass_num > 1 and state.get("last_error"):
        context = f"Previous pass failed with: {state['last_error'][:500]}"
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
    resumable = (
        mission_id and existing_state
        and existing_state.get("mission_id") == mission_id
        and existing_state.get("mode") in ("ACTIVE", "SLEEPING", "PAUSED")
        and existing_state.get("active")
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
    effective_tier = classify_tier(goal, forced=tier, mission_tier=mission.get("tier"))
    if int(mission.get("tier", 0)) != effective_tier:
        try:
            mission_queue.update(mission_id, {"tier": effective_tier})
        except Exception:
            pass

    if resumable:
        state = dict(existing_state)
        state.update({
            "goal": goal,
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
    }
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
             max_same_error: int = None, tier: int = None) -> dict:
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

    state["mode"] = "ACTIVE"
    state["active"] = True
    save_state(state)

    max_p = max(1, int(state.get("max_passes", 6)))
    # Fresh states start at pass 1; a crash-resumed state continues after
    # its last recorded pass_num.
    if state.get("pass_num"):
        first_pass = int(state["pass_num"]) + 1
    else:
        first_pass = 1

    for pass_num in range(first_pass, max_p + 1):
        state["pass_num"] = pass_num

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
        try:
            mission_queue.bump_attempt(mission_id)
        except Exception:
            pass
        _write_checkpoint(mission_id, "PLAN", {"pass_num": pass_num})
        add_history(state, "PLAN", True, f"pass {pass_num} plan mission={mission_id}")
        save_state(state)

        # --- 2. BUILD (last_error feedback is injected on pass > 1) ---
        state["phase"] = "BUILD"
        save_state(state)
        ok, err, tail, cmd_repr = _do_build(state, pass_num, state.get("build_cmd"))
        if not ok:
            tripped = _register_error(state, err, max_same_error)
            add_history(state, "BUILD", False, f"pass {pass_num} build failed: {err[:300]}")
            save_state(state)
            if tripped:
                return _trip_circuit_breaker(state, max_same_error)
            if _deadline_exceeded(state):
                return _stop_for_deadline(state, verified=False)
            if pass_num >= max_p:
                break
            action, state = _sleep_between_passes(state, int(state.get("sleep_seconds", 30)))
            if action == "STOPPED":
                return state
            if action == "DEADLINE":
                return _stop_for_deadline(state, verified=False)
            continue
        add_history(state, "BUILD", True, f"pass {pass_num} build ok via {cmd_repr}")
        state["last_error"] = ""
        save_state(state)

        # --- 3. VERIFY (rejects placeholder; records a claim receipt) ---
        state["phase"] = "VERIFY"
        save_state(state)
        ok, err, tail, cmd_repr = _do_verify(state, pass_num, state.get("verify_cmd"))
        if not ok:
            tripped = _register_error(state, err, max_same_error)
            add_history(state, "VERIFY", False, f"pass {pass_num} verify failed: {err[:300]}")
            save_state(state)
            if tripped:
                return _trip_circuit_breaker(state, max_same_error)
            if _deadline_exceeded(state):
                return _stop_for_deadline(state, verified=False)
            if pass_num >= max_p:
                break
            action, state = _sleep_between_passes(state, int(state.get("sleep_seconds", 30)))
            if action == "STOPPED":
                return state
            if action == "DEADLINE":
                return _stop_for_deadline(state, verified=False)
            continue

        claim_id = _record_claim(
            mission_id,
            f"persistent mission {mission_id} verified pass {pass_num}: {state.get('goal', '')[:60]}",
            command=cmd_repr, exit_code=0, output=tail)
        if claim_id and claim_id not in state["claim_ids"]:
            state["claim_ids"].append(claim_id)
        add_history(state, "VERIFY", True, f"pass {pass_num} verify ok claim={claim_id}")
        save_state(state)

        # --- 4. REFINE: post-green adversarial check ---
        state["phase"] = "REFINE"
        save_state(state)
        ok, err, tail, cmd_repr = _do_refine(state, pass_num, state.get("verify_cmd"),
                                             state.get("refine_cmd"))
        if not ok:
            tripped = _register_error(state, err, max_same_error)
            add_history(state, "REFINE", False, f"pass {pass_num} refine failed: {err[:300]}")
            save_state(state)
            if tripped:
                return _trip_circuit_breaker(state, max_same_error)
            if _deadline_exceeded(state):
                return _stop_for_deadline(state, verified=False)
            if pass_num >= max_p:
                break
            action, state = _sleep_between_passes(state, int(state.get("sleep_seconds", 30)))
            if action == "STOPPED":
                return state
            if action == "DEADLINE":
                return _stop_for_deadline(state, verified=False)
            continue

        if cmd_repr and cmd_repr != state.get("verify_cmd"):
            refine_claim = _record_claim(
                mission_id,
                f"persistent mission {mission_id} refine pass {pass_num}: {state.get('goal', '')[:60]}",
                command=cmd_repr, exit_code=0, output=tail)
            if refine_claim and refine_claim not in state["claim_ids"]:
                state["claim_ids"].append(refine_claim)
        add_history(state, "REFINE", True, f"pass {pass_num} refine clean via {cmd_repr}")

        # Clean -> DONE: deliver the mission and attach every claim receipt.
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
             domain: str = None) -> dict:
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
                    max_passes=max_passes, max_same_error=max_same_error)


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
    for flag, val in (("--build-cmd", build_cmd or state.get("build_cmd")),
                      ("--verify-cmd", verify_cmd or state.get("verify_cmd")),
                      ("--refine-cmd", refine_cmd or state.get("refine_cmd"))):
        if val:
            argv += [flag, val]
    env = dict(os.environ)
    env["OMEGA_PERSISTENT_STATE"] = state_path()
    log_fh = open(log_path, "a", encoding="utf-8")
    try:
        proc = subprocess.Popen(argv, stdout=log_fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=env,
                                start_new_session=True)
    finally:
        log_fh.close()
    # Record the child's pid (it also sets its own pid on resume).
    disk = load_state()
    if disk is not None and disk.get("mission_id") == state.get("mission_id"):
        disk["pid"] = proc.pid
        save_state(disk)
        state = disk
    else:
        state = dict(state)
        state["pid"] = proc.pid
        save_state(state)
    state["pid"] = proc.pid
    return state


# --------------------------------------------------------------------------
# status / pause / resume / stop
# --------------------------------------------------------------------------

def status() -> dict:
    state = load_state()
    return state if state is not None else _idle()


def pause() -> dict:
    state = load_state()
    if state is None:
        return _idle()
    state["mode"] = "PAUSED"
    save_state(state)
    return state


def resume() -> dict:
    state = load_state()
    if state is None:
        return _idle()
    if state.get("mode") == "PAUSED":
        state["mode"] = "ACTIVE"
        state["active"] = True
        save_state(state)
    return state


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
    add_history(state, "STOPPED", False, "stopped via control flag")
    save_state(state)
    # Terminate the detached loop only if it really is this runner (SIGTERM).
    if _pid_is_runner(pid):
        try:
            os.kill(int(pid), signal.SIGTERM)
        except OSError:
            pass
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

    args = ap.parse_args(argv)
    _sync_paths()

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
