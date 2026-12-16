"""Wave 1-3 singularity tests: real, unmocked, isolated via OMEGA_SHARED_ROOT.

Every test gets a fresh shared root under $TMPDIR (never the system temp
root literal) and zero network dependence: scouts/sweeps run offline and
self_evolve is exercised against real local git repository fixtures.
Run: python3 -m unittest tests/test_singularity_waves.py -v
"""
from __future__ import annotations

import inspect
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
if _EXO not in sys.path:
    sys.path.insert(0, _EXO)

import deal_sniper  # noqa: E402
import mind_mirror  # noqa: E402
import netcap_ripper  # noqa: E402
import self_evolve  # noqa: E402
import singularity_hub  # noqa: E402
import vscreen_missions  # noqa: E402

LONG_REPO_TEXT = "Checking https://github.com/psf/requests release notes and python automation patterns today"
LONG_MONEY_TEXT = "Need a python scraper for product listings, budget $600, urgent please help me soon"


def _cli(module: str, *args: str) -> dict:
    proc = subprocess.run(
        [sys.executable, os.path.join(_EXO, module), *args],
        capture_output=True, text=True, timeout=60,
    )
    if proc.returncode != 0:
        raise AssertionError(f"CLI {module} {args} exited {proc.returncode}: {proc.stderr[-1000:]}")
    return json.loads(proc.stdout)


class IsolatedSingularityTest(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("TMPDIR") or os.path.expanduser("~")
        self.iso = tempfile.mkdtemp(prefix="singularity-test-", dir=base)
        self.shared = os.path.join(self.iso, "shared")
        self.tmpdir = os.path.join(self.iso, "tmpdir")
        os.makedirs(self.tmpdir, exist_ok=True)
        os.makedirs(os.path.join(self.iso, "queue"), exist_ok=True)
        self._saved_env = {k: os.environ.get(k) for k in ("OMEGA_SHARED_ROOT", "OMEGA_QUEUE", "TMPDIR")}
        os.environ["OMEGA_SHARED_ROOT"] = self.shared
        os.environ["OMEGA_QUEUE"] = os.path.join(self.iso, "queue", "missions.json")
        os.environ["TMPDIR"] = self.tmpdir

    def tearDown(self):
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.iso, ignore_errors=True)

    def read_jsonl(self, *parts) -> list:
        path = os.path.join(self.shared, *parts)
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def make_git_repo(self, name: str, files: dict) -> str:
        repo = os.path.join(self.iso, "repos", name)
        os.makedirs(repo, exist_ok=True)
        for rel, content in files.items():
            path = os.path.join(repo, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
        for cmd in (
            ["git", "init", "-q"],
            ["git", "add", "."],
            ["git", "-c", "user.name=Omega Test", "-c", "user.email=omega-test@example.invalid", "commit", "-qm", "fixture"],
        ):
            proc = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, f"{cmd} failed: {proc.stderr[-500:]}")
        return repo

    def good_repo(self, name: str = "goodrepo") -> str:
        return self.make_git_repo(name, {
            "goodmod.py": '"""Tiny fixture module."""\n\n\ndef add(a, b):\n    return a + b\n',
            "test_goodmod.py": (
                "import unittest\n\nfrom goodmod import add\n\n\n"
                "class AddTests(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(add(2, 3), 5)\n"
                "    def test_add_negative(self):\n"
                "        self.assertEqual(add(-1, 1), 0)\n"
            ),
        })

    def broken_repo(self, name: str = "brokenrepo") -> str:
        return self.make_git_repo(name, {
            "badmod.py": "def broken(:\n    return 1\n",
            "test_badmod.py": "import unittest\n\nfrom badmod import broken\n\n\nclass BadTests(unittest.TestCase):\n    def test_it(self):\n        self.assertTrue(callable(broken))\n",
        })

    def netcap_flows(self) -> list:
        items = [{"id": i, "title": f"Listing {i}", "price": 100 + i} for i in range(30)]
        return [
            {"method": "GET", "url": "https://api.example.com/static/banner.png", "status": 200,
             "content_type": "image/png", "response_body": "binary"},
            {"method": "GET", "url": "https://www.google-analytics.com/collect?v=1", "status": 200,
             "content_type": "text/plain", "response_body": "ok"},
            {"method": "GET", "url": "https://api.example.com/v1/missing", "status": 404,
             "content_type": "application/json", "response_body": "{}"},
            {"method": "GET", "url": "https://api.example.com/home", "status": 200,
             "content_type": "text/html", "response_body": "<html>hi</html>"},
            {"method": "GET", "url": "https://api.example.com/v1/listings?page=1", "status": 200,
             "content_type": "application/json", "app": "com.example.shop",
             "request_headers": {
                 "Authorization": "Bearer RAWTOPSECRETTOKEN123",
                 "Cookie": "session=RAWCOOKIESECRET999",
                 "X-Api-Key": "RAWAPIKEYSECRET456",
                 "X-Owner": "tester",
             },
             "response_body": json.dumps({"items": items, "next": None, "total": 30})},
            {"method": "POST", "url": "https://api.example.com/graphql", "status": 200,
             "content_type": "application/json",
             "response_body": json.dumps({"data": {"items": [{"id": 1}, {"id": 2}]}})},
        ]

    def write_flows(self) -> str:
        path = os.path.join(self.iso, "flows.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.netcap_flows(), f)
        return path


class MindMirrorTests(IsolatedSingularityTest):
    def test_ingest_accepts_allowlisted_scroll_and_extracts_repo(self):
        result = mind_mirror.ingest_event("scroll", "com.android.chrome", LONG_REPO_TEXT, dwell_ms=8000)
        self.assertTrue(result["accepted"], result)
        self.assertEqual(result["event"]["signal"], "REPO")
        self.assertIn("psf/requests", result["event"]["github_repos"])
        self.assertEqual(len(self.read_jsonl("mind", "events.jsonl")), 1)

    def test_unknown_scroll_package_rejected_by_allowlist(self):
        result = mind_mirror.ingest_event("scroll", "com.example.unknownthing", LONG_REPO_TEXT, dwell_ms=8000)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["reason"], "package_not_allowlisted")

    def test_banking_dm_and_password_manager_packages_blocked(self):
        for pkg in ("com.whatsapp.android", "org.telegram.messenger", "com.tbcbank.android",
                    "com.binance.dev", "com.bitwarden.authenticator"):
            with self.subTest(pkg=pkg):
                result = mind_mirror.ingest_event("scroll", pkg, LONG_REPO_TEXT, dwell_ms=8000)
                self.assertFalse(result["accepted"])
                self.assertIn("blocked", result["reason"])

    def test_password_field_rejected(self):
        result = mind_mirror.ingest_event("manual", "manual", "some quite long copied text here", is_password=True)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["reason"], "password_field")

    def test_sensitive_text_blocks_secrets(self):
        cases = {
            "otp_short": "Your code is 482913 now thanks",
            "otp_mentioned": "Please enter the OTP 739201 for this longer verification step right away",
            "api_key_sk": "here is my rotated key " + "sk-" + "9f8e7d6c5b4a3210 for the dashboard service please",
            "github_token": "token " + "ghp_" + "1234567890abcdefghij leaked into a public pastebin post today",
            "bearer": "header Bearer abcdefghijklmnopqrstuvwx1234567890 was copied from devtools today",
            "iban": "send it to DE89370400440532013000 when you get a chance please thanks",
            "card": "the card 4111 1111 1111 1111 was typed into the wrong form field yesterday",
            "password_assign": "config line password=hunter2secret was pasted into the chat window",
            "private_key": "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA7 example material here",
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                blocked, reason = mind_mirror.is_sensitive_text(text)
                self.assertTrue(blocked, f"{name} should be sensitive")
                self.assertTrue(reason)
        clean, _ = mind_mirror.is_sensitive_text("a perfectly ordinary public post about python automation tools")
        self.assertFalse(clean)

    def test_dwell_too_short_rejected(self):
        result = mind_mirror.ingest_event("scroll", "com.android.chrome", LONG_REPO_TEXT, dwell_ms=3000)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["reason"], "dwell_too_short")

    def test_x_instant_capture_accepted_at_short_dwell(self):
        # X captures instantly on-device (350ms settle, user choice 2026-12-15): short dwell must pass for X only.
        result = mind_mirror.ingest_event("scroll", "com.twitter.android", LONG_REPO_TEXT, dwell_ms=350)
        self.assertTrue(result["accepted"], result)
        self.assertEqual(result["event"]["dwell_ms"], 350)

    def test_dwell_over_45s_clamped_not_rejected(self):
        result = mind_mirror.ingest_event("scroll", "com.android.chrome", LONG_REPO_TEXT, dwell_ms=60000)
        self.assertTrue(result["accepted"], result)
        self.assertEqual(result["event"]["dwell_ms"], 45000)

    def test_short_text_rejected(self):
        result = mind_mirror.ingest_event("manual", "manual", "too short")
        self.assertFalse(result["accepted"])

    def test_deduplication_of_recent_events(self):
        first = mind_mirror.ingest_event("manual", "manual", "unique automation idea about lead lists and python bots")
        second = mind_mirror.ingest_event("manual", "manual", "Unique Automation Idea About Lead Lists And Python Bots")
        self.assertTrue(first["accepted"])
        self.assertFalse(second["accepted"])
        self.assertEqual(second["reason"], "duplicate")

    def test_distill_limit_sections_and_time_decay_ranking(self):
        mind_mirror.ingest_event("manual", "manual",
                                 "ancientkeyword deep dive into vintage mainframe automation history and lore", dwell_ms=45000)
        mind_mirror.ingest_event("manual", "manual",
                                 "freshkeyword python automation scraper guide for lead lists and apis", dwell_ms=4000)
        path = os.path.join(self.shared, "mind", "events.jsonl")
        with open(path, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
        rows[0]["ts"] = time.time() - 720 * 3600  # 30 days old: decay must bury the high dwell
        rows[0]["created_ts"] = rows[0]["ts"]
        with open(path, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row) + "\n")
        result = mind_mirror.distill()
        self.assertLessEqual(result["mind_model_chars"], 1400)
        with open(os.path.join(self.shared, "mind", "MIND_MODEL.md"), encoding="utf-8") as f:
            model = f.read()
        self.assertLessEqual(len(model), 1400)
        for section in ("Top Focus", "Repos/Tools Spotted", "Recent High-Dwell Signals", "Auto-Scout Ready"):
            self.assertIn(section, model)
        self.assertIn("freshkeyword", result["taste_graph"]["recent_high_signal"][0]["text"])
        self.assertTrue(os.path.exists(os.path.join(self.shared, "mind", "taste_graph.json")))

    def test_github_and_arxiv_extraction(self):
        text = "Reading https://arxiv.org/abs/2401.01234 beside https://github.com/example/data-tools today"
        result = mind_mirror.ingest_event("scroll", "com.android.chrome", text, dwell_ms=9000)
        self.assertTrue(result["accepted"], result)
        self.assertIn("2401.01234", result["event"]["arxiv_ids"])
        self.assertIn("example/data-tools", result["event"]["github_repos"])
        self.assertIn("https://arxiv.org/abs/2401.01234", result["event"]["urls"])

    def test_offline_scout_is_honest_and_unverified(self):
        card = mind_mirror.scout_github_repo("psf/requests", offline=True)
        self.assertFalse(card["ok"])
        self.assertEqual(card["verdict"], "UNVERIFIED_OFFLINE")
        cards = self.read_jsonl("mind", "scout_cards.jsonl")
        self.assertEqual(cards[-1]["verdict"], "UNVERIFIED_OFFLINE")

    def test_scout_pending_offline_creates_cards(self):
        mind_mirror.ingest_event("scroll", "com.android.chrome", LONG_REPO_TEXT, dwell_ms=8000)
        result = mind_mirror.scout_pending(limit=3, offline=True)
        self.assertEqual(result["cards_created"], 1)
        self.assertEqual(result["cards"][0]["repo"], "psf/requests")
        self.assertEqual(result["cards"][0]["verdict"], "UNVERIFIED_OFFLINE")

    def test_cli_roundtrip(self):
        ingested = _cli("mind_mirror.py", "ingest", "--source", "scroll", "--package", "com.android.chrome",
                        "--text", LONG_REPO_TEXT, "--dwell-ms", "8000")
        self.assertTrue(ingested["accepted"])
        distilled = _cli("mind_mirror.py", "distill")
        self.assertTrue(distilled["ok"])
        self.assertLessEqual(distilled["mind_model_chars"], 1400)
        context = _cli("mind_mirror.py", "context")
        self.assertLessEqual(context["chars"], 1400)
        status = _cli("mind_mirror.py", "status")
        self.assertEqual(status["events"], 1)


