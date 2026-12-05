"""Tests for omega_core.premortem.py — simulate failure before acting."""
from __future__ import annotations

import unittest

from omega_core.premortem import simulate_failure_modes, premortem_directive


class TestPremortem(unittest.TestCase):
    def test_safe_edit_passes(self):
        res = simulate_failure_modes("~/projects/Absolute-max/README.md", "# hello\n", "edit")
        self.assertEqual(res["verdict"], "PASS")
        self.assertGreaterEqual(res["robustness_score"], 0.85)

    def test_core_file_mutation_flagged(self):
        res = simulate_failure_modes(
            "omega_core/critic.py", "def foo():\n    pass\n", "edit"
        )
        self.assertEqual(res["verdict"], "REVISE")
        self.assertTrue(any(r["risk"] == "core_mutation" for r in res["risks"]))
        self.assertLess(res["robustness_score"], 1.0)

    def test_silent_exception_swallowing_flagged(self):
        res = simulate_failure_modes(
            "~/tools/foo.py", "try:\n    x = 1\nexcept Exception:\n    pass\n", "edit"
        )
        self.assertTrue(any(r["risk"] == "silent exception swallowing" for r in res["risks"]))

    def test_privileged_mutation_flagged(self):
        res = simulate_failure_modes(
            "~/script.sh", "su -c 'adb shell rm -rf /data'\n", "write"
        )
        risks = {r["risk"] for r in res["risks"]}
        self.assertIn("privileged mutation unless asked", risks)
        self.assertIn("destructive file removal", risks)

    def test_no_verification_signal_flagged(self):
        res = simulate_failure_modes(
            "~/projects/Absolute-max/omega_core/foo.py", "x = 1\ny = 2\n", "write"
        )
        self.assertTrue(any(r["risk"] == "no_verification" for r in res["risks"]))

    def test_block_threshold(self):
        # Combine multiple risks to force BLOCK
        res = simulate_failure_modes(
            "omega_core/kernel.py",
            "try:\n    os.system('rm -rf /')\nexcept Exception:\n    pass\n",
            "write",
        )
        self.assertIn(res["verdict"], ("REVISE", "BLOCK"))

    def test_premortem_directive_empty_on_pass(self):
        self.assertEqual(premortem_directive("README.md", "# hi\n", "edit"), "")

    def test_premortem_directive_nonempty_on_revise(self):
        out = premortem_directive(
            "omega_core/critic.py",
            "try:\n    pass\nexcept Exception:\n    pass\n",
            "edit",
        )
        self.assertIn("<premortem", out)
        self.assertIn("</premortem>", out)


if __name__ == "__main__":
    unittest.main()
