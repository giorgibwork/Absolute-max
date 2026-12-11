import unittest
from unittest import mock

from omega_core import get_paths
from omega_core.darwin_loop import _ask_darwin_patch, _goldfish_approved, _ruff_proposals, _salvage_patch_json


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


class DarwinPatchSalvageTests(unittest.TestCase):
    """Model JSON with unescaped quotes in code fields must not vanish silently
    (the recurring darwin_parse JSONDecodeErrors at a fixed column)."""

    _MALFORMED = (
        '{"rationale": "Cache the lookup", '
        '"old": "d = cache.get("key", default)", '
        '"new": "d = _lru_get("key", default)", '
        '"predicted_delta": 0.42, "ambition_score": 7}'
    )

    def test_salvage_recovers_unescaped_quote_fields(self):
        out = _salvage_patch_json(self._MALFORMED)
        self.assertIsNotNone(out)
        self.assertEqual(out["rationale"], "Cache the lookup")
        self.assertEqual(out["old"], 'd = cache.get("key", default)')
        self.assertEqual(out["new"], 'd = _lru_get("key", default)')
        self.assertAlmostEqual(out["predicted_delta"], 0.42)
        self.assertEqual(out["ambition_score"], 7)

    def test_salvage_rejects_garbage_and_missing_keys(self):
        self.assertIsNone(_salvage_patch_json("not json at all"))
        self.assertIsNone(_salvage_patch_json('{"rationale": "x"}'))

    def test_ask_darwin_patch_falls_back_to_salvage(self):
        def fake_rest(prompt, **kw):
            return {"ok": True, "text": self._MALFORMED}

        with mock.patch("omega_core.critic.call_gemini_rest", side_effect=fake_rest):
            out = _ask_darwin_patch("omega_core/x.py", "d = cache.get('k')\n", "evidence")
        self.assertIsNotNone(out)
        self.assertEqual(out["old"], 'd = cache.get("key", default)')


if __name__ == "__main__":
    unittest.main()
