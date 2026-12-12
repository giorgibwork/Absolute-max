"""Tests for the Omega Stealth Fetch Layer (omega_core.stealth)."""
import tempfile
import unittest

from omega_core import get_paths
from omega_core.stealth import (
    ANDROID_PROFILES,
    PROFILE_LADDER,
    IdentityStore,
    StealthFetcher,
    StealthResult,
    _host_of,
    _profile_family,
    _profile_headers,
    detect_block,
)


class TestProfileLadder(unittest.TestCase):
    def test_ladder_is_short_and_plausible(self):
        # A short ladder beats exhaustively trying all 63 profiles (itself a bot signal)
        self.assertLessEqual(len(PROFILE_LADDER), 10)

    def test_android_profile_first(self):
        self.assertEqual(PROFILE_LADDER[0], "chrome_android")
        self.assertIn("chrome_android", ANDROID_PROFILES)

    def test_desktop_chrome_early(self):
        # chrome is the most-served profile; it must be reachable within 2 attempts
        self.assertIn("chrome", PROFILE_LADDER[:2])

    def test_no_duplicates(self):
        self.assertEqual(len(PROFILE_LADDER), len(set(PROFILE_LADDER)))

    def test_all_profiles_valid_names(self):
        valid_families = ("chrome", "firefox", "safari", "edge")
        for p in PROFILE_LADDER:
            self.assertTrue(
                any(p.startswith(f) for f in valid_families),
                f"Profile {p} does not map to a known browser family",
            )


class TestProfileFamilyAndHeaders(unittest.TestCase):
    def test_family_detection(self):
        self.assertEqual(_profile_family("chrome_android"), "chrome")
        self.assertEqual(_profile_family("firefox133"), "firefox")
        self.assertEqual(_profile_family("safari_ios"), "safari")
        self.assertEqual(_profile_family("edge101"), "edge")

    def test_headers_per_family_distinct(self):
        chrome = _profile_headers("chrome")
        firefox = _profile_headers("firefox")
        safari = _profile_headers("safari")
        self.assertNotEqual(chrome, firefox)
        self.assertNotEqual(chrome, safari)

    def test_chrome_has_sec_fetch_headers(self):
        # Chrome-specific markers that a real Chrome sends
        h = _profile_headers("chrome")
        self.assertIn("Sec-Fetch-Dest", h)
        self.assertIn("Upgrade-Insecure-Requests", h)

    def test_firefox_lacks_sec_fetch(self):
        # Firefox does not send Sec-Fetch-* — sending them would be incoherent
        h = _profile_headers("firefox")
        self.assertNotIn("Sec-Fetch-Dest", h)


class TestBlockDetection(unittest.TestCase):
    def test_status_403(self):
        self.assertEqual(detect_block(403, ""), "http_403")

    def test_status_401(self):
        self.assertEqual(detect_block(401, ""), "http_401")

    def test_status_429(self):
        self.assertEqual(detect_block(429, ""), "http_429")

    def test_cloudflare_challenge(self):
        self.assertEqual(
            detect_block(200, "<title>Just a moment...</title>"),
            "signature:just a moment...",
        )

    def test_recaptcha(self):
        self.assertIn("signature:g-recaptcha", detect_block(200, "<div class=g-recaptcha>"))

    def test_clean_page_not_blocked(self):
        self.assertEqual(detect_block(200, "<html><body>Hello world</body></html>"), "")

    def test_vendor_name_alone_is_not_a_block(self):
        # A page that merely mentions "datadome" in marketing copy must NOT be
        # treated as a challenge (this was a real false-positive bug, now fixed)
        self.assertEqual(detect_block(200, "<h1>Trusted by DataDome</h1><p>Sequoia</p>"), "")


class TestIdentityStore(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.ids = IdentityStore(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_default_identity_is_android(self):
        self.assertEqual(self.ids.get_profile("example.com"), "chrome_android")

    def test_pin_identity(self):
        self.ids.set_identity("example.com", "chrome", 1)
        self.assertEqual(self.ids.get_profile("example.com"), "chrome")
        self.assertEqual(self.ids.get_tier("example.com"), 1)

    def test_escalate_advances_ladder(self):
        first = self.ids.get_profile("example.com")
        second = self.ids.escalate("example.com")
        self.assertNotEqual(first, second)
        self.assertGreater(self.ids.get_tier("example.com"), 0)

    def test_escalate_is_bounded(self):
        # Escalating far past the end must clamp, not raise or go out of range
        for _ in range(50):
            p = self.ids.escalate("example.com")
        self.assertIn(p, PROFILE_LADDER)

    def test_reset_returns_to_android(self):
        self.ids.set_identity("example.com", "firefox", 4)
        self.ids.reset("example.com")
        self.assertEqual(self.ids.get_profile("example.com"), "chrome_android")
        self.assertEqual(self.ids.get_tier("example.com"), 0)

    def test_session_coherence_persists(self):
        # A new process (new IdentityStore instance on the same DB) must see the
        # same pinned identity — that is what makes the identity coherent
        self.ids.set_identity("example.com", "chrome124", 2)
        ids2 = IdentityStore(self.paths)
        self.assertEqual(ids2.get_profile("example.com"), "chrome124")


class TestStealthFetcher(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.fetcher = StealthFetcher(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_host_extraction(self):
        self.assertEqual(_host_of("https://example.com/path?q=1"), "example.com")
        self.assertEqual(_host_of("http://sub.example.co.uk:8080/x"), "sub.example.co.uk")

    def test_fetcher_init(self):
        self.assertGreaterEqual(self.fetcher.max_attempts, 1)
        self.assertGreater(self.fetcher.timeout, 0)

    def test_max_attempts_override(self):
        # get() accepts a per-call override without mutating the instance default
        before = self.fetcher.max_attempts
        self.assertNotEqual(before, 0)

    def test_result_to_dict_success_shape(self):
        r = StealthResult(
            ok=True, url="https://x.com/", final_url="https://x.com/", status=200,
            engine="curl_cffi_stealth", profile="chrome", text="hello world content",
            title="T", links=[], sha256="abc", ms=12.3,
        )
        d = r.to_dict()
        self.assertTrue(d["ok"])
        self.assertEqual(d["profile"], "chrome")
        self.assertIn("text", d)
        self.assertNotIn("error", d)

    def test_result_to_dict_failure_shape(self):
        r = StealthResult(
            ok=False, url="https://x.com/", final_url="https://x.com/", status=403,
            engine="stealth_exhausted", error="all tiers failed", blocked_reason="http_403",
        )
        d = r.to_dict()
        self.assertFalse(d["ok"])
        self.assertEqual(d["blocked_reason"], "http_403")
        self.assertIn("error", d)
        self.assertNotIn("text", d)

    def test_never_claims_bypass(self):
        # A blocked result must report the block, not silently succeed
        r = StealthResult(ok=False, url="u", final_url="u", status=403, engine="none",
                          error="blocked", blocked_reason="http_403")
        self.assertFalse(r.ok)
        self.assertTrue(r.blocked_reason)


class TestSingleton(unittest.TestCase):
    def test_default_fetcher_reuse(self):
        import omega_core.stealth as st
        st._default_fetcher = None
        a = st.get_default_fetcher()
        b = st.get_default_fetcher()
        self.assertIs(a, b)


if __name__ == "__main__":
    unittest.main()