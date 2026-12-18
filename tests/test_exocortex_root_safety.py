"""Root-cause Exocortex I/O safety replay tests (unmocked except FUSE flock faults).

Every exploit/crash from the Pass-2 audit is replayed here against a
fresh isolated root under $TMPDIR: camelCase secret redaction,
slug/deal_id traversal, corrupt JSON in orchestrator/mission_queue/
memory_door, the URL_AUDIT blocked-host bypass, a broken mind_mirror
loader, malformed timestamps, and ENOSYS flock fallback in both
_io_safety.fuse_safe_lock and omega_core.locked_file_op.
Run: python3 -m unittest tests.test_exocortex_root_safety -v
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_EXO = os.path.join(_ROOT, "exocortex")
for _p in (_EXO, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _io_safety  # noqa: E402
import deal_sniper  # noqa: E402
import memory_door  # noqa: E402
import mission_queue  # noqa: E402
import netcap_ripper  # noqa: E402
import omega_core  # noqa: E402
import orchestrator  # noqa: E402
import vscreen_missions  # noqa: E402

LONG_MONEY_TEXT = "Need a python scraper for product listings, budget $600, urgent please help me soon"


class ExocortexRootSafetyTests(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.iso = tempfile.mkdtemp(prefix="exocortex-safety-", dir=base)
        self.shared = os.path.join(self.iso, "shared")
        os.makedirs(os.path.join(self.iso, "queue"), exist_ok=True)
        os.makedirs(self.shared, exist_ok=True)
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("OMEGA_SHARED_ROOT", "OMEGA_QUEUE", "OMEGA_EXOCORTEX_CONFIG",
                      "OMEGA_CHECKPOINT", "OMEGA_STORES", "OMEGA_NOTES_DB",
                      "OMEGA_ACTION_QUEUE", "OMEGA_LEDGER")
        }
        os.environ["OMEGA_SHARED_ROOT"] = self.shared
        os.environ["OMEGA_QUEUE"] = os.path.join(self.iso, "queue", "missions.json")
        os.environ["OMEGA_LEDGER"] = os.path.join(self.iso, "ledger", "claims.jsonl")
        self._saved_attrs = []
        self._patch_attr(mission_queue, "QUEUE", os.path.join(self.iso, "queue", "missions.json"))
        self._patch_attr(mission_queue, "ACTION_MD", os.path.join(self.iso, "ACTION_QUEUE.md"))
        self._patch_attr(orchestrator, "CONFIG", os.path.join(self.iso, "exocortex.json"))
        self._patch_attr(orchestrator, "CHECKPOINT", os.path.join(self.iso, "queue", "checkpoints.json"))
        self._patch_attr(memory_door, "STORES", os.path.join(self.iso, "stores.json"))
        self._patch_attr(memory_door, "NOTES_DB", os.path.join(self.iso, "notes.db"))

    def tearDown(self):
        for module, name, old in reversed(self._saved_attrs):
            setattr(module, name, old)
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.iso, ignore_errors=True)

    def _patch_attr(self, module, name, value):
        self._saved_attrs.append((module, name, getattr(module, name)))
        setattr(module, name, value)

    def write_text(self, path, text):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def listings_flow(self):
        items = [{"id": i, "title": f"Listing {i}"} for i in range(30)]
        return [{
            "method": "GET", "url": "https://api.example.com/v1/listings?page=1", "status": 200,
            "content_type": "application/json",
            "request_headers": {"Authorization": "Bearer RAWSECRETTOKEN123",
                                "accessToken": "RAWCAMELHEADER999", "X-Owner": "tester"},
            "response_body": json.dumps({"items": items, "accessToken": "RAWCAMELBODY888", "next": None}),
        }]

    def write_flows(self, flows=None):
        path = os.path.join(self.iso, "flows.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(flows if flows is not None else self.listings_flow(), f)
        return path

    # --- _io_safety primitives -------------------------------------------------

    def test_safe_json_load_corrupt_wrong_type_and_copy(self):
        corrupt = self.write_text(os.path.join(self.iso, "corrupt.json"), "{not json at all")
        wrong = self.write_text(os.path.join(self.iso, "wrong.json"), '{"a": 1}')
        default = []
        self.assertEqual(_io_safety.safe_json_load(corrupt, default, list), [])
        got = _io_safety.safe_json_load(wrong, default, list)
        self.assertEqual(got, [])
        got.append("mutated")
        self.assertEqual(default, [], "safe_json_load must return a copy of default")
        self.assertEqual(_io_safety.safe_json_load(os.path.join(self.iso, "missing.json"), {"x": 1}, dict), {"x": 1})

    def test_atomic_saves_roundtrip_no_tmp_leak(self):
        target = os.path.join(self.iso, "sub", "data.json")
        _io_safety.atomic_json_save(target, {"b": 1, "a": [1, 2]})
        with open(target, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"b": 1, "a": [1, 2]})
        text_target = os.path.join(self.iso, "sub", "note.txt")
        _io_safety.atomic_text_save(text_target, "hello")
        with open(text_target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "hello")
        leftovers = [n for n in os.listdir(os.path.dirname(target)) if n.startswith(".tmp-")]
        self.assertEqual(leftovers, [])

    def test_safe_slug_and_child_path_traversal(self):
        self.assertEqual(_io_safety.safe_slug(".."), "item")
        self.assertEqual(_io_safety.safe_slug("../escape"), "escape")
        self.assertEqual(_io_safety.safe_slug(""), "item")
        self.assertEqual(_io_safety.safe_slug("good-slug_1.txt"), "good-slug_1.txt")
        base = os.path.join(self.iso, "base")
        os.makedirs(base, exist_ok=True)
        self.assertEqual(_io_safety.safe_child_path(base, "ok.txt"), os.path.join(os.path.realpath(base), "ok.txt"))
        with self.assertRaises(ValueError):
            _io_safety.safe_child_path(base, "..", "escape")
        with self.assertRaises(ValueError):
            _io_safety.safe_child_path(base, "/etc/passwd")

    # --- netcap_ripper ---------------------------------------------------------

    def test_camelcase_redaction_body_and_headers(self):
        redacted, _env = netcap_ripper.redact_headers(
            {"accessToken": "RAWCAMELTOKEN1", "ApiKey": "RAWAPIKEY2", "X-Owner": "me"})
        self.assertEqual(redacted["accessToken"], "${ACCESSTOKEN}")
        self.assertEqual(redacted["ApiKey"], "${APIKEY}")
        self.assertEqual(redacted["X-Owner"], "me")
        body = netcap_ripper.redact_body(
            {"accessToken": "RAWBODYTOKEN3", "refresh_token": "RAWREFRESH4",
             "nested": {"apiKey": "RAWNESTED5", "keep": "visible"}})
        self.assertEqual(body["accessToken"], "${ACCESSTOKEN}")
        self.assertEqual(body["refresh_token"], "${REFRESH_TOKEN}")
        self.assertEqual(body["nested"]["apiKey"], "${APIKEY}")
        self.assertEqual(body["nested"]["keep"], "visible")
        flows = [{
            "method": "POST", "url": "https://api.example.com/graphql", "status": 200,
            "content_type": "application/json",
            "request_headers": {"accessToken": "RAWHEADFLOW6"},
            "request_body": json.dumps({"operationName": "Search",
                                        "variables": {"accessToken": "RAWVARFLOW7", "keep": "v"}}),
            "response_body": json.dumps({"data": {"edges": [{"id": 1}, {"id": 2}]}}),
        }]
        candidates = netcap_ripper.analyze_flows(flows)
        blob = json.dumps(candidates)
        for raw in ("RAWCAMELTOKEN1", "RAWBODYTOKEN3", "RAWHEADFLOW6", "RAWVARFLOW7"):
            self.assertNotIn(raw, blob)

    def test_generate_artifacts_slug_traversal_contained_and_no_secret_leak(self):
        result = netcap_ripper.generate_artifacts(self.write_flows(), slug="..")
        self.assertTrue(result["ok"], result)
        self.assertNotEqual(result["slug"], "..")
        real_base = os.path.realpath(netcap_ripper.ripper_dir())
        self.assertTrue(os.path.realpath(result["dir"]).startswith(real_base + os.sep))
        self.assertFalse(os.path.exists(os.path.join(self.shared, "scraper.py")),
                         "slug='..' escaped ripper_dir into the shared root")
        with open(result["scraper_path"], encoding="utf-8") as f:
            generated = f.read()
        with open(os.path.join(result["actor_dir"], "main.py"), encoding="utf-8") as f:
            generated += f.read()
        for raw in ("RAWSECRETTOKEN123", "RAWCAMELHEADER999", "RAWCAMELBODY888"):
            self.assertNotIn(raw, generated)

    # --- orchestrator / mission_queue / memory_door corrupt JSON ---------------

    def test_orchestrator_corrupt_config_checkpoint_and_placeholder(self):
        self.write_text(orchestrator.CONFIG, "{corrupt config")
        cfg = orchestrator.load_config()
        self.assertEqual(cfg["verify_cmd"], "true")
        self.assertEqual(cfg["decree_cmd"], "true")
        self.write_text(orchestrator.CHECKPOINT, "{corrupt checkpoint")
        orchestrator._checkpoint("m1", "building", {"attempt": 1})
        with open(orchestrator.CHECKPOINT, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["m1"]["state"], "building")
        mission = mission_queue.add("placeholder verify must escalate", tier=0)
        os.remove(orchestrator.CONFIG)
        result = orchestrator.process(mission, orchestrator.load_config(), log=lambda *_a: None)
        self.assertEqual(result, "escalated")
        self.assertEqual(mission_queue._load()[0]["status"], "escalated")

    def test_orchestrator_negative_timeout_clamped(self):
        ok, _tail = orchestrator._run_step("true", {"goal": "g", "id": "m-neg"}, timeout=-5)
        self.assertTrue(ok)

    def test_mission_queue_corrupt_json_recovers(self):
        self.write_text(mission_queue.QUEUE, "[{broken missions")
        self.assertEqual(mission_queue._load(), [])
        mission = mission_queue.add("tier one needs a card", tier=1)
        self.assertEqual(mission_queue._load()[0]["id"], mission["id"])
        self.assertTrue(os.path.exists(mission_queue.ACTION_MD))
        with open(mission_queue.ACTION_MD, encoding="utf-8") as f:
            self.assertIn("ACTION QUEUE", f.read())

    def test_memory_door_corrupt_stores_and_missing_path_guard(self):
        self.write_text(memory_door.STORES, "{corrupt stores")
        self.assertEqual(memory_door.load_stores(), {"dbs": [], "dirs": []})
        self.assertIsInstance(memory_door.search("anything at all"), list)
        self.write_text(memory_door.STORES, json.dumps(
            {"dbs": [{}, {"path": "/nonexistent/none.db"}], "dirs": [{}, {"path": 123}]}))
        self.assertIsInstance(memory_door.search("anything at all"), list)
        self.assertIn("dbs", memory_door.doctor())

    def test_memory_door_export_bundle_package_and_script_modes(self):
        env = {**os.environ,
               "OMEGA_SHARED_ROOT": self.shared,
               "OMEGA_QUEUE": os.path.join(self.iso, "queue", "missions.json"),
               "OMEGA_LEDGER": os.path.join(self.iso, "ledger", "claims.jsonl"),
               "OMEGA_STORES": os.path.join(self.iso, "stores.json"),
               "OMEGA_NOTES_DB": os.path.join(self.iso, "notes.db")}
        out_pkg = os.path.join(self.iso, "export_pkg.md")
        code = ("from exocortex.memory_door import export_bundle; "
                "import json,sys; print(json.dumps(export_bundle(sys.argv[1])))")
        proc = subprocess.run([sys.executable, "-c", code, out_pkg],
                              cwd=_ROOT, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr[-1000:])
        self.assertTrue(json.loads(proc.stdout.strip().splitlines()[-1])["ok"])
        out_script = os.path.join(self.iso, "export_script.md")
        proc2 = subprocess.run([sys.executable, os.path.join(_EXO, "memory_door.py"), "export", out_script],
                               cwd=self.iso, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc2.returncode, 0, proc2.stderr[-1000:])
        for out in (out_pkg, out_script):
            with open(out, encoding="utf-8") as f:
                text = f.read()
            for heading in ("## Missions", "## Claims", "## Notes"):
                self.assertIn(heading, text)

    # --- vscreen_missions --------------------------------------------------------

    def test_url_audit_blocked_goal_url_always_scanned(self):
        with self.assertRaises(ValueError):
            vscreen_missions.enqueue_job("URL_AUDIT", "https://example.com",
                                         "audit https://tbcbank.ge/accounts please")
        with self.assertRaises(ValueError):
            vscreen_missions.enqueue_job("URL_AUDIT", "com.android.chrome",
                                         "audit https://tbcbank.ge/accounts please")
        job = vscreen_missions.enqueue_job("URL_AUDIT", "https://example.com",
                                           "audit https://example.com/report please")
        self.assertEqual(job["status"], "queued")

    def test_broken_mind_mirror_loader_still_persists_completed(self):
        job = vscreen_missions.enqueue_job("FEED_SCOUT", "manual", "scout public listings today")
        items = [{"text": "a sufficiently long public listing text for forwarding"}]
        with mock.patch.object(_io_safety, "load_sibling_safe", side_effect=RuntimeError("loader boom")):
            self.assertIsNone(vscreen_missions._load_mind_mirror())
        with mock.patch.object(vscreen_missions, "_load_mind_mirror", side_effect=RuntimeError("loader boom")):
            result = vscreen_missions.complete_job(job["id"], items, "done")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "completed")
        stored = {j["id"]: j for j in vscreen_missions.list_jobs()}
        self.assertEqual(stored[job["id"]]["status"], "completed")

    # --- deal_sniper -------------------------------------------------------------

    def test_deal_id_traversal_contained(self):
        result = deal_sniper.build_proof("../escape", custom_title="Landing page demo",
                                         custom_body="landing page website budget $300", offline=True)
        self.assertTrue(result["ok"], result)
        demos_real = os.path.realpath(deal_sniper.demos_dir())
        self.assertTrue(os.path.realpath(result["demo_dir"]).startswith(demos_real + os.sep))
        self.assertTrue(os.path.exists(os.path.join(result["demo_dir"], "index.html")))
        escape_candidate = os.path.join(os.path.dirname(deal_sniper.demos_dir()), "escape", "index.html")
        self.assertFalse(os.path.exists(escape_candidate),
                         "deal_id='../escape' wrote outside demos_dir")

    def test_malformed_ts_and_jsonl_guarded(self):
        mind_dir = os.path.join(self.shared, "mind")
        os.makedirs(mind_dir, exist_ok=True)
        events = os.path.join(mind_dir, "events.jsonl")
        lines = [
            json.dumps({"text": LONG_MONEY_TEXT, "source": "manual", "ts": "not-a-number", "url": ""}),
            "{this line is corrupt json",
            json.dumps({"text": LONG_MONEY_TEXT, "source": "manual", "ts": 123.5, "url": ""}),
        ]
        self.write_text(events, "\n".join(lines))
        before = time.time()
        candidates = deal_sniper._mind_candidates()
        after = time.time()
        self.assertTrue(candidates, "malformed-ts money event must survive as a candidate")
        for cand in candidates:
            self.assertIsInstance(cand["created_ts"], float)
        self.assertTrue(any(before <= c["created_ts"] <= after for c in candidates),
                        "malformed ts must fall back to now")
        self.assertEqual(deal_sniper._read_jsonl(mind_dir), [])

    # --- FUSE flock fallback ------------------------------------------------------

    def test_fuse_enosys_fallback_io_safety(self):
        lock_path = os.path.join(self.iso, "locks", "test.lock")
        mirror = _io_safety.fuse_mirror_path(lock_path)
        if os.path.exists(mirror):
            os.remove(mirror)
        calls = []

        def fn():
            calls.append(1)
            return 42

        fuse_err = OSError(errno.ENOSYS, "mocked FUSE flock")
        with mock.patch("fcntl.flock", side_effect=fuse_err):
            self.assertEqual(_io_safety.fuse_safe_lock(lock_path, fn), 42)
        self.assertEqual(calls, [1])
        self.assertTrue(os.path.exists(mirror), "ENOSYS must mirror the lock under tempfile/omega_locks")
        self.assertEqual(_io_safety.fuse_safe_lock(lock_path, lambda: "real"), "real")

        def nested():
            return _io_safety.fuse_safe_lock(lock_path, lambda: 7)

        self.assertEqual(_io_safety.fuse_safe_lock(lock_path, nested), 7)

    def test_fuse_enosys_fallback_omega_core(self):
        lock_path = os.path.join(self.iso, "locks", "omega.lock")
        digest = hashlib.sha256(os.path.abspath(lock_path).encode("utf-8")).hexdigest()[:16]
        mirror = os.path.join(tempfile.gettempdir(), "omega_locks", f"{digest}.lock")
        if os.path.exists(mirror):
            os.remove(mirror)
        calls = []

        def fn():
            calls.append(1)
            return "done"

        fuse_err = OSError(errno.ENOSYS, "mocked FUSE flock")
        with mock.patch("fcntl.flock", side_effect=fuse_err):
            self.assertEqual(omega_core.locked_file_op(lock_path, fn), "done")
        self.assertEqual(calls, [1])
        self.assertTrue(os.path.exists(mirror), "ENOSYS must mirror the lock under tempfile/omega_locks")
        self.assertEqual(omega_core.locked_file_op(lock_path, lambda: "real"), "real")


    def test_corrupt_routing_packs_mutation_runner_and_obsidian_status(self):
        import mutation_runner
        import packs
        import routing
        from omega_core.obsidian import ObsidianSync

        bad_cfg = os.path.join(self.iso, "bad_routing.json")
        bad_spend = os.path.join(self.iso, "bad_spend.json")
        bad_packs = os.path.join(self.iso, "bad_packs.json")
        bad_mut = os.path.join(self.iso, "mutations.json")
        for fp in (bad_cfg, bad_spend, bad_packs, bad_mut):
            self.write_text(fp, "{corrupt json")

        with mock.patch.object(routing, "CONFIG", bad_cfg), mock.patch.object(routing, "SPEND", bad_spend):
            picked = routing.pick("gather")
            self.assertTrue(picked["ok"], picked)
            rep = routing.report()
            self.assertIn("caps", rep)

        with mock.patch.object(packs, "PACKS_FILE", bad_packs):
            matched = packs.match("random request")
            self.assertEqual(matched["name"], "general")

        loaded_muts = mutation_runner._load_mutations(self.iso)
        self.assertTrue(loaded_muts)

        import dataclasses

        fake_repo = os.path.join(self.iso, "fake_repo")
        os.makedirs(os.path.join(fake_repo, "ledger"), exist_ok=True)
        self.write_text(os.path.join(fake_repo, "ledger", "status.json"), "{corrupt status")
        fake_vault = os.path.join(self.iso, "fake_vault")
        paths = dataclasses.replace(omega_core.get_paths(), repo_root=fake_repo, state_dir=os.path.join(self.iso, "state"))
        obs = ObsidianSync(vault_dir=fake_vault, paths=paths)
        res = obs.sync_all(include_corpus_highlights=False)
        self.assertTrue(res.get("ok", True))


if __name__ == "__main__":
    unittest.main()
