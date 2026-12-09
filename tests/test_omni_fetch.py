"""Offline unit tests for omega_core.omni_fetch (zero network, <0.5s).

All HTTP transports, the Apify runner, PDF/YouTube extractors, the Wayback
CDX lane and Decision-1 are mocked at the module seams, so this suite is
deterministic with no network flakiness.
"""
from __future__ import annotations

import inspect
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import types
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from omega_core import get_paths
from omega_core import omni_fetch
from omega_core.omni_fetch import (
    extract_pdf,
    extract_youtube,
    fetch_any,
    run_apify_actor,
    search_arxiv,
    search_github,
    search_hn,
    search_reddit,
    search_x,
    triage_items,
    wayback_fallback,
    youtube_video_id,
)

HTML = (
    "<html><head><title>Example Title</title></head><body><article>"
    "<h1>Example Title</h1>"
    "<p>Alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima "
    "mike november oscar papa quebec romeo sierra tango uniform victor whiskey "
    "xray yankee zulu repeated content for clean extraction testing purposes.</p>"
    "<p>Second paragraph with enough additional words so article extractors keep "
    "this page body well above any minimum length threshold used by markdown "
    "converters and text fragility checks in production pipelines today.</p>"
    '<a href="/next">Next page</a><a href="https://other.example/page">Other</a>'
    "</article></body></html>"
)


def _raw(body: bytes, status: int = 200, url: str = "https://example.com/page", ct: str = "text/html; charset=utf-8") -> dict:
    return {"status": status, "headers": {"content-type": ct}, "body": body,
            "final_url": url, "engine": "fake", "error": "" if status < 400 else f"HTTP {status}"}


def _post(sub: str, title: str = "Asyncio deep dive", created: float | None = None) -> dict:
    return {"title": title, "selftext": "body about asyncio internals", "author": "alice",
            "subreddit": sub, "created_utc": created if created is not None else time.time() - 3600,
            "permalink": f"/r/{sub}/comments/abc/{title.split()[0].lower()}/"}


class _PathsCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="omni_fetch_ut_")
        self.paths = get_paths(omega_home=self.tmp)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestSignatures(_PathsCase):
    def test_public_signatures_match_spec(self) -> None:
        sig = inspect.signature(fetch_any)
        self.assertEqual(sig.parameters["cache_ttl"].default, 900)
        self.assertEqual(sig.parameters["timeout"].default, 12)
        self.assertIs(sig.parameters["use_wayback"].default, True)
        self.assertEqual(sig.parameters["paths"].default, None)
        self.assertEqual(inspect.signature(extract_pdf).parameters["timeout"].default, 15)
        self.assertEqual(inspect.signature(extract_youtube).parameters["timeout"].default, 15)
        self.assertEqual(inspect.signature(wayback_fallback).parameters["timeout"].default, 10)
        defaults = {n: p.default for n, p in inspect.signature(search_reddit).parameters.items()}
        self.assertEqual((defaults["days"], defaults["max_items"], defaults["use_apify"]), (3, 100, False))
        xd = {n: p.default for n, p in inspect.signature(search_x).parameters.items()}
        self.assertEqual((xd["max_items"], xd["since_days"]), (25, 7))
        td = {n: p.default for n, p in inspect.signature(triage_items).parameters.items()}
        self.assertEqual((td["min_score"], td["text_key"], td["batch_size"]), (0.5, "text", 20))
        ad = {n: p.default for n, p in inspect.signature(run_apify_actor).parameters.items()}
        self.assertEqual((ad["wait_s"], ad["max_items"]), (60, 100))

    def test_load_secret_env_first_and_missing_empty(self) -> None:
        with patch.dict(os.environ, {"OMNI_FETCH_TEST_SECRET": "from-env"}):
            self.assertEqual(omni_fetch._load_secret("OMNI_FETCH_TEST_SECRET"), "from-env")
        self.assertEqual(omni_fetch._load_secret("OMNI_FETCH_DEFINITELY_MISSING_XYZ_9"), "")