class DealSniperTests(IsolatedSingularityTest):
    def _seed_money_deal(self) -> dict:
        mind_mirror.ingest_event("manual", "manual", LONG_MONEY_TEXT)
        scan = deal_sniper.scan_sources(offline=True)
        deals = [d for d in scan["deals"] if d.get("source") == "mind"]
        self.assertTrue(deals, scan)
        return deals[0]

    def test_excluded_patterns_hard_reject(self):
        now = time.time()
        texts = [
            "Bug bounty python script, $2000 budget",
            "Hackathon contest: build a bot, prize budget $5000",
            "Kwork bidding gig: python scraper needed $100",
            "Equity only role: automation script, no cash budget",
            "Unpaid volunteer python bot help wanted urgently",
            "Profit share only: ai agent startup needs a script",
            "Telegram crypto pump signals, send money first to join",
        ]
        for text in texts:
            with self.subTest(text=text[:40]):
                scored = deal_sniper.score_opportunity(text, "", "test", now, now_ts=now)
                self.assertTrue(scored["excluded"])
                self.assertEqual(scored["score"], 0)

    def test_scoring_freshness_budget_and_lane(self):
        now = time.time()
        body = "Need a python scraper api automation now, budget $500 paying today"
        fresh = deal_sniper.score_opportunity("Scraper wanted", body, "test", now - 600, now_ts=now)
        old = deal_sniper.score_opportunity("Scraper wanted", body, "test", now - 3 * 86400, now_ts=now)
        self.assertEqual(fresh["lane"], "SCRAPING")
        self.assertIn("500", fresh["budget_hint"])
        self.assertGreater(fresh["score"], old["score"])
        self.assertLessEqual(fresh["score"], 100)
        self.assertFalse(fresh["excluded"])

    def test_scan_ingests_money_buyer_from_mind(self):
        deal = self._seed_money_deal()
        self.assertEqual(deal["status"], "new")
        self.assertEqual(deal["lane"], "SCRAPING")
        with open(os.path.join(self.shared, "sniper", "deals.json"), encoding="utf-8") as f:
            stored = json.load(f)
        self.assertTrue(any(d["id"] == deal["id"] for d in stored))

    def test_build_proof_generates_real_demo_and_draft(self):
        deal = self._seed_money_deal()
        proof = deal_sniper.build_proof(deal["id"])
        self.assertTrue(proof["ok"], proof)
        self.assertEqual(proof["status"], "READY_FOR_HUMAN_SEND")
        self.assertIs(proof["auto_sent"], False)
        self.assertTrue(os.path.exists(proof["preview_path"]))
        with open(proof["preview_path"], encoding="utf-8") as f:
            page = f.read()
        self.assertIn("scraper", page.lower())
        self.assertIn("50%", page)
        self.assertTrue(os.path.exists(proof["deliverable_path"]))
        with open(proof["deliverable_path"], encoding="utf-8") as f:
            compile(f.read(), proof["deliverable_path"], "exec")
        self.assertTrue(os.path.exists(proof["sample_csv_path"]))
        lines = [line for line in proof["reply_draft"].splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)
        for needle in ("50%", "Wise", "USDT", "pay-on-unlock"):
            self.assertIn(needle, proof["reply_draft"])
        self.assertTrue(os.path.exists(os.path.join(self.shared, "sniper", "proofs", f"{deal['id']}.json")))
        with open(os.path.join(self.shared, "sniper", "deals.json"), encoding="utf-8") as f:
            stored = {d["id"]: d for d in json.load(f)}
        self.assertEqual(stored[deal["id"]]["status"], "proof_ready")

    def test_build_proof_custom_mode(self):
        proof = deal_sniper.build_proof("", custom_title="Landing page for a neighbourhood bakery",
                                        custom_body="Need a landing page website with menu and order button, budget $400 this week")
        self.assertTrue(proof["ok"], proof)
        self.assertEqual(proof["lane"], "WEB_DEMO")
        self.assertTrue(os.path.exists(os.path.join(proof["demo_dir"], "index.html")))
        self.assertTrue(os.path.exists(os.path.join(proof["demo_dir"], "starter_deliverable.py")))
        self.assertEqual(len([ln for ln in proof["reply_draft"].splitlines() if ln.strip()]), 3)

    def test_dismiss_and_mark_sent_persist(self):
        first = deal_sniper.add_custom("Python scraper for listings A", "python scraper api budget $300")
        second = deal_sniper.add_custom("Automation bot for reports B", "automation bot script budget $300")
        deal_sniper.dismiss(first["id"])
        deal_sniper.mark_sent(second["id"])
        stored = {d["id"]: d for d in deal_sniper.list_deals()}
        self.assertEqual(stored[first["id"]]["status"], "dismissed")
        self.assertEqual(stored[second["id"]]["status"], "sent")

    def test_cli_roundtrip(self):
        mind_mirror.ingest_event("manual", "manual", LONG_MONEY_TEXT)
        scan = _cli("deal_sniper.py", "scan", "--offline")
        self.assertTrue(scan["ok"])
        self.assertGreaterEqual(scan["count"], 1)
        listed = _cli("deal_sniper.py", "list")
        self.assertGreaterEqual(listed["count"], 1)
        proof = _cli("deal_sniper.py", "build-proof", "--title", "Landing page for a gym",
                     "--body", "landing page website budget $350 this week please")
        self.assertTrue(proof["ok"], proof)
        self.assertTrue(os.path.exists(os.path.join(proof["demo_dir"], "index.html")))
        dismissed = _cli("deal_sniper.py", "dismiss", proof["deal_id"])
        self.assertTrue(dismissed["ok"])


