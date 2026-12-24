"""Live build + verification test for scripts/export_astra_bundle.py."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import tarfile
import unittest


def _load_exporter():
    fp = Path.home() / "projects/Absolute-max/scripts/export_astra_bundle.py"
    spec = importlib.util.spec_from_file_location("export_astra_bundle", fp)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class TestExportAstraBundle(unittest.TestCase):
    def test_redaction_and_live_bundle_build(self) -> None:
        mod = _load_exporter()
        fake_a = "sk" + "-" + ("a" * 24)
        fake_b = "AIza" + ("B" * 34)
        cleaned, hits = mod.scrub_text(f"token={fake_a} key={fake_b}")
        self.assertGreaterEqual(hits, 2)
        self.assertNotIn(fake_a, cleaned)
        self.assertNotIn(fake_b, cleaned)

        out = Path("/sdcard/Download/omega_astra_bundle.tar.gz")
        if not out.parent.is_dir():
            out = Path.home() / "omega_astra_bundle.tar.gz"
        rc = mod.main(["--out", str(out)])
        self.assertEqual(rc, 0)
        self.assertTrue(out.is_file())
        with tarfile.open(out, "r:gz") as tf:
            names = tf.getnames()
            self.assertIn("MANIFEST.json", names)


if __name__ == "__main__":
    unittest.main()