class TestFetchAnyCache(_PathsCase):
    def test_wal_cache_hit_second_call_no_network(self) -> None:
        with patch.object(omni_fetch, "_fetch_raw", return_value=_raw(HTML.encode())) as fetch:
            first = fetch_any("https://example.com/page", paths=self.paths)
            second = fetch_any("https://example.com/page", paths=self.paths)
        self.assertTrue(first["ok"])
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(fetch.call_count, 1)  # warm hit: no second network call
        self.assertEqual(first["text"], second["text"])
        self.assertEqual(first["title"], second["title"])

    def test_cache_db_is_wal_with_spec_schema(self) -> None:
        with patch.object(omni_fetch, "_fetch_raw", return_value=_raw(HTML.encode())):
            fetch_any("https://example.com/page", paths=self.paths)
        db = os.path.join(self.paths.state_dir, "omni_cache.db")
        self.assertTrue(os.path.isfile(db))
        con = sqlite3.connect(db)
        try:
            mode = con.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")
            cols = [r[1] for r in con.execute("PRAGMA table_info(cache)").fetchall()]
            self.assertEqual(cols, ["k", "v", "exp"])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM cache").fetchone()[0], 1)
        finally:
            con.close()

    def test_extracts_title_text_and_links(self) -> None:
        with patch.object(omni_fetch, "_fetch_raw", return_value=_raw(HTML.encode())):
            r = fetch_any("https://example.com/page", paths=self.paths)
        self.assertEqual(r["source"], "http")
        self.assertEqual(r["status"], 200)
        self.assertIn("Example Title", r["title"])
        self.assertIn("Alpha bravo charlie", r["text"])
        self.assertIn("https://example.com/next", r["links"])

    def test_404_falls_back_to_wayback(self) -> None:
        wb = {"ok": True, "source": "wayback_archive", "url": "https://example.com/gone",
              "final_url": "https://web.archive.org/web/20260101000000id_/https://example.com/gone",
              "status": 200, "title": "Archived", "text": "archived body text", "links": [], "ms": 1.0}
        with patch.object(omni_fetch, "_fetch_raw", return_value=_raw(b"nope", 404)), \
                patch.object(omni_fetch, "wayback_fallback", return_value=wb) as fake_wb:
            r = fetch_any("https://example.com/gone", paths=self.paths)
        fake_wb.assert_called_once_with("https://example.com/gone")
        self.assertEqual(r["source"], "wayback_archive")
        self.assertTrue(r["ok"])
        self.assertEqual(r["text"], "archived body text")

    def test_network_failure_falls_back_to_wayback(self) -> None:
        dead = {"status": 0, "headers": {}, "body": b"", "final_url": "https://example.com/x",
                "engine": "urllib", "error": "URLError: timed out"}
        wb = {"ok": True, "source": "wayback_archive", "final_url": "https://web.archive.org/web/1id_/https://example.com/x",
              "status": 200, "title": "", "text": "rescued", "links": [], "ms": 2.0}
        with patch.object(omni_fetch, "_fetch_raw", return_value=dead), \
                patch.object(omni_fetch, "wayback_fallback", return_value=wb):
            r = fetch_any("https://example.com/x", paths=self.paths)
        self.assertTrue(r["ok"])
        self.assertEqual(r["source"], "wayback_archive")

    def test_no_wayback_when_disabled(self) -> None:
        with patch.object(omni_fetch, "_fetch_raw", return_value=_raw(b"nope", 410)), \
                patch.object(omni_fetch, "wayback_fallback") as fake_wb:
            r = fetch_any("https://example.com/gone", use_wayback=False, paths=self.paths)
        fake_wb.assert_not_called()
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], 410)

    def test_403_does_not_trigger_wayback(self) -> None:
        with patch.object(omni_fetch, "_fetch_raw", return_value=_raw(b"forbidden", 403)), \
                patch.object(omni_fetch, "wayback_fallback") as fake_wb:
            r = fetch_any("https://example.com/secret", paths=self.paths)
        fake_wb.assert_not_called()
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], 403)

    def test_fetch_any_via_patched_urlopen_stdlib_tier(self) -> None:
        resp = MagicMock()
        entered = resp.__enter__.return_value
        entered.read.return_value = HTML.encode()
        entered.status = 200
        entered.headers = {"content-type": "text/html; charset=utf-8"}
        entered.geturl.return_value = "https://example.com/page"
        with patch("urllib.request.urlopen", return_value=resp):
            r = fetch_any("https://example.com/page", paths=self.paths)
        self.assertTrue(r["ok"])
        self.assertIn("Alpha bravo", r["text"])