class NetcapRipperTests(IsolatedSingularityTest):
    def test_filters_static_trackers_errors_and_tiny_payloads(self):
        candidates = netcap_ripper.analyze_flows(self.netcap_flows())
        urls = [c["url"] for c in candidates]
        self.assertEqual(len(candidates), 2)
        self.assertFalse(any("banner.png" in u or "google-analytics" in u or "/missing" in u or "/home" in u for u in urls))
        self.assertTrue(all(200 <= c["status"] < 300 for c in candidates))

    def test_json_graphql_ranking(self):
        candidates = netcap_ripper.analyze_flows(self.netcap_flows())
        self.assertIn("listings", candidates[0]["url"])
        self.assertTrue(candidates[0]["is_json"])
        self.assertEqual(candidates[0]["item_count"], 30)
        graphql = [c for c in candidates if c["is_graphql"]]
        self.assertEqual(len(graphql), 1)

    def test_secret_headers_redacted_in_analysis(self):
        candidates = netcap_ripper.analyze_flows(self.netcap_flows())
        blob = json.dumps(candidates)
        for raw in ("RAWTOPSECRETTOKEN123", "RAWCOOKIESECRET999", "RAWAPIKEYSECRET456"):
            self.assertNotIn(raw, blob)
        top = candidates[0]
        self.assertEqual(top["redacted_headers"]["Authorization"], "${AUTHORIZATION}")
        self.assertEqual(top["redacted_headers"]["Cookie"], "${COOKIE}")
        self.assertEqual(top["redacted_headers"]["X-Api-Key"], "${X_API_KEY}")
        self.assertIn("AUTHORIZATION", top["env_vars"])

    def test_generate_artifacts_compiles_and_never_leaks_secrets(self):
        result = netcap_ripper.generate_artifacts(self.write_flows(), slug="example-listings")
        self.assertTrue(result["ok"], result)
        with open(result["scraper_path"], encoding="utf-8") as f:
            scraper = f.read()
        compile(scraper, result["scraper_path"], "exec")
        actor_main = os.path.join(result["actor_dir"], "main.py")
        with open(actor_main, encoding="utf-8") as f:
            actor_src = f.read()
        compile(actor_src, actor_main, "exec")
        for raw in ("RAWTOPSECRETTOKEN123", "RAWCOOKIESECRET999", "RAWAPIKEYSECRET456"):
            self.assertNotIn(raw, scraper)
            self.assertNotIn(raw, actor_src)
        self.assertIn("os.environ.get('AUTHORIZATION'", scraper)
        with open(os.path.join(result["actor_dir"], "actor.json"), encoding="utf-8") as f:
            actor_json = json.load(f)
        self.assertEqual(actor_json["minMemoryMbytes"], 512)
        self.assertEqual(actor_json["maxMemoryMbytes"], 1024)
        with open(os.path.join(result["actor_dir"], "pay_per_event.json"), encoding="utf-8") as f:
            ppe = json.load(f)
        events = ppe.get("actorChargeEvents") or ppe.get("events") or {}
        self.assertAlmostEqual(events["apify-actor-start"]["unitPriceUsd"], 0.00005)
        self.assertIn("result-item", events)
        blueprints = netcap_ripper.list_blueprints()
        self.assertTrue(any(b["slug"] == "example-listings" for b in blueprints))

    def test_cli_roundtrip(self):
        flows = self.write_flows()
        analyzed = _cli("netcap_ripper.py", "analyze", flows)
        self.assertEqual(analyzed["count"], 2)
        generated = _cli("netcap_ripper.py", "generate", flows, "--slug", "cli-listings")
        self.assertTrue(generated["ok"], generated)
        listed = _cli("netcap_ripper.py", "list")
        self.assertTrue(any(b["slug"] == "cli-listings" for b in listed["blueprints"]))
        status = _cli("netcap_ripper.py", "status")
        self.assertGreaterEqual(status["blueprints"], 1)


