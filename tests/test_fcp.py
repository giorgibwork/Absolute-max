"""Tests for FCP — Formal Context Protocol (arXiv:2611.21679)."""
import unittest

from omega_core.fcp import (
    FormalizerEngine,
    FormalCheck,
    FCPReport,
    FCPVerifier,
    fcp_verify,
)


class TestFormalizerEngine(unittest.TestCase):
    def setUp(self):
        self.engine = FormalizerEngine("test-engine")

    def test_return_requirement_holds(self):
        c = self.engine.check_requirement("R1", "Function must return a value", "def f(): return 42")
        self.assertEqual(c.verdict, "holds")
        self.assertEqual(c.engine, "test-engine")

    def test_return_requirement_violated(self):
        c = self.engine.check_requirement("R1", "Function must return a value", "def f(): pass")
        self.assertEqual(c.verdict, "violated")
        self.assertIn("return", c.witness.lower())

    def test_error_handling_holds(self):
        c = self.engine.check_requirement("R2", "Must handle errors gracefully", "try: x = 1\nexcept: pass")
        self.assertEqual(c.verdict, "holds")

    def test_error_handling_violated(self):
        c = self.engine.check_requirement("R2", "Must handle errors gracefully", "x = 1 / 0")
        self.assertEqual(c.verdict, "violated")

    def test_test_requirement_question(self):
        c = self.engine.check_requirement("R3", "Must have tests", "def f(): return 1")
        self.assertEqual(c.verdict, "question")


class TestFCPVerifier(unittest.TestCase):
    def setUp(self):
        self.verifier = FCPVerifier()

    def test_all_hold(self):
        report = self.verifier.verify(
            artifact_id="ART-001",
            request_text="Write a function that returns a value and handles errors",
            requirements=[
                {"id": "R1", "text": "Function must return a value"},
                {"id": "R2", "text": "Must handle errors gracefully"},
            ],
            artifact="def f(): try: return 42\nexcept: return 0",
        )
        self.assertEqual(report.overall_verdict, "holds")
        self.assertTrue(report.agreement)

    def test_violated(self):
        report = self.verifier.verify(
            artifact_id="ART-002",
            request_text="Write a function that returns a value",
            requirements=[
                {"id": "R1", "text": "Function must return a value"},
            ],
            artifact="def f(): pass",
        )
        self.assertEqual(report.overall_verdict, "violated")
        self.assertFalse(report.agreement)

    def test_question(self):
        report = self.verifier.verify(
            artifact_id="ART-003",
            request_text="Write tested code",
            requirements=[
                {"id": "R1", "text": "Must have tests"},
            ],
            artifact="def f(): return 1",
        )
        self.assertEqual(report.overall_verdict, "question")


class TestFCPReport(unittest.TestCase):
    def test_to_dict(self):
        r = FCPReport(
            artifact_id="ART-1",
            request_text="test",
            overall_verdict="holds",
        )
        d = r.to_dict()
        self.assertEqual(d["artifact_id"], "ART-1")
        self.assertEqual(d["overall_verdict"], "holds")


def test_fcp_verify_convenience():
    report = fcp_verify(
        artifact_id="ART-C",
        request_text="do X",
        requirements=[{"id": "R1", "text": "must do X"}],
        artifact="does X",
    )
    assert isinstance(report, FCPReport)


if __name__ == "__main__":
    unittest.main()
