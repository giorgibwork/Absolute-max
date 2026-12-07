import unittest

from omega_core import get_paths
from omega_core.darwin_loop import _goldfish_approved, _ruff_proposals


class DarwinEvolutionTests(unittest.TestCase):
    def test_goldfish_floor_and_llm_shapes(self):
        self.assertTrue(_goldfish_approved({"decision": "APPROVE"}))
        self.assertTrue(_goldfish_approved({"approved": True}))
        self.assertFalse(_goldfish_approved({"decision": "REJECT"}))
        self.assertFalse(_goldfish_approved({}))

    def test_ruff_fallback_produces_real_anchored_patches(self):
        p = get_paths()
        rel = "omega_core/memory.py"
        orig = (
            "from __future__ import annotations\n"
            "from omega_core.errors import swallow as _omega_swallow\n"
            "\n"
            "import hashlib\n"
            "\n"
            "print(hashlib, _omega_swallow)\n"
        )
        props = _ruff_proposals(rel, orig, p, limit=3)
        self.assertTrue(props, "Ruff fallback must produce at least one real patch")
        for pr in props:
            self.assertIn(pr["old"], orig)
            self.assertNotEqual(pr["old"], pr["new"])
            self.assertGreaterEqual(int(pr.get("ambition_score", 0)), 6)


if __name__ == "__main__":
    unittest.main()