class VscreenMissionsTests(IsolatedSingularityTest):
    def test_enqueue_complete_lifecycle_feeds_mind(self):
        job = vscreen_missions.enqueue_job("FEED_SCOUT", "com.android.chrome",
                                           "Scout the Chrome feed for python automation tools and repos")
        self.assertEqual(job["status"], "queued")
        vscreen_missions.mark_running(job["id"])
        items = [
            "Found a python automation scraper example that collects lead lists via an api script",
            "Guide to automation bots for scheduling reports with python scripts and data extraction",
        ]
        done = vscreen_missions.complete_job(job["id"], items, "captured two automation signals")
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["items_captured"], 2)
        self.assertEqual(done["mind_forwarded"], 2)
        events = self.read_jsonl("mind", "events.jsonl")
        self.assertEqual(len(events), 2)

    def test_hard_reject_send_payment_and_credentials(self):
        bad_goals = [
            "Send a message to the seller about this listing",
            "Make a payment to the seller for this item now",
            "Enter the password and OTP code on the checkout page",
        ]
        for goal in bad_goals:
            with self.subTest(goal=goal[:30]), self.assertRaises(ValueError):
                vscreen_missions.enqueue_job("FEED_SCOUT", "com.android.chrome", goal)

    def test_hard_reject_blocked_apps_unknown_package_and_bad_kind(self):
        with self.assertRaises(ValueError):
            vscreen_missions.enqueue_job("APP_CAPTURE", "com.x8bit.bitwarden", "Scout their vault for keys")
        job_tg = vscreen_missions.enqueue_job("APP_CAPTURE", "org.telegram.messenger", "Scout channel for AI releases")
        self.assertEqual(job_tg["target_package"], "org.telegram.messenger")
        with self.assertRaises(ValueError):
            vscreen_missions.enqueue_job("APP_CAPTURE", "com.tbcbank.android", "Scout their feed for tools")
        with self.assertRaises(ValueError):
            vscreen_missions.enqueue_job("FEED_SCOUT", "com.example.randomapp", "Scout tabs for automation tools")
        with self.assertRaises(ValueError):
            vscreen_missions.enqueue_job("MESSAGE_SEND", "com.android.chrome", "Scout tabs for automation tools")

    def test_cancel_lifecycle_persists(self):
        job = vscreen_missions.enqueue_job("URL_AUDIT", "https://example.com/landing",
                                           "Audit this landing page URL for offer proof and call to action")
        cancelled = vscreen_missions.cancel_job(job["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        stored = vscreen_missions.list_jobs()
        self.assertEqual(stored[0]["status"], "cancelled")

    def test_cli_roundtrip(self):
        enqueued = _cli("vscreen_missions.py", "enqueue", "--kind", "FEED_SCOUT",
                        "--target-package", "com.android.chrome",
                        "--goal", "Scout the Chrome feed for python automation tools")
        self.assertTrue(enqueued["ok"], enqueued)
        listed = _cli("vscreen_missions.py", "list")
        self.assertEqual(listed["count"], 1)
        completed = _cli("vscreen_missions.py", "complete", enqueued["id"],
                         "--items", "Automation bot idea for lead lists with python api scripts and scheduling",
                         "--summary", "captured one signal via cli")
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["mind_forwarded"], 1)
        status = _cli("vscreen_missions.py", "status")
        self.assertEqual(status["completed"], 1)


class SelfEvolveTests(IsolatedSingularityTest):
    def test_pipeline_pass_real_local_git_repo(self):
        repo = self.good_repo()
        candidates = self_evolve.scout_candidates(custom=repo)
        self.assertTrue(candidates)
        cand = candidates[0]
        bench = self_evolve.sandbox_benchmark(cand, offline=True)
        self.assertTrue(bench["ok"], bench)
        self.assertGreaterEqual(bench["tests_passed"], 1)
        self.assertGreaterEqual(bench["files_checked"], 2)
        self.assertTrue(bench["scratch_cleaned"])
        self.assertFalse(os.path.exists(bench["scratch_dir"]))
        record = self_evolve.prosecute(cand, bench)
        self.assertEqual(record["verdict"], "PASS")
        self.assertEqual(record["VERDICT"], "PASS")
        self.assertEqual(record["status"], "STAGED_FOR_APPROVAL")
        self.assertGreater(record["files_checked"], 0)
        self.assertTrue(record["integration_plan"])
        stored = self_evolve.list_candidates()
        self.assertTrue(any(c["id"] == record["id"] and c["status"] == "STAGED_FOR_APPROVAL" for c in stored))

    def test_pipeline_kill_broken_repo_and_scratch_cleaned(self):
        repo = self.broken_repo()
        cand = self_evolve.normalize_candidate(repo)
        bench = self_evolve.sandbox_benchmark(cand, offline=True)
        self.assertFalse(bench["ok"], bench)
        self.assertTrue(any("syntax" in e for e in bench["errors"]), bench["errors"])
        self.assertTrue(bench["scratch_cleaned"])
        self.assertFalse(os.path.exists(bench["scratch_dir"]))
        record = self_evolve.prosecute(cand, bench)
        self.assertEqual(record["verdict"], "KILL")
        self.assertEqual(record["status"], "KILLED")
        self.assertTrue(record["kill_reasons"])

    def test_sleep_run_offline_end_to_end(self):
        mind_mirror.ingest_event("scroll", "com.android.chrome",
                                 "Spotted https://github.com/nonexistent-owner-xyz/nonexistent-repo-xyz for automation", dwell_ms=8000)
        result = self_evolve.sleep_run(offline=True, max_candidates=2)
        self.assertTrue(result["ok"], result)
        self.assertIn("Sleep run", result["morning_summary"])
        runs = self.read_jsonl("evolution", "runs.jsonl")
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["morning_summary"], result["morning_summary"])
        # Remote candidate cannot be verified offline: the prosecutor must KILL, not PASS.
        self.assertGreaterEqual(result["killed"], 1)
        self.assertTrue(os.path.exists(os.path.join(self.shared, "mind", "MIND_MODEL.md")))
        self.assertTrue(os.path.exists(os.path.join(self.shared, "sniper", "deals.json")))

    def test_approve_and_reject_transitions(self):
        good = self.good_repo("goodrepo")
        cand = self_evolve.normalize_candidate(good)
        record = self_evolve.prosecute(cand, self_evolve.sandbox_benchmark(cand, offline=True))
        self.assertEqual(record["status"], "STAGED_FOR_APPROVAL")
        approved = self_evolve.approve_candidate(record["id"])
        self.assertEqual(approved["status"], "APPROVED_READY_TO_INSTALL")
        self.assertTrue(approved.get("mission_id"), approved)
        with open(os.environ["OMEGA_QUEUE"], encoding="utf-8") as f:
            queue = json.load(f)
        self.assertTrue(any(m["id"] == approved["mission_id"] for m in queue))

        other = self.good_repo("otherrepo")
        cand2 = self_evolve.normalize_candidate(other)
        record2 = self_evolve.prosecute(cand2, self_evolve.sandbox_benchmark(cand2, offline=True))
        rejected = self_evolve.reject_candidate(record2["id"])
        self.assertEqual(rejected["status"], "REJECTED")
        stored = {c["id"]: c for c in self_evolve.list_candidates()}
        self.assertEqual(stored[record["id"]]["status"], "APPROVED_READY_TO_INSTALL")
        self.assertEqual(stored[record2["id"]]["status"], "REJECTED")

    def test_cli_roundtrip(self):
        repo = self.good_repo()
        bench = _cli("self_evolve.py", "benchmark", repo, "--offline")
        self.assertTrue(bench["ok"], bench)
        self.assertGreaterEqual(bench["tests_passed"], 1)
        cand = self_evolve.normalize_candidate(repo)
        record = self_evolve.prosecute(cand, self_evolve.sandbox_benchmark(cand, offline=True))
        approved = _cli("self_evolve.py", "approve", record["id"])
        self.assertEqual(approved["status"], "APPROVED_READY_TO_INSTALL")
        run = _cli("self_evolve.py", "sleep-run", "--offline", "--max-candidates", "1")
        self.assertTrue(run["ok"], run)
        listed = _cli("self_evolve.py", "list")
        self.assertGreaterEqual(listed["count"], 1)
        status = _cli("self_evolve.py", "status")
        self.assertEqual(status["approved"], 1)


