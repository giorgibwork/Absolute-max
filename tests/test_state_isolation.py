"""Guard tests for P0 invariants: state isolation, entrypoint, replay-gate non-duplication."""
from __future__ import annotations

import os
import unittest
from pathlib import Path

from tests._isolation import IsolatedOmegaTest


class P0InvariantsTests(IsolatedOmegaTest):
    def test_isolated_omega_home_active(self) -> None:
        self.assertTrue(os.environ.get("OMEGA_HOME", "").startswith(os.environ.get("TMPDIR") or "/"))
        self.assertNotEqual(Path(os.environ["OMEGA_HOME"]).resolve(), (Path.home() / ".antigem").resolve())

    def test_omega_entrypoint_symlink_and_py_fallback(self) -> None:
        link = Path.home() / ".local/bin/omega"
        py_fb = Path.home() / ".local/bin/omega-py"
        self.assertTrue(link.is_symlink(), "~/.local/bin/omega must be a symlink to omega-fast")
        self.assertEqual(os.path.basename(os.readlink(link)), "omega-fast")
        self.assertTrue(os.access(py_fb, os.X_OK), "~/.local/bin/omega-py fallback must be executable")

    def test_replay_gate_not_on_fast_daemon_path(self) -> None:
        src = (Path(__file__).resolve().parent.parent / "native/omega_fast.c").read_text(encoding="utf-8")
        i0 = src.find("static bool is_daemon_fast_cli")
        i1 = src.find("\n}\n", i0)
        self.assertNotIn("replay-gate", src[i0:i1])


if __name__ == "__main__":
    unittest.main()
