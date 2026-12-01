"""Tests for State-Transfer Auditing (arXiv:2611.23346)."""
import unittest
import tempfile
import os

from omega_core.state_transfer import StateTransferAudit, TransferRecord, get_default_audit
from omega_core import get_paths


class TestTransferRecord(unittest.TestCase):
    def test_record_creation(self):
        r = TransferRecord(
            transfer_id="XFER-001",
            from_store="context",
            to_store="session",
            content_hash="abc123",
            content_summary="summary",
            deterministic_ok=True,
            timestamp=1000,
            prev_hash="genesis",
        )
        d = r.to_dict()
        self.assertEqual(d["transfer_id"], "XFER-001")
        self.assertEqual(d["from_store"], "context")
        self.assertTrue(d["deterministic_ok"])

    def test_record_line(self):
        r = TransferRecord(
            transfer_id="XFER-001",
            from_store="context",
            to_store="session",
            content_hash="abc123",
            content_summary="summary",
            deterministic_ok=True,
            timestamp=1000,
            prev_hash="genesis",
        )
        line = r.to_line()
        parsed = __import__("json").loads(line)
        self.assertEqual(parsed["transfer_id"], "XFER-001")


class TestStateTransferAudit(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.audit = StateTransferAudit(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_record_and_verify_chain(self):
        r1 = self.audit.record_transfer(
            from_store="context",
            to_store="session",
            content="hello world",
            deterministic_ok=True,
        )
        r2 = self.audit.record_transfer(
            from_store="session",
            to_store="memory",
            content="more data",
            deterministic_ok=True,
        )
        chain = self.audit.verify_chain()
        self.assertTrue(chain["ok"])
        self.assertEqual(chain["checked"], 2)

    def test_chain_detects_tampering(self):
        self.audit.record_transfer(from_store="a", to_store="b", content="x", deterministic_ok=True)
        self.audit.record_transfer(from_store="b", to_store="c", content="y", deterministic_ok=True)

        # Tamper with the first record's content_hash directly in DB
        conn = self.audit._connect()
        try:
            conn.execute(
                "UPDATE state_transfer_audit SET content_hash = 'tampered' WHERE transfer_id = ?",
                # Get the first record
                (self.audit.list_recent(1)[0]["transfer_id"],),
            )
            conn.commit()
        finally:
            conn.close()

        chain = self.audit.verify_chain()
        self.assertFalse(chain["ok"])
        self.assertIsNotNone(chain["broken_at"])

    def test_stats(self):
        self.audit.record_transfer(from_store="a", to_store="b", content="x", deterministic_ok=True)
        stats = self.audit.get_stats()
        self.assertEqual(stats["total_records"], 1)
        self.assertTrue(stats["chain_ok"])

    def test_deterministic_failure_recorded(self):
        self.audit.record_transfer(from_store="a", to_store="b", content="x", deterministic_ok=False)
        stats = self.audit.get_stats()
        self.assertEqual(stats["deterministic_failures"], 1)


class TestDefaultAudit(unittest.TestCase):
    def test_default_audit_creation(self):
        paths = get_paths(omega_home=tempfile.mkdtemp())
        audit = get_default_audit(paths)
        self.assertIsInstance(audit, StateTransferAudit)
        # Calling again returns same instance
        audit2 = get_default_audit(paths)
        self.assertIs(audit, audit2)


if __name__ == "__main__":
    unittest.main()