class SingularityHubTests(IsolatedSingularityTest):
    def _seed_layers(self):
        mind_mirror.ingest_event("manual", "manual", LONG_MONEY_TEXT)
        deal_sniper.scan_sources(offline=True)
        vscreen_missions.enqueue_job("FEED_SCOUT", "com.android.chrome",
                                     "Scout the Chrome feed for python automation tools")

    def test_status_schema_and_morning_brief_fast(self):
        self._seed_layers()
        started = time.perf_counter()
        snap = singularity_hub.get_status()
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.5)
        for key in ("mind", "sniper", "ripper", "vscreen", "evolution", "ready_actions_count", "updated_ts"):
            self.assertIn(key, snap)
        self.assertIsInstance(snap["ready_actions_count"], int)
        self.assertGreaterEqual(snap["mind"]["events"], 1)
        self.assertGreaterEqual(snap["sniper"]["deals"], 1)
        self.assertGreaterEqual(snap["vscreen"]["queued"], 1)
        self.assertGreaterEqual(snap["ready_actions_count"], 1)
        brief = singularity_hub.morning_brief()
        self.assertIn("Morning Brief", brief["markdown"])
        self.assertEqual(brief["summary"]["ready_actions_count"], snap["ready_actions_count"])

    def test_cli_roundtrip(self):
        self._seed_layers()
        snap = _cli("singularity_hub.py", "status")
        self.assertIn("ready_actions_count", snap)
        brief = _cli("singularity_hub.py", "morning-brief")
        self.assertIn("Morning Brief", brief["markdown"])
        self.assertIn("summary", brief)


class BayesianMindMirrorMaxTests(IsolatedSingularityTest):
    def test_topic_posteriors_high_normal_reject_ordering_with_h_other(self):
        mind_mirror.ingest_event("scroll", "com.android.chrome",
                                   "zephyrquark deep dive into python automation patterns https://github.com/psf/requests", dwell_ms=9000)
        mind_mirror.ingest_event("manual", "manual",
                                   "normalword python automation scraper guide for lead lists", dwell_ms=5000)
        mind_mirror.ingest_event("manual", "manual",
                                   "rejectword terrible spammy marketing hype content here", dwell_ms=5000, action="reject")
        result = mind_mirror.distill()
        posts = result["taste_graph"]["topic_posteriors"]
        self.assertIn("H_other", posts)
        self.assertAlmostEqual(sum(posts.values()), 1.0, places=5)
        self.assertGreater(posts["zephyrquark"], posts["normalword"])
        self.assertGreater(posts["normalword"], posts["rejectword"])
        self.assertIn("rejectword", result["taste_graph"]["rejected_topics"])
        # Clipboard copy is also a high LR (3.2) signal.
        mind_mirror.ingest_event("manual", "manual",
                                   "clipwordunique automation workflow patterns for teams", dwell_ms=1000, action="clipboard")
        posts2 = mind_mirror.distill()["taste_graph"]["topic_posteriors"]
        self.assertGreater(posts2.get("clipwordunique", 0), posts2.get("rejectword", 1))

    def test_distill_predicted_next_3_moves_sections_and_use_llm_flag(self):
        sig = inspect.signature(mind_mirror.distill)
        self.assertEqual(sig.parameters["use_llm"].default, False)
        mind_mirror.ingest_event("scroll", "com.android.chrome", LONG_REPO_TEXT, dwell_ms=9000)
        mind_mirror.ingest_event("manual", "manual", LONG_MONEY_TEXT)
        started = time.perf_counter()
        result = mind_mirror.distill(use_llm=False)
        self.assertLess(time.perf_counter() - started, 5.0)  # deterministic path, no network/LLM
        self.assertTrue(result["ok"])
        self.assertLessEqual(result["mind_model_chars"], 1400)
        for section in ("Top Interests (Bayesian Posterior)", "Active Obsessions & Rejections",
                        "Repos / Tools Spotted", "Predicted Next 3 Moves"):
            self.assertIn(section, result["mind_model"])
        moves = result["predicted_next_3_moves"]
        self.assertEqual(len(moves), 3)
        self.assertTrue(any("psf/requests" in m for m in moves), moves)
        with mock.patch("omega_core.free_compute.run_free", return_value={"text": "refined taste insight"}) as _rf:
            llm_result = mind_mirror.distill(use_llm=True)
        self.assertTrue(_rf.called)
        self.assertTrue(llm_result["taste_graph"].get("llm_refined"))
        self.assertEqual(llm_result["taste_graph"].get("llm_refinement"), "refined taste insight")

    def test_xray_claim_and_cli_writes_verdict_card(self):
        card = mind_mirror.xray_claim(
            "This revolutionary guaranteed 10x magic tool fixes omega_core/non_consensus_v2.py and all 9999 tests pass with 100% guarantee")
        self.assertTrue(card["ok"], card)
        self.assertIn(card["verdict"], ("LIKELY_BS", "HYPE_RISK", "NEEDS_EVIDENCE"))
        self.assertGreaterEqual(card["claim_count"], 1)
        self.assertGreaterEqual(card["hype_score"], 2)
        cards = [c for c in self.read_jsonl("mind", "scout_cards.jsonl") if c.get("kind") == "xray"]
        self.assertTrue(cards)
        self.assertEqual(cards[-1]["verdict"], card["verdict"])
        cli_card = _cli("mind_mirror.py", "xray", "--text", "Revolutionary guaranteed 10x magic cure, all 12345 users cured instantly")
        self.assertTrue(cli_card["ok"], cli_card)
        self.assertIn(cli_card["verdict"], ("LIKELY_BS", "HYPE_RISK", "NEEDS_EVIDENCE", "NO_BS_FOUND"))

    def test_offline_scout_card_sandbox_recommended_false(self):
        card = mind_mirror.scout_github_repo("psf/requests", offline=True)
        self.assertEqual(card["verdict"], "UNVERIFIED_OFFLINE")
        self.assertIs(card["sandbox_recommended"], False)
        self.assertIn("arm64_viable", card)


