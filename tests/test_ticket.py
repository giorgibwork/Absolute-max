"""Tests for Ticket and Tool Projection (TICKET-AND-TOOLS v5.4)."""
import unittest
import tempfile
import os

from omega_core.ticket import (
    Ticket,
    TicketRegistry,
    check_tool_class_allowed,
    truth_category,
    ticket_to_text,
    parse_ticket_text,
    VALID_TOOL_CLASSES,
    VALID_STATES,
    VALID_TRUTH_CATEGORIES,
)
from omega_core import get_paths


class TestTicketCreation(unittest.TestCase):
    def test_valid_ticket(self):
        t = Ticket(
            goal="Fix audio HAL stutter",
            success="0 underruns in 120s capture",
            fail="Kernel panic or reboot",
            max_turns=10,
            tool_class="SHELL",
            risk="T1",
            model_tier="standard",
        )
        self.assertIsNotNone(t.ticket_id)
        self.assertEqual(t.state, "Draft")
        self.assertTrue(t.ticket_id.startswith("TKT-"))

    def test_requires_approval_high_risk(self):
        t = Ticket(goal="g", success="s", fail="f", max_turns=5, risk="T2")
        self.assertTrue(t.requires_approval())

    def test_requires_approval_device(self):
        t = Ticket(goal="g", success="s", fail="f", max_turns=5, tool_class="DEVICE")
        self.assertTrue(t.requires_approval())

    def test_invalid_tool_class(self):
        with self.assertRaises(ValueError):
            Ticket(goal="g", success="s", fail="f", max_turns=5, tool_class="INVALID")

    def test_invalid_risk(self):
        with self.assertRaises(ValueError):
            Ticket(goal="g", success="s", fail="f", max_turns=5, risk="T9")

    def test_empty_goal(self):
        with self.assertRaises(ValueError):
            Ticket(goal="", success="s", fail="f", max_turns=5)


class TestTicketRegistry(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.registry = TicketRegistry(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_create_and_get(self):
        t = Ticket(goal="Test goal", success="Test success", fail="Test fail", max_turns=5)
        tid = self.registry.create(t)
        t2 = self.registry.get(tid)
        self.assertIsNotNone(t2)
        self.assertEqual(t2.goal, "Test goal")
        self.assertEqual(t2.state, "Draft")

    def test_list_all(self):
        self.registry.create(Ticket(goal="g1", success="s", fail="f", max_turns=1))
        self.registry.create(Ticket(goal="g2", success="s", fail="f", max_turns=1))
        tickets = self.registry.list_all()
        self.assertEqual(len(tickets), 2)

    def test_update_state(self):
        t = Ticket(goal="g", success="s", fail="f", max_turns=1)
        tid = self.registry.create(t)
        self.registry.update_state(tid, "Verified")
        t2 = self.registry.get(tid)
        self.assertEqual(t2.state, "Verified")


class TestCheckToolClassAllowed(unittest.TestCase):
    def test_no_ticket_readonly_allowed(self):
        allowed, reason = check_tool_class_allowed(None, "read_file", caller_ring=0)
        self.assertTrue(allowed)

    def test_no_ticket_shell_denied(self):
        allowed, reason = check_tool_class_allowed(None, "run_command", caller_ring=0)
        self.assertFalse(allowed)
        self.assertIn("ticket", reason.lower())

    def test_ticket_shell_allowed_correct_ring(self):
        t = Ticket(goal="g", success="s", fail="f", max_turns=5, tool_class="SHELL", risk="T0")
        allowed, reason = check_tool_class_allowed(t, "run_command", caller_ring=2)
        self.assertTrue(allowed)

    def test_ticket_shell_denied_wrong_ring(self):
        t = Ticket(goal="g", success="s", fail="f", max_turns=5, tool_class="SHELL", risk="T0")
        allowed, reason = check_tool_class_allowed(t, "run_command", caller_ring=0)
        self.assertFalse(allowed)
        self.assertIn("ring", reason.lower())

    def test_ticket_edit_tool_allowed(self):
        t = Ticket(goal="g", success="s", fail="f", max_turns=5, tool_class="EDIT", risk="T0")
        allowed, reason = check_tool_class_allowed(t, "write_file", caller_ring=2)
        self.assertTrue(allowed)

    def test_high_risk_unverified_denied(self):
        t = Ticket(goal="g", success="s", fail="f", max_turns=5, tool_class="SHELL", risk="T2", state="Draft")
        allowed, reason = check_tool_class_allowed(t, "run_command", caller_ring=2)
        self.assertFalse(allowed)
        self.assertIn("approval", reason.lower())

    def test_high_risk_verified_allowed(self):
        t = Ticket(goal="g", success="s", fail="f", max_turns=5, tool_class="SHELL", risk="T2", state="Verified")
        allowed, reason = check_tool_class_allowed(t, "run_command", caller_ring=2)
        self.assertTrue(allowed)


class TestTruthCategory(unittest.TestCase):
    def test_valid_categories(self):
        for cat in VALID_TRUTH_CATEGORIES:
            self.assertEqual(truth_category(cat), cat)

    def test_invalid_defaults_to_unknown(self):
        self.assertEqual(truth_category("nonsense"), "unknown")


class TestTicketTextRoundtrip(unittest.TestCase):
    def test_to_text_and_back(self):
        t = Ticket(
            goal="Fix audio stutter",
            success="0 underruns in 120s",
            fail="Kernel panic",
            max_turns=10,
            tool_class="SHELL",
            risk="T1",
            model_tier="standard",
            deliverables=["patched driver"],
            scope=["audio HAL"],
        )
        text = ticket_to_text(t)
        t2 = parse_ticket_text(text)
        self.assertEqual(t2.goal, t.goal)
        self.assertEqual(t2.success, t.success)
        self.assertEqual(t2.fail, t.fail)
        self.assertEqual(t2.max_turns, t.max_turns)
        self.assertEqual(t2.tool_class, t.tool_class)
        self.assertEqual(t2.risk, t.risk)
        self.assertEqual(t2.deliverables, t.deliverables)
        self.assertEqual(t2.scope, t.scope)


if __name__ == "__main__":
    unittest.main()
