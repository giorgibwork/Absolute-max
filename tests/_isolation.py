"""Shared isolated OMEGA_HOME test base class (P0.5)."""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest


class IsolatedOmegaTest(unittest.TestCase):
    """Isolates OMEGA_HOME to a temp dir in $TMPDIR so tests never pollute live ~/.antigem/state."""

    _orig_omega_home: str | None = None
    _iso_dir: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        cls._iso_dir = tempfile.mkdtemp(prefix="omega_iso_", dir=base)
        for sub in ("state", "memory", "omega", "uploads"):
            os.makedirs(os.path.join(cls._iso_dir, sub), exist_ok=True)
        cls._orig_omega_home = os.environ.get("OMEGA_HOME")
        os.environ["OMEGA_HOME"] = cls._iso_dir

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._orig_omega_home is None:
            os.environ.pop("OMEGA_HOME", None)
        else:
            os.environ["OMEGA_HOME"] = cls._orig_omega_home
        if cls._iso_dir:
            shutil.rmtree(cls._iso_dir, ignore_errors=True)
        super().tearDownClass()
