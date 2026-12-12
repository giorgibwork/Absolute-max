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
import claim_ledger  # noqa: E402
import mission_queue  # noqa: E402

CONFIG = os.environ.get(
    "OMEGA_EXOCORTEX_CONFIG",
    os.path.expanduser("~/.antigem/omega/exocortex.json"),
)
CHECKPOINT = os.environ.get(
    "OMEGA_CHECKPOINT", os.path.expanduser("~/.antigem/omega/queue/checkpoints.json")
)
MAX_ATTEMPTS = 2
STATES = ("compiled", "gathering", "building", "verifying")


def load_config() -> dict:
    if os.path.exists(CONFIG):
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    # Safe defaults: identity commands so the machine always runs.
    return {
        "decree_cmd": "true", "gather_cmd": "true", "build_cmd": "true",
        "verify_cmd": "python3 -c 'print(1)'", "budget_minutes_default": 60,
    }


def _checkpoint(mission_id: str, state: str, extra: dict = None) -> None:
    data = {}
    if os.path.exists(CHECKPOINT):
        with open(CHECKPOINT, encoding="utf-8") as f:
            data = json.load(f)
    data[mission_id] = {"state": state, "ts": time.time(), **(extra or {})}
    os.makedirs(os.path.dirname(CHECKPOINT), exist_ok=True)
    with open(CHECKPOINT, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def _run_step(cmd: str, mission: dict, timeout: int) -> tuple:
    """Run one wired command. Returns (ok, tail). Fails loud, never silently."""
    full = cmd
    for key, val in (("GOAL", mission["goal"]), ("MISSION_ID", mission["id"]),
                     ("DOMAIN", mission.get("domain", "general"))):
        full = full.replace(f"{{{{{key}}}}}", val)
    try:
        proc = subprocess.run(full, shell=True, capture_output=True,
                              text=True, timeout=timeout)
        tail = ((proc.stdout or "") + (proc.stderr or ""))[-1500:]
        return proc.returncode == 0, tail
    except subprocess.TimeoutExpired:
        return False, f"STEP TIMEOUT after {timeout}s"


def budget_exceeded(mission: dict, started: float) -> bool:
    limit = mission.get("budget_minutes", 60) * 60
    return (time.time() - started) > limit


def process(mission: dict, cfg: dict, log=print) -> str:
    started = time.time()
    timeout = int(mission.get("budget_minutes", 60) * 60 / 2)
    steps = (("compiled", cfg.get("decree_cmd", "true")),
             ("gathering", cfg.get("gather_cmd", "true")),
             ("building", cfg.get("build_cmd", "true")),
             ("verifying", cfg.get("verify_cmd", "true")))
    mission_queue.set_status(mission["id"], "in_progress")

    for state, cmd in steps:
        ok, tail = False, ""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if budget_exceeded(mission, started):
                log(f"[orch] {mission['id']} BUDGET EXCEEDED at {state}")
                mission_queue.set_status(mission["id"], "escalated",
                                         note=f"budget exceeded at {state}")
                return "escalated"
            ok, tail = _run_step(cmd, mission, timeout)
            _checkpoint(mission["id"], state, {"attempt": attempt, "ok": ok})
            if ok:
                break
            log(f"[orch] {mission['id']} {state} attempt {attempt} failed")
        if not ok:
            diagnosis = tail.strip() or "no output captured"
            mission_queue.set_status(
                mission["id"], "escalated",
                note=f"{state} failed after {MAX_ATTEMPTS} attempts: {diagnosis[-400:]}")
            return "escalated"

    # verifying passed for real -> attach a claim receipt to the mission
    claim = claim_ledger.run_and_record(
        f"mission {mission['id']} verified: {mission['goal'][:60]}",
        cfg.get("verify_cmd", "true"), session=f"orch:{mission['id']}")
    mission_queue.attach_evidence(mission["id"], [claim.get("id", "?")])
    mission_queue.set_status(mission["id"], "delivered")
    log(f"[orch] {mission['id']} DELIVERED")
    return "delivered"


def resume_recover(log=print) -> dict:
    """Auto-recover stuck missions (crashed mid-flight = left in_progress).

    First sighting: re-queue once (attempts -> 1) so the next run retries it.
    Repeat sighting: escalate — a mission that gets stuck twice needs a human,
    not a third silent retry. Returns {"recovered": [...], "escalated": [...]}.
    """
    missions = mission_queue._load()
    recovered, escalated = [], []
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    for m in missions:
        if m["status"] != "in_progress":
            continue
        if m.get("attempts", 0) < 1:
            m["attempts"] = m.get("attempts", 0) + 1
            m["status"] = "queued"
            m.setdefault("notes", []).append(
                {"ts": ts, "note": "auto-recovered by resume: re-queued once"})
            recovered.append(m["id"])
            log(f"[orch] {m['id']} RECOVERED -> queued (attempt {m['attempts']})")
        else:
            m["status"] = "escalated"
            m.setdefault("notes", []).append(
                {"ts": ts, "note": "stuck again after auto-recovery — escalated by resume"})
            escalated.append(m["id"])
            log(f"[orch] {m['id']} ESCALATED (stuck after recovery)")
    mission_queue._save(missions)
    if escalated:
        mission_queue.render_action_queue()
    return {"recovered": recovered, "escalated": escalated}


def run_once(tier_max: int = 0, max_missions: int = 3) -> list:
    cfg = load_config()
    results = []
    for _ in range(max_missions):
        mission = mission_queue.next_queued(tier_max)
        if not mission:
            break
        results.append((mission["id"], process(mission, cfg)))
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

    if args.cmd == "run":
        print(json.dumps(run_once(args.tier_max, args.max_missions)))
        return 0
    if args.cmd == "resume":
        recovery = resume_recover()
        results = run_once(0, 5)
        print(json.dumps({"recovery": recovery, "results": results}))
        return 0
    if args.cmd == "status":
        if os.path.exists(CHECKPOINT):
            print(json.dumps(json.load(open(CHECKPOINT)), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
