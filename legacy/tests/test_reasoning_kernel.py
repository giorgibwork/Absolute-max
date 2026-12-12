import os
import tempfile
import unittest

from omega_core import ensure_dirs, get_paths, OmegaPaths
from omega_core.constitution import DEFAULT_CONSTRAINTS, block, digest, load, seed
from omega_core.extreme_mode import STAGES, anchor_block, clear, detect, latch, mark, state
from omega_core.reasoning_gate import audit


class ReasoningKernelTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or os.path.expanduser("~"))
        self.root = self.td.name
        os.environ["OMEGA_HOME"] = self.root
        self.paths = get_paths()
        ensure_dirs(self.paths)
        seed(self.paths)

    def tearDown(self):
        os.environ.pop("OMEGA_HOME", None)
        self.td.cleanup()

    def test_constitution_seed_load_digest(self):
        self.assertEqual(seed(self.paths), len(DEFAULT_CONSTRAINTS))
        self.assertEqual(len(load(self.paths)), len(DEFAULT_CONSTRAINTS))
        self.assertEqual(digest(self.paths), digest(self.paths))
        self.assertIn("<pinned_constraints>", block(self.paths))

    def test_extreme_latch_and_anchor(self):
        self.assertFalse(state(self.paths)["latched"])
        self.assertTrue(detect("/be-delusional make it 100x"))
        latch("make the whole thing maxed", self.paths, conv_id="chatA")
        mark("objective", "baseline measured", self.paths)
        self.assertEqual(anchor_block(self.paths, conv_id="chatB"), "")  # no bleed into other chats
        self.assertEqual(anchor_block(self.paths), "")
        a = anchor_block(self.paths, conv_id="chatA")
        self.assertIn("extreme_mode latched", a)
        self.assertIn("objective", a)
        self.assertIn("move37", a)
        self.assertEqual(len(STAGES), 12)
        clear(self.paths)
        self.assertEqual(anchor_block(self.paths), "")

    def test_unified_gate_shape(self):
        r = audit("t1", "fix this", "Everything is fixed", paths=self.paths)
        self.assertIsInstance(r["block"], bool)
        self.assertIn("defects", r)
        self.assertGreaterEqual(r["pins"], 1)

    def test_max_gate_rejects_consensus_only_report(self):
        import subprocess
        gate = os.path.expanduser("~/tools/non_consensus_gate.py")
        if not os.path.isfile(gate):
            self.skipTest("gate not installed")
        md = (
            "## Evidence\n- https://techcrunch.com/2026/01/01/ai-trends\n"
            "- https://blog.example.com/best-practices\n- https://news.example.org/x\n"
            "## Contrarian / Non-Consensus Point\n- Static allowlists ignore undoability; measured gating cuts recovery cost by 18% in trials.\n"
            "## Falsification Check\n- Fails if any REV3 command returns allow without approval in 20 probe cases.\n"
            "## UNVERIFIED\n- None\n"
        )
        r = subprocess.run(["python3", gate, "-", "--max"], input=md, capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, msg=r.stdout)
        self.assertIn("hostile/primary source", r.stdout)

    def test_missing_omega_home_falls_back(self):
        bogus = os.path.join(self.root, "deleted_test_home_zz")
        os.environ["OMEGA_HOME"] = bogus
        p = get_paths()
        self.assertTrue(p.vault_db.endswith("/.antigem/memory/omega_vault.db"))


if __name__ == "__main__":
    unittest.main()
