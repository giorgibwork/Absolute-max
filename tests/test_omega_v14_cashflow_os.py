"""Unit tests for OMEGA APEX v14.0 — UK-10K Autonomous Cashflow OS & Anti-Honeypot Sniper."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from omega_core import get_paths
from omega_core.bounty_sniper import _HONEYPOT_TITLE_RX, _SPAM_REPO_RX
from omega_core.cashflow_os import (
    _compute_ev_score,
    cashflow_status,
    evolve_cashflow,
    ingest_cloud_cashflow,
    log_cashflow_outcome,
    pitch_opportunity,
)


class TestOmegaV14CashflowOS(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or tempfile.gettempdir())
        self._old_home = os.environ.get("OMEGA_HOME")
        os.environ["OMEGA_HOME"] = self._tmp.name
        self.paths = get_paths()

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("OMEGA_HOME", None)
        else:
            os.environ["OMEGA_HOME"] = self._old_home
        self._tmp.cleanup()

    def test_anti_honeypot_kills_synthetic_repos(self) -> None:
        self.assertIsNotNone(_SPAM_REPO_RX.search("WholeTroutMedia/protocol-conformance-relay"))
        self.assertIsNotNone(_SPAM_REPO_RX.search("limitlessprojects/Go-Hybrid"))
        self.assertIsNotNone(_SPAM_REPO_RX.search("zhangjiayang6835-cyber/bounty-plaza"))
        self.assertIsNotNone(_HONEYPOT_TITLE_RX.search("[Bounty $600 USDC] ... (recount_bot_fable004_clockwork)"))
        self.assertIsNone(_SPAM_REPO_RX.search("drizzle-team/drizzle-orm"))
        self.assertIsNone(_HONEYPOT_TITLE_RX.search("Fix SQL column wrapping for custom types"))

    def test_principal_ringfence_and_bandit_self_evolution(self) -> None:
        st0 = cashflow_status(write_obsidian=False, paths=self.paths)
        self.assertTrue(st0["ok"])
        self.assertEqual(st0["mission"]["start_gel"], 2000.0)
        self.assertEqual(st0["mission"]["target_gel"], 10000.0)
        self.assertTrue(st0["mission"]["principal_ringfenced"])

        # Ingest synthetic cloud opportunities across two lanes
        ing = ingest_cloud_cashflow(
            {
                "top_opportunities": [
                    {
                        "opp_id": "supe_test001",
                        "lane": "superteam_usdc",
                        "title": "[$500 USDC] Solana Capital Agent",
                        "url": "https://earn.superteam.fun/listing/test",
                        "payout_usd": 500.0,
                        "est_hours": 10.0,
                        "georgia_rail": "SOLANA_USDC_DIRECT_GEORGIA",
                        "competition": 4,
                        "ev_score": 45.0,
                        "summary": "Direct USDC payout",
                    },
                    {
                        "opp_id": "poly_test002",
                        "lane": "polymarket_resolution",
                        "title": "[ALERT ONLY] Short market",
                        "url": "https://polymarket.com/event/test",
                        "payout_usd": 40.0,
                        "est_hours": 2.0,
                        "georgia_rail": "PAPER_ALERT_ONLY_PROTECT_2000_GEL",
                        "competition": 2,
                        "ev_score": 10.0,
                        "summary": "Alert only",
                    },
                ]
            },
            paths=self.paths,
        )
        self.assertEqual(ing["ingested"], 2)

        # Paper-alert EV is strictly capped below real zero-risk cash lanes
        poly_ev = _compute_ev_score(
            payout_usd=500.0, est_hours=2.0, competition=1,
            georgia_rail="PAPER_ALERT_ONLY_PROTECT_2000_GEL", lane_weight=1.0,
        )
        usdc_ev = _compute_ev_score(
            payout_usd=500.0, est_hours=10.0, competition=4,
            georgia_rail="SOLANA_USDC_DIRECT_GEORGIA", lane_weight=1.35,
        )
        self.assertGreater(usdc_ev, poly_ev)

        # Log a $500 win in 5h on superteam_usdc -> GEL ledger increases & bandit weight rises!
        w0 = next(b["weight"] for b in st0["bandit"] if b["lane"] == "superteam_usdc")
        lg = log_cashflow_outcome(
            opp_id="supe_test001", status="won", amount_usd=500.0, hours_spent=5.0,
            payout_rail="SOLANA_USDC_DIRECT_GEORGIA", note="First USDC win", paths=self.paths,
        )
        self.assertTrue(lg["ok"])
        self.assertGreater(lg["mission"]["current_gel"], 3200.0)
        self.assertEqual(lg["mission"]["earned_usd"], 500.0)
        w1 = next(b["weight"] for b in lg["bandit"] if b["lane"] == "superteam_usdc")
        self.assertGreater(w1, w0)

        # Offline deterministic pitch works with zero LLM calls
        pi = pitch_opportunity("supe_test001", use_llm=False, paths=self.paths)
        self.assertTrue(pi["ok"])
        self.assertEqual(pi["source"], "deterministic_offline")
        self.assertIn("USDC", pi["pitch"])

        # Evolve prunes expired leads cleanly
        ev = evolve_cashflow(paths=self.paths)
        self.assertTrue(ev["ok"])


if __name__ == "__main__":
    unittest.main()
