#!/usr/bin/env python3
"""Live unmocked verification tests for native ARM64 Camoufox Tier-2 fallback."""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from omega_core import camoufox_tier2, scrapling_daemon


class _EmptyJSShellHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/js-shell":
            html = (
                "<!doctype html><html><head><title>JS Shell</title></head>"
                "<body><div id='app'></div>"
                "<script>setTimeout(function(){"
                "document.getElementById('app').innerText = "
                "'CAMOUFOX_LIVE_JS_RENDERED_OK: Redmi K70 vermeer HyperOS verified content payload.';"
                "document.title = 'JS Rendered Ready';"
                "}, 250);</script></body></html>"
            )
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/plain-ok":
            html = (
                "<!doctype html><html><head><title>Plain OK</title></head><body><article>"
                + ("Fast Tier 1 static article content with plenty of visible text. " * 6)
                + "</article></body></html>"
            )
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


class TestCamoufoxTier2Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._srv = HTTPServer(("127.0.0.1", 0), _EmptyJSShellHandler)
        cls._port = int(cls._srv.server_address[1])
        cls._thread = threading.Thread(target=cls._srv.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        camoufox_tier2.stop("test_teardown")
        cls._srv.shutdown()
        cls._srv.server_close()

    def test_01_escalation_policy_and_idle_clamp(self) -> None:
        for code in (403, 429, 503):
            esc, reason = camoufox_tier2.should_escalate_to_tier2(code, f"http_{code}", useful=False)
            self.assertTrue(esc, f"Expected escalation for HTTP {code}")
            self.assertTrue(reason)
        for br in ("cloudflare_challenge", "captcha_wall", "empty_or_thin_shell", "login_or_js_wall"):
            esc, reason = camoufox_tier2.should_escalate_to_tier2(200, br, useful=False)
            self.assertTrue(esc, f"Expected escalation for {br}")
            self.assertEqual(reason, br)

        self.assertEqual(camoufox_tier2.should_escalate_to_tier2(200, "", useful=True), (False, ""))
        for code in (200, 400, 401, 404, 410):
            esc, _ = camoufox_tier2.should_escalate_to_tier2(
                code, f"http_{code}" if code >= 400 else "", useful=(code == 200)
            )
            self.assertFalse(esc, f"Must not escalate on HTTP {code}")

        mgr = camoufox_tier2.get_camoufox_manager()
        old_idle = mgr.idle_timeout_s
        try:
            self.assertEqual(mgr.set_idle_timeout(9999.0), 180.0)
            self.assertEqual(mgr.set_idle_timeout(120.0), 120.0)
        finally:
            mgr.set_idle_timeout(old_idle)

    def test_02_version_passes(self) -> None:
        self.assertTrue(camoufox_tier2.get_camoufox_manager().is_installed(), "Camoufox is not installed in ~/browsers/camoufox")
        ver = camoufox_tier2.run_camoufox_version()
        print("CAMOUFOX_VERSION_RECEIPT:", json.dumps(ver, ensure_ascii=False))
        self.assertTrue(ver.get("ok"), f"camoufox --version failed: {ver}")
        self.assertTrue(str(ver.get("version") or "").strip())

    def test_03_tier1_plain_ok_never_starts_camoufox(self) -> None:
        camoufox_tier2.stop("pre_lazy_check")
        url = f"http://127.0.0.1:{self._port}/plain-ok"
        res = scrapling_daemon.fetch_with_tier2(url, timeout_s=5, allow_tier2=True)
        st = camoufox_tier2.status()
        print("TIER1_BYPASS_RECEIPT:", json.dumps({"tier2_used": res["tier2_used"], "status": res["status"], "engine": res["engine"], "camoufox_running": st["running"]}))
        self.assertEqual(res["status"], 200)
        self.assertTrue(res["useful"])
        self.assertFalse(res["tier2_used"])
        self.assertFalse(st["running"], "Lazy start violated: Camoufox started for plain 200 OK page!")

    def test_04_empty_js_shell_escalates_and_renders(self) -> None:
        url = f"http://127.0.0.1:{self._port}/js-shell"
        res = scrapling_daemon.fetch_with_tier2(url, timeout_s=5, allow_tier2=True, tier2_timeout_s=25)
        receipt = {
            "url": url,
            "tier1_status": res.get("tier1_status"),
            "tier1_block_reason": res.get("tier1_block_reason"),
            "tier2_used": res.get("tier2_used"),
            "tier2_reason": res.get("tier2_reason"),
            "final_status": res.get("status"),
            "final_engine": res.get("engine"),
            "title": res.get("title"),
            "visible_text_len": res.get("visible_text_len"),
            "marker_found": "CAMOUFOX_LIVE_JS_RENDERED_OK" in str(res.get("text") or ""),
            "error": res.get("tier2_error"),
        }
        print("JS_SHELL_ESCALATION_RECEIPT:", json.dumps(receipt, ensure_ascii=False))
        self.assertTrue(res.get("tier2_used"), f"Expected Tier-2 escalation: {receipt}")
        self.assertEqual(res.get("tier1_block_reason"), "empty_or_thin_shell")
        self.assertFalse(res.get("tier2_error"), f"Tier-2 errored instead of rendering: {receipt}")
        self.assertEqual(res.get("engine"), "camoufox_juggler", f"Expected Camoufox engine: {receipt}")
        self.assertGreater(int(res.get("visible_text_len") or 0), 20, f"JS did not render visible text: {receipt}")
        self.assertEqual(res.get("status"), 200)
        self.assertIn("CAMOUFOX_LIVE_JS_RENDERED_OK", str(res.get("text") or ""))

    def test_05_live_js_and_403_sites_receipts(self) -> None:
        # 1) Real public JS-rendered SPA (empty shell for HTTP, populated quotes after JS executes)
        # 2) Real external 403/bot-wall sites (V2EX & Zhihu) showing honest Tier-1 403 -> Tier-2 render/wall report
        targets = (
            "https://quotes.toscrape.com/js/",
            "https://www.v2ex.com/t/1000000",
            "https://www.zhihu.com/question/632404155",
        )
        receipts = []
        for url in targets:
            res = scrapling_daemon.fetch_with_tier2(url, timeout_s=8, allow_tier2=True, tier2_timeout_s=25)
            text = str(res.get("text") or "")
            rec = {
                "url": url,
                "tier1_status": res.get("tier1_status"),
                "tier1_engine": res.get("tier1_engine"),
                "tier1_block_reason": res.get("tier1_block_reason"),
                "tier2_used": res.get("tier2_used"),
                "tier2_reason": res.get("tier2_reason"),
                "tier2_elapsed_ms": res.get("tier2_elapsed_ms"),
                "final_status": res.get("status"),
                "final_engine": res.get("engine"),
                "useful": res.get("useful"),
                "block_reason": res.get("block_reason"),
                "title": str(res.get("title") or "")[:120],
                "visible_text_len": res.get("visible_text_len"),
                "html_bytes": len(text.encode("utf-8", errors="ignore")),
                "tier2_error": res.get("tier2_error"),
            }
            receipts.append(rec)
        print("LIVE_SITE_RECEIPTS:", json.dumps(receipts, indent=2, ensure_ascii=False))
        # External CN hosts: any site that hit Tier-1 403 MUST escalate cleanly to Tier-2
        # without error; sites that already returned useful HTTP 200 on Tier-1 must skip Tier-2.
        ext_cn = [r for r in receipts if "v2ex.com" in r["url"] or "zhihu.com" in r["url"]]
        blocked_t1 = [r for r in ext_cn if r["tier1_status"] in (403, 429, 503)]
        self.assertTrue(blocked_t1, f"Expected at least one live Tier-1 403 host: {ext_cn}")
        for r in blocked_t1:
            self.assertTrue(r["tier2_used"], f"Expected Tier-2 escalation on {r['tier1_status']}: {r}")
            self.assertFalse(r["tier2_error"], f"Tier-2 errored on {r['url']}: {r}")
            self.assertEqual(r["final_status"], 200, f"Tier-2 did not get HTTP 200 on {r['url']}: {r}")
            self.assertGreater(int(r["html_bytes"] or 0), 200, f"Tier-2 returned tiny body on {r['url']}: {r}")
        for r in ext_cn:
            if r["tier1_status"] == 200 and r["useful"]:
                self.assertFalse(r["tier2_used"], f"Lazy rule violated on useful Tier-1 200: {r}")
        # Live JS site quotes.toscrape.com/js/ must yield rendered quote text.
        js_rec = next(r for r in receipts if "quotes.toscrape.com" in r["url"])
        self.assertEqual(js_rec["final_status"], 200)
        self.assertGreater(int(js_rec["visible_text_len"] or 0), 200)

    def test_06_idle_auto_shutdown_reaps_process(self) -> None:
        mgr = camoufox_tier2.get_camoufox_manager()
        old_idle = mgr.idle_timeout_s
        mgr.set_idle_timeout(3.0)
        try:
            url = f"http://127.0.0.1:{self._port}/js-shell"
            res = mgr.fetch(url, timeout_s=20, wait_js_s=0.5)
            self.assertTrue(res.get("ok"), f"Warm fetch failed: {res}")
            st_alive = mgr.status()
            pid = st_alive.get("pid")
            self.assertTrue(st_alive.get("running"))
            self.assertIsInstance(pid, int)
            self.assertGreater(int(st_alive.get("rss_kb") or 0), 0)

            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if not mgr.is_running():
                    break
                time.sleep(0.5)
            st_after = mgr.status()
            print("IDLE_SHUTDOWN_RECEIPT:", json.dumps({"before": st_alive, "after": st_after}, ensure_ascii=False))
            self.assertFalse(st_after.get("running"), f"Camoufox did not auto-shutdown after idle: {st_after}")
            self.assertIsNone(st_after.get("pid"))
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid), 0)
        finally:
            mgr.set_idle_timeout(old_idle)


if __name__ == "__main__":
    unittest.main(verbosity=2)
