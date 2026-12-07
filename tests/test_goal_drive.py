import os
import tempfile
import unittest

from omega_core import ensure_dirs, get_paths
from omega_core.goal_drive import block, check, clear_drive, load, set_drive


class GoalDriveTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or os.path.expanduser("~"))
        os.environ["OMEGA_HOME"] = self.td.name
        self.paths = get_paths()
        ensure_dirs(self.paths)
        self.flag = os.path.join(self.td.name, "done.flag")

    def tearDown(self):
        os.environ.pop("OMEGA_HOME", None)
        self.td.cleanup()

    def test_drive_blocks_until_acceptance_passes(self):
        d = set_drive("make it perfect", f'test -f "{self.flag}"', paths=self.paths, conv_id="chatA")
        self.assertTrue(d["active"])
        self.assertIn("goal_drive ACTIVE", block(self.paths, conv_id="chatA"))
        self.assertEqual(block(self.paths, conv_id="chatB"), "")  # no bleed into other chats
        self.assertEqual(block(self.paths), "")
        r1 = check(self.paths, force=True)
        self.assertTrue(r1["active"])
        self.assertFalse(r1["met"])
        with open(self.flag, "w") as f:
            f.write("ok")
        r2 = check(self.paths, force=True)
        self.assertFalse(r2["active"])
        self.assertTrue(r2["met"])
        self.assertEqual(block(self.paths), "")

    def test_cancel(self):
        set_drive("x", "false", paths=self.paths)
        clear_drive(self.paths)
        self.assertFalse(load(self.paths)["active"])


if __name__ == "__main__":
    unittest.main()
