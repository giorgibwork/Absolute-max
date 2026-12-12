import unittest
from omega_core.darwin_loop import _is_cosmetic_only_diff, _evaluate_candidate
from omega_core.free_compute import active_role_chain
from omega_core.kernel import get_paths


class TestOmegaV20Evolution(unittest.TestCase):
    def test_darwin_blocks_comment_only_diff(self):
        old_s = "except Exception:  # noqa: BLE001 - clean offline fallback below"
        new_s = "except Exception:"
        self.assertTrue(_is_cosmetic_only_diff(old_s, new_s))

    def test_darwin_blocks_import_reorder_only(self):
        old_s = "import sys\nimport os"
        new_s = "import os\nimport sys"
        self.assertTrue(_is_cosmetic_only_diff(old_s, new_s))

    def test_darwin_allows_real_logic_change(self):
        old_s = "return x + 1"
        new_s = "return x + 2"
        self.assertFalse(_is_cosmetic_only_diff(old_s, new_s))

    def test_darwin_evaluate_rejects_cosmetic_without_worktree(self):
        p = get_paths()
        orig = "try:\n    pass\nexcept Exception:  # noqa: BLE001\n    x = 1\n"
        prop = {
            "rationale": "remove noqa",
            "old": "except Exception:  # noqa: BLE001",
            "new": "except Exception:",
            "ambition_score": 7,
            "predicted_delta": 0.1,
        }
        res = _evaluate_candidate(p, "omega_core/free_compute.py", {"evidence": "lint"}, orig, prop, "latency", 10.0)
        self.assertEqual(res.get("verdict"), "REJECTED_COSMETIC_ONLY")

    def test_free_compute_private_chain_is_zero_retention_only(self):
        self.assertEqual(active_role_chain("private", today_iso="2026-12-11"), ["opencode/deepseek-v4.1-flash-free"])

    def test_free_compute_auto_retires_muse_ember_after_dec_15(self):
        before = active_role_chain("code", today_iso="2026-12-15")
        after = active_role_chain("code", today_iso="2026-12-16")
        self.assertIn("opencode/muse-ember-1.1-free", before)
        self.assertNotIn("opencode/muse-ember-1.1-free", after)
        self.assertEqual(after[0], "opencode/nemotron-3.5-lightning-free")


if __name__ == "__main__":
    unittest.main()
