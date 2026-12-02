"""Unit tests for OMEGA v10.0 Open-Source Capability Arsenal."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests._isolation import IsolatedOmegaTest


class OssArsenalTests(IsolatedOmegaTest):
    def test_solve_math_exact_and_calculus(self) -> None:
        from omega_core.oss_arsenal import solve_math
        r1 = solve_math("x**2 - 5*x + 6 = 0", solve_for="x")
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["exact"], ["2", "3"])
        r2 = solve_math("x**3 + 2*x", diff_var="x")
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["exact"], "3*x**2 + 2")

    def test_doc_read_docx_and_xlsx(self) -> None:
        import docx
        import openpyxl
        from omega_core.oss_arsenal import doc_read

        with tempfile.TemporaryDirectory() as td:
            dp = Path(td) / "sample.docx"
            d = docx.Document()
            d.add_paragraph("OMEGA APEX v10 test doc")
            d.save(str(dp))
            r_doc = doc_read(str(dp))
            self.assertTrue(r_doc["ok"])
            self.assertIn("OMEGA APEX v10", r_doc["content"])

            xp = Path(td) / "sample.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["Metric", "Value"])
            ws.append(["LatencyMs", 4.5])
            wb.save(str(xp))
            r_xl = doc_read(str(xp))
            self.assertTrue(r_xl["ok"])
            self.assertIn("LatencyMs | 4.5", r_xl["content"])

    def test_code_metrics_and_ast_search(self) -> None:
        from omega_core.oss_arsenal import ast_search, code_metrics
        repo = Path(__file__).resolve().parent.parent / "omega_core"
        cm = code_metrics(str(repo))
        self.assertTrue(cm["ok"])
        self.assertGreater(cm["python_graph"]["modules"], 20)
        ast_r = ast_search("func", str(repo / "errors.py"), name_rx="swallow")
        self.assertTrue(ast_r["ok"])
        self.assertGreaterEqual(ast_r["count"], 1)


if __name__ == "__main__":
    unittest.main()
