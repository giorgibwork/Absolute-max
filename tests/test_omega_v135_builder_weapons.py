"""Regression tests for OMEGA APEX v13.5 — Builder Weapons Suite (`omega ship` + `omega preview`).

Verifies end-to-end with zero network flakiness and Android+Ubuntu portability:
1. `omega ship init` scaffolds clean `vite-ts` and `python` projects with CI + `$0` GitHub Pages deploy.
2. `omega ship check` runs compile/lint/tests + hard-blocks leaked secrets in git diff!
3. `omega ship workspace` + `deploy_readiness` report live repo board & `$0` channels.
4. `omega preview` serves a local HTML directory on ephemeral port, detects missing viewport & broken 404 assets, and passes clean mobile-ready HTML!
5. `omega_cloud_army.yml` contains the `visual-qa` Playwright Chromium job + `cloud_army` ingests visual QA PNGs cleanly.
6. Zero circular imports across all `omega_core/` modules!
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from omega_core import ensure_dirs, get_paths
from omega_core.cloud_army import _ingest_synced_artifacts
from omega_core.oss_arsenal import code_metrics
from omega_core.project_ship import deploy_readiness, detect_stack, init_project, ship_check, workspace_board
from omega_core.web_preview import audit_local_dir


def _tmp_dir() -> str:
    return os.environ.get("TMPDIR") or tempfile.gettempdir()


class TestOmegaV135BuilderWeapons(unittest.TestCase):
    def test_01_ship_init_and_check_clean_python_and_vite_projects(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            # Python project scaffold + ship check PASS
            r_py = init_project("demo-py-app", stack="python", dest_root=td)
            self.assertTrue(r_py["ok"], r_py)
            p_py = r_py["path"]
            st = detect_stack(p_py)
            self.assertIn("python", st["stacks"])
            chk = ship_check(p_py, run_tests=True)
            self.assertTrue(chk["ok"], chk)
            self.assertEqual(chk["verdict"], "SHIP_READY")
            self.assertTrue(chk["gates"]["tests"]["passed"])

            # Secret-leak gate MUST hard-block if a real-shaped key is added to a tracked file!
            subprocess.run(["git", "-C", p_py, "add", "-A"], check=True, capture_output=True)
            subprocess.run(
                ["git", "-C", p_py, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "init"],
                check=True, capture_output=True,
            )
            bad_f = Path(p_py) / "demo_py_app" / "main.py"
            bad_f.write_text(bad_f.read_text() + '\nKEY = "AIzaSy' + 'A' * 33 + '"\n', encoding="utf-8")
            chk_leak = ship_check(p_py, run_tests=False)
            self.assertFalse(chk_leak["ok"])
            self.assertEqual(chk_leak["verdict"], "BLOCKED")
            self.assertTrue(any("Secret leak" in b for b in chk_leak["blockers"]))

            # Vite-TS project scaffold includes GitHub Pages $0 deploy workflow
            r_vt = init_project("demo-web", stack="vite-ts", dest_root=td)
            self.assertTrue(r_vt["ok"], r_vt)
            self.assertTrue((Path(r_vt["path"]) / ".github" / "workflows" / "deploy_pages.yml").is_file())

            # Workspace board sees both repos
            wb = workspace_board(root=td)
            self.assertTrue(wb["ok"])
            self.assertEqual(wb["total_repos"], 2)

    def test_02_web_preview_local_dom_viewport_and_broken_asset_detection(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            # Good mobile-ready page with existing JS asset -> PASS
            good_dir = Path(td) / "good"
            good_dir.mkdir()
            (good_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
            (good_dir / "index.html").write_text(
                '<!doctype html><html><head><title>Good App</title>'
                '<meta name="viewport" content="width=device-width, initial-scale=1.0"/>'
                '<meta name="description" content="Test"/></head>'
                '<body><h1>Hi</h1><script src="/app.js"></script></body></html>',
                encoding="utf-8",
            )
            rg = audit_local_dir(str(good_dir))
            self.assertTrue(rg["ok"], rg)
            self.assertEqual(rg["verdict"], "PASS")
            self.assertTrue(rg["has_viewport"])
            self.assertEqual(rg["broken_assets"], [])

            # Bad page missing viewport + broken 404 script -> FAIL with P0 issues
            bad_dir = Path(td) / "bad"
            bad_dir.mkdir()
            (bad_dir / "index.html").write_text(
                '<html><head></head><body><script src="/missing_bundle.js"></script></body></html>',
                encoding="utf-8",
            )
            rb = audit_local_dir(str(bad_dir))
            self.assertFalse(rb["ok"])
            codes = {i["code"] for i in rb["issues"]}
            self.assertIn("MISSING_VIEWPORT", codes)
            self.assertIn("BROKEN_ASSETS", codes)

    def test_03_cloud_visual_qa_workflow_ingest_deploy_check_and_zero_cycles(self) -> None:
        wf = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "omega_cloud_army.yml"
        self.assertIn("visual-qa:", wf.read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory(dir=_tmp_dir()) as td:
            p = get_paths(td)
            ensure_dirs(p)
            rdir = Path(td) / "vqa_run"
            rdir.mkdir()
            (rdir / "visual_qa_report.json").write_text(json.dumps({"ok": True, "url": "https://example.com"}), encoding="utf-8")
            (rdir / "desktop_1440x900.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            ing = _ingest_synced_artifacts(str(rdir), p)
            self.assertTrue(ing.get("visual_qa_synced"))
            self.assertEqual(len(ing.get("visual_qa_screenshots") or []), 1)

        dr = deploy_readiness()
        self.assertTrue(dr["ok"])
        self.assertIn("python_ruff", dr["ready_channels"])

        repo_root = Path(__file__).resolve().parent.parent
        cm = code_metrics(str(repo_root / "omega_core"))
        self.assertEqual(cm["python_graph"]["circular_imports"], [])


if __name__ == "__main__":
    unittest.main()
