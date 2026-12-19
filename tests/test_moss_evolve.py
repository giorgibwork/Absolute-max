import tempfile
import unittest
from pathlib import Path

from scripts import moss_evolve as me


class TestMossEvolveGates(unittest.TestCase):
    def test_immutable_core_paths_blocked(self) -> None:
        violations = me.check_immutable_paths(
            [
                "omega_core/router.py",
                "native/omega-daemon/src/main.rs",
                "tests/unfakeable_everything_test.py",
                ".github/workflows/ci.yml",
            ]
        )
        self.assertEqual(
            violations,
            [
                "native/omega-daemon/src/main.rs",
                "tests/unfakeable_everything_test.py",
                ".github/workflows/ci.yml",
            ],
        )

    def test_dimension_gate_blocks_single_regression(self) -> None:
        base = {"ruff_errors": 0, "tests_passed": 10, "tests_failed": 0}
        # Higher tests_passed cannot mask a ruff error or immutable violation
        cand_ruff = {"ruff_errors": 1, "tests_passed": 15, "tests_failed": 0, "immutable_violations": 0}
        res1 = me.evaluate_dimension_gate(base, cand_ruff)
        self.assertFalse(res1["passed"])
        self.assertTrue(any("ruff_errors" in r for r in res1["regressions"]))

        cand_ok = {
            "ruff_errors": 0,
            "tests_passed": 10,
            "tests_failed": 0,
            "immutable_violations": 0,
            "oversized_skills": 0,
            "changed_files": 2,
            "changed_lines": 40,
        }
        res2 = me.evaluate_dimension_gate(base, cand_ok)
        self.assertTrue(res2["passed"])

    def test_skill_size_cap_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            small = Path(td) / "ok.md"
            big = Path(td) / "bloat.md"
            small.write_text("x" * 1024, encoding="utf-8")
            big.write_text("x" * (me.MAX_SKILL_BYTES + 1), encoding="utf-8")
            over = me.check_skill_size_caps([small, big])
            self.assertEqual(len(over), 1)
            self.assertEqual(Path(over[0]["path"]).name, "bloat.md")


if __name__ == "__main__":
    unittest.main()
