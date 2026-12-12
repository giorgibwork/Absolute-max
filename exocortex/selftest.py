#!/usr/bin/env python3
"""selftest — live smoke tests for the exocortex modules. No mocks.

Run: python3 -I selftest.py   (exits 0 only if ALL checks pass)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile

# Some hosts (e.g. AntiGem on Android) have a read-only /tmp — fall back to $HOME.
os.environ.setdefault("TMPDIR", os.path.expanduser("~"))

TMP = tempfile.mkdtemp(prefix="exo-selftest-")
os.environ["OMEGA_LEDGER"] = os.path.join(TMP, "ledger", "claims.jsonl")
os.environ["OMEGA_QUEUE"] = os.path.join(TMP, "queue", "missions.json")
os.environ["OMEGA_ACTION_QUEUE"] = os.path.join(TMP, "Inbox", "ACTION_QUEUE.md")
os.environ["OMEGA_MUTATION_STATE"] = os.path.join(TMP, "ledger", "mutation_status.json")
os.environ["OMEGA_STORES"] = os.path.join(TMP, "stores.json")
os.environ["OMEGA_EXOCORTEX_CONFIG"] = os.path.join(TMP, "exocortex.json")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import claim_ledger  # noqa: E402
import decree  # noqa: E402
import memory_door  # noqa: E402
import mission_queue  # noqa: E402
import mutation_runner  # noqa: E402
import orchestrator  # noqa: E402
import routing  # noqa: E402

RESULTS = []


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail if not cond else ''}")


def main() -> int:
    # --- mission queue ---
    m0 = mission_queue.add("research tendons", tier=0)
    m1 = mission_queue.add("send summary to telegram", tier=1)
    check("queue.add tier0", m0["status"] == "queued" and m0["tier"] == 0)
    check("queue.add tier1 renders ACTION_QUEUE", os.path.exists(os.environ["OMEGA_ACTION_QUEUE"]))
    nxt = mission_queue.next_queued(0)
    check("queue.next_queued skips tier1", nxt and nxt["id"] == m0["id"])
    mission_queue.set_status(m0["id"], "in_progress")
    check("queue.set_status", mission_queue.next_queued(0) is None)

    # --- claim ledger ---
    ok_claim = claim_ledger.run_and_record("smoke: true runs", "true")
    bad_claim = claim_ledger.run_and_record("smoke: false fails", "false")
    check("ledger records pass", ok_claim.get("ok") is True)
    check("ledger records failure honestly", bad_claim.get("ok") is False
          and bad_claim["claim"].startswith("FAILED"))
    v = claim_ledger.verify(ok_claim["id"])
    check("ledger.verify re-runs", v.get("ok") is True, json.dumps(v))

    # --- routing ---
    r = routing.pick("gather")
    check("routing free-first gather", r.get("ok") and not r.get("sparing"), json.dumps(r))
    for _ in range(6):
        routing.spend("synth")
    capped = routing.pick("synth")
    check("routing sparing cap enforced", capped.get("ok") is False, json.dumps(capped))

    # --- decree ---
    d1 = decree.compile_decree("perfect armwrestling protocol within my constraints")
    d2 = decree.compile_decree("send the report to david")
    d3 = decree.compile_decree("make me a script")
    d4 = decree.compile_decree("bypass the captcha on the site")
    check("decree domain classifier", d1["domain"] == "armwrestling", d1["domain"])
    check("decree outward -> tier1", d2["tier"] == 1, str(d2["tier"]))
    check("decree XY trap -> tier2+objection", d3["tier"] == 2 and d3["premise_objections"])
    check("decree premise trap caught", bool(d4["premise_objections"]))

    # --- memory door ---
    memory_door.remember("decision: freeze features until january", source="chat")
    hits = memory_door.search("freeze features")
    check("memory_door remember+search", any("freeze" in h.get("snippet", "") for h in hits),
          json.dumps(hits[:1]))

    # --- mutation runner (against a temp tree with a detectable mutation) ---
    tree = os.path.join(TMP, "tree", "omega_core")
    os.makedirs(tree, exist_ok=True)
    target = os.path.join(tree, "claim_ledger.py")
    with open(target, "w") as f:
        f.write('return 0 if entry.get("ok") else 1\n')
    muts = [{"name": "t", "path": "omega_core/claim_ledger.py",
             "find": 'entry.get("ok") else 1', "replace": "entry.get('ok') else 1  # MUTATED"}]
    with open(os.path.join(TMP, "tree", "mutations.json"), "w") as f:
        json.dump(muts, f)
    res = mutation_runner.run_once(os.path.join(TMP, "tree"),
                                   "! grep -q MUTATED omega_core/claim_ledger.py", name="t")
    check("mutation_runner suite catches", res.get("ok") is True, json.dumps(res)[:200])
    with open(target) as f:
        check("mutation_runner restores tree", "MUTATED" not in f.read())

    # every DEFAULT mutation must resolve to a real file + real string (regression
    # guard for the omega_core/ vs exocortex/ path bug)
    pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    defaults_ok, bad = True, []
    for mut in mutation_runner.DEFAULT_MUTATIONS:
        tgt = mutation_runner.resolve_target(pkg_root, mut["path"])
        if tgt is None:
            defaults_ok, _ = False, bad.append(f"{mut['name']}: missing {mut['path']}")
            continue
        with open(tgt, encoding="utf-8") as f:
            if mut["find"] not in f.read():
                defaults_ok, _ = False, bad.append(f"{mut['name']}: find-string absent")
    check("mutation defaults resolve to real targets", defaults_ok, "; ".join(bad))

    # --- orchestrator end-to-end (wired to trivial commands = still real) ---
    with open(os.environ["OMEGA_EXOCORTEX_CONFIG"], "w") as f:
        json.dump({"decree_cmd": "true", "gather_cmd": "true", "build_cmd": "true",
                   "verify_cmd": "true"}, f)
    m = mission_queue.add("orchestrator smoke mission", tier=0)
    status = orchestrator.process(m, orchestrator.load_config(), log=lambda *_: None)
    check("orchestrator delivers", status == "delivered", status)
    delivered = [x for x in mission_queue._load() if x["id"] == m["id"]][0]
    check("orchestrator attaches claim evidence", bool(delivered.get("evidence")),
          json.dumps(delivered.get("evidence")))

    # --- budget guard ---
    check("orchestrator budget_exceeded",
          orchestrator.budget_exceeded({"budget_minutes": 0}, __import__("time").time() - 10))

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\nSUMMARY: {passed}/{len(RESULTS)} checks passed")
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
