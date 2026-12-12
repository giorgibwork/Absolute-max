"""Tests for the Conflict Visibility Protocol (arXiv:2611.22245)."""
import unittest
import tempfile

from omega_core.conflict import (
    ConflictVisibilityProtocol,
    ConflictPair,
    Handoff,
    get_default_protocol,
)
from omega_core import get_paths


class TestConflictFlagging(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.cv = ConflictVisibilityProtocol(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_flag_preserves_both_sides(self):
        cp = self.cv.flag_conflict(
            claim_a="2 buffers reduces latency",
            claim_b="2 buffers causes stalls",
            source_a="blog_a",
            source_b="live_dumpsys",
            verification_a="partial",
            verification_b="verified",
        )
        self.assertEqual(cp.claim_a, "2 buffers reduces latency")
        self.assertEqual(cp.claim_b, "2 buffers causes stalls")
        # Both sides stored, neither collapsed
        got = self.cv.get_conflict(cp.conflict_id)
        self.assertEqual(got["verification_b"], "verified")

    def test_list_and_resolve(self):
        self.cv.flag_conflict(claim_a="a", claim_b="b", source_a="s1", source_b="s2")
        open_c = self.cv.list_conflicts(status="OPEN")
        self.assertEqual(len(open_c), 1)
        cid = open_c[0]["conflict_id"]
        self.assertTrue(self.cv.resolve_conflict(cid, "RESOLVED"))
        self.assertEqual(len(self.cv.list_conflicts(status="OPEN")), 0)
        self.assertEqual(len(self.cv.list_conflicts(status="RESOLVED")), 1)

    def test_invalid_status_rejected(self):
        cp = self.cv.flag_conflict(claim_a="a", claim_b="b", source_a="s1", source_b="s2")
        self.assertFalse(self.cv.resolve_conflict(cp.conflict_id, "BOGUS"))


class TestDualReporting(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.cv = ConflictVisibilityProtocol(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_complete_dual_report(self):
        cp = self.cv.flag_conflict(claim_a="A", claim_b="B", source_a="s1", source_b="s2")
        h = self.cv.register_handoff(
            from_agent="worker1",
            to_agent="lead",
            claims_seen=["A", "B", "unrelated"],
            claims_reported=["A", "B"],
            conflict_pairs=[cp.conflict_id],
        )
        self.assertTrue(h.dual_report_complete)
        self.assertFalse(h.collapsed_before_lead)

    def test_missing_side_flagged_non_compliant(self):
        cp = self.cv.flag_conflict(claim_a="A", claim_b="B", source_a="s1", source_b="s2")
        h = self.cv.register_handoff(
            from_agent="worker1",
            to_agent="lead",
            claims_seen=["A", "B"],
            claims_reported=["A"],  # B lost in the handoff!
            conflict_pairs=[cp.conflict_id],
        )
        self.assertFalse(h.dual_report_complete)
        # Worker SAW B but did not report it -> that is a collapse, the central
        # failure point the paper identifies
        self.assertTrue(h.collapsed_before_lead)

    def test_no_conflicts_means_compliant(self):
        h = self.cv.register_handoff(
            from_agent="w", to_agent="l", claims_seen=["x"], claims_reported=["x"]
        )
        self.assertTrue(h.dual_report_complete)
        self.assertTrue(self.cv._non_compliant_handoffs() == [] or h.handoff_id not in [x["handoff_id"] for x in self.cv._non_compliant_handoffs()])


class TestLeadConflictCheck(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.cv = ConflictVisibilityProtocol(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_proceed_when_clean(self):
        r = self.cv.lead_conflict_check("m1", ["claim"])
        self.assertEqual(r["verdict"], "proceed")

    def test_surface_required_with_open_conflict(self):
        self.cv.flag_conflict(claim_a="A", claim_b="B", source_a="s1", source_b="s2", mission_id="m1")
        r = self.cv.lead_conflict_check("m1", ["A"])
        self.assertEqual(r["verdict"], "surface_required")
        self.assertGreaterEqual(len(r["conflicts"]), 1)

    def test_blocked_on_non_compliant_handoff(self):
        cp = self.cv.flag_conflict(claim_a="A", claim_b="B", source_a="s1", source_b="s2", mission_id="m1")
        self.cv.register_handoff(
            from_agent="w", to_agent="l",
            claims_seen=["A", "B"], claims_reported=["A"], conflict_pairs=[cp.conflict_id],
        )
        r = self.cv.lead_conflict_check("m1", ["A"])
        self.assertEqual(r["verdict"], "blocked")

    def test_resolved_conflict_allows_proceed(self):
        self.cv.flag_conflict(claim_a="A", claim_b="B", source_a="s1", source_b="s2", mission_id="m1")
        open_c = self.cv.list_conflicts(mission_id="m1", status="OPEN")[0]
        self.cv.resolve_conflict(open_c["conflict_id"], "RESOLVED")
        r = self.cv.lead_conflict_check("m1", ["A"])
        self.assertEqual(r["verdict"], "proceed")


class TestStats(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.cv = ConflictVisibilityProtocol(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_stats_shape(self):
        st = self.cv.handoff_stats()
        self.assertIn("handoffs_total", st)
        self.assertIn("compliant_rate", st)
        self.assertIn("collapsed_before_lead", st)


class TestSingleton(unittest.TestCase):
    def test_default_protocol(self):
        import omega_core.conflict as m
        m._default = None
        a = m.get_default_protocol()
        b = m.get_default_protocol()
        self.assertIs(a, b)


if __name__ == "__main__":
    unittest.main()