class TestRouting(_PathsCase):
    def test_youtube_video_id_forms(self) -> None:
        vid = "dQw4w9WgXcQ"
        for url in (
            f"https://www.youtube.com/watch?v={vid}&t=3s",
            f"https://youtu.be/{vid}?si=abc",
            f"https://www.youtube.com/shorts/{vid}",
            f"https://www.youtube.com/embed/{vid}",
            vid,
        ):
            self.assertEqual(youtube_video_id(url), vid, url)
        self.assertIsNone(youtube_video_id("https://example.com/watch?v=nope"))

    def test_fetch_any_routes_youtube_without_fetching(self) -> None:
        fake = {"ok": True, "source": "youtube", "video_id": "dQw4w9WgXcQ",
                "text": "never gonna give you up", "segments": [{"start": 0.0, "end": 1.0, "text": "never"}], "ms": 3.0}
        with patch.object(omni_fetch, "extract_youtube", return_value=fake) as yt, \
                patch.object(omni_fetch, "_fetch_raw") as raw:
            r = fetch_any("https://www.youtube.com/shorts/dQw4w9WgXcQ", paths=self.paths)
        yt.assert_called_once()
        raw.assert_not_called()
        self.assertEqual(r["source"], "youtube")
        self.assertEqual(r["video_id"], "dQw4w9WgXcQ")
        self.assertEqual(r["text"], "never gonna give you up")

    def test_fetch_any_routes_pdf_url_and_local_path(self) -> None:
        fake = {"ok": True, "source": "pdf", "pages": 4, "text": "pdf body", "ms": 2.0}
        local = os.path.join(self.tmp, "paper.pdf")
        with open(local, "wb") as f:
            f.write(b"%PDF-1.4 fake")
        with patch.object(omni_fetch, "extract_pdf", return_value=fake) as pdf:
            r1 = fetch_any("https://example.com/paper.pdf?dl=1", paths=self.paths)
            r2 = fetch_any(local, paths=self.paths)
        self.assertEqual(pdf.call_count, 2)
        self.assertEqual((r1["source"], r1["pages"]), ("pdf", 4))
        self.assertEqual(r2["source"], "pdf")

    def test_fetch_any_routes_pdf_by_content_type(self) -> None:
        fake = {"ok": True, "source": "pdf", "pages": 2, "text": "typed pdf", "ms": 1.0}
        raw = _raw(b"%PDF-1.4 binary", 200, "https://example.com/download?id=7", "application/pdf")
        with patch.object(omni_fetch, "_fetch_raw", return_value=raw), \
                patch.object(omni_fetch, "extract_pdf", return_value=fake) as pdf:
            r = fetch_any("https://example.com/download?id=7", paths=self.paths)
        pdf.assert_called_once_with("https://example.com/download?id=7")
        self.assertEqual(r["source"], "pdf")
        self.assertEqual(r["text"], "typed pdf")


class _FakePypdf:
    class _Page:
        def extract_text(self) -> str:
            return "Hello PDF world"

    class PdfReader:
        def __init__(self, _src):  # noqa: ANN001
            self.pages = [_FakePypdf._Page(), _FakePypdf._Page()]
            self.metadata = {"/Title": "Fake"}


