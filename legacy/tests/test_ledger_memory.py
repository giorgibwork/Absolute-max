"""Tests for LEDGER — Auditable Agent Memory Under Change (arXiv:2611.20927)."""
import unittest
import tempfile

from omega_core.ledger_memory import (
    LedgerMemory,
    LedgerFact,
    ledger_propose,
    ledger_get_current,
    ledger_delete,
)
from omega_core import get_paths


class TestLedgerFact(unittest.TestCase):
    def test_is_current(self):
        f = LedgerFact(
            fact_id="LF-1",
            claim="test claim",
            source_id="src-1",
            origin_uri="local://cli",
            validity_start=1000,
            validity_end=None,
            current_value="value-1",
        )
        self.assertTrue(f.is_current(now=2000))
        self.assertFalse(f.is_current(now=500))

    def test_is_current_with_end(self):
        f = LedgerFact(
            fact_id="LF-1",
            claim="test claim",
            source_id="src-1",
            origin_uri="local://cli",
            validity_start=1000,
            validity_end=2000,
            current_value="value-1",
        )
        self.assertTrue(f.is_current(now=1500))
        self.assertFalse(f.is_current(now=2500))


class TestLedgerMemory(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.ledger = LedgerMemory(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_propose_and_get_current(self):
        fid = self.ledger.propose_fact(
            claim="polymarket odds",
            source_id="src-1",
            origin_uri="https://polymarket.com",
            proposed_value="0.65",
        )
        val = self.ledger.get_current_value("polymarket odds")
        self.assertEqual(val, "0.65")

    def test_supersede_existing(self):
        fid1 = self.ledger.propose_fact(
            claim="odds", source_id="s1", origin_uri="u1", proposed_value="0.5",
        )
        fid2 = self.ledger.propose_fact(
            claim="odds", source_id="s2", origin_uri="u2", proposed_value="0.7",
        )
        # Current value should be the most recent
        val = self.ledger.get_current_value("odds")
        self.assertEqual(val, "0.7")

    def test_delete_fact(self):
        fid = self.ledger.propose_fact(
            claim="temp", source_id="s1", origin_uri="u1", proposed_value="temp-val",
        )
        self.assertEqual(self.ledger.get_current_value("temp"), "temp-val")
        result = self.ledger.delete_fact(fid)
        self.assertTrue(result)
        self.assertIsNone(self.ledger.get_current_value("temp"))

    def test_delete_nonexistent(self):
        result = self.ledger.delete_fact("LF-nonexistent")
        self.assertFalse(result)

    def test_resolve_conflicts(self):
        self.ledger.propose_fact(claim="c", source_id="s1", origin_uri="u1", proposed_value="v1")
        self.ledger.propose_fact(claim="c", source_id="s2", origin_uri="u2", proposed_value="v2")
        resolution = self.ledger.resolve_conflicts("c")
        self.assertEqual(resolution["current_value"], "v2")  # most recent wins
        self.assertGreaterEqual(len(resolution["conflicts"]), 2)  # both facts
        winners = [c for c in resolution["conflicts"] if c["is_winner"]]
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners[0]["value"], "v2")

    def test_list_facts(self):
        self.ledger.propose_fact(claim="a", source_id="s1", origin_uri="u1", proposed_value="va")
        self.ledger.propose_fact(claim="b", source_id="s2", origin_uri="u2", proposed_value="vb")
        facts = self.ledger.list_facts()
        self.assertEqual(len(facts), 2)


class TestLedgerConvenience(unittest.TestCase):
    def test_ledger_propose(self):
        fid = ledger_propose(
            claim="test", source_id="s", origin_uri="u", proposed_value="v",
        )
        self.assertIsNotNone(fid)

    def test_ledger_get_current(self):
        fid = ledger_propose(
            claim="claim-1", source_id="s", origin_uri="u", proposed_value="val-1",
        )
        val = ledger_get_current("claim-1")
        self.assertEqual(val, "val-1")

    def test_ledger_delete(self):
        fid = ledger_propose(
            claim="claim-2", source_id="s", origin_uri="u", proposed_value="val-2",
        )
        result = ledger_delete(fid)
        self.assertTrue(result)
        self.assertIsNone(ledger_get_current("claim-2"))


if __name__ == "__main__":
    unittest.main()