class DealSniperMaxTests(IsolatedSingularityTest):
    def test_bayesian_ev_fields_formula_and_composite_sort(self):
        now = time.time()
        scored = deal_sniper.score_opportunity(
            "Scraper wanted", "Need a python scraper api automation now, budget $500 paying today urgent",
            "test", now - 600, now_ts=now)
        self.assertFalse(scored["excluded"])
        self.assertGreaterEqual(scored["p_close"], 0.05)
        self.assertLessEqual(scored["p_close"], 0.65)
        self.assertEqual(scored["payout_est_usd"], 500.0)
        self.assertGreater(scored["build_minutes_est"], 0)
        self.assertEqual(
            scored["ev_per_hour"],
            round(scored["p_close"] * scored["payout_est_usd"] / (scored["build_minutes_est"] / 60.0), 2))
        first = deal_sniper.add_custom("Python scraper listings one", "python scraper api budget $300 urgent today")
        second = deal_sniper.add_custom("Landing page simple page two", "landing page website budget $2000 this week")
        deals = deal_sniper.list_deals()
        keys = [(float(d.get("score") or 0), float(d.get("ev_per_hour") or 0), float(d.get("created_ts") or 0)) for d in deals]
        self.assertEqual(keys, sorted(keys, reverse=True))
        by_id = {d["id"]: d for d in deals}
        self.assertIn("ev_per_hour", by_id[first["id"]])
        self.assertIn("ev_per_hour", by_id[second["id"]])

    def test_7lane_scan_pacing_and_per_source_error_isolation(self):
        sleeps: list[float] = []

        def boom(*_a, **_k):
            raise RuntimeError("lane down")

        with mock.patch.object(deal_sniper.time, "sleep", side_effect=lambda s: sleeps.append(float(s))), \
                mock.patch.object(deal_sniper, "_arctic_candidates", side_effect=boom), \
                mock.patch.object(deal_sniper, "_hn_candidates", side_effect=boom), \
                mock.patch.object(deal_sniper, "_github_issue_candidates", side_effect=boom):
            result = deal_sniper.scan_sources(offline=False, include_mind=True, limit_per_source=3)
        self.assertTrue(result["ok"], result)
        for sub in ("forhire", "slavelabour", "Automate", "freelance_forhire"):
            self.assertIn(f"reddit:{sub}", result["source_errors"], result["source_errors"])
        self.assertIn("hn", result["source_errors"])
        self.assertIn("github_issues", result["source_errors"])
        self.assertGreaterEqual(len(sleeps), 3)
        self.assertTrue(all(s >= 1.2 for s in sleeps), sleeps)
        # GitHub lane hard-excludes bounty/contest/hackathon at scoring time too.
        now = time.time()
        excluded = deal_sniper.score_opportunity(
            "help wanted automation", "python automation script, bounty contest hackathon prize",
            "github_issues", now, now_ts=now)
        self.assertTrue(excluded["excluded"])

    def test_real_local_html_extraction_proof_factory(self):
        html_doc = (
            "<html><head><title>Acme Widgets Inc</title>"
            '<meta name="description" content="Acme makes fine widgets"></head><body>'
            "<h1>Widgets Galore</h1><h2>Catalog</h2>"
            '<a href="https://example.com/widget-1">Widget One</a>'
            '<a href="/widget-2">Widget Two</a></body></html>'
        )
        with mock.patch.object(deal_sniper, "_fetch_live_page", return_value=html_doc):
            proof = deal_sniper.build_proof(
                "", custom_title="Scrape Acme catalog",
                custom_body="python scraper for https://example.com/catalog budget $500 please", offline=False)
        self.assertTrue(proof["ok"], proof)
        self.assertEqual(proof["status"], "READY_FOR_HUMAN_SEND")
        self.assertIs(proof["auto_sent"], False)
        self.assertEqual(proof["live_title"], "Acme Widgets Inc")
        self.assertGreaterEqual(proof["extracted_rows_count"], 2)
        with open(proof["sample_csv_path"], encoding="utf-8") as f:
            csv_text = f.read()
        self.assertIn("Widget One", csv_text)
        self.assertIn("https://example.com/widget-1", csv_text)
        with open(proof["preview_path"], encoding="utf-8") as f:
            page = f.read()
        self.assertIn("Acme Widgets Inc", page)
        self.assertIn("Live extracted preview", page)
        self.assertIn("Widget One", page)
        self.assertTrue(os.path.exists(proof["deploy_preview_path"]))
        with open(proof["deploy_preview_path"], encoding="utf-8") as f:
            script = f.read()
        self.assertIn("NEVER auto-executed", script)
        # Offline proof never fetches the live target.
        offline_proof = deal_sniper.build_proof(
            "", custom_title="Offline landing proof",
            custom_body="landing page https://example.invalid/catalog budget $300", offline=True)
        self.assertEqual(offline_proof["extracted_rows_count"], 0)


