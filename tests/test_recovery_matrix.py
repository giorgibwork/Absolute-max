"""Real subprocess SIGKILL 9-point crash-recovery matrix & single-scheduler tests (Goal 8)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXO = os.path.join(ROOT, "exocortex")
for _p in (EXO, ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import mission_queue  # noqa: E402
from omega_core import get_paths  # noqa: E402
from omega_core.mission import MissionKernel, StaleWorkerError  # noqa: E402

WORKER_SCRIPT = r"""
import hashlib, json, os, sys, time
sys.path.insert(0, sys.argv[1])
from omega_core import get_paths
from omega_core.mission import MissionKernel, StaleWorkerError

mode = sys.argv[2]
omega_home = sys.argv[3]
mission_id = sys.argv[4]
extra = json.loads(sys.argv[5]) if len(sys.argv) > 5 else {}
kernel = MissionKernel(get_paths(omega_home=omega_home))

def hang(tag):
    print(f"READY:{tag}", flush=True)
    while True:
        time.sleep(0.05)

if mode == "before_claim":
    hang("before_claim")

elif mode == "during_research":
    c = kernel.claim_mission(mission_id, "worker-a", lease_ttl_s=float(extra.get("ttl", 0.2)))
    assert c["claimed"], c
    print(json.dumps({"event": "claimed", **c}), flush=True)
    hang("during_research")

elif mode == "after_commit":
    c = kernel.claim_mission(mission_id, "worker-a", lease_ttl_s=5.0)
    assert c["claimed"], c
    st = kernel.commit_stage(
        mission_id, "research", f"{mission_id}:research",
        {"findings": ["primary-doc-1", "primary-doc-2"]},
        worker_id="worker-a", fencing_token=c["fencing_token"], attempt_id=c["attempt_id"],
    )
    assert st["committed"], st
    print(json.dumps({"event": "committed", "token": c["fencing_token"], "commit_id": st["commit_id"]}), flush=True)
    hang("after_commit")

elif mode == "during_generation":
    c = kernel.claim_mission(mission_id, "worker-a", lease_ttl_s=float(extra.get("ttl", 0.2)))
    assert c["claimed"], c
    print(json.dumps({"event": "claimed", **c}), flush=True)
    hang("during_generation")

elif mode == "after_edit":
    c = kernel.claim_mission(mission_id, "worker-a", lease_ttl_s=5.0)
    assert c["claimed"], c
    art = extra["artifact"]
    tmp = art + ".tmp"
    content = "VERIFIED_EDIT_PAYLOAD\n"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, art)
    sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
    st = kernel.commit_stage(
        mission_id, "edit", f"{mission_id}:edit",
        {"artifact": art, "sha256": sha},
        worker_id="worker-a", fencing_token=c["fencing_token"], attempt_id=c["attempt_id"],
    )
    assert st["committed"], st
    print(json.dumps({"event": "edited", "sha256": sha, "commit_id": st["commit_id"]}), flush=True)
    hang("after_edit")

elif mode == "during_approval":
    kernel.update_mission_state(mission_id, "WAITING_APPROVAL")
    apr = kernel.request_approval("EXTERNAL_SEND", "Send report", "payload-hash-1", mission_id=mission_id)
    print(json.dumps({"event": "approval_requested", **apr}), flush=True)
    hang("during_approval")

elif mode == "after_effect_before_receipt":
    c = kernel.claim_mission(mission_id, "worker-a", lease_ttl_s=float(extra.get("ttl", 0.2)))
    assert c["claimed"], c
    pre = kernel.begin_consequential_effect(
        mission_id, extra["idem_key"], "append_external_log",
        worker_id="worker-a", fencing_token=c["fencing_token"], attempt_id=c["attempt_id"],
        effect_ref=extra["effect_log"],
    )
    assert pre["execute"], pre
    with open(extra["effect_log"], "a", encoding="utf-8") as f:
        f.write(f"EFFECT:{extra['idem_key']}:{c['attempt_id']}\n")
        f.flush()
        os.fsync(f.fileno())
    print(json.dumps({"event": "effect_applied_no_receipt", **c}), flush=True)
    hang("after_effect_before_receipt")

elif mode == "reboot_check":
    rec = kernel.recover_expired_leases()
    chain = kernel.verify_event_chain()
    commits = kernel.list_stage_commits(mission_id)
    uncertain = kernel.list_uncertain_effects(mission_id)
    print(json.dumps({"recovered": rec, "chain": chain, "commits": len(commits), "uncertain": len(uncertain)}))

