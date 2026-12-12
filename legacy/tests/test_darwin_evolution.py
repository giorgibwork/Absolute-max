import os
import unittest
from unittest import mock

from omega_core import get_paths
from omega_core.darwin_loop import _ask_darwin_patch, _goldfish_approved, _ruff_proposals, _salvage_patch_json, _tree_compiles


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

    def test_salvage_handles_reordered_keys(self):
        reordered = (
            '{"old": "x = f("a")", "new": "x = g("a")", '
            '"rationale": "swap f for g", "predicted_delta": 0.3, "ambition_score": 6}'
        )
        out = _salvage_patch_json(reordered)
        self.assertIsNotNone(out)
        self.assertEqual(out["old"], 'x = f("a")')
        self.assertEqual(out["new"], 'x = g("a")')
        self.assertEqual(out["rationale"], "swap f for g")
        self.assertEqual(out["ambition_score"], 6)

    def test_salvage_rejects_garbage_and_missing_keys(self):
        self.assertIsNone(_salvage_patch_json("not json at all"))
        self.assertIsNone(_salvage_patch_json('{"rationale": "x"}'))

    def test_salvage_never_raises_on_mutated_json(self):
        # Ephyra-style property fuzz (deterministic seed): mutations of a valid
        # patch must never raise; a result is None or a well-shaped dict.
        import random

        rng = random.Random(42)
        base = (
            '{"rationale": "r", "old": "x = f(1)", "new": "x = g(2)", '
            '"predicted_delta": 0.5, "ambition_score": 7}'
        )
        alphabet = '",:{}[]\\ \nabcxyz0189'
        for _ in range(300):
            s = list(base)
            for _m in range(rng.randint(1, 4)):
                op = rng.random()
                i = rng.randrange(len(s))
                if op < 0.4:
                    s[i] = rng.choice(alphabet)
                elif op < 0.7 and len(s) > 10:
                    del s[i]
                else:
                    s.insert(i, rng.choice(alphabet))
            out = _salvage_patch_json("".join(s))
            if out is not None:
                self.assertTrue({"rationale", "old", "new"} <= set(out), out)
                self.assertIsInstance(out["predicted_delta"], float)
                self.assertIsInstance(out["ambition_score"], int)

    def test_ask_darwin_patch_falls_back_to_salvage(self):
        def fake_rest(prompt, **kw):
            return {"ok": True, "text": self._MALFORMED}

        with mock.patch("omega_core.critic.call_gemini_rest", side_effect=fake_rest):
            out = _ask_darwin_patch("omega_core/x.py", "d = cache.get('k')\n", "evidence")
        self.assertIsNotNone(out)
        self.assertEqual(out["old"], 'd = cache.get("key", default)')

    def test_tree_compiles_detects_broken_file(self):
        import tempfile
        from dataclasses import replace

        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or os.path.expanduser("~")) as td:
            # repo_root is derived from the real checkout; point it at the temp tree.
            paths = replace(get_paths(td), repo_root=td)
            core = os.path.join(td, "omega_core")
            os.makedirs(core)
            with open(os.path.join(core, "good.py"), "w", encoding="utf-8") as f:
                f.write("x = 1\n")
            self.assertTrue(_tree_compiles(paths))
            with open(os.path.join(core, "bad.py"), "w", encoding="utf-8") as f:
                f.write("def broken(:\n")
            self.assertFalse(_tree_compiles(paths))


if __name__ == "__main__":
    unittest.main()