class NetcapMaxTests(IsolatedSingularityTest):
    def _graphql_flows(self) -> list:
        return [{
            "method": "POST", "url": "https://api.example.com/graphql", "status": 200,
            "content_type": "application/json",
            "request_headers": {"Authorization": "Bearer RAWSECRET123"},
            "request_body": json.dumps({
                "operationName": "Search",
                "query": "query Search($cursor:String){search{edges{id}}}",
                "variables": {"cursor": None, "password": "RAWPASS999", "apiKey": "RAWKEY888",
                              "nested": {"token": "RAWTOK777", "keep": "visible"}},
            }),
            "response_body": json.dumps({
                "data": {"search": {
                    "edges": [{"id": 1, "title": "a"}, {"id": 2, "title": "b"}],
                    "pageInfo": {"hasNextPage": True, "endCursor": "abc123"},
                }},
            }),
        }]

    def test_post_graphql_body_redaction_recursive(self):
        candidates = netcap_ripper.analyze_flows(self._graphql_flows())
        self.assertEqual(len(candidates), 1)
        top = candidates[0]
        self.assertEqual(top["method"], "POST")
        self.assertTrue(top["is_graphql"])
        self.assertEqual(top["graphql_operation"], "Search")
        blob = json.dumps(candidates)
        for raw in ("RAWPASS999", "RAWKEY888", "RAWTOK777", "RAWSECRET123"):
            self.assertNotIn(raw, blob)
        req = top["request_body"]
        self.assertEqual(req["variables"]["password"], "${PASSWORD}")
        self.assertEqual(req["variables"]["apiKey"], "${APIKEY}")
        self.assertEqual(req["variables"]["nested"]["token"], "${TOKEN}")
        self.assertEqual(req["variables"]["nested"]["keep"], "visible")
        self.assertIn("PASSWORD", top["env_vars"])

    def test_nested_path_cursor_discovery_and_schema(self):
        candidates = netcap_ripper.analyze_flows(self._graphql_flows())
        top = candidates[0]
        self.assertEqual(top["list_path"], "data.search.edges")
        self.assertEqual(top["pagination"]["endCursor"], "abc123")
        self.assertIs(top["pagination"]["hasNextPage"], True)
        self.assertEqual(top["item_count"], 2)
        path = os.path.join(self.iso, "gql_flows.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self._graphql_flows(), f)
        result = netcap_ripper.generate_artifacts(path, slug="gql-search")
        self.assertTrue(result["ok"], result)
        schema_path = os.path.join(result["dir"], "schema.json")
        self.assertTrue(os.path.exists(schema_path))
        with open(schema_path, encoding="utf-8") as f:
            schema = json.load(f)
        self.assertEqual(schema["list_path"], "data.search.edges")
        field_types = {fld["name"]: fld["type"] for fld in schema["fields"]}
        self.assertEqual(field_types.get("id"), "integer")
        self.assertEqual(field_types.get("title"), "string")

    def test_live_self_test_subprocess_proof(self):
        path = self.write_flows()
        result = netcap_ripper.generate_artifacts(path, slug="example-listings")
        self.assertTrue(result["ok"], result)
        blueprint = result["blueprint"]
        self.assertIs(blueprint["verified"], True)
        self.assertGreaterEqual(blueprint["self_test_items"], 1)
        stored = [b for b in netcap_ripper.list_blueprints() if b["slug"] == "example-listings"][0]
        self.assertIs(stored["verified"], True)
        sample = os.path.join(self.iso, "sample_response.json")
        with open(sample, "w", encoding="utf-8") as f:
            json.dump({"items": [{"id": 1, "title": "x"}, {"id": 2, "title": "y"}], "next": None}, f)
        proc = subprocess.run(
            [sys.executable, result["scraper_path"], "--self-test", sample],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertGreaterEqual(payload["extracted_items"], 2)
        with open(result["scraper_path"], encoding="utf-8") as f:
            scraper = f.read()
        self.assertIn("chrome131", scraper)
        self.assertIn("Session", scraper)


class SelfEvolveMultiRuntimeTests(IsolatedSingularityTest):
    def test_node_sandbox_and_prosecute_pass(self):
        if not shutil.which("node"):
            self.skipTest("node not installed on host")
        repo = self.make_git_repo("noderepo", {
            "main.mjs": "export function add(a, b) {\n  return a + b;\n}\n",
            "main.test.mjs": (
                "import test from 'node:test';\n"
                "import assert from 'node:assert';\n"
                "import { add } from './main.mjs';\n"
                "test('add', () => { assert.equal(add(2, 3), 5); });\n"
            ),
        })
        cand = self_evolve.normalize_candidate(repo)
        bench = self_evolve.sandbox_benchmark(cand, offline=True)
        self.assertEqual(bench["language"], "node", bench)
        self.assertEqual(bench["runtime_used"], "node", bench)
        self.assertTrue(bench["compile_ok"], bench)
        self.assertTrue(bench["arm64_viable"], bench)
        self.assertGreaterEqual(bench["tests_passed"], 1, bench)
        record = self_evolve.prosecute(cand, bench)
        self.assertEqual(record["verdict"], "PASS", record)
        self.assertEqual(record["status"], "STAGED_FOR_APPROVAL")
        self.assertIn("runtime_used", record)
        self.assertTrue(record["delta_summary"])
        self.assertTrue(record["integration_plan"])
        self.assertIn("veriharness", record)

    def test_python_sandbox_delta_summary_and_patch_preview(self):
        repo = self.make_git_repo("pymainrepo", {
            "main.py": "def add(a, b):\n    return a + b\n",
            "test_main.py": (
                "import unittest\n\nfrom main import add\n\n\n"
                "class AddTests(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(add(2, 3), 5)\n"
            ),
        })
        cand = self_evolve.normalize_candidate(repo)
        bench = self_evolve.sandbox_benchmark(cand, offline=True)
        self.assertEqual(bench["runtime_used"], "python", bench)
        self.assertTrue(bench["arm64_viable"], bench)
        self.assertGreaterEqual(bench["tests_passed"], 1, bench)
        record = self_evolve.prosecute(cand, bench, target_file=os.path.join(self.iso, "target_main.py"))
        self.assertEqual(record["verdict"], "PASS", record)
        self.assertGreater(record["duration_ms"], 0)
        self.assertGreater(record["files_checked"], 0)
        self.assertIn("python", record["delta_summary"])
        self.assertIn("worktree", record["integration_plan"])
        self.assertIn("def add", record["patch_preview"])

    def test_c_sandbox_syntax_only_arm64_viable(self):
        if not (shutil.which("clang") or shutil.which("gcc")):
            self.skipTest("no clang/gcc on host")
        repo = self.make_git_repo("crepo", {
            "main.c": '#include <stdio.h>\nint main(void) {\n  printf("hi\\n");\n  return 0;\n}\n',
        })
        cand = self_evolve.normalize_candidate(repo)
        bench = self_evolve.sandbox_benchmark(cand, offline=True)
        self.assertEqual(bench["language"], "c", bench)
        self.assertTrue(bench["compile_ok"], bench)
        self.assertTrue(bench["arm64_viable"], bench)
        self.assertGreaterEqual(bench["files_checked"], 1, bench)


class ConnectFixRegressionTests(IsolatedSingularityTest):
    """Live-OS connectivity fixes: TikTok allowlist, social-chrome stripping,
    tightened MONEY_BUYER, near-duplicate merging, named entities, connect."""

    def test_tiktok_packages_allowed_in_both_modules(self):
        for pkg in ("com.zhiliaoapp.musically", "com.ss.android.ugc.trill"):
            with self.subTest(pkg=pkg):
                self.assertIn(pkg, mind_mirror.ALLOWLIST_PACKAGES)
                self.assertIn(pkg, vscreen_missions.ALLOWLIST_PACKAGES)
        result = mind_mirror.ingest_event(
            "scroll", "com.zhiliaoapp.musically",
            "Found a python automation scraper guide for lead lists on TikTok today", dwell_ms=8000)
        self.assertTrue(result["accepted"], result)
        instant = mind_mirror.ingest_event(
            "scroll", "com.ss.android.ugc.trill",
            "Another automation bot workflow demo for scheduling reports with python scripts", dwell_ms=350)
        self.assertTrue(instant["accepted"], instant)
        job = vscreen_missions.enqueue_job("FEED_SCOUT", "com.zhiliaoapp.musically",
                                           "Scout the TikTok feed for python automation tools")
        self.assertEqual(job["status"], "queued")

    def test_strip_social_ui_chrome_preserves_actual_tweet(self):
        raw = (
            "@skydivefan\n· 2h\nPost options\nExplain this post with Grok\n"
            "Introducing Skydive in ChatGPT for computer use\n1.3K\n"
            "Verified Business\nRelevant\nView quotes\nImpressions\n"
            "10:12 AM • 15 Dec • 42K Views\nfrom starlink.com\nShow more\n"
            "Thanks @skydivefan for sharing this computer use demo today"
        )
        cleaned = mind_mirror.strip_social_ui_chrome(raw)
        for chrome in ("Post options", "Explain this post with Grok", "Impressions",
                       "1.3K", "Verified Business", "Relevant", "View quotes"):
            self.assertNotIn(chrome, cleaned)
        self.assertIn("Introducing Skydive in ChatGPT", cleaned)
        self.assertIn("@skydivefan", cleaned)  # inline mentions survive

    def test_chrome_words_never_appear_in_top_focus(self):
        texts = [
            "Post options\nExplain this post with Grok\nImpressions\nVerified\n"
            "quixotic skydive automation demo for computer use agents today",
            "Post options\nExplain this post with Grok\n1.3K\nVerified Business\nRelevant\n"
            "quixotic skydive workflow for browser computer agents daily",
            "Impressions\nPost options\nView quotes\nExplain this\n"
            "quixotic skydive patterns for scheduling computer agents weekly",
        ]
        for text in texts:
            result = mind_mirror.ingest_event("manual", "manual", text)
            self.assertTrue(result["accepted"], result)
        distilled = mind_mirror.distill()
        top_focus = {str(w).lower() for w in distilled["top_focus"]}
        chrome_words = {"post", "options", "grok", "impressions", "verified", "views",
                        "relevant", "quotes", "explain", "unmute", "translated",
                        "original", "reply"}
        self.assertTrue(top_focus.isdisjoint(chrome_words), top_focus)
        self.assertIn("quixotic", top_focus)

    def test_api_pricing_not_money_buyer_but_real_hiring_is(self):
        pricing = mind_mirror.classify_text("Reference to Video API from $0.0269 a second")
        self.assertNotEqual(pricing, "MONEY_BUYER")
        self.assertNotEqual(
            mind_mirror.classify_text("Our price list and cost guide for clients who already paid for this course"),
            "MONEY_BUYER")
        self.assertEqual(
            mind_mirror.classify_text("[Hiring] Need Python scraper - paying $150 for automation work"),
            "MONEY_BUYER")
        for phrase in ("[task] python automation bot, budget is $300 this week",
                       "looking for a developer to build a scraper for listings",
                       "need someone to build a python automation script please",
                       "freelancer needed for a website demo project",
                       "dm me your rates for python automation help"):
            with self.subTest(phrase=phrase[:30]):
                self.assertEqual(mind_mirror.classify_text(phrase), "MONEY_BUYER")
        self.assertEqual(mind_mirror.classify_text("some general automation notes here", source="deal_sniper"),
                         "MONEY_BUYER")
        ingested = mind_mirror.ingest_event("manual", "manual", "Reference to Video API from $0.0269 a second")
        self.assertTrue(ingested["accepted"], ingested)
        self.assertNotEqual(ingested["event"]["signal"], "MONEY_BUYER")

    def test_near_duplicate_scroll_frames_merge_in_distill(self):
        first = mind_mirror.ingest_event(
            "scroll", "com.twitter.android",
            "Introducing Skydive in ChatGPT for computer use with fast browser agents today", dwell_ms=5000)
        second = mind_mirror.ingest_event(
            "scroll", "com.twitter.android",
            "Introducing Skydive in ChatGPT for computer use with fast browser agents today and note the live demo",
            dwell_ms=6000)
        self.assertTrue(first["accepted"], first)
        self.assertTrue(second["accepted"], second)
        result = mind_mirror.distill()
        self.assertEqual(result["raw_event_count"], 2)
        self.assertEqual(result["event_count"], 1)
        self.assertEqual(result["merged_duplicates"], 1)
        recent = result["taste_graph"]["recent_high_signal"]
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0]["dwell_ms"], 11000)
        self.assertIn("live demo", recent[0]["text"])

    def test_extract_tech_entities_without_github_urls(self):
        entities = mind_mirror.extract_tech_entities(
            "Introducing DeerFlow and GLM-OCR, EverMemOS with DeckardPlayer today")
        for name in ("DeerFlow", "GLM-OCR", "EverMemOS", "DeckardPlayer"):
            self.assertIn(name, entities)
        result = mind_mirror.ingest_event(
            "manual", "manual",
            "Introducing DeerFlow and GLM-OCR, EverMemOS with DeckardPlayer for python agents")
        self.assertTrue(result["accepted"], result)
        distilled = mind_mirror.distill()
        for name in ("DeerFlow", "GLM-OCR", "EverMemOS", "DeckardPlayer"):
            self.assertIn(name, distilled["taste_graph"]["entities_spotted"])
        self.assertIn("DeerFlow", distilled["mind_model"])

    def test_historical_chrome_and_pure_ad_events_cleaned_on_distill(self):
        path = os.path.join(self.shared, "mind", "events.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        now = time.time()
        rows = [
            {"id": "hist1", "ts": now, "created_ts": now, "source": "scroll",
             "package": "com.twitter.android", "dwell_ms": 8000, "action": "dwell",
             "signal": "MONEY_BUYER",
             "text": "Post options\nExplain this post with Grok\nImpressions\n1.3K\nVerified Business\n"
                     "Reference to Video API from $0.0269 a second for creators worldwide"},
            {"id": "ad1", "ts": now, "created_ts": now, "source": "scroll",
             "package": "com.twitter.android", "dwell_ms": 8000, "action": "dwell",
             "signal": "MONEY_BUYER",
             "text": "Order now buy shiny gadgets from starlink.com today only now"},
        ]
        with open(path, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row) + "\n")
        result = mind_mirror.distill()
        self.assertEqual(result["raw_event_count"], 2)
        self.assertEqual(result["event_count"], 1)  # pure ad dropped
        self.assertEqual(result["taste_graph"]["money_signals"], [])
        recent = result["taste_graph"]["recent_high_signal"]
        self.assertEqual(len(recent), 1)
        self.assertNotEqual(recent[0]["signal"], "MONEY_BUYER")
        self.assertIn("Reference to Video API", recent[0]["text"])
        # Raw historical records are preserved on disk (cleaning is distill-only).
        self.assertEqual(len(self.read_jsonl("mind", "events.jsonl")), 2)

    def test_mind_model_observational_format_tags_and_timestamps(self):
        mind_mirror.ingest_event("scroll", "com.android.chrome", LONG_REPO_TEXT, dwell_ms=9000)
        mind_mirror.ingest_event(
            "manual", "manual",
            "fresh automation agent api workflow patterns for teams and scheduling reports", dwell_ms=5000)
        result = mind_mirror.distill()
        model = result["mind_model"]
        for section in ("Top Interests (Bayesian Posterior)", "Active Obsessions & Rejections",
                        "Repos / Tools Spotted", "Predicted Next 3 Moves",
                        "Top Focus", "Repos/Tools Spotted", "Recent High-Dwell Signals", "Auto-Scout Ready"):
            self.assertIn(section, model)
        self.assertLessEqual(len(model), 1400)
        self.assertIn("🔴", model)
        self.assertRegex(model, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC")
        priorities = [r.get("priority") for r in result["taste_graph"]["recent_high_signal"]]
        self.assertIn("🔴", priorities)
        self.assertIn("🟡", priorities)

    def test_deal_sniper_scan_cleans_stale_mind_deal(self):
        mind_mirror.ingest_event("manual", "manual", LONG_MONEY_TEXT)
        deals_file = os.path.join(self.shared, "sniper", "deals.json")
        os.makedirs(os.path.dirname(deals_file), exist_ok=True)
        now = time.time()
        stale = {"id": "stale-pricing-1", "title": "Reference to Video API from $0.0269 a second",
                 "body": "Reference to Video API from $0.0269 a second", "source": "mind", "url": "",
                 "created_ts": now, "score": 50, "lane": "GENERAL", "budget_hint": "$0.0269",
                 "status": "new", "found_ts": now}
        with open(deals_file, "w", encoding="utf-8") as f:
            json.dump([stale], f)
        scan = deal_sniper.scan_sources(offline=True, include_mind=True)
        self.assertTrue(scan["ok"], scan)
        self.assertGreaterEqual(scan["stale_mind_removed"], 1)
        ids = [d["id"] for d in deal_sniper.list_deals()]
        self.assertNotIn("stale-pricing-1", ids)
        self.assertTrue(any(d.get("source") == "mind" for d in deal_sniper.list_deals()))

    def test_scout_pending_resolves_named_entity_via_github_search(self):
        mind_mirror.ingest_event(
            "manual", "manual",
            "Introducing DeerFlow for python automation agents and browser workflows today")
        mind_mirror.distill()
        pushed = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        seen_urls: list[str] = []

        class _FakeResp:
            def __init__(self, body: bytes):
                self._body = body

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def read(self):
                return self._body

        def fake_urlopen(req, timeout=None):
            url = getattr(req, "full_url", str(req))
            seen_urls.append(url)
            if "search/repositories" in url:
                payload = {"items": [{"full_name": "example/DeerFlow", "stargazers_count": 500}]}
                return _FakeResp(json.dumps(payload).encode())
            if "api.github.com/repos/example/DeerFlow" in url:
                payload = {"full_name": "example/DeerFlow", "stargazers_count": 500,
                           "pushed_at": pushed, "language": "Python", "license": {},
                           "description": "DeerFlow automation tool", "html_url": "https://github.com/example/DeerFlow"}
                return _FakeResp(json.dumps(payload).encode())
            return _FakeResp(b"# DeerFlow\nA python automation tool for agents")

        with mock.patch.object(mind_mirror.urllib.request, "urlopen", side_effect=fake_urlopen):
            result = mind_mirror.scout_pending(limit=1, offline=False)
        self.assertEqual(result["cards_created"], 1, result)
        self.assertEqual(result["repos"], ["example/DeerFlow"])
        self.assertIn("example/DeerFlow", result["entities_resolved"])
        self.assertTrue(any("search/repositories?q=DeerFlow" in u for u in seen_urls), seen_urls)

    def test_connect_offline_end_to_end_library_and_cli(self):
        mind_mirror.ingest_event("manual", "manual", LONG_MONEY_TEXT)
        mind_mirror.ingest_event("scroll", "com.android.chrome", LONG_REPO_TEXT, dwell_ms=8000)
        result = singularity_hub.connect(offline=True)
        self.assertTrue(result["connected"], result.get("steps"))
        self.assertTrue(result["ok"])
        for step in ("distill", "scout_pending", "scan_sources", "health"):
            self.assertIn(step, result["steps"])
            self.assertTrue(result["steps"][step]["ok"], result["steps"][step])
            self.assertIn("ms", result["steps"][step])
        self.assertEqual(result["steps"]["health"]["healthy"], 4)
        cli = _cli("singularity_hub.py", "connect", "--offline")
        self.assertTrue(cli["connected"], cli.get("steps"))
        alias = _cli("singularity_hub.py", "sync-all", "--offline")
        self.assertTrue(alias["connected"], alias.get("steps"))


if __name__ == "__main__":
    unittest.main()
