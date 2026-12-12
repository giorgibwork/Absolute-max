#!/usr/bin/env python3
"""mutation_runner — the Goodhart countermeasure.

Stdlib-only. Randomly applies ONE hidden mutation (from mutations.json) to the
tree, runs the test command, and demands the suite CAUGHT it. If the suite
passes while the tree is broken, the suite is marked UNTRUSTED.

Usage:
  mutation_runner.py run --tree ~/projects/Absolute-max --test "python3 selftest.py"
  mutation_runner.py status
  mutation_runner.py seed --name broken-claim   # inject a known bug for a demo catch
"""
from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import time

STATE = os.environ.get(
    "OMEGA_MUTATION_STATE",
    os.path.expanduser("~/.antigem/omega/ledger/mutation_status.json"),
)

# Default hidden mutations: small, real breakages a test suite should notice.
# Paths are relative to the repo tree and resolved tolerant of install layout
# (package lives at exocortex/ here, omega_core/ after install).
DEFAULT_MUTATIONS = [
    {"name": "failures-pass", "path": "exocortex/claim_ledger.py",
     "find": "ok = code == 0",
     "replace": "ok = True  # MUTATED: failures now report success"},
    {"name": "verify-always-pass", "path": "exocortex/claim_ledger.py",
     "find": 'ok = proc.returncode == entry.get("exit_code") == 0',
     "replace": "ok = True  # MUTATED: verify always passes"},
    {"name": "tier-gate-off", "path": "exocortex/mission_queue.py",
     "find": 'if m["status"] == "queued" and m["tier"] <= tier_max:',
     "replace": 'if m["tier"] <= tier_max:  # MUTATED: tier gate off'},
    {"name": "budget-off", "path": "exocortex/orchestrator.py",
     "find": "return (time.time() - started) > limit",
     "replace": "return False  # MUTATED: budget never trips"},
]


def resolve_target(tree: str, rel_path: str) -> str | None:
    """Find a mutation target regardless of exocortex/ vs omega_core/ layout."""
    candidates = [rel_path,
                  rel_path.replace("exocortex/", "omega_core/"),
                  rel_path.replace("omega_core/", "exocortex/")]
    for cand in candidates:
        target = os.path.join(tree, cand)
        if os.path.exists(target):
            return target
    return None


def _load_mutations(tree: str) -> list:
    path = os.path.join(tree, "mutations.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return DEFAULT_MUTATIONS


def _apply(tree: str, mut: dict):
    target = resolve_target(tree, mut["path"])
    if target is None:
        return None, None, f"mutation target file not found: {mut['path']}"
    with open(target, encoding="utf-8") as f:
        src = f.read()
    if mut["find"] not in src:
        return None, None, f"mutation target string not found in {mut['path']}: {mut['find'][:60]!r}"
    backup = src
    with open(target, "w", encoding="utf-8") as f:
        f.write(src.replace(mut["find"], mut["replace"], 1))
    return target, backup, None


def _restore(target: str, backup: str) -> None:
    with open(target, "w", encoding="utf-8") as f:
        f.write(backup)


def _save_state(state: dict) -> None:
    os.makedirs(os.path.dirname(STATE) or ".", exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def run_once(tree: str, test_cmd: str, name: str = None, timeout: int = 900) -> dict:
    muts = _load_mutations(tree)
    if name:
        muts = [m for m in muts if m["name"] == name]
        if not muts:
            return {"ok": False, "reason": f"no mutation named {name!r}"}
    mut = random.SystemRandom().choice(muts)
    target, backup, err = _apply(tree, mut)
    if err:
        return {"ok": False, "mutation": mut["name"], "reason": err}
    try:
        proc = subprocess.run(test_cmd, shell=True, cwd=tree,
                              capture_output=True, text=True, timeout=timeout)
        suite_passed = proc.returncode == 0
        tail = ((proc.stdout or "") + (proc.stderr or ""))[-1500:]
    finally:
        _restore(target, backup)
    caught = not suite_passed  # suite must FAIL while the tree is broken
    state = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "mutation": mut["name"],
        "test_cmd": test_cmd,
        "caught": caught,
        "suite_status": "TRUSTED" if caught else "UNTRUSTED",
        "tail": tail,
    }
    _save_state(state)
    verdict = "CAUGHT" if caught else "MISSED — suite is UNTRUSTED"
    print(f"[mutation_runner] {mut['name']}: {verdict}")
    fail_lines = [line for line in tail.splitlines() if line.startswith("FAIL")]
    if fail_lines:
        print("[mutation_runner] failing checks:\n" + "\n".join(fail_lines))
    return {"ok": caught, **state}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run")
    p_run.add_argument("--tree", required=True)
    p_run.add_argument("--test", required=True)
    p_run.add_argument("--name")
    p_run.add_argument("--timeout", type=int, default=900)
    sub.add_parser("status")
    p_seed = sub.add_parser("seed")
    p_seed.add_argument("--name", default="broken-claim")
    p_seed.add_argument("--tree", required=True)
    args = ap.parse_args()

    if args.cmd == "run":
        result = run_once(args.tree, args.test, args.name, args.timeout)
        return 0 if result.get("ok") else 1
    if args.cmd == "status":
        if os.path.exists(STATE):
            print(json.dumps(json.load(open(STATE)), indent=2))
        else:
            print('{"suite_status": "NEVER-TESTED"}')
        return 0
    if args.cmd == "seed":
        target = seed_bug(args.tree)
        if target is None:
            print("seed failed: claim_ledger.py not found in exocortex/ or omega_core/")
            return 1
        print(f"seeded bug into {target} — the suite must catch this")
        return 0
    return 2


def seed_bug(tree: str):
    """Inject the demo bug into claim_ledger.py, layout-tolerant
    (exocortex/ here, omega_core/ after install). Returns target path or None."""
    target = resolve_target(tree, "exocortex/claim_ledger.py")
    if target is None:
        return None
    with open(target, encoding="utf-8") as f:
        src = f.read()
    with open(target, "w", encoding="utf-8") as f:
        f.write(src.replace('ok = code == 0', 'ok = True  # SEEDED BUG', 1))
    return target


if __name__ == "__main__":
    sys.exit(main())