elif mode == "concurrent_claim":
    go_file = extra["go_file"]
    wid = extra["worker_id"]
    while not os.path.exists(go_file):
        time.sleep(0.005)
    c = kernel.claim_mission(mission_id, wid, lease_ttl_s=10.0)
    stale_blocked = False
    if not c["claimed"]:
        try:
            kernel.commit_stage(
                mission_id, "race_stage", f"{mission_id}:race:{wid}", {"by": wid},
                worker_id=wid, fencing_token=0,
            )
        except StaleWorkerError:
            stale_blocked = True
        print(json.dumps({"worker_id": wid, "claimed": False, "stale_blocked": stale_blocked}))
    else:
        st = kernel.commit_stage(
            mission_id, "race_stage", f"{mission_id}:race_shared", {"by": wid},
            worker_id=wid, fencing_token=c["fencing_token"], attempt_id=c["attempt_id"],
        )
        print(json.dumps({"worker_id": wid, "claimed": True, "token": c["fencing_token"], "committed": st.get("committed")}))
"""


class RecoveryMatrixTests(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.iso = tempfile.mkdtemp(prefix="omega-recovery-", dir=base)
        self.worker_py = os.path.join(self.iso, "worker.py")
        with open(self.worker_py, "w", encoding="utf-8") as f:
            f.write(WORKER_SCRIPT)
        self.paths = get_paths(omega_home=self.iso)
        self.kernel = MissionKernel(self.paths)
        self._saved_q = mission_queue.QUEUE
        self._saved_md = mission_queue.ACTION_MD

    def tearDown(self) -> None:
        mission_queue.QUEUE = self._saved_q
        mission_queue.ACTION_MD = self._saved_md
        shutil.rmtree(self.iso, ignore_errors=True)

    def _spawn_and_sigkill(self, mode: str, mission_id: str, extra: dict | None = None) -> list[str]:
        proc = subprocess.Popen(
            [sys.executable, self.worker_py, ROOT, mode, self.iso, mission_id, json.dumps(extra or {})],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        lines: list[str] = []
        assert proc.stdout is not None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            ln = proc.stdout.readline()
            if not ln:
                break
            lines.append(ln.strip())
            if ln.strip().startswith("READY:"):
                break
        if not any(ln.startswith("READY:") for ln in lines):
            os.kill(proc.pid, signal.SIGKILL) if proc.poll() is None else None
            err = proc.stderr.read() if proc.stderr else ""
            proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
            self.fail(f"worker failed to reach READY: {lines} stderr={err}")
        os.kill(proc.pid, signal.SIGKILL)
        rc = proc.wait(timeout=5.0)
        proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()
        self.assertEqual(rc, -signal.SIGKILL)
        return lines

    def _new_mission(self, objective: str) -> str:
        return self.kernel.compile_intent(objective)["mission_id"]

    # Point 1: SIGKILL before claim
    def test_01_sigkill_before_claim(self) -> None:
        mid = self._new_mission("Point 1 before claim")
        self._spawn_and_sigkill("before_claim", mid)
        m = self.kernel.get_mission(mid)
        self.assertEqual(m["lease_owner"], "")
        self.assertEqual(m["fencing_token"], 0)
        c = self.kernel.claim_mission(mid, "worker-fresh")
        self.assertTrue(c["claimed"])
        self.assertEqual(c["fencing_token"], 1)
        self.assertEqual(len(self.kernel.list_stage_commits(mid)), 0)

    # Point 2: SIGKILL during research
    def test_02_sigkill_during_research(self) -> None:
        mid = self._new_mission("Point 2 during research")
        lines = self._spawn_and_sigkill("during_research", mid, {"ttl": 0.15})
        old_tok = json.loads(lines[0])["fencing_token"]
        time.sleep(0.25)
        c2 = self.kernel.claim_mission(mid, "worker-b", lease_ttl_s=10.0)
        self.assertTrue(c2["claimed"])
        self.assertTrue(c2["reclaimed"])
        self.assertGreater(c2["fencing_token"], old_tok)
        with self.assertRaises(StaleWorkerError):
            self.kernel.commit_stage(mid, "research", f"{mid}:res", {"stale": True}, worker_id="worker-a", fencing_token=old_tok)
        st = self.kernel.commit_stage(mid, "research", f"{mid}:res", {"fresh": True}, worker_id="worker-b", fencing_token=c2["fencing_token"])
        self.assertTrue(st["committed"])
        self.assertEqual(len(self.kernel.list_stage_commits(mid)), 1)

    # Point 3: SIGKILL after commit
    def test_03_sigkill_after_commit(self) -> None:
        mid = self._new_mission("Point 3 after commit")
        self._spawn_and_sigkill("after_commit", mid)
        commits = self.kernel.list_stage_commits(mid)
        self.assertEqual(len(commits), 1)
        self.assertEqual(commits[0]["payload"]["findings"], ["primary-doc-1", "primary-doc-2"])
        replay = self.kernel.commit_stage(mid, "research", f"{mid}:research", {"findings": ["overwrite-attempt"]})
        self.assertTrue(replay["replayed"])
        self.assertFalse(replay["committed"])
        self.assertEqual(len(self.kernel.list_stage_commits(mid)), 1)
        self.assertEqual(self.kernel.list_stage_commits(mid)[0]["payload"]["findings"], ["primary-doc-1", "primary-doc-2"])

    # Point 4: SIGKILL during generation
    def test_04_sigkill_during_generation(self) -> None:
        mid = self._new_mission("Point 4 during generation")
        lines = self._spawn_and_sigkill("during_generation", mid, {"ttl": 0.15})
        old_tok = json.loads(lines[0])["fencing_token"]
        time.sleep(0.25)
        c2 = self.kernel.claim_mission(mid, "worker-gen-2", lease_ttl_s=10.0)
        self.assertTrue(c2["claimed"])
        with self.assertRaises(StaleWorkerError):
            self.kernel.heartbeat_lease(mid, "worker-a", old_tok)
        st = self.kernel.commit_stage(mid, "generation", f"{mid}:gen", {"output": "clean-gen"}, worker_id="worker-gen-2", fencing_token=c2["fencing_token"])
        self.assertTrue(st["committed"])
        self.assertEqual(len(self.kernel.list_stage_commits(mid)), 1)

    # Point 5: SIGKILL after edit
    def test_05_sigkill_after_edit(self) -> None:
        mid = self._new_mission("Point 5 after edit")
        artifact = os.path.join(self.iso, "edited_artifact.txt")
        lines = self._spawn_and_sigkill("after_edit", mid, {"artifact": artifact})
        sha_expected = json.loads(lines[0])["sha256"]
        self.assertTrue(os.path.isfile(artifact))
        with open(artifact, "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), sha_expected)
        replay = self.kernel.commit_stage(mid, "edit", f"{mid}:edit", {"artifact": artifact, "sha256": "wrong"})
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["payload"]["sha256"], sha_expected)
        self.assertEqual(len(self.kernel.list_stage_commits(mid)), 1)

    # Point 6: SIGKILL during approval
    def test_06_sigkill_during_approval(self) -> None:
        mid = self._new_mission("Point 6 during approval")
        lines = self._spawn_and_sigkill("during_approval", mid)
        aid = json.loads(lines[0])["approval_id"]
        m = self.kernel.get_mission(mid)
        self.assertEqual(m["state"], "WAITING_APPROVAL")
        pending = self.kernel.list_approvals("PENDING")
        self.assertTrue(any(a["approval_id"] == aid for a in pending))
        resolved = self.kernel.resolve_approval(aid, "APPROVED", "operator verified")
        self.assertEqual(resolved["status"], "APPROVED")

    # Point 7: SIGKILL after effect / before receipt (NO blind retry!)
    def test_07_sigkill_after_effect_before_receipt(self) -> None:
        mid = self._new_mission("Point 7 after effect before receipt")
        effect_log = os.path.join(self.iso, "external_effect.log")
        idem = f"{mid}:send-once"
        lines = self._spawn_and_sigkill("after_effect_before_receipt", mid, {"ttl": 0.15, "idem_key": idem, "effect_log": effect_log})
        old_tok = json.loads(lines[0])["fencing_token"]
        time.sleep(0.25)

        rec = self.kernel.recover_expired_leases()
        self.assertIn(mid, rec["expired_missions"])
        self.assertEqual(len(self.kernel.list_uncertain_effects(mid)), 1)

        c2 = self.kernel.claim_mission(mid, "worker-reconciler", lease_ttl_s=10.0)
        self.assertTrue(c2["claimed"])
        self.assertGreater(c2["fencing_token"], old_tok)

        # Must REFUSE blind retry when uncertain effect exists
        called = [0]

        def side_effect() -> dict:
            called[0] += 1
            with open(effect_log, "a", encoding="utf-8") as f:
                f.write("DUPLICATE\n")
            return {"sent": True}

        res = self.kernel.execute_idempotent(
            mid, "", idem, "append_external_log", side_effect,
            worker_id="worker-reconciler", fencing_token=c2["fencing_token"],
        )
        self.assertFalse(res["executed"])
        self.assertTrue(res["requires_reconciliation"])
        self.assertEqual(called[0], 0)
        with open(effect_log, encoding="utf-8") as f:
            self.assertEqual(len(f.readlines()), 1, "zero duplicate external effects")

        # Explicit reconciliation after inspecting target boundary
        reconciled = self.kernel.reconcile_effect(mid, idem, observed_applied=True, note="verified 1 line in effect_log")
        self.assertEqual(reconciled["phase"], "RECONCILED_APPLIED")
        self.assertEqual(len(self.kernel.list_uncertain_effects(mid)), 0)

    # Point 8: Simulated reboot (brand-new process, zero volatile RAM)
    def test_08_simulated_reboot_fresh_process(self) -> None:
        mid = self._new_mission("Point 8 reboot")
        self._spawn_and_sigkill("after_commit", mid)
        idem = f"{mid}:eff"
        self.kernel.begin_consequential_effect(mid, idem, "external_op")
        proc = subprocess.run(
            [sys.executable, self.worker_py, ROOT, "reboot_check", self.iso, mid, "{}"],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout.strip())
        self.assertTrue(report["chain"]["ok"], report)
        self.assertEqual(report["commits"], 1)
        self.assertEqual(report["uncertain"], 1)

    # Point 9: Concurrent resumes (3 processes racing on the same mission)
    def test_09_concurrent_resumes_single_winner_and_stale_rejected(self) -> None:
        mid = self._new_mission("Point 9 concurrent race")
        go_file = os.path.join(self.iso, "go.flag")
        procs = []
        for idx in range(3):
            p = subprocess.Popen(
                [
                    sys.executable, self.worker_py, ROOT, "concurrent_claim", self.iso, mid,
                    json.dumps({"go_file": go_file, "worker_id": f"racer-{idx}"}),
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            procs.append(p)
        time.sleep(0.15)
        with open(go_file, "w", encoding="utf-8") as f:
            f.write("GO\n")
        outcomes = []
        for p in procs:
            out, err = p.communicate(timeout=15)
            self.assertEqual(p.returncode, 0, err)
            outcomes.append(json.loads(out.strip()))
        winners = [o for o in outcomes if o["claimed"]]
        losers = [o for o in outcomes if not o["claimed"]]
        self.assertEqual(len(winners), 1, outcomes)
        self.assertEqual(len(losers), 2, outcomes)
        self.assertTrue(all(o["stale_blocked"] for o in losers), losers)
        self.assertEqual(len(self.kernel.list_stage_commits(mid)), 1)

    # Single-scheduler projection contract check
    def test_single_scheduler_projection_backed_by_missions_db(self) -> None:
        qdir = os.path.join(self.iso, "q")
        os.makedirs(qdir, exist_ok=True)
        mission_queue.QUEUE = os.path.join(qdir, "missions.json")
        mission_queue.ACTION_MD = os.path.join(qdir, "ACTION_QUEUE.md")
        self.assertTrue(mission_queue.IS_PROJECTION)
        m = mission_queue.add("single scheduler task", tier=0, domain="code")
        db_path = mission_queue.queue_db_path()
        self.assertTrue(os.path.isfile(db_path))
        # Corrupt the JSON projection AFTER commit: canonical DB still serves truth!
        with open(mission_queue.QUEUE, "w", encoding="utf-8") as f:
            f.write("{corrupt projection!")
        loaded = mission_queue._load()
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["id"], m["id"])
        # sync_projection repairs JSON projection from canonical DB
        mission_queue.sync_projection()
        with open(mission_queue.QUEUE, encoding="utf-8") as f:
            proj = json.load(f)
        self.assertEqual(proj[0]["id"], m["id"])
        # claim_next claims canonically with fencing token
        claimed = mission_queue.claim_next("worker-1", tier_max=0)
        self.assertIsNotNone(claimed)
        assert claimed is not None
        self.assertEqual(claimed["fencing_token"], 1)
        self.assertIsNone(mission_queue.claim_next("worker-2", tier_max=0))

    # Event-chain tamper check (fail-closed)
    def test_event_chain_detects_tampering(self) -> None:
        mid = self._new_mission("Tamper test")
        self.kernel.commit_stage(mid, "s1", f"{mid}:s1", {"v": 1})
        self.assertTrue(self.kernel.verify_event_chain()["ok"])
        conn = sqlite3.connect(self.paths.missions_db)
        conn.execute("UPDATE mission_events SET payload_json = '{\"tampered\":true}' WHERE seq = 1")
        conn.commit()
        conn.close()
        self.assertFalse(self.kernel.verify_event_chain()["ok"])


if __name__ == "__main__":
    unittest.main()
