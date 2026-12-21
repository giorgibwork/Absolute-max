from __future__ import annotations

import unittest
from pathlib import Path

from omega_core.oss_arsenal import code_metrics


class LiveOssArsenalTests(unittest.TestCase):
    def test_workflow_modules_exist_and_have_no_import_time_cycles(self) -> None:
        root = Path(__file__).resolve().parents[1]
        for module in ("oss_arsenal", "quant_lab", "bounty_sniper", "cashflow_os"):
            self.assertTrue((root / "omega_core" / f"{module}.py").is_file(), module)
        graph = code_metrics(str(root / "omega_core"))["python_graph"]
        self.assertEqual(graph["import_time_circular_imports"], [])
        self.assertIsInstance(graph["circular_imports"], list)


if __name__ == "__main__":
    unittest.main()