def _fake_pypdf_module() -> types.ModuleType:
    mod = types.ModuleType("pypdf")
    mod.PdfReader = _FakePypdf.PdfReader  # type: ignore[attr-defined]
    return mod


class TestExtractors(_PathsCase):
    def test_extract_pdf_local_file_fake_pypdf(self) -> None:
        path = os.path.join(self.tmp, "doc.pdf")
        with open(path, "wb") as f:
            f.write(b"%PDF-1.4 fake bytes")
        with patch.dict(sys.modules, {"pypdf": _fake_pypdf_module()}):
            r = extract_pdf(path)
        self.assertTrue(r["ok"])
        self.assertEqual(r["source"], "pdf")
        self.assertEqual(r["pages"], 2)
        self.assertEqual(r["text"].count("Hello PDF world"), 2)

    def test_extract_pdf_http_url_fake_pypdf(self) -> None:
        raw = _raw(b"%PDF-1.4 remote bytes", 200, "https://example.com/r.pdf", "application/pdf")
        with patch.dict(sys.modules, {"pypdf": _fake_pypdf_module()}), \
                patch.object(omni_fetch, "_fetch_raw", return_value=raw):
            r = extract_pdf("https://example.com/r.pdf")
        self.assertTrue(r["ok"])
        self.assertEqual(r["pages"], 2)

    def test_extract_pdf_missing_file(self) -> None:
        r = extract_pdf(os.path.join(self.tmp, "nope.pdf"))
        self.assertFalse(r["ok"])
        self.assertEqual(r["pages"], 0)

    def test_extract_youtube_fake_transcript_api_objects(self) -> None:
        class _Seg:
            def __init__(self, text: str, start: float, duration: float):
                self.text, self.start, self.duration = text, start, duration

        class _API:
            def fetch(self, vid):  # noqa: ANN001
                return [_Seg("hello", 0.0, 1.5), _Seg("world", 1.5, 2.0)]

        mod = types.ModuleType("youtube_transcript_api")
        mod.YouTubeTranscriptApi = _API  # type: ignore[attr-defined]
        with patch.dict(sys.modules, {"youtube_transcript_api": mod}):
            r = extract_youtube("https://youtu.be/dQw4w9WgXcQ")
        self.assertTrue(r["ok"])
        self.assertEqual(r["video_id"], "dQw4w9WgXcQ")
        self.assertEqual(r["text"], "hello world")
        self.assertEqual(r["segments"][1], {"start": 1.5, "end": 3.5, "text": "world"})

    def test_extract_youtube_fake_transcript_api_dicts(self) -> None:
        class _API:
            def fetch(self, vid):  # noqa: ANN001
                return [{"text": "dict seg", "start": 2, "duration": 3}]

        mod = types.ModuleType("youtube_transcript_api")
        mod.YouTubeTranscriptApi = _API  # type: ignore[attr-defined]
        with patch.dict(sys.modules, {"youtube_transcript_api": mod}):
            r = extract_youtube("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(r["segments"], [{"start": 2.0, "end": 5.0, "text": "dict seg"}])

    def test_extract_youtube_invalid(self) -> None:
        r = extract_youtube("https://example.com/not-a-video")
        self.assertFalse(r["ok"])
        self.assertEqual(r["video_id"], "")


class TestWayback(_PathsCase):
    _CDX = [["urlkey", "timestamp", "original", "mimetype", "statuscode"],
            ["x", "20230101000000", "https://old.example/", "text/html", "200"],
            ["x", "20260601000000", "https://old.example/", "text/html", "200"]]

    def test_wayback_picks_newest_capture(self) -> None:
        raw = _raw(HTML.encode(), 200, "https://web.archive.org/web/20260601000000id_/https://old.example/")
        with patch.object(omni_fetch, "_http_json", return_value=(200, self._CDX)) as cdx, \
                patch.object(omni_fetch, "_fetch_raw", return_value=raw) as fetch:
            r = wayback_fallback("https://old.example/")
        self.assertTrue(r["ok"])
        self.assertEqual(r["source"], "wayback_archive")
        self.assertEqual(r["timestamp"], "20260601000000")
        self.assertIn("20260601000000id_/https://old.example/", r["final_url"])
        cdx_url = cdx.call_args.args[0]
        self.assertIn("cdx/search/cdx", cdx_url)
        self.assertIn("filter=statuscode:200", cdx_url)
        self.assertIn("output=json", cdx_url)
        self.assertIn("Alpha bravo", r["text"])
        self.assertIn("web.archive.org/web/", fetch.call_args.args[0])

    def test_wayback_no_capture(self) -> None:
        with patch.object(omni_fetch, "_http_json", return_value=(200, [])):
            r = wayback_fallback("https://old.example/never")
        self.assertFalse(r["ok"])
        self.assertEqual(r["text"], "")

    def test_fetch_any_404_real_wayback_path(self) -> None:
        def fake_raw(url: str, **_kw):  # noqa: ANN001
            if "web.archive.org/web/" in url:
                return _raw(HTML.encode(), 200, url)
            return _raw(b"gone", 404, url)

        with patch.object(omni_fetch, "_fetch_raw", side_effect=fake_raw), \
                patch.object(omni_fetch, "_http_json", return_value=(200, self._CDX)):
            r = fetch_any("https://old.example/", paths=self.paths)
        self.assertTrue(r["ok"])
        self.assertEqual(r["source"], "wayback_archive")
        self.assertIn("20260601000000id_/", r["final_url"])


class TestReddit(_PathsCase):
    def setUp(self) -> None:
        super().setUp()
        omni_fetch._last_arctic_mono = 0.0

    def tearDown(self) -> None:
        omni_fetch._last_arctic_mono = 0.0
        super().tearDown()

    def test_no_title_param_and_1p1s_pacing(self) -> None:
        urls: list[str] = []

        def fake_json(url, **_kw):  # noqa: ANN001
            urls.append(url)
            sub = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("subreddit", [""])[0]
            return 200, {"data": [_post(sub or "all")]}

        with patch.object(omni_fetch, "_http_json", side_effect=fake_json), \
                patch("time.sleep") as sleep:
            r = search_reddit(["python", "coding"], days=3, max_items=10)
        self.assertTrue(r["ok"])
        self.assertEqual(r["count"], 2)
        for u in urls:
            self.assertNotIn("title=", u)
            self.assertIn("limit=50", u)
            self.assertIn("sort=desc", u)
            self.assertIn("after=", u)
        self.assertIn("subreddit=python", urls[0])
        # Second request must be paced by ~1.1s.
        waits = [c.args[0] for c in sleep.call_args_list if c.args]
        self.assertTrue(any(1.0 <= w <= 1.11 for w in waits), waits)
        item = r["items"][0]
        self.assertEqual(item["platform"], "reddit")
        self.assertEqual(item["subreddit"], "python")
        self.assertAlmostEqual(item["age_h"], 1.0, delta=0.1)

    def test_422_retries_once_with_one_day_window(self) -> None:
        with patch.object(omni_fetch, "_http_json",
                          side_effect=[(422, None), (200, {"data": [_post("python")]})]) as http, \
                patch("time.sleep"):
            r = search_reddit(["python"], days=3, max_items=5)
        self.assertEqual(http.call_count, 2)
        first_after = int(urllib.parse.parse_qs(urllib.parse.urlparse(http.call_args_list[0].args[0]).query)["after"][0])
        second_after = int(urllib.parse.parse_qs(urllib.parse.urlparse(http.call_args_list[1].args[0]).query)["after"][0])
        self.assertGreater(second_after, first_after)
        self.assertLess(abs((time.time() - second_after) - 86400), 10)
        self.assertTrue(any("422" in e for e in r["errors"]))
        self.assertEqual(r["count"], 1)

    def test_queries_filter_client_side_without_title_param(self) -> None:
        off_topic = _post("python", "Cooking recipes daily")
        off_topic["selftext"] = "recipes and cooking steps"
        posts = [_post("python", "Asyncio deep dive"), off_topic]
        with patch.object(omni_fetch, "_http_json", return_value=(200, {"data": posts})) as http, \
                patch("time.sleep"):
            r = search_reddit(["python"], queries=["asyncio"], max_items=10)
        self.assertNotIn("title=", http.call_args.args[0])
        self.assertEqual(r["count"], 1)
        self.assertEqual(r["items"][0]["title"], "Asyncio deep dive")

    def test_apify_path_delegates_and_normalizes(self) -> None:
        raw_items = [{"title": "T", "body": "B", "author": "bob", "subreddit": "x",
                      "url": "https://reddit.com/r/x/1", "created_utc": time.time() - 7200}]
        with patch.object(omni_fetch, "run_apify_actor",
                          return_value={"ok": True, "items": raw_items}) as apify:
            r = search_reddit(["x"], use_apify=True, max_items=5)
        self.assertEqual(apify.call_args.args[0], "automation-lab~reddit-scraper")
        self.assertTrue(r["ok"])
        self.assertEqual(r["items"][0]["text"], "B")
        self.assertEqual(r["items"][0]["platform"], "reddit")


class TestSearchX(_PathsCase):
    def test_since_date_appended_and_replies_excluded(self) -> None:
        raw = [
            {"text": "fresh original post", "author": "alice", "url": "https://x.com/alice/status/1", "isReply": False},
            {"text": "@bob replying", "author": "carol", "url": "https://x.com/carol/status/2", "isReply": True},
            {"text": "@someone mention", "author": "dan", "url": "https://x.com/dan/status/3", "isReply": False},
            {"full_text": "second fresh post", "username": "erin", "id": "4", "isReply": False},
        ]
        expected_since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
        with patch.object(omni_fetch, "run_apify_actor",
                          return_value={"ok": True, "items": raw}) as apify:
            r = search_x(["python agents"], max_items=10, since_days=7)
        actor_id, payload = apify.call_args.args[0], apify.call_args.args[1]
        self.assertEqual(actor_id, "kaitoeasyapi~twitter-x-data-tweet-scraper-pay-per-result-cheapest")
        self.assertEqual(payload["queryType"], "Latest")
        self.assertEqual(payload["lang"], "en")
        self.assertEqual(payload["maxItems"], 10)
        term = payload["searchTerms"][0]
        self.assertIn(f"since:{expected_since}", term)
        self.assertIn("-filter:replies", term)
        self.assertIn("-is:retweet", term)
        self.assertTrue(r["ok"])
        self.assertEqual(r["count"], 2)
        self.assertEqual([i["text"] for i in r["items"]], ["fresh original post", "second fresh post"])

    def test_existing_since_not_duplicated(self) -> None:
        with patch.object(omni_fetch, "run_apify_actor", return_value={"ok": True, "items": []}) as apify:
            search_x(["python since:2026-01-01"], max_items=5)
        term = apify.call_args.args[1]["searchTerms"][0]
        self.assertEqual(term, "python since:2026-01-01")
        self.assertEqual(term.count("since:"), 1)


class TestApify(_PathsCase):
    def test_bearer_header_never_token_in_url(self) -> None:
        calls: list[tuple[str, dict]] = []

        def fake_json(url, **kw):  # noqa: ANN001
            calls.append((url, kw))
            if "/runs" in url:
                return 200, {"data": {"id": "run1", "status": "SUCCEEDED", "defaultDatasetId": "ds1"}}
            return 200, [{"text": "hello"}, {"text": "world"}]

        with patch.dict(os.environ, {"APIFY_TOKEN": "test-token-xyz"}), \
                patch.object(omni_fetch, "_http_json", side_effect=fake_json):
            r = run_apify_actor("some~actor", {"q": 1}, wait_s=5, max_items=10)
        self.assertTrue(r["ok"])
        self.assertEqual(r["count"], 2)
        self.assertEqual(r["status"], "SUCCEEDED")
        for url, _kw in calls:
            self.assertNotIn("test-token-xyz", url)
        self.assertIn("api.apify.com/v2/acts/some~actor/runs?waitForFinish=5", calls[0][0])
        self.assertEqual(calls[0][1]["headers"]["Authorization"], "Bearer test-token-xyz")
        self.assertEqual(calls[0][1]["method"], "POST")
        self.assertIn("datasets/ds1/items", calls[1][0])
        self.assertIn("limit=10", calls[1][0])

    def test_running_poll_then_succeeded(self) -> None:
        seq = [
            (200, {"data": {"id": "run9", "status": "RUNNING"}}),
            (200, {"data": {"id": "run9", "status": "SUCCEEDED", "defaultDatasetId": "ds9"}}),
            (200, [{"text": "done"}]),
        ]
        with patch.dict(os.environ, {"APIFY_TOKEN": "tok"}), \
                patch.object(omni_fetch, "_http_json", side_effect=seq) as http, \
                patch("time.sleep"):
            r = run_apify_actor("a~b", {}, wait_s=30)
        self.assertTrue(r["ok"])
        self.assertEqual(http.call_count, 3)
        self.assertIn("actor-runs/run9", http.call_args_list[1].args[0])

    def test_failed_status_is_clear_error(self) -> None:
        seq = [(200, {"data": {"id": "r1", "status": "FAILED"}})]
        with patch.dict(os.environ, {"APIFY_TOKEN": "tok"}), \
                patch.object(omni_fetch, "_http_json", side_effect=seq):
            r = run_apify_actor("a~b", {}, wait_s=5)
        self.assertFalse(r["ok"])
        self.assertIn("FAILED", r["error"])

    def test_missing_token_no_http_call(self) -> None:
        with patch.object(omni_fetch, "_load_secret", return_value=""), \
                patch.object(omni_fetch, "_http_json") as http:
            r = run_apify_actor("a~b", {}, wait_s=5)
        http.assert_not_called()
        self.assertFalse(r["ok"])
        self.assertIn("APIFY_TOKEN", r["error"])


class TestTriage(_PathsCase):
    _ITEMS = [{"id": 0, "text": "python asyncio internals"}, {"id": 1, "text": "confidence trap item"},
              {"id": 2, "text": "unrelated cooking"}, {"id": 3, "text": "python performance notes"}]

    @staticmethod
    def _fake_decide(input_text, questions, **_kw):  # noqa: ANN001
        answers = {
            "i0": {"noul": 0.9, "confidence": 0.1},
            "i1": {"confidence": 0.99},  # no noul -> must be dropped (noul-first invariant)
            "i2": {"noul": 0.3},
            "i3": {"noul": 0.7},
        }
        return {"ok": True, "answers": {k: answers[k] for k in questions if k in answers}}

    def test_noul_first_filter_and_sort_via_decisions_patch(self) -> None:
        captured: dict = {}

        def fake(input_text, questions, **kw):  # noqa: ANN001
            captured["text"] = input_text
            captured["questions"] = questions
            return self._fake_decide(input_text, questions, **kw)

        with patch("omega_core.decisions.decide", fake):
            r = triage_items(self._ITEMS, "relevant to python", min_score=0.5)
        self.assertTrue(r["ok"])
        self.assertEqual(r["total"], 4)
        self.assertEqual(r["kept"], 2)
        self.assertEqual(r["output_tokens"], 0)
        self.assertEqual([i["id"] for i in r["items"]], [0, 3])  # sorted desc by noul
        self.assertNotIn(1, [i["id"] for i in r["items"]])  # confidence-only item dropped
        self.assertEqual(captured["questions"]["i0"]["instructions"],
                         "Does item [I0] satisfy: relevant to python")
        self.assertIn("[I1]", captured["text"])

    def test_noul_first_via_module_alias_patch(self) -> None:
        with patch.object(omni_fetch, "decide", self._fake_decide):
            r = triage_items(self._ITEMS, "relevant to python", min_score=0.5)
        self.assertEqual([i["id"] for i in r["items"]], [0, 3])

    def test_batches_and_empty(self) -> None:
        calls: list[list[str]] = []

        def fake(_text, questions, **_kw):  # noqa: ANN001
            calls.append(list(questions.keys()))
            return {"ok": True, "answers": {k: {"noul": 0.9} for k in questions}}

        with patch.object(omni_fetch, "decide", fake):
            r = triage_items([{"text": "a"}, {"text": "b"}, {"text": "c"}], "anything", batch_size=2)
        self.assertEqual(calls, [["i0", "i1"], ["i2"]])
        self.assertEqual(r["kept"], 3)
        with patch.object(omni_fetch, "decide", fake):
            empty = triage_items([], "anything")
        self.assertEqual((empty["ok"], empty["kept"], empty["total"]), (True, 0, 0))


class TestOtherSearch(_PathsCase):
    def test_search_hn(self) -> None:
        payload = {"hits": [{"objectID": "42", "title": "HN Post", "url": "https://ex.com/a",
                             "author": "pg", "points": 77, "created_at": "2026-12-01T00:00:00Z",
                             "story_text": "<p>body</p>"}]}
        with patch.object(omni_fetch, "_http_json", return_value=(200, payload)) as http:
            r = search_hn("sqlite wal", days=30, max_items=5)
        url = http.call_args.args[0]
        self.assertIn("hn.algolia.com/api/v1/search_by_date", url)
        self.assertIn("created_at_i%3E", url)
        self.assertTrue(r["ok"])
        self.assertEqual(r["items"][0]["points"], 77)
        self.assertEqual(r["items"][0]["title"], "HN Post")

    def test_search_github_repositories_and_issues(self) -> None:
        payload = {"items": [{"full_name": "o/r", "description": "desc", "html_url": "https://github.com/o/r",
                              "owner": {"login": "o"}, "stargazers_count": 123, "created_at": "2026-01-01"}]}
        with patch.object(omni_fetch, "_http_json", return_value=(200, payload)) as http:
            r = search_github("sqlite", kind="repositories", max_items=3)
        self.assertIn("api.github.com/search/repositories", http.call_args.args[0])
        self.assertEqual(r["items"][0]["stars"], 123)
        with patch.object(omni_fetch, "_http_json", return_value=(200, {"items": []})) as http2:
            search_github("bug", kind="issues")
        self.assertIn("api.github.com/search/issues", http2.call_args.args[0])

    def test_search_arxiv_atom(self) -> None:
        xml = (
            '<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
            "<id>http://arxiv.org/abs/2601.00001</id><title>Paper Title</title>"
            "<summary>Abstract body here</summary><published>2026-01-02T00:00:00Z</published>"
            "<author><name>Jane Doe</name></author></entry></feed>"
        )
        with patch.object(omni_fetch, "_fetch_raw",
                          return_value=_raw(xml.encode(), 200, "https://export.arxiv.org/api/query", "application/atom+xml")) as fetch:
            r = search_arxiv("attention heads", max_items=5)
        self.assertIn("export.arxiv.org/api/query", fetch.call_args.args[0])
        self.assertTrue(r["ok"])
        self.assertEqual(r["items"][0]["title"], "Paper Title")
        self.assertEqual(r["items"][0]["author"], "Jane Doe")
        self.assertEqual(r["items"][0]["url"], "http://arxiv.org/abs/2601.00001")


class TestHttpJsonStdlib(_PathsCase):
    def test_http_json_via_patched_urlopen(self) -> None:
        resp = MagicMock()
        entered = resp.__enter__.return_value
        entered.read.return_value = b'{"ok": true}'
        entered.status = 200
        with patch("urllib.request.urlopen", return_value=resp):
            status, data = omni_fetch._http_json("https://api.example/x", timeout=5)
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True})


if __name__ == "__main__":
    unittest.main()
