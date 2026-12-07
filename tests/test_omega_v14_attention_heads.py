"""Unit tests for OMEGA APEX v14.5 — Attention Heads Max automatic OS hooks & IMPOSSIBLE.md ledger."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from omega_core import get_paths
from omega_core.attention_heads import (
    audit_attention_heads_stop,
    heads_status,
    list_ceilings,
    log_impossible_ceiling,
    route_attention_heads,
)
from omega_core.cognitive_kernel import audit_draft_cognition


class TestOmegaV14AttentionHeads(unittest.TestCase):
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

    def test_automatic_routing_all_modes(self) -> None:
        self.assertFalse(route_attention_heads("hi", tier="trivial")["active"])
        r_m37 = route_attention_heads("none of this is going to work, find a hidden loophole or orthogonal edge")
        self.assertEqual(r_m37["route"], "move-37")
        self.assertIn("Move-37", r_m37["directive"])

        r_si = route_attention_heads("give me a roadmap in 2 months to ship this")
        self.assertEqual(r_si["route"], "be-superintelligent")
        self.assertIn("÷30", r_si["directive"])

        r_full = route_attention_heads("/goal /boost none of this works, need 10000 GEL in 2 months, find hidden loophole")
        self.assertEqual(r_full["route"], "full_stack")
        self.assertEqual(len(r_full["skills"]), 4)

        r_amb = route_attention_heads("audit this database architecture deeply")
        self.assertEqual(r_amb["route"], "be-ambitious")

    def test_stop_hook_flags_obvious_cliches_on_move37(self) -> None:
        req = "none of this is going to work, find a real hidden loophole to 5x my money"
        slop = (
            "Here is a solid realistic plan to reach your goal: first you should update your resume and "
            "apply on Upwork for remote developer jobs. Also build a portfolio and send cold emails to founders "
            "while keeping a steady routine every morning for two months until you land enough clients."
        )
        defs = audit_attention_heads_stop(req, slop)
        self.assertTrue(any(d["code"] == "OBVIOUS_DIRECT_MOVE_SLOP" for d in defs), defs)

        # Cognitive kernel inherits the same guard automatically
        cog = audit_draft_cognition(req, slop)
        self.assertTrue(any(d["code"] == "OBVIOUS_DIRECT_MOVE_SLOP" for d in cog["defects"]), cog)

        # Orthogonal Move-37 response with explicit Adversarial Kill Log passes cleanly
        good = (
            "Adversarial Kill Log: killed consensus job boards. Hidden defaults: (1) trading time linearly. "
            "Move 37 (Contract Dissolution + Control Inversion): target non-dilutive Superteam Georgia Instagrants "
            "and Stellar SCF Kickstart awards because they fund shipped prototypes directly without job interviews."
        )
        self.assertEqual(audit_attention_heads_stop(req, good), [])

    def test_impossible_ceilings_ledger_and_status(self) -> None:
        st = heads_status(paths=self.paths)
        self.assertTrue(st["auto_hooks"]["pre_invocation_router"])
        self.assertTrue(st["auto_hooks"]["stop_anti_slop_guard"])
        if (Path.home() / ".config/opencode/skills").is_dir():
            self.assertTrue(st["ok"], st)
            self.assertEqual(len(st["skills_installed"]), 5)
        res = log_impossible_ceiling(
            "quant_test",
            "Zero-capital risk-free 500% passive APY in 60 days",
            "Violates no-arbitrage bounds on liquid public markets without information/labor/grant subsidy.",
            paths=self.paths,
        )
        self.assertTrue(res["ok"])
        cl = list_ceilings(paths=self.paths)
        self.assertEqual(cl["count"], 1)


if __name__ == "__main__":
    unittest.main()
