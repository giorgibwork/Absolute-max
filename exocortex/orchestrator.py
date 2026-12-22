#!/usr/bin/env python3
"""orchestrator — the deterministic loop. The LLM is NOT the loop.

Stdlib-only. State machine per mission:
  queued -> compiled -> gathering -> building -> verifying -> delivered | escalated

The model is called only via the shell commands configured in exocortex.json
(decree_cmd / gather_cmd / build_cmd / verify_cmd). Everything between those
calls is if/else: retries, timeouts, budget caps, checkpoints.

Usage:
  orchestrator.py run [--tier-max 0] [--max-missions 3]
  orchestrator.py resume          # continue from checkpoints after a crash
  orchestrator.py status
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _io_safety  # noqa: E402
import claim_ledger  # noqa: E402
import mission_queue  # noqa: E402

CONFIG = os.environ.get(
    "OMEGA_EXOCORTEX_CONFIG",
    os.path.expanduser("~/.antigem/omega/exocortex.json"),
)
CHECKPOINT = os.environ.get(
    "OMEGA_CHECKPOINT",
    os.path.expanduser("~/.antigem/omega/queue/checkpoints.json"),
)
MAX_ATTEMPTS = 2
STATES = ("compiled", "gathering", "building", "verifying")


_DEFAULT_CONFIG = {
    "decree_cmd": "true", "gather_cmd": "true", "build_cmd": "true",
    "verify_cmd": "true", "budget_minutes_default": 60,
}


def load_config() -> dict:
    # Safe defaults: identity commands so the machine always runs. The
    # default verify_cmd is the placeholder "true" on purpose: process()
    # refuses vacuous verification and escalates instead of delivering
    # unverified work (a fake "python3 -c print(1)" verify would pass).
    return _io_safety.safe_json_load(CONFIG, _DEFAULT_CONFIG, dict)


def _checkpoint(mission_id: str, state: str, extra: dict = None) -> None:
    data = _io_safety.safe_json_load(CHECKPOINT, {}, dict)
    data[mission_id] = {"state": state, "ts": time.time(), **(extra or {})}
    _io_safety.atomic_json_save(CHECKPOINT, data)


def _organism_module():
    try:
        from omega_core import organism
        return organism
    except Exception:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if root not in sys.path:
            sys.path.insert(0, root)
        from omega_core import organism
        return organism


def _record_step(mission: dict, state: str, cmd: str, ok: bool, paths=None) -> dict:
    try:
        organism = _organism_module()
        keys = [state, cmd]
        if state == "verifying" and mission.get("engine"):
            keys.append(str(mission["engine"]))
        outcomes = [
            {"key": key, "outcome": "win" if ok else "failure", "metric": 0 if ok else 1}
            for key in dict.fromkeys(keys)
        ]
        recorded = organism.record_subsystem_outcomes(
            "exocortex", outcomes, paths=paths
        )
        if state == "verifying" and mission.get("engine"):
            organism.record_truth_outcome(
                model=str(mission["engine"]), outcome="win" if ok else "failure",
                metric=0 if ok else 1, paths=paths,
            )
        return recorded[0] if recorded else {}
    except Exception:
        return {}


def _step_prior(cmd: str, paths=None) -> dict:
    try:
        return _organism_module().subsystem_prior("exocortex", cmd, paths=paths)
    except Exception:
        return {}


def _run_step(cmd: str, mission: dict, timeout: int) -> tuple:
    """Run one wired command. Returns (ok, tail). Fails loud, never silently."""
    try:
        timeout = max(1, int(timeout))
    except (TypeError, ValueError, OverflowError):
        timeout = 60
    env = os.environ.copy()
    full = cmd
    for key, val in (("GOAL", str(mission["goal"])), ("MISSION_ID", str(mission["id"])),
                     ("DOMAIN", str(mission.get("domain", "general"))),
                     ("CONTEXT", ", ".join(mission.get("context", []))[:2000])):
        env_key = f"OMEGA_TMPL_{key}"
        env[env_key] = val
        full = full.replace(f'"{{{{{key}}}}}"', f'"${env_key}"')
        full = full.replace(f"{{{{{key}}}}}", f'"${env_key}"')
    try:
        proc = subprocess.run(full, shell=True, capture_output=True,
                              text=True, timeout=timeout, env=env)
        tail = ((proc.stdout or "") + (proc.stderr or ""))[-1500:]
        return proc.returncode == 0, tail
    except subprocess.TimeoutExpired:
        return False, f"STEP TIMEOUT after {timeout}s"


def budget_exceeded(mission: dict, started: float) -> bool:
    limit = mission.get("budget_minutes", 60) * 60
    return (time.time() - started) > limit


def process(mission: dict, cfg: dict, log=print, *, organism_paths=None) -> str:
    if cfg.get("verify_cmd", "true").strip() in ("true", ":", ""):
        mission_queue.set_status(
            mission["id"], "escalated",
            note="vacuous verification refused: verify_cmd is a placeholder - wire a real one")
        return "escalated"
    started = time.time()
    try:
        timeout = max(1, int(float(mission.get("budget_minutes", 60)) * 60 / 2))
    except (TypeError, ValueError, OverflowError):
        timeout = 60
    steps = (("compiled", cfg.get("decree_cmd", "true")),
             ("gathering", cfg.get("gather_cmd", "true")),
             ("building", cfg.get("build_cmd", "true")),
             ("verifying", cfg.get("verify_cmd", "true")))
    mission_queue.set_status(mission["id"], "in_progress")
    verify_tail = ""

    for state, cmd in steps:
        ok, tail = False, ""
        prior = _step_prior(cmd, organism_paths)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if budget_exceeded(mission, started):
                log(f"[orch] {mission['id']} BUDGET EXCEEDED at {state}")
                mission_queue.set_status(mission["id"], "escalated",
                                         note=f"budget exceeded at {state}")
                return "escalated"
            ok, tail = _run_step(cmd, mission, timeout)
            outcome = _record_step(mission, state, cmd, ok, organism_paths)
            _checkpoint(mission["id"], state, {
                "attempt": attempt, "ok": ok, "organism_prior": prior,
                "organism_outcome": outcome,
            })
            if ok:
                break
            log(f"[orch] {mission['id']} {state} attempt {attempt} failed")
        if not ok:
            diagnosis = tail.strip() or "no output captured"
            mission_queue.set_status(
                mission["id"], "escalated",
                note=f"{state} failed after {MAX_ATTEMPTS} attempts: {diagnosis[-400:]}")
            return "escalated"
        if state == "verifying":
            verify_tail = tail

    # verifying passed for real -> attach a claim receipt to the mission,
    # reusing the verify step's actual output (verify_cmd runs exactly once)
    claim = claim_ledger.record(
        f"mission {mission['id']} verified: {mission['goal'][:60]}",
        command=cfg.get("verify_cmd", "true"), exit_code=0,
        output=verify_tail, session=f"orch:{mission['id']}")
    mission_queue.attach_evidence(mission["id"], [claim.get("id", "?")])
    mission_queue.set_status(mission["id"], "delivered")
    log(f"[orch] {mission['id']} DELIVERED")
    return "delivered"


def recover_stuck(max_age_minutes: float = 180.0) -> list:
    """Re-queue missions stuck in in_progress past the window; escalate repeat offenders."""
    now = time.time()
    actions = []
    for m in mission_queue._load():
        if m.get("status") != "in_progress":
            continue
        ts = m.get("status_ts", 0.0)
        if ts and (now - ts) < max_age_minutes * 60:
            continue
        if m.get("attempts", 0) + 1 < MAX_ATTEMPTS:
            mission_queue.set_status(m["id"], "queued",
                                     note=f"auto-recovered (stuck > {max_age_minutes}m)")
            mission_queue.bump_attempt(m["id"])
            actions.append((m["id"], "requeued"))
        else:
            mission_queue.set_status(m["id"], "escalated",
                                     note=f"stuck {m.get('attempts', 0) + 1}x - needs human")
            actions.append((m["id"], "escalated"))
    return actions


def run_once(tier_max: int = 0, max_missions: int = 3, *, organism_paths=None) -> list:
    cfg = load_config()
    results = []
    for _ in range(max_missions):
        mission = mission_queue.next_queued(tier_max)
        if not mission:
            break
        results.append((mission["id"], process(mission, cfg, organism_paths=organism_paths)))
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run")
    p_run.add_argument("--tier-max", type=int, default=0)
    p_run.add_argument("--max-missions", type=int, default=3)
    sub.add_parser("resume")
    sub.add_parser("status")
    args = ap.parse_args()

    if args.cmd == "resume":
        print(json.dumps(recover_stuck()))
    if args.cmd in ("run", "resume"):
        results = run_once(args.tier_max if args.cmd == "run" else 0,
                           args.max_missions if args.cmd == "run" else 5)
        print(json.dumps(results))
        return 0
    if args.cmd == "status":
        print(json.dumps(_io_safety.safe_json_load(CHECKPOINT, {}, dict), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
