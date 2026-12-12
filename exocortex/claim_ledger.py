#!/usr/bin/env python3
"""claim_ledger — make "done" a machine-checkable record, not prose.

Stdlib-only. Lives in omega_core/ of Absolute-max.
Every verification emits {claim, command, exit_code, output_hash, ts} to a JSONL ledger.
Rule (OMEGA): no claim record -> the work cannot be marked done.

Usage:
  claim_ledger.py run "research engine passes 3/3" -- "python3 -m pytest -q"
  claim_ledger.py record "manually verified X" --evidence notes.md
  claim_ledger.py verify <claim_id>          # re-runs the recorded command, compares outcome
  claim_ledger.py list --last 20
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

LEDGER = os.environ.get(
    "OMEGA_LEDGER", os.path.expanduser("~/.antigem/omega/ledger/claims.jsonl")
)


def _sha(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8", "replace")).hexdigest()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _append(entry: dict, ledger: str) -> dict:
    os.makedirs(os.path.dirname(ledger) or ".", exist_ok=True)
    with open(ledger, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def record(claim: str, command=None, exit_code=None, output=None,
           evidence=None, session="local", ledger: str = LEDGER) -> dict:
    entry = {
        "id": _sha(f"{claim}|{command}|{time.time()}")[:16],
        "ts": _now(),
        "claim": claim,
        "command": command,
        "exit_code": exit_code,
        "output_hash": _sha(output) if output is not None else None,
        "evidence": evidence,
        "session": session,
    }
    return _append(entry, ledger)


def run_and_record(claim: str, cmd: str, session="local",
                   ledger: str = LEDGER, timeout: int = 900) -> dict:
    """Run a REAL command and attach its receipt to the claim. No receipt, no done."""
    try:
        proc = subprocess.run(cmd, shell=True, capture_output=True,
                              text=True, timeout=timeout)
        out = (proc.stdout or "") + (proc.stderr or "")
        code = proc.returncode
    except subprocess.TimeoutExpired:
        out, code = f"TIMEOUT after {timeout}s", -9
    ok = code == 0
    entry = record(claim if ok else f"FAILED: {claim}", command=cmd,
                   exit_code=code, output=out, session=session, ledger=ledger)
    entry["ok"] = ok
    if not ok:
        sys.stderr.write(f"[claim_ledger] claim FAILED (exit {code}):\n{out[-2000:]}\n")
    return entry


def load(ledger: str = LEDGER) -> list:
    if not os.path.exists(ledger):
        return []
    out = []
    with open(ledger, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def verify(claim_id: str, ledger: str = LEDGER) -> dict:
    """Re-run the recorded command and compare the outcome. Honest re-proof.

    Verify-once: a claim is re-run at most once. A second verify returns the
    cached RE-VERIFY receipt instead of double-running the command."""
    entries = load(ledger)
    for e in reversed(entries):
        if e.get("verify_of") == claim_id:
            return {"id": claim_id, "ok": bool(e.get("ok")), "cached": True,
                    "exit_code_then": e.get("exit_code_then"),
                    "exit_code_now": e.get("exit_code_now")}
    for entry in reversed(entries):
        if entry.get("id") == claim_id:
            if not entry.get("command"):
                return {"id": claim_id, "ok": False, "reason": "no recorded command to re-run"}
            proc = subprocess.run(entry["command"], shell=True,
                                  capture_output=True, text=True, timeout=900)
            ok = proc.returncode == entry.get("exit_code") == 0
            result = {"id": claim_id, "ok": ok,
                      "exit_code_then": entry.get("exit_code"),
                      "exit_code_now": proc.returncode}
            _append({**entry, "id": _sha(f"verify|{claim_id}|{time.time()}")[:16],
                     "ts": _now(), "claim": f"RE-VERIFY: {entry.get('claim')}",
                     "output_hash": _sha((proc.stdout or "") + (proc.stderr or "")),
                     "verify_of": claim_id, **result}, ledger)
            return result
    return {"id": claim_id, "ok": False, "reason": "claim id not found"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="run a real command and record its receipt")
    p_run.add_argument("claim")
    p_run.add_argument("command", nargs=argparse.REMAINDER)

    p_rec = sub.add_parser("record", help="record a claim with evidence (no auto-run)")
    p_rec.add_argument("claim")
    p_rec.add_argument("--evidence")

    p_ver = sub.add_parser("verify", help="re-run a recorded claim's command")
    p_ver.add_argument("claim_id")

    p_ls = sub.add_parser("list", help="show recent claims")
    p_ls.add_argument("--last", type=int, default=20)

    args = ap.parse_args()
    if args.cmd == "run":
        cmd = " ".join(args.command).lstrip("- ").strip()
        if not cmd:
            print("no command given", file=sys.stderr)
            return 2
        entry = run_and_record(args.claim, cmd)
        print(json.dumps({k: entry[k] for k in ("id", "claim", "exit_code", "ok")}))
        return 0 if entry.get("ok") else 1
    if args.cmd == "record":
        entry = record(args.claim, evidence=args.evidence)
        print(json.dumps(entry))
        return 0
    if args.cmd == "verify":
        result = verify(args.claim_id)
        print(json.dumps(result))
        return 0 if result.get("ok") else 1
    if args.cmd == "list":
        for entry in load()[-args.last:]:
            mark = "OK " if entry.get("exit_code") == 0 else "ERR"
            print(f"{mark} {entry['id']}  {entry['ts']}  {entry['claim'][:90]}")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
