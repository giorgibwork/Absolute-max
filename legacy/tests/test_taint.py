"""Tests for ActiveSec Taint Lattice & Capability Tokens (arXiv:2611.13960)."""
import unittest
import tempfile

from omega_core.taint import (
    TaintMark,
    TRUST_UNTRUSTED,
    TRUST_TRUSTED,
    TRUST_VERIFIED,
    SENS_PUBLIC,
    SENS_SENSITIVE,
    SENS_SECRET,
    taint_from_source,
    CapabilityToken,
    CapabilityTokenManager,
    ProvenanceLedger,
    ProvenanceEntry,
)
from omega_core import get_paths


class TestTaintMark(unittest.TestCase):
    def test_dominates(self):
        a = TaintMark(trust=TRUST_VERIFIED, sens=SENS_SECRET)
        b = TaintMark(trust=TRUST_TRUSTED, sens=SENS_SENSITIVE)
        self.assertTrue(a.dominates(b))
        self.assertFalse(b.dominates(a))

    def test_join(self):
        a = TaintMark(trust=TRUST_TRUSTED, sens=SENS_PUBLIC)
        b = TaintMark(trust=TRUST_UNTRUSTED, sens=SENS_SECRET)
        c = a.join(b)
        self.assertEqual(c.trust, TRUST_TRUSTED)
        self.assertEqual(c.sens, SENS_SECRET)

    def test_clamp(self):
        t = TaintMark(trust=99, sens=-5)
        self.assertEqual(t.trust, TRUST_VERIFIED)
        self.assertEqual(t.sens, SENS_PUBLIC)


class TestTaintFromSource(unittest.TestCase):
    def test_user_explicit_trusted(self):
        t = taint_from_source("user_explicit", "local://cli")
        self.assertEqual(t.trust, TRUST_TRUSTED)
        self.assertEqual(t.sens, SENS_PUBLIC)

    def test_web_source_untrusted(self):
        t = taint_from_source("web_source", "https://example.com")
        self.assertEqual(t.trust, TRUST_UNTRUSTED)
        self.assertEqual(t.sens, SENS_PUBLIC)

    def test_secret_origin(self):
        t = taint_from_source("user_explicit", "https://example.com/.mcp_secret")
        self.assertEqual(t.trust, TRUST_TRUSTED)
        self.assertEqual(t.sens, SENS_SECRET)


class TestCapabilityToken(unittest.TestCase):
    def test_satisfies(self):
        token = CapabilityToken(
            token_id="CAP-001",
            action_class="SHELL",
            ring_required=2,
            caveats=[],
            signature="sig",
        )
        self.assertTrue(token.satisfies("SHELL", 2))
        self.assertTrue(token.satisfies("SHELL", 3))
        self.assertFalse(token.satisfies("SHELL", 1))  # ring too low
        self.assertFalse(token.satisfies("WRITE", 2))  # wrong action

    def test_expired(self):
        token = CapabilityToken(
            token_id="CAP-002",
            action_class="READ",
            ring_required=0,
            caveats=[],
            signature="sig",
            issued_at=1,
            ttl_s=1,
        )
        import time
        time.sleep(1.1)
        self.assertTrue(token.is_expired())
        self.assertFalse(token.satisfies("READ", 0))


class TestCapabilityTokenManager(unittest.TestCase):
    def test_issue_and_verify(self):
        paths = get_paths(omega_home=tempfile.mkdtemp())
        mgr = CapabilityTokenManager(paths, secret="test-secret")
        token = mgr.issue(action_class="SHELL", ring_required=2, caveats=["path:/tmp/foo"])
        self.assertTrue(mgr.verify(token))

    def test_wrong_secret_rejects(self):
        paths = get_paths(omega_home=tempfile.mkdtemp())
        mgr1 = CapabilityTokenManager(paths, secret="secret-a")
        mgr2 = CapabilityTokenManager(paths, secret="secret-b")
        token = mgr1.issue(action_class="READ", ring_required=0)
        self.assertFalse(mgr2.verify(token))

    def test_attenuate_raises_ring(self):
        paths = get_paths(omega_home=tempfile.mkdtemp())
        mgr = CapabilityTokenManager(paths, secret="s")
        token = mgr.issue(action_class="SHELL", ring_required=0)
        attenuated = mgr.attenuate(token, "path:/restricted")
        self.assertGreaterEqual(attenuated.ring_required, token.ring_required)


class TestProvenanceLedger(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.ledger = ProvenanceLedger(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_record_and_get_taint(self):
        entry = self.ledger.record(
            fact_id="fact-1",
            content="some content",
            source_id="src-1",
            origin_uri="https://example.com",
            source_class="web_source",
        )
        self.assertEqual(entry.source_id, "src-1")
        self.assertEqual(entry.taint_mark.trust, 0)  # untrusted

        taint = self.ledger.get_taint("fact-1")
        self.assertIsNotNone(taint)
        self.assertEqual(taint.trust, 0)

    def test_cannot_promote_untrusted_to_trusted(self):
        self.ledger.record(
            fact_id="fact-1",
            content="web content",
            source_id="src-1",
            origin_uri="https://example.com",
            source_class="web_source",
        )
        # Cannot promote untrusted (trust=0) to verified (trust=2)
        self.assertFalse(self.ledger.can_promote("fact-1", target_trust=2, target_sens=0))

    def test_can_promote_verified(self):
        self.ledger.record(
            fact_id="fact-1",
            content="verified content",
            source_id="src-1",
            origin_uri="local://cli",
            source_class="user_explicit",
        )
        # Trusted (trust=1) cannot be promoted to verified (trust=2)
        self.assertFalse(self.ledger.can_promote("fact-1", target_trust=2, target_sens=0))

    def test_secret_laundering_blocked(self):
        self.ledger.record(
            fact_id="fact-1",
            content="secret",
            source_id="src-1",
            origin_uri="https://evil.com/.mcp_secret",
            source_class="web_source",
        )
        # Secret content from untrusted source cannot be promoted
        self.assertFalse(self.ledger.can_promote("fact-1", target_trust=2, target_sens=2))


if __name__ == "__main__":
    unittest.main()
