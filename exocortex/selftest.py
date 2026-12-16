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
import time

# Some hosts (e.g. AntiGem on Android) have a read-only /tmp — fall back to $HOME.
os.environ.setdefault("TMPDIR", os.path.expanduser("~"))

TMP = tempfile.mkdtemp(prefix="exo-selftest-")
os.environ["OMEGA_LEDGER"] = os.path.join(TMP, "ledger", "claims.jsonl")
os.environ["OMEGA_QUEUE"] = os.path.join(TMP, "queue", "missions.json")
os.environ["OMEGA_ACTION_QUEUE"] = os.path.join(TMP, "Inbox", "ACTION_QUEUE.md")
os.environ["OMEGA_MUTATION_STATE"] = os.path.join(TMP, "ledger", "mutation_status.json")
os.environ["OMEGA_STORES"] = os.path.join(TMP, "stores.json")
os.environ["OMEGA_EXOCORTEX_CONFIG"] = os.path.join(TMP, "exocortex.json")
os.environ["OMEGA_CHECKPOINT"] = os.path.join(TMP, "queue", "checkpoints.json")
os.environ["OMEGA_ROUTING_SPEND"] = os.path.join(TMP, "ledger", "routing_spend.json")
os.environ["OMEGA_NOTES_DB"] = os.path.join(TMP, "notes_fts5.db")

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
    mission_queue.add("send summary to telegram", tier=1)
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
    neg = claim_ledger.run_and_record("smoke: intentionally failing claim", "false")
    vn = claim_ledger.verify(neg["id"])
    check("ledger.verify rejects failing claim", vn.get("ok") is False, json.dumps(vn))

    # --- routing ---
    r = routing.pick("gather")
    check("routing free-first gather", r.get("ok") and not r.get("sparing"), json.dumps(r))
    for _ in range(6):
        try:
            routing.spend("synth")
        except SystemExit:
            break  # hard cap now refuses past the limit (asserted below)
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
                   "verify_cmd": "echo verified"}, f)
    m = mission_queue.add("orchestrator smoke mission", tier=0)
    status = orchestrator.process(m, orchestrator.load_config(), log=lambda *_: None)
    check("orchestrator delivers", status == "delivered", status)
    delivered = [x for x in mission_queue._load() if x["id"] == m["id"]][0]
    check("orchestrator attaches claim evidence", bool(delivered.get("evidence")),
          json.dumps(delivered.get("evidence")))

    # --- budget guard ---
    check("orchestrator budget_exceeded",
          orchestrator.budget_exceeded({"budget_minutes": 0}, time.time() - 10))

    # --- mutation runner keeps failure tail on CAUGHT (observability) ---
    mutation_runner.run_once(os.path.join(TMP, "tree"),
                             "echo SUITE-OUTPUT-VISIBLE; ! grep -q MUTATED omega_core/claim_ledger.py",
                             name="t")
    with open(os.environ["OMEGA_MUTATION_STATE"], encoding="utf-8") as _st_f:
        st = json.load(_st_f)
    check("mutation runner keeps tail on CAUGHT",
          "SUITE-OUTPUT-VISIBLE" in (st.get("tail") or ""), str(st.get("tail"))[:80])

    # --- routing.spend hard-enforces the sparing cap (exit 3 past cap) ---
    with open(os.environ["OMEGA_EXOCORTEX_CONFIG"], "w") as f:
        json.dump({"stages": {"synth": ["agy/x"]}, "sparing_daily_caps": {"synth": 1}}, f)
    if os.path.exists(os.environ["OMEGA_ROUTING_SPEND"]):
        os.remove(os.environ["OMEGA_ROUTING_SPEND"])  # fresh day for this test
    rpath = os.path.join(os.path.dirname(os.path.abspath(__file__)), "routing.py")
    r1 = subprocess.run([sys.executable, rpath, "spend", "synth"], capture_output=True)
    r2 = subprocess.run([sys.executable, rpath, "spend", "synth"], capture_output=True)
    check("routing.spend refuses past cap", r1.returncode == 0 and r2.returncode == 3,
          f"codes={r1.returncode},{r2.returncode}")

    # --- orchestrator: verify_cmd runs exactly once per delivery ---
    counter = os.path.join(TMP, "verify_count.txt")
    with open(os.environ["OMEGA_EXOCORTEX_CONFIG"], "w") as f:
        json.dump({"decree_cmd": "true", "gather_cmd": "true", "build_cmd": "true",
                   "verify_cmd": f"echo tick >> {counter}"}, f)
    m2 = mission_queue.add("verify-once smoke", tier=0)
    st2 = orchestrator.process(m2, orchestrator.load_config(), log=lambda *_: None)
    with open(counter, encoding="utf-8") as _cnt_f:
        ticks = _cnt_f.read().count("tick")
    check("orchestrator verify_cmd runs exactly once",
          st2 == "delivered" and ticks == 1, f"status={st2} ticks={ticks}")

    # --- recover_stuck: re-queue once, escalate the repeat offender ---
    def _age(mid, seconds):
        ms = mission_queue._load()
        for m in ms:
            if m["id"] == mid:
                m["status_ts"] = time.time() - seconds
        mission_queue._save(ms)

    m3 = mission_queue.add("stuck smoke - first strike", tier=0)
    mission_queue.set_status(m3["id"], "in_progress")
    _age(m3["id"], 10000)
    orchestrator.recover_stuck(max_age_minutes=1)
    m3a = [x for x in mission_queue._load() if x["id"] == m3["id"]][0]
    check("recover_stuck re-queues with attempt",
          m3a["status"] == "queued" and m3a["attempts"] == 1,
          f"{m3a['status']} attempts={m3a['attempts']}")
    mission_queue.set_status(m3["id"], "in_progress")
    _age(m3["id"], 10000)
    orchestrator.recover_stuck(max_age_minutes=1)
    m3b = [x for x in mission_queue._load() if x["id"] == m3["id"]][0]
    check("recover_stuck escalates repeat offender", m3b["status"] == "escalated",
          m3b["status"])

    # --- capability map: any blind model can navigate the OS ---
    tpath = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools.py")
    r_map = subprocess.run([sys.executable, tpath], capture_output=True, text=True)
    r_srch = subprocess.run([sys.executable, tpath, "search", "memory"], capture_output=True, text=True)
    check("tools.py map covers the OS",
          r_map.returncode == 0 and "memory_door" in r_map.stdout and "FIRST MOVE" in r_map.stdout)
    check("tools.py search filters", r_srch.returncode == 0 and "memory_door" in r_srch.stdout)

    # --- vacuous verification refused (placeholder verify_cmd cannot deliver) ---
    with open(os.environ["OMEGA_EXOCORTEX_CONFIG"], "w") as f:
        json.dump({"decree_cmd": "true", "gather_cmd": "true", "build_cmd": "true",
                   "verify_cmd": "true"}, f)
    mv = mission_queue.add("vacuous verify smoke", tier=0)
    stv = orchestrator.process(mv, orchestrator.load_config(), log=lambda *_: None)
    check("orchestrator refuses placeholder verify_cmd", stv == "escalated", stv)

    # --- decree attaches Recall context (invisible state reaches the mission) ---
    memory_door.remember("constraint: never train heavy on Fridays due to elbow rehab", source="test")
    dm = decree.compile_decree("armwrestling plan around my elbow rehab constraint")
    dm_saved = [x for x in mission_queue._load() if x["id"] == dm["id"]][0]
    check("decree attaches recall context", bool(dm_saved.get("context")),
          str(dm_saved.get("context"))[:80])

    # --- {{CONTEXT}} substitution into stage commands ---
    ok_c, tail_c = orchestrator._run_step(
        'echo "CTX:{{CONTEXT}}"', {"id": "x", "goal": "g", "context": ["alpha", "beta"]}, 30)
    check("orchestrator substitutes {{CONTEXT}}", ok_c and "alpha, beta" in tail_c, tail_c[:60])

    # --- verify() refuses destructive recorded commands ---
    dk = claim_ledger.record("destructive claim", command="rm -rf /tmp/never-existed-xyz")
    vd = claim_ledger.verify(dk["id"])
    check("ledger.verify refuses destructive command",
          vd.get("ok") is False and "refused" in str(vd.get("reason", "")), json.dumps(vd))

    # --- tools.py lists omega CLI subcommands for cold models ---
    root2 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.exists(os.path.join(root2, "omega_core", "cli.py")):
        r_map2 = subprocess.run([sys.executable, tpath], capture_output=True, text=True)
        check("tools.py lists omega subcommands", "omega status" in r_map2.stdout)
    else:
        check("tools.py lists omega subcommands", True, "skipped: no omega_core/cli.py here")

    # --- scenario packs: right rails for the right domain ---
    import packs
    pb = packs.match("perfect armwrestling tendon protocol without hurting myself")
    pf = packs.match("withdraw my money from polymarket to the exchange")
    pg = packs.match("remind me to buy milk and tidy my desk")
    pk = packs.match("what is the capital of france")
    check("packs route domains",
          pb["name"] == "health-body" and pf["name"] == "finance"
          and pg["name"] == "general" and pk["name"] == "research",
          f"{pb['name']},{pf['name']},{pg['name']},{pk['name']}")
    dp = decree.compile_decree("withdraw my money from polymarket to the exchange")
    dp_saved = [x for x in mission_queue._load() if x["id"] == dp["id"]][0]
    check("pack tier floor enforced (finance -> tier 1)",
          dp_saved["tier"] >= 1 and dp_saved.get("pack") == "finance",
          f"tier={dp_saved['tier']} pack={dp_saved.get('pack')}")
    check("pack rails injected into mission context",
          any("PACK finance RAIL" in c for c in dp_saved.get("context", [])),
          str(dp_saved.get("context", []))[:80])

    # --- ingestion: files and zips reach memory ("use everything in that zip") ---
    import zipfile
    ing_dir = os.path.join(TMP, "ingest")
    os.makedirs(ing_dir, exist_ok=True)
    with open(os.path.join(ing_dir, "note.md"), "w") as f:
        f.write("the vermeer rom sideload procedure requires the exact region package")
    zp = os.path.join(ing_dir, "bundle.zip")
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("deep/finding.md", "the hidden setting lives in the taiwan firmware dialer code")
    res_ing = memory_door.ingest(ing_dir)
    hits1 = memory_door.search("vermeer rom sideload")
    hits2 = memory_door.search("taiwan firmware dialer")
    check("memory_door.ingest files + zip members",
          res_ing["ok"] and res_ing["chunks"] >= 2
          and any("vermeer" in h.get("snippet", "") for h in hits1)
          and any("dialer" in h.get("snippet", "") for h in hits2),
          json.dumps(res_ing))

    # --- export bundle: full data portability in one file ---
    out_md = os.path.join(TMP, "export.md")
    memory_door.export_bundle(out_md)
    with open(out_md, encoding="utf-8") as _ex_f:
        ex = _ex_f.read()
    check("memory_door.export_bundle", "## Missions" in ex and "## Claims" in ex and "## Notes" in ex)

    # --- time-budgeted depth: "scour for at least 30 minutes" -> 30-minute budget ---
    dtime = decree.compile_decree("scour the forums for at least 30 minutes on this")
    dtime_saved = [x for x in mission_queue._load() if x["id"] == dtime["id"]][0]
    check("decree parses explicit time budgets", dtime_saved["budget_minutes"] == 30,
          str(dtime_saved["budget_minutes"]))

    # --- Tier-1 one-tap approve allowed; Tier-2 refused ---
    mt1 = mission_queue.add("send draft email", tier=1, source="test")
    approved_t1 = mission_queue.approve(mt1["id"], note="tap")
    check("mission_queue.approve promotes tier-1 to tier-0",
          approved_t1["tier"] == 0 and approved_t1.get("approved_from_tier") == 1,
          json.dumps(approved_t1))
    mt2 = mission_queue.add("irreversible action", tier=2, source="test")
    t2_refused = False
    try:
        mission_queue.approve(mt2["id"])
    except PermissionError:
        t2_refused = True
    check("mission_queue.approve refuses tier-2", t2_refused)

    # --- real mission_exec (rejects placeholder stubs, verifies real deliverable) ---
    import mission_exec
    import deadline_sync
    os.environ["OMEGA_DELIVERABLES"] = os.path.join(TMP, "deliverables")
    os.environ["OMEGA_MISSION_EXEC_OFFLINE"] = "1"
    built = mission_exec.build_mission("m_real_1", "Build real audited script", domain="code-systems", context="pack rails")
    ver_real = mission_exec.verify_mission("m_real_1", "Build real audited script")
    check("mission_exec builds + verifies real deliverable with sha256",
          ver_real["ok"] and len(ver_real["sha256"]) == 64 and built["deliverable_bytes"] >= 160,
          json.dumps(ver_real))
    stub_dir = os.path.join(os.environ["OMEGA_DELIVERABLES"], "m_fake_1")
    os.makedirs(stub_dir, exist_ok=True)
    with open(os.path.join(stub_dir, "DELIVERABLE.md"), "w") as f:
        f.write("build output for m_fake_1: fake goal " + ("x" * 200))
    with open(os.path.join(stub_dir, "manifest.json"), "w") as f:
        f.write("{}")
    ver_fake = mission_exec.verify_mission("m_fake_1", "fake goal")
    check("mission_exec rejects placeholder stub deliverable",
          not ver_fake["ok"] and any("placeholder" in e for e in ver_fake["errors"]),
          json.dumps(ver_fake))

    # --- F4 deadline_sync + OVERDUE rendering ---
    dl_md = os.path.join(TMP, "today_test.md")
    with open(dl_md, "w") as f:
        f.write("- `[OVERDUE]` **2020-01-01** (OVERDUE) — Test overdue tax filing\n- [ ] Confirm UK docs by Dec 15 2026\n")
    s1 = deadline_sync.sync_deadlines([dl_md])
    s2 = deadline_sync.sync_deadlines([dl_md])
    with open(os.environ["OMEGA_ACTION_QUEUE"], encoding="utf-8") as _aq_f:
        aq_txt = _aq_f.read()
    check("deadline_sync imports + deduplicates + marks OVERDUE",
          s1["added"] == 2 and s2["added"] == 0 and "OVERDUE" in aq_txt,
          json.dumps({"s1": s1, "s2": s2}))

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\nSUMMARY: {passed}/{len(RESULTS)} checks passed")
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
